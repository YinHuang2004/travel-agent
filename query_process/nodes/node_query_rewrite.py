# -*- coding: utf-8 -*-
"""节点1-意图识别与改写：多轮历史 + 当前问题 -> 标准问题 + 目的地列表。"""
import json
import os

from app.conf.settings import BASE_DIR, settings
from app.core.llm_client import chat_json
from app.core.logger import logger
from query_process.state import QueryState

_PROMPT_PATH = os.path.join(BASE_DIR, "prompts", "query_rewrite.txt")


def _fmt_history(history: list) -> str:
    """把最近对话压缩为提示词文本，并限制单条长度控制上下文成本。"""
    if not history:
        return "（无，本轮为会话首轮）"
    lines = []
    # 窗口参数由评测配置控制，便于比较上下文成本与改写质量。
    for h in history[-settings.REWRITE_HISTORY_LIMIT:]:
        who = "用户" if h["role"] == "user" else "助手"
        lines.append(f"{who}：{h['content'][:200]}")
    return "\n".join(lines)


def _fallback_extract(query: str, history: list) -> list:
    """降级方案：LLM 不可用时，按知识库目的地枚举 + 正则直接匹配（保证主体确认不空转）。"""
    from app.conf.settings import settings as _s
    import re
    text = query + " " + " ".join(h.get("content", "") for h in (history or [])[-4:])
    return [c for c in _s.DESTINATIONS if re.search(c, text)]


def query_rewrite(state: QueryState) -> dict:
    """生成自包含检索问题与目的地候选；模型失败时退回规则抽取。"""
    query = state["query"]
    history = state.get("history", []) or []

    # 首轮已含明确目的地时，原问题已可独立检索，无需调用模型改写。
    if not history:
        direct = _fallback_extract(query, [])
        if direct:
            logger.info("意图改写（快速路径，跳过 LLM）：{} -> 目的地={}", query, direct)
            return {"rewritten_query": query, "item_names": direct}

    prompt = open(_PROMPT_PATH, encoding="utf-8").read()
    try:
        raw = chat_json(prompt.replace("{history}", _fmt_history(history)).replace("{query}", query),
                        purpose="query_rewrite")
        raw = raw.strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
        data = json.loads(raw)
        rewritten = str(data.get("rewritten_query", "")).strip() or query
        item_names = [str(x).strip() for x in data.get("item_names", []) if str(x).strip()]
    except Exception as e:  # noqa: BLE001 —— 鲁棒性：改写失败用原问题 + 枚举匹配兜底
        logger.warning("意图改写失败，使用原始问题 + 规则提取兜底：{}", e)
        rewritten, item_names = query, _fallback_extract(query, history)
    logger.info("意图改写：{} -> {} | 目的地={}", query, rewritten, item_names)
    return {"rewritten_query": rewritten, "item_names": item_names}
