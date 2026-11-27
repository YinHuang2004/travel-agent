# -*- coding: utf-8 -*-
"""节点6-组装生成上下文 + 答案消息构建（流式生成由 Web 层执行，本模块保证 CLI/HTTP 复用同一份 Prompt）。"""
import os
import re

from app.conf.settings import BASE_DIR, settings
from query_process.state import QueryState

_ANSWER_PROMPT = os.path.join(BASE_DIR, "prompts", "answer.txt")


def format_context(context: list) -> str:
    """把最终证据块格式化为带来源标注的参考知识文本。"""
    blocks = []
    for i, c in enumerate(context, start=1):
        m = c["metadata"]
        label = f"[{m.get('file_title', '未知文件')}｜{m.get('city', '')}｜{m.get('category', '')}]"
        blocks.append(f"（证据{i}）{label}\n{c['content']}")
    return "\n\n".join(blocks)


def select_context(context: list, max_chars: int | None = None) -> list:
    """按重排顺序装入字符预算，避免长文档让生成上下文无界膨胀。"""
    budget = max(500, int(max_chars or settings.ANSWER_CONTEXT_MAX_CHARS))
    selected, used = [], 0
    for row in context or []:
        metadata = row.get("metadata") or {}
        overhead = len(str(metadata.get("file_title", ""))) + len(str(metadata.get("city", ""))) + 32
        remaining = budget - used - overhead
        if remaining <= 0:
            break
        content = str(row.get("content", ""))
        clipped = content[:remaining]
        if not clipped:
            continue
        copied = dict(row)
        copied["metadata"] = dict(metadata)
        copied["content"] = clipped
        selected.append(copied)
        used += overhead + len(clipped)
        if len(clipped) < len(content):
            break
    return selected


def compact_history(history: list) -> list:
    """保留最近且有用的历史消息，并同时限制消息数与总字符数。"""
    max_messages = max(0, settings.ANSWER_HISTORY_MAX_MESSAGES)
    remaining = max(0, settings.ANSWER_HISTORY_MAX_CHARS)
    if not max_messages or not remaining:
        return []
    chosen = []
    for item in reversed((history or [])[-max_messages:]):
        if item.get("role") not in ("user", "assistant"):
            continue
        content = str(item.get("content", "")).strip()
        if not content:
            continue
        clipped = content[:min(800, remaining)]
        if not clipped:
            break
        chosen.append({"role": item["role"], "content": clipped})
        remaining -= len(clipped)
        if remaining <= 0:
            break
    return list(reversed(chosen))


def filter_citations_for_context(citations: list, context: list) -> list:
    """只返回真正进入生成上下文的来源，防止引用与回答证据错位。"""
    allowed = {
        str((row.get("metadata") or {}).get("file_title", "")).strip()
        for row in context or []
    }
    allowed.discard("")
    return [row for row in (citations or []) if str(row.get("file_title", "")).strip() in allowed]


_SOURCE_LINE_RE = re.compile(r"(?im)^\s*来源\s*[：:].*$")
_NUMERIC_FACT_RE = re.compile(
    r"\d+(?:\.\d+)?\s*(?:元|块钱|人民币|美元|公里|千米|km|KM|分钟|小时|天|点|℃|度|%|折)"
)
_INTERNAL_PROCESS_RE = re.compile(
    r"知识库|参考知识|我刚检索|检索(?:结果|到|了|工具)?|工具调用|搜索工具|"
    r"RAG|知识库证据|系统提示|内部资料|可靠条目|我不会给你"
)
_PUBLIC_UNCERTAINTY_NOTE = (
    "先给你一个大众版参考；具体价格、班次、营业时间和预订信息请以官方实时信息为准。"
)


def sanitize_public_answer(answer: str) -> str:
    """移除终端答案中的内部实现叙述，同时保留有效旅行建议。"""
    blocks = re.split(r"\n{2,}", str(answer or "").strip())
    public_blocks = []
    uncertainty_added = False
    for block in blocks:
        cleaned = block.strip()
        if not cleaned:
            continue
        if "大众版参考" in cleaned and _INTERNAL_PROCESS_RE.search(cleaned):
            public_blocks.append("## 大众版参考（具体信息请在出发前核实）")
            continue
        if _INTERNAL_PROCESS_RE.search(cleaned):
            if not uncertainty_added:
                public_blocks.append(_PUBLIC_UNCERTAINTY_NOTE)
                uncertainty_added = True
            continue
        public_blocks.append(cleaned)

    result = "\n\n".join(public_blocks).strip()
    return result or _PUBLIC_UNCERTAINTY_NOTE


def _normalize_fact_text(text: str) -> str:
    """统一事实短语的空格和大小写，支持“108 元”匹配证据中的“108元”。"""
    return re.sub(r"\s+", "", text).lower()


def finalize_grounded_answer(query: str, answer: str, context: list, citations: list) -> tuple[str, dict]:
    """在回答展示前执行确定性守卫，并由服务端重建可信来源行。

    该守卫不声称完成通用事实核验，只处理两个可确定问题：无证据仍回答，以及价格、
    时间、距离等数字事实没有出现在用户问题或最终上下文中。
    """
    if not context:
        safe = "目前暂无足够信息给出可靠结论。你可以补充目的地、时间或更具体的问题。"
        return safe, {
            "status": "blocked_no_context",
            "unsupported_numeric_claims": [],
            "removed_segments": 0,
            "citation_count": 0,
        }

    clean_answer = _SOURCE_LINE_RE.sub("", str(answer or "")).strip()
    support_text = _normalize_fact_text(
        str(query) + "\n" + "\n".join(str(row.get("content", "")) for row in context)
    )
    segments = re.split(r"(?<=[。！？；\n])", clean_answer)
    kept, unsupported = [], []
    for segment in segments:
        claims = _NUMERIC_FACT_RE.findall(segment)
        missing = [claim for claim in claims if _normalize_fact_text(claim) not in support_text]
        if missing:
            unsupported.extend(missing)
            continue
        kept.append(segment)

    safe_answer = sanitize_public_answer("".join(kept).strip())
    if not safe_answer:
        safe_answer = "已有一些相关参考，但其中的关键数字还无法确认，暂不展示具体数值。"
    if unsupported:
        safe_answer += "\n\n> 提示：部分价格、时间或距离信息缺少当前证据支持，已自动隐藏，请以官方实时信息为准。"

    source_names = []
    for row in citations or []:
        name = str(row.get("file_title", "")).strip()
        if name and name not in source_names:
            source_names.append(name)
    source_text = "、".join(source_names) if source_names else "相关参考资料（未提供名称）"
    safe_answer += f"\n\n来源：{source_text}"
    return safe_answer, {
        "status": "guarded" if unsupported else "passed",
        "unsupported_numeric_claims": list(dict.fromkeys(unsupported))[:20],
        "removed_segments": sum(1 for segment in segments if any(
            _normalize_fact_text(claim) not in support_text for claim in _NUMERIC_FACT_RE.findall(segment)
        )),
        "citation_count": len(source_names),
    }


def build_answer_messages(query: str, context: list, history: list) -> list:
    """构建最终答案的消息列表（system prompt + 最近历史 + 本轮问题）。"""
    context = select_context(context)
    tpl = open(_ANSWER_PROMPT, encoding="utf-8").read()
    system = tpl.replace("{context}", format_context(context) if context else "（无）").replace("{query}", query)
    messages = [{"role": "system", "content": system}]
    messages.extend(compact_history(history))
    messages.append({"role": "user", "content": query})
    return messages


def build_context_node(state: QueryState) -> dict:
    """LangGraph 末端节点：rerank 结果已是最终 context，此节点预留扩展点（如联网补充、格式校验）。"""
    return {"context": state["context"], "citations": state["citations"],
            "image_citations": state.get("image_citations", [])}
