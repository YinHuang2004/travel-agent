# -*- coding: utf-8 -*-
"""节点0-任务路由与受控的 Agent 工具循环。

职责：
- classify_intent：意图分类（正则快速判定先行，LLM 兜底，失败默认 qa 快路径）；
- run_agent：手写 function calling while 循环（最多 AGENT_MAX_ROUNDS 轮），
  工具池 = search_kb / web_search / get_weather（演示态）/ plan_itinerary；
- route_and_plan：主入口。qa → 返回 None（调用方走现有固定流水线，零额外延迟）；
  plan → 工具循环 + 复核（node_review）→ 返回结构化结果。

降级纪律：循环超限 / LLM 调用失败 / 任何未预期异常 → 返回 None，
调用方无感回退到固定流水线（用户不会拿到一个报错页）。
"""
import json
import re
import time
from typing import Callable, Dict, List, Optional

from app.conf.settings import settings
from app.core.llm_client import get_sync_client, chat_detailed, _usage_to_dict
from app.core.logger import logger
from app.core.observability import record_llm_call
from query_process.tools import create_tool_context, execute_tool, TOOLS_SCHEMA
from query_process.trip_requirements import clarification_for, extract_trip_requirements

# 明确的规划句式走规则快路径，避免为常见请求额外调用一次模型。
_PLAN_RE = re.compile(
    r"(规划|设计|安排|生成)[^。？?]{0,10}(行程|路线|日程|计划)"   # "帮我规划3天行程"
    r"|\d+\s*天[^。？?]{0,6}(游|行程|路线|安排)"                  # "3天怎么游"
    r"|(行程|路线|日程)(怎么|如何)(安排|规划|设计)"
    r"|(帮我|帮我做)(一?份|个).{0,6}(行程|攻略|计划)"
)

_INTENT_PROMPT = """你是旅游助手的意图分类器。判断用户问题是哪类：
- plan：需要生成多天行程/路线安排/多步骤任务（如"帮我规划3天成都亲子行程"）；
- qa：普通知识问答/检索类问题（如"三亚有哪些景点""成都有什么好吃的"）。

只输出 JSON：{"intent":"plan 或 qa","origin":"出发地或空串","destination":"目的地或空串","start_date":"日期或空串","days":数字天数或0,"adults":成人数或0,"children":儿童数或0,"seniors":老人数或0,"budget":总预算数字或0,"currency":"CNY/USD","preferences":"偏好关键词或空串"}

【历史对话（最近几条）】
{history}

【当前问题】
{query}
"""

_AGENT_SYSTEM_PROMPT = """你是"智游智库"的旅游规划 Agent，负责为用户生成可靠的行程规划。

工作方式（严格遵守）：
1. 先调用 search_kb 工具检索知识库，获取目的地的景点/美食/酒店/交通真实资料；可换不同关键词调用多次；
2. 需要最新时效信息时调用 web_search；天气参考调用 get_weather（演示数据）；
3. 资料收集足够后，调用 plan_itinerary 工具生成结构化行程（它会基于你收集的资料合成 JSON）；
4. 最后输出一段简短的中文总结（行程亮点 + 实用建议），不要再调用工具。

纪律：最多 {max_rounds} 轮；知识库没有的信息不要编造；place/价格必须来自工具返回的资料。
"""


def classify_intent(query: str, history: list) -> Dict:
    """意图分类：正则先行 → LLM 兜底 → 失败默认 qa（快路径，永不阻断）。"""
    if _PLAN_RE.search(query):
        logger.info("意图分类（正则快速路径）：plan | {}", query)
        result = {"intent": "plan", "city": "", "days": 0, "preferences": "", "by": "regex"}
        result["requirements"] = extract_trip_requirements(query, history).to_dict()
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
              resume_checkpoint: Optional[dict] = None) -> Optional[Dict]:
    """手写 function calling 循环。成功返回规划结果 dict；任何失败返回 None（降级）。"""
    def emit(event: str, **data) -> None:
        """向调用方发送轻量进度事件；未注册回调时保持为空操作。"""
        if progress:
            progress({"event": event, **data})

    use_model = settings.AGENT_MODEL or settings.LLM_MODEL
    resume_checkpoint = resume_checkpoint or {}
    tool_context = create_tool_context(
        tenant_id, resume_checkpoint.get("citations"), resume_checkpoint.get("evidence")
    )
    tool_trace: List[Dict] = list(resume_checkpoint.get("tool_trace") or [])
    rounds_used = 0
    agent_started = time.monotonic()

    def stop_reason() -> str:
        """在安全轮次边界检查用户取消与总超时。"""
        if should_cancel and should_cancel():
            return "cancelled"
        if time.monotonic() - agent_started > settings.AGENT_TIMEOUT_SECONDS:
            return "timeout"
        return ""

    hist_text = "\n".join(f"{'用户' if h['role'] == 'user' else '助手'}：{h['content'][:100]}"
                          for h in (history or [])[-4:])
    constraints = json.dumps(intent_info.get("requirements", {}), ensure_ascii=False)
    user_content = f"【结构化约束】\n{constraints}\n\n【当前需求】\n{query}"
    if hist_text:
        user_content = f"【历史对话】\n{hist_text}\n\n{user_content}"
    saved_messages = resume_checkpoint.get("messages") or []
    if saved_messages:
        messages = list(saved_messages)
        messages.append({"role": "user", "content": f"【恢复任务后的补充要求】\n{query}"})
    else:
        messages: List[dict] = [
            {"role": "system", "content": _AGENT_SYSTEM_PROMPT.replace("{max_rounds}", str(settings.AGENT_MAX_ROUNDS))},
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
                return {
                    "mode": "cancelled" if reason == "cancelled" else "fallback",
                    "intent": intent_info,
                    "answer_text": "本次规划已取消。" if reason == "cancelled" else "规划超时，已保存已有证据，可稍后继续。",
                    "itinerary": None, "citations": tool_context.get_citations(), "review": None,
                    "tool_trace": tool_trace,
                    "fallback_reason": reason,
                    "metrics": {"rounds": rounds_used, "tool_calls": len(tool_trace),
                                "fallback": reason == "timeout", "review_pass": None},
                }
            rounds_used = round_i + 1
            emit("agent_round", round=rounds_used, message=f"规划第 {rounds_used} 轮")
            call_started = time.perf_counter()
            try:
                resp = client.chat.completions.create(
                    model=use_model,
                    messages=messages,
                    tools=TOOLS_SCHEMA,
                    temperature=0.3,
                )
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
            messages.append({"role": "assistant", "content": msg.content or "",
                             "tool_calls": [tc.model_dump() for tc in msg.tool_calls]})
            round_had_itinerary = False
            for tc in msg.tool_calls:
                reason = stop_reason()
                if reason:
                    return {
                        "mode": "cancelled" if reason == "cancelled" else "fallback",
                        "intent": intent_info,
                        "answer_text": "本次规划已取消。" if reason == "cancelled" else "规划超时，已保存已有证据，可稍后继续。",
                        "itinerary": None, "citations": tool_context.get_citations(), "review": None,
                        "tool_trace": tool_trace, "fallback_reason": reason,
                        "metrics": {"rounds": rounds_used, "tool_calls": len(tool_trace),
                                    "fallback": reason == "timeout", "review_pass": None},
                    }
                name = tc.function.name
                round_had_itinerary = round_had_itinerary or name == "plan_itinerary"
                arguments = tc.function.arguments or "{}"
                emit("tool_started", tool=name, round=rounds_used, arguments=arguments[:500])
                tool_started = time.perf_counter()
                result_text = execute_tool(name, arguments, tool_context)
                trace_row = {
                    "tool": name, "arguments": arguments, "result_preview": result_text[:200],
                    "round": rounds_used, "latency_ms": round((time.perf_counter() - tool_started) * 1000, 2),
                }
                tool_trace.append(trace_row)
                emit("tool_finished", **trace_row)
                logger.info("[Agent 第{}轮] 工具 {} -> {} 字", round_i + 1, name, len(result_text))
                messages.append({"role": "tool", "tool_call_id": tc.id, "content": result_text})
                if checkpoint:
                    checkpoint({
                        "intent": intent_info,
                        "round": rounds_used,
                        "tool_trace": tool_trace,
                        "citations": tool_context.get_citations(),
                        "evidence": tool_context.get_evidence(),
                        "messages": messages,
                    })
            # 最后一轮已经产出结构化行程时视为收敛；总结可在循环后单独生成。
            if round_had_itinerary:
                break
        else:
            # for 未 break = 达到最大轮数仍未收敛 → 按纪律降级到固定流水线
            logger.warning("Agent 循环达到最大轮数（{}），降级到固定流水线", settings.AGENT_MAX_ROUNDS)
            return None
    except Exception as e:  # noqa: BLE001 —— LLM 调用失败等：降级，用户无感
        logger.warning("Agent 循环异常，降级到固定流水线：{}", e)
        return None

    # 行程 JSON 从 messages 的 tool 消息里提取（完整结果在这里，trace 里只有 preview）
    itinerary = _extract_itinerary_from_trace(tool_trace, messages)

    # ---- 复核-修复（RoadMan 思想，开关可控）----
    review = None
    if itinerary and settings.AGENT_REVIEW_ENABLED:
        from query_process.nodes.node_review import review_itinerary
        review = review_itinerary(itinerary, tool_context.get_evidence(), intent_info.get("requirements", {}))
        emit("review_finished", pass_=review["pass"], issues=review["issues"])
        if not review["pass"]:
            logger.warning("复核未通过，带 issues 重算一次行程：{}", review["issues"])
            req = intent_info.get("requirements", {})
            fix_args = json.dumps({
                "city": (intent_info.get("city") or _guess_city(query)),
                "days": max(intent_info.get("days") or 3, 1),
                "preferences": (intent_info.get("preferences", "") + "；注意规避以下问题：" + "；".join(review["issues"])),
                "origin": req.get("origin", ""),
                "start_date": req.get("start_date", ""),
                "travelers": req.get("travelers", ""),
                "budget": req.get("budget", 0),
                "currency": req.get("currency", "CNY"),
                "transport_preference": req.get("transport_preference", ""),
                "hotel_level": req.get("hotel_level", ""),
                "hard_constraints": "、".join(req.get("hard_constraints", [])),
            }, ensure_ascii=False)
            fixed_text = execute_tool("plan_itinerary", fix_args, tool_context)
            tool_trace.append({"tool": "plan_itinerary(修复)", "arguments": fix_args, "result_preview": fixed_text[:200]})
            try:
                new_itinerary = json.loads(fixed_text)
                review2 = review_itinerary(new_itinerary, tool_context.get_evidence(), intent_info.get("requirements", {}))
                itinerary, review = new_itinerary, review2  # 修复后以新结果为准（不再二次重算，防死循环）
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
            "tool_calls": len(tool_trace),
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


def _guess_city(query: str) -> str:
    """从配置的目的地枚举中提取城市；不再用固定默认城市掩盖缺失信息。"""
    for city in settings.DESTINATIONS:
        if city in query:
            return city
    return ""


def route_and_plan(query: str, history: list, tenant_id: str = "default",
                   progress: Optional[Callable[[dict], None]] = None,
                   checkpoint: Optional[Callable[[dict], None]] = None,
                   should_cancel: Optional[Callable[[], bool]] = None,
                   resume_checkpoint: Optional[dict] = None) -> Optional[Dict]:
    """主入口：qa → None（快路径）；plan → run_agent 结果。总开关 AGENT_ENABLED。"""
    if not settings.AGENT_ENABLED:
        return None
    resume_checkpoint = resume_checkpoint or {}
    if resume_checkpoint.get("messages") and resume_checkpoint.get("intent"):
        intent_info = resume_checkpoint["intent"]
    else:
        intent_info = classify_intent(query, history)
    if intent_info["intent"] != "plan":
        return None
    requirements = intent_info.get("requirements", {})
    missing = list(requirements.get("missing_required") or [])
    if missing:
        return {
            "mode": "clarify",
            "intent": intent_info,
            "answer_text": clarification_for(missing),
            "missing_fields": missing,
            "itinerary": None,
            "citations": [],
            "review": None,
            "tool_trace": [],
            "metrics": {"rounds": 0, "tool_calls": 0, "fallback": False, "review_pass": None},
        }
    result = run_agent(query, history, intent_info, tenant_id=tenant_id, progress=progress,
                       checkpoint=checkpoint, should_cancel=should_cancel,
                       resume_checkpoint=resume_checkpoint)
    if result is None:
        return {
            "mode": "fallback",
            "intent": intent_info,
            "fallback_reason": "agent_failed_or_exhausted",
            "metrics": {"rounds": settings.AGENT_MAX_ROUNDS, "tool_calls": 0,
                        "fallback": True, "review_pass": None},
        }
    return result
