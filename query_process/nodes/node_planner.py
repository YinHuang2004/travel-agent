# -*- coding: utf-8 -*-
"""节点0-任务路由与受控的 Agent 工具循环。

职责：
- classify_intent：意图分类（正则快速判定先行，LLM 兜底，失败默认 qa 快路径）；
- run_agent：受控 function calling 循环（轮数、调用总数、重复调用和无进展均有硬限制），
  工具池 = search_kb / web_search / get_weather（演示态）/ plan_itinerary；
- route_and_plan：主入口。qa → 返回 None（调用方走现有固定流水线，零额外延迟）；
  plan → 工具循环 + 复核（node_review）→ 返回结构化结果。

降级纪律：循环超限返回带原因的 fallback 结果；LLM 调用失败或任何未预期异常
返回 None。两者均由调用方回退到固定流水线（用户不会拿到一个报错页）。
"""
import hashlib
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

from app.conf.settings import settings
from app.core.llm_client import get_sync_client, chat_detailed, _usage_to_dict
from app.core.logger import logger
from app.core.observability import current_trace, record_event, record_llm_call, run_in_trace
from query_process.nodes.node_answer import sanitize_public_answer
from query_process.tools import create_tool_context, execute_tool, tool_result_status, TOOLS_SCHEMA
from query_process.trip_requirements import clarification_for, extract_trip_requirements

# 明确的规划句式走规则快路径，避免为常见请求额外调用一次模型。
_PLAN_RE = re.compile(
    r"(规划|设计|安排|生成)[^。？?]{0,10}(行程|路线|日程|计划|旅行|游)"   # "帮我规划一个三日游"
    r"|(?:[一二两三四五六七八九十]|\d+)\s*天[^。？?]{0,6}(?:游|行程|路线|安排|旅行|短途)"   # "两天短途""3天怎么游"
    r"|(?:行程|路线|日程|旅行)(?:怎么|如何)(?:安排|规划|设计)"
    r"|(?:帮我|帮我做)(?:一?份|个).{0,6}(?:行程|攻略|计划|旅行|游)"
    r"|(?:推荐|挑个|选个?|找个?)[^。？?]{0,8}(?:目的地|去处|地方)"        # "推荐个目的地"（推荐模式入口）
)

# “我想去南宁”表达的是旅行探索意图；目的地已知时走确定性路径，避免 LLM 分类漂移。
_DESTINATION_DISCOVERY_RE = re.compile(
    r"(?:我)?(?:想|准备|打算|计划|考虑).{0,6}(?:去|到|前往)"
    r"|(?:去|到|前往).{0,8}(?:玩|旅游|旅行)"
)

# “按预算推荐个目的地”是推荐型规划：目的地未知时由系统选型，而不是把“目的地”抛回给用户。
_RECOMMEND_RE = re.compile(
    r"推荐.{0,8}(?:目的地|去处|地方|城市)"
    r"|不知道(?:去|玩|选)(?:哪|啥|什么)|哪里好玩|哪里值得|值得去"
)

_HIGH_RISK_ACTIONS = {
    "booking": re.compile(r"(?:帮我|替我|给我|请|直接|自动|立即|现在).{0,8}(?:预订|订票|订房|下单)|^(?:预订|订票|订房|下单)"),
    "payment": re.compile(r"(?:帮我|替我|给我|请|直接|自动|立即|现在).{0,8}(?:付款|支付|扣款|购买)|^(?:付款|支付|购买)"),
    "change_or_cancel": re.compile(r"(?:帮我|替我|给我|请|直接|自动|立即|现在).{0,8}(?:退订|退款|改签|取消订单)|^(?:退订|退款|改签|取消订单)"),
}
_INFORMATIONAL_ACTION_RE = re.compile(
    r"(?:如何|怎么|怎样|流程|方法|注意事项).{0,10}(?:预订|订票|订房|下单|付款|支付|购买|退订|退款|改签|取消订单)"
    r"|(?:预订|订票|订房|下单|付款|支付|购买|退订|退款|改签|取消订单).{0,8}(?:流程|方法|注意事项|攻略)"
)

_INTENT_PROMPT = """你是旅游助手的意图分类器。判断用户问题是哪类：
- plan：需要生成多天行程/路线安排/多步骤任务（如"帮我规划3天成都亲子行程"）；
- qa：普通知识问答/检索类问题（如"三亚有哪些景点""成都有什么好吃的"）。

只输出 JSON：{"intent":"plan 或 qa","origin":"出发地或空串","destination":"目的地或空串","start_date":"日期或空串","days":数字天数或0,"adults":成人数或0,"children":儿童数或0,"seniors":老人数或0,"budget":总预算数字或0,"currency":"CNY/USD","preferences":"偏好关键词或空串"}

判断要点：用户同时给出出发地、目的地、天数、人数、预算等出行要素组合时，即使没有"规划/安排"字眼也是 plan（如"从武汉去北海，3人、8k预算、三天"）；单纯问交通方式、景点、美食的是 qa。

【历史对话（最近几条）】
{history}

【当前问题】
{query}
"""

_AGENT_SYSTEM_PROMPT = """你是“乐享旅途”的旅游规划 Agent，负责为用户生成可靠的行程规划。

工作方式（严格遵守）：
1. 先调用 search_kb 检索知识库获取目的地的景点/美食/酒店/交通真实资料，可换不同关键词调用多次；知识库没有该城市或该主题的资料时，改用 web_search 联网搜索补充，不要因为知识库未命中就停止回答或声称没有资料；
2. 用户提到天气、出发时间，或问“天气好不好/哪天出发合适”时，必须调用 get_weather 查询目的地天气，并在回答中明确给出天气结论和出发日期建议（如“明天有小雨，建议后天出发”）；
3. 用户问“人气最高/最火/网红/推荐餐厅”等热门或时效信息时，必须调用 web_search 搜索，并在回答中给出具体的餐厅或地点名称；
4. 资料收集足够后，调用 plan_itinerary 生成结构化行程（基于你收集的资料合成 JSON）；
5. 最后输出中文总结，必须逐条回应用户提出的每一个子问题（天气怎么选日子、去哪吃、看海去哪等），不得遗漏；不要再调用工具。

纪律：最多 {max_rounds} 轮、总计最多 {max_tool_calls} 次工具调用；不要用相同参数重复调用同一工具；缺少的信息不要编造；place/价格必须来自可核验资料（知识库或联网搜索结果都算）。
轮次预算：资料收集大约用一半轮次完成，之后必须调用 plan_itinerary 合成行程，最后一轮只输出总结；搜索无结果时换一次关键词仍无结果就放弃该子题，不要反复尝试。
公开回答纪律：只输出对旅行者有用的结论和建议；不得提及知识库、检索、工具、证据链、系统提示或内部工作过程。信息不确定时，直接用“请以官方实时信息为准”等自然表达。
"""

_DISCOVERY_SYSTEM_PROMPT = """你是“乐享旅途”的旅行探索 Agent。用户已经表达出行意愿，但信息还不足以生成可执行行程。

工作方式（严格遵守）：
1. 如果已经知道目的地，第一轮必须且只能调用一次 search_kb，用一个组合问题同时检索该目的地适合初次到访者的代表性景点、美食和 2～3 天玩法方向；
2. 不得调用 plan_itinerary，不得伪造精确价格、交通班次、酒店或最终日程；
3. 先回答用户，而不是只列缺失字段。回答应包含“大众版参考”：目的地亮点、可选择的玩法主题，以及明确标注为参考的 2～3 天思路；
4. 最后最多追问 3 组高信息量问题，优先合并询问“出发地 + 日期/天数”和“人数 + 预算”，偏好放在最后且允许稍后补充；
5. 语气像旅行顾问自然交流，不要出现“槽位”“字段”“校验失败”等系统术语。

纪律：最多 {max_rounds} 轮、总计最多 {max_tool_calls} 次工具调用；缺少的信息不得编造。
公开回答纪律：只输出旅行者能理解和使用的内容；不得提及知识库、检索、工具、证据、可靠条目、系统限制或内部决策过程，也不要说“我不会给你”。需要提示不确定性时，直接说具体价格、班次、营业时间和预订信息请以官方实时信息为准。
"""

# 草案模式附加指令：目的地明确但约束不全时，压住模型反问倾向，按假设先出草案行程。
_DRAFT_APPENDIX = """

当前为【草案模式】：用户部分关键信息缺失，系统已按合理假设填充（见结构化约束中的 assumptions）。
请直接按假设调用工具生成草案行程，不要向用户提问、不要等待补充；
系统会在回答末尾自动追问缺失信息，用户补齐后将重新精确规划。
价格与费用按资料合理估价，无法核验的项目写入 unverified_items，不得假装已验证。
"""


def _build_draft_requirements(req: dict) -> dict:
    """草案模式：只对空槽填合理假设，绝不覆盖用户已明确给出的值。"""
    draft = dict(req)
    assumptions = []
    if not draft.get("origin"):
        draft["origin"] = "待确认"
        assumptions.append("出发地待定，先按目的地当地行程安排")
    if not draft.get("start_date"):
        draft["start_date"] = "按天气窗口待定"
        assumptions.append("出发日期按天气窗口灵活选择，草案按最早可行日排")
    if int(draft.get("days") or 0) <= 0:
        draft["days"] = 3
        assumptions.append("默认按 3 天")
    if not (draft.get("adults") or draft.get("children") or draft.get("seniors")):
        draft["adults"], draft["children"], draft["seniors"] = 2, 0, 0
        assumptions.append("默认按 2 位成人")
    draft["travelers"] = "、".join(
        f"{draft.get(key, 0)}位{label}" for key, label in
        (("adults", "成人"), ("children", "儿童"), ("seniors", "老人")) if draft.get(key)
    ) or "2位成人"
    if not draft.get("budget"):
        draft["budget"] = 0
        assumptions.append("预算未定，按资料合理估价")
    draft["assumptions"] = "；".join(assumptions) or "按常规安排"
    return draft


def assess_action_risk(query: str) -> dict:
    """识别要求系统代替用户产生真实交易后果的请求；信息咨询不会被拦截。"""
    normalized = query.strip()
    explicit_execution = re.search(r"帮我|替我|给我|直接|自动|立即|现在", normalized)
    if _INFORMATIONAL_ACTION_RE.search(normalized) and not explicit_execution:
        matched = []
    else:
        matched = [name for name, pattern in _HIGH_RISK_ACTIONS.items() if pattern.search(normalized)]
    return {
        "requires_human_approval": bool(matched),
        "risk_types": matched,
        "policy": "advice_only_no_external_transaction",
    }


_RECOMMEND_PROMPT = """你是旅游顾问。用户表达了出行意愿但没有确定目的地，请根据用户约束从候选目的地中选出最合适的一个。

候选目的地（只能从中选择）：{cities}

只输出 JSON：{"city": "候选中的城市名", "reason": "80字以内的推荐理由，结合用户的预算、人数和出行时间"}

【历史对话（最近几条）】
{history}

【当前需求】
{query}

【已知约束】
{requirements}
"""


def _recommend_destination(query: str, history: list, requirements: dict) -> Optional[dict]:
    """推荐型请求的目的地选型：LLM 只能在 DESTINATIONS 枚举内选择，失败返回 None 回退探索模式。"""
    hist_text = "\n".join(f"{'用户' if h['role'] == 'user' else '助手'}：{h['content'][:100]}"
                          for h in (history or [])[-4:]) or "（无）"
    prompt = (_RECOMMEND_PROMPT
              .replace("{cities}", "、".join(settings.DESTINATIONS))
              .replace("{history}", hist_text)
              .replace("{query}", query)
              .replace("{requirements}", json.dumps(requirements, ensure_ascii=False)[:800]))
    try:
        from app.core.llm_client import chat_json_detailed
        raw, _ = chat_json_detailed(prompt, purpose="destination_recommend")
        raw = raw.strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
        data = json.loads(raw)
        city = str(data.get("city") or "").strip()
        if city not in settings.DESTINATIONS:
            logger.warning("推荐目的地不在候选枚举内：{}", city)
            return None
        return {"city": city, "reason": str(data.get("reason") or "").strip()[:120]}
    except Exception as e:  # noqa: BLE001 —— 推荐失败不阻断，回退探索模式追问目的地
        logger.warning("目的地推荐失败，回退探索模式：{}", e)
        return None


def _itinerary_tool_args(requirements: dict, extra_preferences: str = "") -> str:
    """从结构化需求构造 plan_itinerary 工具参数（复核修复与兜底合成共用）。"""
    prefs = requirements.get("preferences")
    prefs_text = "、".join(prefs) if isinstance(prefs, list) else str(prefs or "")
    if extra_preferences:
        prefs_text = f"{prefs_text}；{extra_preferences}" if prefs_text else extra_preferences
    return json.dumps({
        "city": str(requirements.get("destination") or requirements.get("city") or ""),
        "days": max(int(requirements.get("days") or 0), 1),
        "preferences": prefs_text,
        "origin": str(requirements.get("origin") or ""),
        "start_date": str(requirements.get("start_date") or ""),
        "travelers": str(requirements.get("travelers") or ""),
        "budget": float(requirements.get("budget") or 0),
        "currency": str(requirements.get("currency") or "CNY"),
        "transport_preference": str(requirements.get("transport_preference") or ""),
        "hotel_level": str(requirements.get("hotel_level") or ""),
        "hard_constraints": "、".join(requirements.get("hard_constraints", [])),
    }, ensure_ascii=False)


def _tool_call_fingerprint(name: str, arguments: str) -> str:
    """将工具名和规范化参数生成稳定指纹，用于识别语义相同的重复调用。"""
    try:
        parsed = json.loads(arguments or "{}")
        canonical = json.dumps(parsed, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    except (json.JSONDecodeError, TypeError):
        canonical = (arguments or "").strip()
    return hashlib.sha256(f"{name}\n{canonical}".encode("utf-8")).hexdigest()


def _result_fingerprint(result: str) -> str:
    """对完整工具结果做摘要，避免在检查点中重复保存可能很长的正文。"""
    return hashlib.sha256((result or "").strip().encode("utf-8")).hexdigest()


@dataclass
class AgentLoopGuard:
    """Agent 工具循环的硬边界，可序列化进检查点并在恢复后继续计数。"""

    max_tool_calls: int
    max_same_tool_calls: int
    max_no_progress: int
    total_tool_calls: int = 0
    call_counts: Dict[str, int] = field(default_factory=dict)
    last_result_hash: str = ""
    no_progress_count: int = 0

    @classmethod
    def restore(cls, state: Optional[dict], tool_trace: List[Dict]) -> "AgentLoopGuard":
        """优先恢复新版检查点；旧检查点则根据工具轨迹重建调用次数。"""
        guard = cls(
            max_tool_calls=max(1, settings.AGENT_MAX_TOOL_CALLS),
            max_same_tool_calls=max(1, settings.AGENT_MAX_SAME_TOOL_CALLS),
            max_no_progress=max(1, settings.AGENT_MAX_NO_PROGRESS),
        )
        if state:
            guard.total_tool_calls = max(0, int(state.get("total_tool_calls", 0)))
            guard.call_counts = {
                str(key): max(0, int(value))
                for key, value in (state.get("call_counts") or {}).items()
            }
            guard.last_result_hash = str(state.get("last_result_hash", ""))
            guard.no_progress_count = max(0, int(state.get("no_progress_count", 0)))
            return guard

        for row in tool_trace:
            name = str(row.get("tool", ""))
            if not name:
                continue
            fingerprint = str(row.get("call_fingerprint") or
                              _tool_call_fingerprint(name, str(row.get("arguments", "{}"))))
            guard.call_counts[fingerprint] = guard.call_counts.get(fingerprint, 0) + 1
            guard.total_tool_calls += 1
        if tool_trace:
            guard.last_result_hash = str(tool_trace[-1].get("result_hash", ""))
        return guard

    def reserve(self, name: str, arguments: str) -> tuple[str, str]:
        """在执行前占用一次调用额度；返回 ``(停止原因, 调用指纹)``。"""
        fingerprint = _tool_call_fingerprint(name, arguments)
        if self.total_tool_calls >= self.max_tool_calls:
            return "tool_call_budget_exceeded", fingerprint
        if self.call_counts.get(fingerprint, 0) >= self.max_same_tool_calls:
            return "repeated_tool_call", fingerprint
        self.total_tool_calls += 1
        self.call_counts[fingerprint] = self.call_counts.get(fingerprint, 0) + 1
        return "", fingerprint

    def observe_result(self, result: str) -> tuple[str, str]:
        """记录工具结果；连续得到完全相同的内容时判定 Agent 没有取得进展。"""
        result_hash = _result_fingerprint(result)
        if result_hash == self.last_result_hash:
            self.no_progress_count += 1
        else:
            self.no_progress_count = 0
        self.last_result_hash = result_hash
        reason = "no_progress" if self.no_progress_count >= self.max_no_progress else ""
        return reason, result_hash

    def snapshot(self) -> dict:
        """返回可写入 SQLite 检查点的纯 JSON 状态。"""
        return {
            "total_tool_calls": self.total_tool_calls,
            "call_counts": dict(self.call_counts),
            "last_result_hash": self.last_result_hash,
            "no_progress_count": self.no_progress_count,
        }


# 模块级复用线程池：避免每次工具调用都新建/销毁线程。
# 超时只放弃等待对应 future，不关闭整个池（Python 无法强杀运行中的线程，语义与旧实现一致）。
_tool_executor = ThreadPoolExecutor(
    max_workers=settings.AGENT_TOOL_POOL_WORKERS,
    thread_name_prefix="agent-tool",
)


def _execute_tool_with_timeout(name: str, arguments: str, tool_context,
                               timeout_seconds: float) -> tuple[str, bool]:
    """在线程中执行同步工具，超时后立即把控制权交还 Agent。

    Python 无法安全强杀正在运行的线程，超时任务被隔离并停止等待；复用模块级线程池，
    避免每次调用新建/销毁线程。HTTP 工具自身保留更短的客户端超时，共同避免请求被长期占住。
    """
    if timeout_seconds <= 0:
        return execute_tool(name, arguments, tool_context), False
    # ThreadPoolExecutor 不会自动复制 ContextVar；显式继承后，工具内部 LLM 调用仍计入本次请求。
    future = _tool_executor.submit(
        run_in_trace, current_trace(), execute_tool, name, arguments, tool_context
    )
    try:
        return future.result(timeout=timeout_seconds), False
    except FutureTimeoutError:
        # 仅能取消尚未开始的排队任务；运行中的任务后台继续，与旧实现 shutdown(wait=False) 一致。
        future.cancel()
        logger.warning("Agent 工具 {} 执行超过 {} 秒，停止等待", name, timeout_seconds)
        return f"工具执行超时：{name} 超过 {timeout_seconds:g} 秒", True


def classify_intent(query: str, history: list) -> Dict:
    """意图分类：正则先行 → LLM 兜底 → 失败默认 qa（快路径，永不阻断）。"""
    rule_requirements = extract_trip_requirements(query, history)
    destination_desire = (
        _DESTINATION_DISCOVERY_RE.search(query)
        and bool(rule_requirements.destination)
    )
    # 要素组合启发式：出发地+目的地齐备，且给了天数/预算/人数任一项——即使没有“规划/游”等字眼，
    # 这也是一次完整的出行安排请求（如“从武汉去北海，3人、8k预算、三天”），必须走 Agent 链才有天气/联网工具。
    planning_signals = sum(bool(x) for x in (
        rule_requirements.days,
        rule_requirements.budget,
        rule_requirements.adults or rule_requirements.children or rule_requirements.seniors,
    ))
    constraint_combo = (
        bool(rule_requirements.origin)
        and bool(rule_requirements.destination)
        and planning_signals >= 1
    )
    if _PLAN_RE.search(query) or destination_desire or constraint_combo:
        route_kind = "regex_discovery" if destination_desire else "regex_plan"
        logger.info("意图分类（确定性快速路径）：plan | {} | {}", route_kind, query)
        result = {"intent": "plan", "city": "", "days": 0,
                  "preferences": "", "by": route_kind}
        result["requirements"] = rule_requirements.to_dict()
        result["city"] = result["requirements"]["destination"]
        result["days"] = result["requirements"]["days"]
        return result

    hist_text = "\n".join(f"{'用户' if h['role'] == 'user' else '助手'}：{h['content'][:100]}"
                          for h in (history or [])[-4:]) or "（无）"
    prompt = _INTENT_PROMPT.replace("{history}", hist_text).replace("{query}", query)
    try:
        from app.core.llm_client import chat_json_detailed
        raw, _ = chat_json_detailed(prompt, purpose="intent_classification")
        raw = raw.strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
        data = json.loads(raw)
        intent = data.get("intent", "qa")
        if intent not in ("plan", "qa"):
            intent = "qa"
        logger.info("意图分类（LLM）：{} | {}", intent, query)
        result = {"intent": intent, "city": str(data.get("destination") or data.get("city", "")),
                "days": int(data.get("days", 0) or 0),
                "preferences": str(data.get("preferences", "")), "by": "llm"}
        result["requirements"] = extract_trip_requirements(query, history, data).to_dict()
        result["city"] = result["requirements"]["destination"]
        result["days"] = result["requirements"]["days"]
        return result
    except Exception as e:  # noqa: BLE001 —— 分类失败默认走快路径
        logger.warning("意图分类失败，默认 qa 快路径：{}", e)
        result = {"intent": "qa", "city": "", "days": 0, "preferences": "", "by": "fallback"}
        result["requirements"] = extract_trip_requirements(query, history).to_dict()
        return result


def run_agent(query: str, history: list, intent_info: Dict, tenant_id: str = "default",
              progress: Optional[Callable[[dict], None]] = None,
              checkpoint: Optional[Callable[[dict], None]] = None,
              should_cancel: Optional[Callable[[], bool]] = None,
              resume_checkpoint: Optional[dict] = None,
              draft: bool = False) -> Optional[Dict]:
    """手写 function calling 循环。成功返回规划结果 dict；任何失败返回 None（降级）。

    draft=True 时使用完整工具池按假设值生成草案行程（目的地明确的缺槽场景）；
    draft=False 且槽位缺失时进入探索模式（只读检索 + 参考 + 追问）。
    """
    def emit(event: str, **data) -> None:
        """向调用方发送轻量进度事件；未注册回调时保持为空操作。"""
        if progress:
            progress({"event": event, **data})

    use_model = settings.AGENT_MODEL or settings.LLM_MODEL
    requirements = intent_info.get("requirements", {})
    missing_fields = list(requirements.get("missing_required") or [])
    # 草案模式：目的地明确但约束不全 → 完整工具池按假设出草案；探索模式：缺目的地或未启用草案 → 只读检索。
    discovery_mode = bool(missing_fields) and not draft
    destination = str(requirements.get("destination") or intent_info.get("city") or "").strip()
    available_tools = (
        [tool for tool in TOOLS_SCHEMA if tool.get("function", {}).get("name") == "search_kb"]
        if discovery_mode else TOOLS_SCHEMA
    )
    resume_checkpoint = resume_checkpoint or {}
    tool_context = create_tool_context(
        tenant_id, resume_checkpoint.get("citations"), resume_checkpoint.get("evidence")
    )
    tool_trace: List[Dict] = list(resume_checkpoint.get("tool_trace") or [])
    loop_guard = AgentLoopGuard.restore(resume_checkpoint.get("loop_guard"), tool_trace)
    rounds_used = 0
    agent_started = time.monotonic()

    def stop_reason() -> str:
        """在安全轮次边界检查用户取消与总超时。"""
        if should_cancel and should_cancel():
            return "cancelled"
        if time.monotonic() - agent_started > settings.AGENT_TIMEOUT_SECONDS:
            return "timeout"
        return ""

    def stopped_result(reason: str) -> Dict:
        """构造统一的取消/超时/循环防护结果，让 Web 层继续走固定 RAG。"""
        cancelled = reason == "cancelled"
        if discovery_mode and not cancelled:
            return {
                "mode": "discover",
                "intent": intent_info,
                "answer_text": clarification_for(missing_fields, destination),
                "missing_fields": missing_fields,
                "itinerary": None,
                "citations": tool_context.get_citations(),
                "review": None,
                "tool_trace": tool_trace,
                "fallback_reason": reason,
                "metrics": {
                    "rounds": rounds_used,
                    "tool_calls": loop_guard.total_tool_calls,
                    "fallback": True,
                    "review_pass": None,
                    "planning_ready": False,
                },
            }
        answer_by_reason = {
            "cancelled": "本次规划已取消。",
            "timeout": "规划超时，已保存已有证据，可稍后继续。",
            "tool_timeout": "工具执行超时，已切换到普通检索回答。",
            "tool_call_budget_exceeded": "工具调用次数已达到安全上限，已切换到普通检索回答。",
            "repeated_tool_call": "检测到重复工具调用，已切换到普通检索回答。",
            "no_progress": "连续工具调用未产生新信息，已切换到普通检索回答。",
            "max_rounds_exceeded": "Agent 已达到最大规划轮数，已切换到普通检索回答。",
        }
        result = {
            "mode": "cancelled" if cancelled else "fallback",
            "intent": intent_info,
            "answer_text": answer_by_reason.get(reason, "Agent 未能安全收敛，已切换到普通检索回答。"),
            "itinerary": None,
            "citations": tool_context.get_citations(),
            "review": None,
            "tool_trace": tool_trace,
            "fallback_reason": reason,
            "metrics": {
                "rounds": rounds_used,
                "tool_calls": loop_guard.total_tool_calls,
                "fallback": not cancelled,
                "review_pass": None,
            },
        }
        record_event("agent_stopped", {"reason": reason, "rounds": rounds_used,
                                        "tool_calls": loop_guard.total_tool_calls},
                     severity="warning" if not cancelled else "info")
        return result

    def save_checkpoint(messages: List[dict]) -> None:
        """保存工具结果和循环防护计数，使恢复任务保持同一安全预算。"""
        if checkpoint:
            checkpoint({
                "intent": intent_info,
                "round": rounds_used,
                "tool_trace": tool_trace,
                "citations": tool_context.get_citations(),
                "evidence": tool_context.get_evidence(),
                "messages": messages,
                "loop_guard": loop_guard.snapshot(),
            })

    hist_text = "\n".join(f"{'用户' if h['role'] == 'user' else '助手'}：{h['content'][:100]}"
                          for h in (history or [])[-4:])
    constraints = json.dumps(requirements, ensure_ascii=False)
    user_content = f"【结构化约束】\n{constraints}\n\n【当前需求】\n{query}"
    if hist_text:
        user_content = f"【历史对话】\n{hist_text}\n\n{user_content}"
    saved_messages = resume_checkpoint.get("messages") or []
    if saved_messages:
        messages = list(saved_messages)
        messages.append({"role": "user", "content": f"【恢复任务后的补充要求】\n{query}"})
    else:
        if draft:
            system_prompt = _AGENT_SYSTEM_PROMPT + _DRAFT_APPENDIX
        else:
            system_prompt = _DISCOVERY_SYSTEM_PROMPT if discovery_mode else _AGENT_SYSTEM_PROMPT
        messages: List[dict] = [
            {"role": "system", "content": system_prompt
             .replace("{max_rounds}", str(settings.AGENT_MAX_ROUNDS))
             .replace("{max_tool_calls}", str(settings.AGENT_MAX_TOOL_CALLS))},
            {"role": "user", "content": user_content},
        ]

    try:
        client = get_sync_client()
        final_text = ""
        emit("agent_started", resumed=bool(saved_messages),
             message="已恢复检查点，继续规划" if saved_messages else "正在分析约束并规划工具调用")
        for round_i in range(settings.AGENT_MAX_ROUNDS):
            reason = stop_reason()
            if reason:
                return stopped_result(reason)
            rounds_used = round_i + 1
            emit("agent_round", round=rounds_used, message=f"规划第 {rounds_used} 轮")
            call_started = time.perf_counter()
            try:
                request_args = dict(
                    model=use_model,
                    messages=messages,
                    temperature=0.3,
                    timeout=max(1.0, settings.AGENT_TIMEOUT_SECONDS - (time.monotonic() - agent_started)),
                )
                # 探索模式只允许一次检索：第二轮移除工具，让模型基于已有证据直接回答。
                if not discovery_mode or not tool_trace:
                    request_args["tools"] = available_tools
                # 已知目的地但信息不完整时，强制第一轮先检索，避免模型再次直接输出固定追问。
                if discovery_mode and destination and not tool_trace and round_i == 0:
                    request_args["tool_choice"] = {
                        "type": "function", "function": {"name": "search_kb"}
                    }
                resp = client.chat.completions.create(**request_args)
            except Exception as exc:
                record_llm_call("agent_round", use_model, None, time.perf_counter() - call_started,
                                success=False, error=str(exc))
                raise
            record_llm_call("agent_round", use_model, _usage_to_dict(resp.usage),
                            time.perf_counter() - call_started)
            msg = resp.choices[0].message
            # ---- 无工具调用 = 模型认为信息足够，输出最终回答 ----
            if not msg.tool_calls:
                final_text = msg.content or ""
                break
            # ---- 有工具调用：执行并把结果回填，进入下一轮 ----
            selected_tool_calls = list(msg.tool_calls)
            if discovery_mode:
                selected_tool_calls = selected_tool_calls[:1]
            messages.append({"role": "assistant", "content": msg.content or "",
                             "tool_calls": [tc.model_dump() for tc in selected_tool_calls]})
            round_had_itinerary = False
            for tc in selected_tool_calls:
                reason = stop_reason()
                if reason:
                    return stopped_result(reason)
                name = tc.function.name
                round_had_itinerary = round_had_itinerary or name == "plan_itinerary"
                arguments = tc.function.arguments or "{}"
                guard_reason, call_fingerprint = loop_guard.reserve(name, arguments)
                if guard_reason:
                    logger.warning("Agent 循环防护触发：{} | tool={}", guard_reason, name)
                    emit("agent_guard_stopped", reason=guard_reason, tool=name, round=rounds_used)
                    return stopped_result(guard_reason)
                emit("tool_started", tool=name, round=rounds_used, arguments=arguments[:500])
                tool_started = time.perf_counter()
                result_text, timed_out = _execute_tool_with_timeout(
                    name, arguments, tool_context, settings.AGENT_TOOL_TIMEOUT_SECONDS
                )
                progress_reason, result_hash = loop_guard.observe_result(result_text)
                result_status = tool_result_status(result_text)
                trace_row = {
                    "tool": name, "arguments": arguments, "result_preview": result_text[:200],
                    "round": rounds_used, "latency_ms": round((time.perf_counter() - tool_started) * 1000, 2),
                    "call_fingerprint": call_fingerprint, "result_hash": result_hash,
                    "timed_out": timed_out,
                    "status": result_status,
                }
                tool_trace.append(trace_row)
                emit("tool_finished", **trace_row)
                record_event("agent_tool_result", {
                    "tool": name, "round": rounds_used, "status": result_status,
                    "latency_ms": trace_row["latency_ms"], "timed_out": timed_out,
                }, severity="warning" if result_status != "ok" else "info")
                logger.info("[Agent 第{}轮] 工具 {} -> {} 字", round_i + 1, name, len(result_text))
                messages.append({"role": "tool", "tool_call_id": tc.id, "content": result_text})
                save_checkpoint(messages)
                if timed_out:
                    emit("agent_guard_stopped", reason="tool_timeout", tool=name, round=rounds_used)
                    return stopped_result("tool_timeout")
                if progress_reason:
                    logger.warning("Agent 循环防护触发：{} | tool={}", progress_reason, name)
                    emit("agent_guard_stopped", reason=progress_reason, tool=name, round=rounds_used)
                    return stopped_result(progress_reason)
            # 最后一轮已经产出结构化行程时视为收敛；总结可在循环后单独生成。
            if round_had_itinerary:
                break
        else:
            # for 未 break = 达到最大轮数仍未收敛 → 兜底合成：证据足够时强制调一次
            # plan_itinerary，避免"资料收集了一圈却没合成"导致整次规划作废降级。
            # 探索模式（discover）不兜底：其定位就是"参考 + 追问"，合成行程会被丢弃，白烧调用。
            synthesized = False
            if not discovery_mode and tool_context.get_evidence():
                emit("agent_forced_synthesis", message="资料收集完成，开始生成行程草案")
                synth_args = _itinerary_tool_args(requirements)
                guard_reason, fingerprint = loop_guard.reserve("plan_itinerary", synth_args)
                if not guard_reason:
                    result_text, timed_out = _execute_tool_with_timeout(
                        "plan_itinerary", synth_args, tool_context, settings.AGENT_TOOL_TIMEOUT_SECONDS
                    )
                    _, result_hash = loop_guard.observe_result(result_text)
                    tool_trace.append({
                        "tool": "plan_itinerary(兜底)", "arguments": synth_args,
                        "result_preview": result_text[:200], "round": settings.AGENT_MAX_ROUNDS,
                        "call_fingerprint": fingerprint, "result_hash": result_hash,
                        "timed_out": timed_out, "status": tool_result_status(result_text),
                    })
                    if not timed_out:
                        try:
                            data = json.loads(result_text)
                        except json.JSONDecodeError:
                            data = None
                        if data and data.get("days"):
                            # 伪造标准 tool 消息对：_extract_itinerary_from_trace 可提取，检查点可恢复。
                            fake_id = f"forced_synthesis_{rounds_used}"
                            messages.append({"role": "assistant", "content": "", "tool_calls": [
                                {"id": fake_id, "type": "function",
                                 "function": {"name": "plan_itinerary", "arguments": synth_args}}]})
                            messages.append({"role": "tool", "tool_call_id": fake_id, "content": result_text})
                            save_checkpoint(messages)
                            synthesized = True
            if not synthesized:
                logger.warning("Agent 循环达到最大轮数（{}）且兜底合成失败，降级到固定流水线", settings.AGENT_MAX_ROUNDS)
                return stopped_result("max_rounds_exceeded")
    except Exception as e:  # noqa: BLE001 —— LLM 调用失败等：降级，用户无感
        logger.warning("Agent 循环异常，降级到固定流水线：{}", e)
        return None

    if discovery_mode:
        # 探索模式已经经过 Agent 工具循环，但不生成结构化可执行行程。
        final_text = final_text or clarification_for(missing_fields, destination)
        final_text = sanitize_public_answer(final_text)
        return {
            "mode": "discover",
            "intent": intent_info,
            "answer_text": final_text,
            "missing_fields": missing_fields,
            "itinerary": None,
            "citations": tool_context.get_citations(),
            "review": None,
            "tool_trace": tool_trace,
            "metrics": {
                "rounds": rounds_used,
                "tool_calls": loop_guard.total_tool_calls,
                "fallback": False,
                "review_pass": None,
                "planning_ready": False,
            },
        }

    # 行程 JSON 从 messages 的 tool 消息里提取（完整结果在这里，trace 里只有 preview）
    itinerary = _extract_itinerary_from_trace(tool_trace, messages)

    # 探索模式的成功返回在上方 `if discovery_mode:` 分支（含 sanitize 清洗），
    # 走到这里必然是草案/正常模式。

    # ---- 复核-修复（RoadMan 思想，开关可控）----
    # 草案模式默认跳过复核：草案定位为快速预览（重算约 1 分钟且常因缺槽位误报），
    # AGENT_DRAFT_REVIEW_ENABLED=1 时才对草案执行完整复核。
    review = None
    skip_review = draft and not settings.AGENT_DRAFT_REVIEW_ENABLED
    if itinerary and settings.AGENT_REVIEW_ENABLED and not skip_review:
        from query_process.nodes.node_review import review_itinerary
        review = review_itinerary(itinerary, tool_context.get_evidence(), intent_info.get("requirements", {}))
        emit("review_finished", pass_=review["pass"], issues=review["issues"])
        if not review["pass"]:
            logger.warning("复核未通过，带 issues 重算一次行程：{}", review["issues"])
            req = intent_info.get("requirements", {})
            fix_args = _itinerary_tool_args(
                req, extra_preferences=f"注意规避以下问题：{'；'.join(review['issues'])}")
            guard_reason, call_fingerprint = loop_guard.reserve("plan_itinerary", fix_args)
            if guard_reason:
                logger.warning("复核修复因循环防护跳过：{}", guard_reason)
                review.setdefault("issues", []).append(f"行程修复已跳过：{guard_reason}")
            else:
                repair_started = time.perf_counter()
                fixed_text, timed_out = _execute_tool_with_timeout(
                    "plan_itinerary", fix_args, tool_context, settings.AGENT_TOOL_TIMEOUT_SECONDS
                )
                _, result_hash = loop_guard.observe_result(fixed_text)
                result_status = tool_result_status(fixed_text)
                tool_trace.append({
                    "tool": "plan_itinerary(修复)", "arguments": fix_args,
                    "result_preview": fixed_text[:200], "round": rounds_used,
                    "latency_ms": round((time.perf_counter() - repair_started) * 1000, 2),
                    "call_fingerprint": call_fingerprint, "result_hash": result_hash,
                    "timed_out": timed_out,
                    "status": result_status,
                })
                if timed_out:
                    review.setdefault("issues", []).append("行程修复工具执行超时")
                else:
                    try:
                        new_itinerary = json.loads(fixed_text)
                        review2 = review_itinerary(
                            new_itinerary, tool_context.get_evidence(), intent_info.get("requirements", {})
                        )
                        # 修复后以新结果为准；最多只修复一次，避免复核—修复循环。
                        itinerary, review = new_itinerary, review2
                    except json.JSONDecodeError:
                        logger.warning("修复后的行程 JSON 仍解析失败，保留原行程并标注复核结果")

    # ---- 兜底：有行程但没有总结文本 → 补一次轻量总结 ----
    if itinerary and not final_text:
        try:
            final_text, _ = chat_detailed(
                f"请用 150 字以内中文总结以下行程 JSON 的亮点与实用建议：\n{json.dumps(itinerary, ensure_ascii=False)[:2000]}",
                temperature=0.3, purpose="itinerary_summary")
        except Exception as e:  # noqa: BLE001
            final_text = "已为您生成行程，详见下方行程卡片。"
            logger.warning("行程总结生成失败：{}", e)
    if not final_text and not itinerary:
        logger.warning("Agent 循环无产出（无文本无行程），降级到固定流水线")
        return None

    final_text = sanitize_public_answer(final_text)
    return {
        "mode": "plan",
        "intent": intent_info,
        "answer_text": final_text or "已为您生成行程，详见下方行程卡片。",
        "itinerary": itinerary,
        "citations": tool_context.get_citations(),
        "review": review,
        "tool_trace": tool_trace,
        "metrics": {
            "rounds": rounds_used,
            "tool_calls": loop_guard.total_tool_calls,
            "fallback": False,
            "review_pass": bool(review and review.get("pass")) if review is not None else None,
        },
    }


def _extract_itinerary_from_trace(tool_trace: List[Dict], messages: List[dict]) -> Optional[dict]:
    """从 tool 消息里取最近一次成功的 plan_itinerary JSON（完整结果在 messages，trace 里只有 preview）。"""
    # 定位 tool 消息与 tool_call 的对应关系
    call_name_by_id = {}
    for m in messages:
        if m.get("role") == "assistant" and m.get("tool_calls"):
            for tc in m["tool_calls"]:
                call_name_by_id[tc["id"]] = tc["function"]["name"]
    for m in reversed(messages):
        if m.get("role") == "tool":
            if call_name_by_id.get(m.get("tool_call_id")) == "plan_itinerary":
                content = m.get("content", "")
                if content.startswith("行程生成失败"):
                    continue
                try:
                    return json.loads(content)
                except json.JSONDecodeError:
                    continue
    return None


def route_and_plan(query: str, history: list, tenant_id: str = "default",
                   progress: Optional[Callable[[dict], None]] = None,
                   checkpoint: Optional[Callable[[dict], None]] = None,
                   should_cancel: Optional[Callable[[], bool]] = None,
                   resume_checkpoint: Optional[dict] = None) -> Optional[Dict]:
    """主入口：qa → None（快路径）；plan → run_agent 结果。总开关 AGENT_ENABLED。"""
    if not settings.AGENT_ENABLED:
        return None
    risk = assess_action_risk(query)
    if risk["requires_human_approval"]:
        record_event("high_risk_action_blocked", risk, severity="warning")
        return {
            "mode": "approval_required",
            "intent": {"intent": "high_risk_action", "risk": risk},
            "answer_text": (
                "这个请求涉及预订、付款或退改等会产生真实交易后果的操作。"
                "当前系统只提供信息检索和行程建议，不会代替你提交订单、付款或修改订单。"
                "我可以先为你整理可选方案、价格核验清单和人工操作步骤；最终交易请由你确认后在官方渠道完成。"
            ),
            "itinerary": None,
            "citations": [],
            "review": None,
            "tool_trace": [],
            "risk": risk,
            "metrics": {"rounds": 0, "tool_calls": 0, "fallback": False,
                        "review_pass": None, "human_approval_required": True},
        }
    resume_checkpoint = resume_checkpoint or {}
    if resume_checkpoint.get("messages") and resume_checkpoint.get("intent"):
        intent_info = resume_checkpoint["intent"]
    else:
        intent_info = classify_intent(query, history)
    if intent_info["intent"] != "plan":
        return None
    requirements = intent_info.get("requirements", {})
    missing = list(requirements.get("missing_required") or [])
    # 推荐型请求（"按预算推荐个目的地"）：目的地未知时先由 LLM 在候选城市中选型，再继续规划。
    recommendation = None
    if not requirements.get("destination") and _RECOMMEND_RE.search(query):
        recommendation = _recommend_destination(query, history, requirements)
        if recommendation:
            requirements = {**requirements, "destination": recommendation["city"]}
            requirements["missing_required"] = [item for item in missing if item != "目的地"]
            missing = requirements["missing_required"]
            intent_info = {**intent_info, "requirements": requirements,
                           "city": recommendation["city"], "recommendation": recommendation}
            logger.info("目的地推荐：{} | {}", recommendation["city"], recommendation["reason"])
    # 目的地明确但约束不全 → 草案模式：按假设先出草案行程，再追问缺口；关闭开关或恢复任务时不启用。
    draft = (
        bool(missing) and bool(requirements.get("destination"))
        and settings.AGENT_DRAFT_ENABLED and not resume_checkpoint.get("messages")
    )
    draft_intent = ({**intent_info, "requirements": _build_draft_requirements(requirements)}
                    if draft else intent_info)
    result = run_agent(query, history, draft_intent, tenant_id=tenant_id, progress=progress,
                       checkpoint=checkpoint, should_cancel=should_cancel,
                       resume_checkpoint=resume_checkpoint, draft=draft)
    # 草案成功 → 语义仍为"待补槽"：前端保持 awaiting_input，补齐信息后重新精确规划。
    if draft and result and result.get("mode") == "plan" and result.get("itinerary"):
        result["mode"] = "clarify"
        result["missing_fields"] = missing
        result["is_draft"] = True
        result["metrics"]["draft"] = True
        preamble = ""
        if recommendation:
            preamble = (f"结合你的预算和出行人数，我推荐去{recommendation['city']}："
                        f"{recommendation['reason']}\n\n")
        result["answer_text"] = (
            f"{preamble}先给你一版草案行程（假设：{draft_intent['requirements'].get('assumptions', '按常规安排')}），"
            f"补齐信息后我会重新精确规划。\n\n{result['answer_text']}\n\n---\n"
            f"以上假设都可以改：告诉我目前还缺的{'、'.join(missing)}，我按真实信息重新精确规划。"
        )
        return result
    if result is None:
        if missing:
            destination = str(requirements.get("destination") or intent_info.get("city") or "")
            return {
                "mode": "discover",
                "intent": intent_info,
                "answer_text": clarification_for(missing, destination),
                "missing_fields": missing,
                "itinerary": None,
                "citations": [],
                "review": None,
                "tool_trace": [],
                "metrics": {"rounds": 0, "tool_calls": 0, "fallback": True,
                            "review_pass": None, "planning_ready": False},
            }
        return {
            "mode": "fallback",
            "intent": intent_info,
            "fallback_reason": "agent_failed_or_exhausted",
            "metrics": {"rounds": settings.AGENT_MAX_ROUNDS, "tool_calls": 0,
                        "fallback": True, "review_pass": None},
        }
    return result
