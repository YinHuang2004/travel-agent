# -*- coding: utf-8 -*-
"""节点6-组装生成上下文 + 答案消息构建（流式生成由 Web 层执行，本模块保证 CLI/HTTP 复用同一份 Prompt）。"""
import os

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


def build_answer_messages(query: str, context: list, history: list) -> list:
    """构建最终答案的消息列表（system prompt + 最近历史 + 本轮问题）。"""
    tpl = open(_ANSWER_PROMPT, encoding="utf-8").read()
    system = tpl.replace("{context}", format_context(context) if context else "（无）").replace("{query}", query)
    messages = [{"role": "system", "content": system}]
    for h in (history or [])[-4:]:  # 最近两轮上下文，保持生成连贯
        if h["role"] in ("user", "assistant") and h["content"]:
            messages.append({"role": h["role"], "content": h["content"][:800]})
    messages.append({"role": "user", "content": query})
    return messages


def build_context_node(state: QueryState) -> dict:
    """LangGraph 末端节点：rerank 结果已是最终 context，此节点预留扩展点（如联网补充、格式校验）。"""
    return {"context": state["context"], "citations": state["citations"],
            "image_citations": state.get("image_citations", [])}
