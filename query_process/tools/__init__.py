# -*- coding: utf-8 -*-
"""Agent 工具注册表：OpenAI function calling schema + 本地执行器。

工具清单：
- search_kb      : 复用现有检索链（改写→确认→三路召回→RRF→重排）查知识库；
- web_search     : 复用 node_web_search 的手写 MCP 客户端（百炼联网搜索）；
- get_weather    : 通过 Open-Meteo 查询城市未来五天天气；
- plan_itinerary : 基于已收集资料合成结构化行程 JSON。

设计要点：
- execute_tool(name, arguments) -> str：统一入口，工具内部异常自己兜底返回错误文本，
  绝不抛出（function calling 循环里工具崩溃会让整个 Agent 挂掉）；
- search_kb 返回带 [文件|城市] 标注的证据文本，供规划引用与 citations 收集。
"""
import json
import re
import threading
from dataclasses import dataclass, field
from typing import Dict, List

from app.conf.settings import settings
from app.core.logger import logger

# ---- OpenAI function calling 工具 schema（给模型的"工具说明书"）----
TOOLS_SCHEMA: List[dict] = [
    {
        "type": "function",
        "function": {
            "name": "search_kb",
            "description": "在旅游知识库中检索攻略资料（景点/线路/美食/酒店/交通）。规划行程前必须先用它获取真实资料，可换不同关键词多次调用。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "检索问题，如：成都必去景点"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": "联网搜索最新信息（知识库可能没有的时效性内容）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "搜索关键词"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_weather",
            "description": "查询城市未来5天真实天气（Open-Meteo 开放数据），用于行程安排的天气参考。",
            "parameters": {
                "type": "object",
                "properties": {
                    "city": {"type": "string", "description": "城市名，如：成都"},
                    "date_hint": {"type": "string", "description": "日期提示，如：下周、12月"},
                },
                "required": ["city"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "plan_itinerary",
            "description": "基于已收集的知识库资料生成结构化行程 JSON。信息收集足够后再调用；调用前必须先 search_kb。",
            "parameters": {
                "type": "object",
                "properties": {
                    "city": {"type": "string", "description": "目的城市"},
                    "days": {"type": "integer", "description": "行程天数"},
                    "preferences": {"type": "string", "description": "用户偏好，如：亲子、美食"},
                    "origin": {"type": "string", "description": "出发地"},
                    "start_date": {"type": "string", "description": "出发日期"},
                    "travelers": {"type": "string", "description": "成人/儿童/老人数量"},
                    "budget": {"type": "number", "description": "总预算数值"},
                    "currency": {"type": "string", "description": "预算币种，如 CNY"},
                    "transport_preference": {"type": "string", "description": "交通偏好"},
                    "hotel_level": {"type": "string", "description": "酒店档次"},
                    "hard_constraints": {"type": "string", "description": "饮食、无障碍等硬约束"},
                },
                "required": ["city", "days", "origin", "start_date", "travelers", "budget", "currency"],
            },
        },
    },
]

@dataclass
class AgentToolContext:
    """单次 Agent 运行的工具上下文。

    该对象由 planner 在请求开始时创建，并显式传给每次工具调用。引用、证据和
    tenant_id 不再保存在模块级全局变量中，因此两个线程并发规划时不会互相清空
    状态或跨租户检索。锁用于兼容同一轮模型并行返回多个 tool_call 的执行方式。
    """

    tenant_id: str = "default"
    kb_citations: List[dict] = field(default_factory=list)
    evidence: List[str] = field(default_factory=list)
    lock: threading.RLock = field(default_factory=threading.RLock, repr=False)

    def add_citations(self, rows: List[dict]) -> None:
        """在锁内追加去重后的知识库引用，防止同轮并行工具互相覆盖。"""
        with self.lock:
            for row in rows:
                if row not in self.kb_citations:
                    self.kb_citations.append(row)

    def add_evidence(self, text: str) -> None:
        """追加供规划器和复核器使用的证据文本。"""
        with self.lock:
            self.evidence.append(text)

    def get_citations(self) -> List[dict]:
        """返回引用快照，避免调用方修改请求内共享列表。"""
        with self.lock:
            return list(self.kb_citations)

    def get_evidence(self) -> List[str]:
        """返回证据快照，供检查点持久化和行程合成使用。"""
        with self.lock:
            return list(self.evidence)


def create_tool_context(tenant_id: str = "default", citations: List[dict] | None = None,
                        evidence: List[str] | None = None) -> AgentToolContext:
    """为单次 Agent 运行建立请求局部状态，并可从检查点恢复已有证据。"""
    return AgentToolContext(tenant_id=tenant_id or "default",
                            kb_citations=list(citations or []), evidence=list(evidence or []))


def _tool_search_kb(query: str, context: AgentToolContext) -> str:
    """复用现有检索链查知识库（Agent 的核心工具）。"""
    from query_process.graph import run_retrieval

    state = run_retrieval(query, session_id="agent-tool", tenant_id=context.tenant_id)
    if state.get("clarify_question"):
        return f"知识库无法确定目的地：{state['clarify_question']}（请换更明确的查询词）"
    chunks = state.get("context", [])
    if not chunks:
        return "知识库未命中相关内容。"
    context.add_citations(state.get("citations", []))
    parts = [f"（证据{i + 1}）[{c['metadata'].get('file_title', '')}|{c['metadata'].get('city', '')}]\n{c['content']}"
             for i, c in enumerate(chunks)]
    text = "\n\n".join(parts)
    context.add_evidence(f"[search_kb:{query}]\n{text[:2000]}")
    return text[:3000]


def _tool_web_search(query: str, context: AgentToolContext) -> str:
    """联网搜索（复用手写 MCP 客户端的底层函数）。"""
    from query_process.nodes.node_web_search import _call_web_search

    try:
        docs = _call_web_search(query, count=8)
    except Exception as e:  # noqa: BLE001
        return f"联网搜索失败：{str(e)[:120]}"
    if not docs:
        return "联网搜索无结果。"
    text = "\n".join(f"- {d['title']}（{d['url']}）：{d['snippet'][:300]}" for d in docs)
    context.add_evidence(f"[web_search:{query}]\n{text[:2500]}")
    return text[:4000]


_WMO_CODE = {
    0: "晴", 1: "大致晴朗", 2: "局部多云", 3: "阴", 45: "雾", 48: "雾凇",
    51: "小毛毛雨", 53: "毛毛雨", 55: "大毛毛雨", 61: "小雨", 63: "中雨", 65: "大雨",
    66: "冻雨", 67: "强冻雨", 71: "小雪", 73: "中雪", 75: "大雪", 77: "雪粒",
    80: "小阵雨", 81: "阵雨", 82: "强阵雨", 85: "小阵雪", 86: "大阵雪",
    95: "雷暴", 96: "雷暴伴冰雹", 99: "强雷暴伴冰雹",
}


def _tool_get_weather(city: str, date_hint: str, context: AgentToolContext) -> str:
    """真实天气查询（Open-Meteo 免费开放 API，无需 key）：地理编码 → 5 日预报。

    接入的是真实数据源，不再是演示态 mock；API 失败时返回错误文本由模型自行
    决定是否换工具（Agent 工具循环的正常容错，不阻断规划）。
    """
    import httpx

    try:
        geo = httpx.get("https://geocoding-api.open-meteo.com/v1/search",
                        params={"name": city, "count": 1, "language": "zh", "format": "json"}, timeout=15)
        results = geo.json().get("results") or []
        if not results:
            return f"未查到城市「{city}」的地理位置。"
        loc = results[0]
        lat, lon, resolved = loc["latitude"], loc["longitude"], loc.get("name", city)
        wx = httpx.get("https://api.open-meteo.com/v1/forecast",
                       params={"latitude": lat, "longitude": lon,
                               "daily": "temperature_2m_max,temperature_2m_min,weather_code",
                               "timezone": "Asia/Shanghai", "forecast_days": 5}, timeout=15)
        daily = wx.json().get("daily") or {}
        dates = daily.get("time", [])
        lines = [f"{resolved}（{date_hint or '未来5天'}）天气预报："]
        for i, d in enumerate(dates[:5]):
            code = _WMO_CODE.get((daily.get("weather_code") or [])[i], "未知")
            tmax = (daily.get("temperature_2m_max") or [])[i]
            tmin = (daily.get("temperature_2m_min") or [])[i]
            lines.append(f"- {d}：{code}，{tmin}~{tmax}℃")
        text = "\n".join(lines)
        context.add_evidence(f"[get_weather:{city}] {text[:300]}")
        return text
    except Exception as e:  # noqa: BLE001 —— 工具失败返回错误文本，循环继续
        return f"天气查询失败（Open-Meteo）：{str(e)[:120]}"


_PLAN_PROMPT = """你是资深旅游行程规划师。请严格基于【参考资料】为用户生成行程，不要编造资料中没有的景点/餐厅/价格。

只输出 JSON（不要输出任何其他内容），schema：
{"days": [{"day": 1, "date": "YYYY-MM-DD", "date_plan": "第1天主题", "time_slots": [{"time": "09:00", "place": "地点", "activity": "做什么", "transport": "怎么去", "duration_minutes": 120, "estimated_cost": 100, "budget": "预算说明", "food_tips": "餐饮建议", "evidence_refs": [1]}], "hotel": "当晚住宿建议", "hotel_cost": 300}], "budget_summary": {"transport": 0, "tickets": 0, "food": 0, "hotel": 0, "total": 0, "currency": "CNY"}, "unverified_items": []}

要求：{days}天；每天 3~5 个 time_slot；place/activity/budget 必须来自参考资料；每个地点用 evidence_refs 指向证据编号；预算合计不得超过总预算（总预算为 0 或未提供时，按资料合理估价并正常输出 budget_summary，不做上限校验）；资料不足或营业时间/路程无法验证的项目必须写入 unverified_items，不得假装已验证。

【参考资料】
{evidence}

【规划需求】
出发地：{origin}；城市：{city}；日期：{start_date}；天数：{days} 天；出行人：{travelers}；总预算：{budget} {currency}；交通偏好：{transport_preference}；酒店档次：{hotel_level}；偏好：{preferences}；硬约束：{hard_constraints}
"""


def _tool_plan_itinerary(city: str, days: int, preferences: str, context: AgentToolContext,
                         origin: str = "", start_date: str = "", travelers: str = "",
                         budget: float = 0, currency: str = "CNY",
                         transport_preference: str = "", hotel_level: str = "",
                         hard_constraints: str = "") -> str:
    """行程规划工具：用独立 LLM 调用把已收集资料合成为结构化行程 JSON。

    JSON 解析失败自动重试一次，避免偶发格式漂移直接导致整个 Agent 降级。
    """
    from app.core.llm_client import chat_json_detailed

    evidence_text = "\n\n".join(context.get_evidence()[-6:]) or "（暂无资料，请如实输出'资料未提及'）"
    prompt = (_PLAN_PROMPT.replace("{evidence}", evidence_text[:6000])
              .replace("{city}", city).replace("{days}", str(days))
              .replace("{preferences}", preferences or "无")
              .replace("{origin}", origin or "未提供")
              .replace("{start_date}", start_date or "未提供")
              .replace("{travelers}", travelers or "未提供")
              .replace("{budget}", str(budget or 0)).replace("{currency}", currency or "CNY")
              .replace("{transport_preference}", transport_preference or "无")
              .replace("{hotel_level}", hotel_level or "无")
              .replace("{hard_constraints}", hard_constraints or "无"))
    last_err = None
    for attempt in range(2):
        try:
            raw, _usage = chat_json_detailed(prompt, purpose="plan_itinerary")
            raw = raw.strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
            data = json.loads(raw)
            if not data.get("days"):
                raise ValueError("缺少 days 字段")
            # 追加 meta 便于前端渲染
            data["meta"] = {
                "origin": origin, "city": city, "start_date": start_date, "days": days,
                "travelers": travelers, "budget": budget, "currency": currency,
                "transport_preference": transport_preference, "hotel_level": hotel_level,
                "preferences": preferences, "hard_constraints": hard_constraints,
            }
            text = json.dumps(data, ensure_ascii=False)
            context.add_evidence(f"[plan_itinerary:{city}x{days}] 行程JSON已生成")
            logger.info("plan_itinerary：{} x {}天 生成成功", city, days)
            return text
        except Exception as e:  # noqa: BLE001
            last_err = e
            logger.warning("plan_itinerary 第 {} 次解析失败：{}", attempt + 1, e)
    return f"行程生成失败：{str(last_err)[:120]}"


def tool_result_status(result: str) -> str:
    """把工具结果归一为 ok/empty/error，供轨迹和 bad case 归因使用。"""
    text = str(result or "").strip()
    error_markers = (
        "工具参数 JSON 解析失败", "工具执行异常", "工具输出异常", "工具执行超时",
        "未知工具", "联网搜索失败", "天气查询失败", "行程生成失败",
    )
    if not text or any(marker in text for marker in error_markers):
        return "error"
    if any(marker in text for marker in ("未命中", "无结果", "未查到", "暂无资料")):
        return "empty"
    return "ok"


def _validate_tool_output(name: str, result) -> str:
    """统一清洗工具脏数据：校验类型、空值、控制字符、长度和行程 JSON 结构。"""
    if not isinstance(result, str):
        return f"工具输出异常：{name} 返回类型 {type(result).__name__}，预期 str"
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", result).strip()
    if not text:
        return f"工具输出异常：{name} 返回空内容"

    max_chars = max(1000, settings.AGENT_TOOL_MAX_OUTPUT_CHARS)
    if name != "plan_itinerary":
        max_chars = min(max_chars, 4000)
    if len(text) > max_chars:
        if name == "plan_itinerary":
            return f"工具输出异常：plan_itinerary 结果超过 {max_chars} 字符，拒绝截断无效 JSON"
        text = text[:max_chars] + "\n[工具输出已按安全上限截断]"

    if name == "plan_itinerary" and not text.startswith("行程生成失败"):
        try:
            data = json.loads(text)
            if not isinstance(data, dict) or not isinstance(data.get("days"), list) or not data["days"]:
                return "工具输出异常：plan_itinerary 缺少非空 days 数组"
        except json.JSONDecodeError as exc:
            return f"工具输出异常：plan_itinerary 返回无效 JSON：{str(exc)[:100]}"
    return text


def execute_tool(name: str, arguments: str, context: AgentToolContext) -> str:
    """统一工具执行入口：白名单分发并校验输出，任何失败都转为可观测错误文本。"""
    try:
        args = json.loads(arguments) if arguments else {}
    except json.JSONDecodeError:
        return f"工具参数 JSON 解析失败：{arguments[:120]}"

    try:
        if name == "search_kb":
            raw = _tool_search_kb(str(args.get("query", "")), context)
        elif name == "web_search":
            raw = _tool_web_search(str(args.get("query", "")), context)
        elif name == "get_weather":
            raw = _tool_get_weather(str(args.get("city", "")), str(args.get("date_hint", "")), context)
        elif name == "plan_itinerary":
            raw = _tool_plan_itinerary(str(args.get("city", "")),
                                       int(args.get("days", 3)),
                                       str(args.get("preferences", "")), context,
                                       origin=str(args.get("origin", "")),
                                       start_date=str(args.get("start_date", "")),
                                       travelers=str(args.get("travelers", "")),
                                       budget=float(args.get("budget", 0) or 0),
                                       currency=str(args.get("currency", "CNY")),
                                       transport_preference=str(args.get("transport_preference", "")),
                                       hotel_level=str(args.get("hotel_level", "")),
                                       hard_constraints=str(args.get("hard_constraints", "")))
        else:
            return f"未知工具：{name}"
        return _validate_tool_output(name, raw)
    except Exception as e:  # noqa: BLE001 —— 工具崩溃不阻断 Agent 循环
        logger.warning("工具 {} 执行异常：{}", name, e)
        return f"工具执行异常：{str(e)[:120]}"
