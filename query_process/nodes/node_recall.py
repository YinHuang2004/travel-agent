# -*- coding: utf-8 -*-
"""节点3-多路召回：两条本地并行路线（与原版掌柜智库"多路召回引擎"对齐）。

路线① Milvus 混合检索 —— BGE-M3 稠密（语义泛化）+ 稀疏（术语精确）两路
       AnnSearchRequest 由 Milvus hybrid_search + RRFRanker(k=60) 服务端融合，
       确认目的地时带 city 标量过滤（范围检索，避免跨目的地污染）；
路线② HyDE 假设性文档检索 —— 先让 LLM 写"假设答案"再编码，弥补问法与文档的表述鸿沟。
（路线③"联网搜索"在 node_web_search.py，用百炼 WebSearch MCP，见 graph 三路扇出）
"""
import os

from app.clients import milvus_store
from app.clients.bge_m3_embed import embed_queries
from app.conf.settings import BASE_DIR, settings
from app.core.llm_client import chat
from app.core.logger import logger
from query_process.state import QueryState

_HYDE_PROMPT = os.path.join(BASE_DIR, "prompts", "hyde.txt")


def hybrid_search(state: QueryState) -> dict:
    """路线①：Milvus 混合检索（稠密+稀疏 + RRFRanker 服务端融合）。"""
    dense, sparse = embed_queries([state["rewritten_query"]])
    hits = milvus_store.hybrid_search_chunks(
        dense[0], sparse[0],
        top_k=settings.RECALL_TOP_K,
        confirmed_cities=state.get("confirmed_cities", []),
        tenant_id=state.get("tenant_id", "default"),   # 多租户行级隔离（v2 schema 生效）
    )
    for h in hits:
        h["route"] = "hybrid"
    logger.info("路线① Milvus 混合召回：{} 条", len(hits))
    return {"dense_hits": hits}   # 复用 dense_hits 字段名（RRF 融合路由）


def hyde_search(state: QueryState) -> dict:
    """路线②：HyDE 假设性文档。LLM 失败时静默跳过该路（鲁棒性：不阻断整体召回）。"""
    if not settings.HYDE_ENABLED:
        return {"hyde_hits": [], "hyde_text": ""}
    try:
        tpl = open(_HYDE_PROMPT, encoding="utf-8").read()
        hyde_text = chat(tpl.replace("{query}", state["rewritten_query"]), temperature=0.5,
                         purpose="hyde").strip()[:300]
        dense, sparse = embed_queries([hyde_text])
        hits = milvus_store.hybrid_search_chunks(
            dense[0], sparse[0],
            top_k=settings.RECALL_TOP_K,
            confirmed_cities=state.get("confirmed_cities", []),
            tenant_id=state.get("tenant_id", "default"),
        )
        for h in hits:
            h["route"] = "hyde"
        logger.info("路线② HyDE 召回：{} 条（假设答案：{}）", len(hits), hyde_text[:50])
        return {"hyde_hits": hits, "hyde_text": hyde_text}
    except Exception as e:  # noqa: BLE001
        logger.warning("HyDE 召回失败，跳过该路：{}", e)
        return {"hyde_hits": [], "hyde_text": ""}
