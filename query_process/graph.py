# -*- coding: utf-8 -*-
"""查询流水线：rewrite -> confirm -> {hybrid, hyde 并行召回} -> rrf -> rerank（LangGraph 扇出/汇聚）。

主体确认节点支持**澄清追问短路**（对齐原版四级阈值交互闭环）：
confirm 节点若判定"有候选但未确信"，通过条件边短路到 END，由调用方直接返回澄清话术，
不再走检索与生成。
"""
from langgraph.graph import END, START, StateGraph

from query_process.nodes.node_answer import build_context_node
from query_process.nodes.node_item_confirm import item_confirm
from query_process.nodes.node_query_rewrite import query_rewrite
from query_process.nodes.node_recall import hybrid_search, hyde_search
from query_process.nodes.node_rrf import rrf_fusion
from query_process.nodes.node_rerank import rerank_nodes
from query_process.nodes.node_web_search import web_search
from query_process.state import QueryState


def _route_after_confirm(state: QueryState) -> str:
    """条件边路由：有澄清追问 -> 短路到 END；否则继续并行召回。"""
    return "shortcut" if state.get("clarify_question") else "recall"


def build_graph():
    g = StateGraph(QueryState)
    g.add_node("rewrite", query_rewrite)
    g.add_node("confirm", item_confirm)
    g.add_node("hybrid", hybrid_search)
    g.add_node("hyde", hyde_search)
    g.add_node("web", web_search)
    g.add_node("rrf", rrf_fusion)
    g.add_node("rerank", rerank_nodes)
    g.add_node("build_context", build_context_node)

    g.add_edge(START, "rewrite")
    g.add_edge("rewrite", "confirm")
    # 主体确认后：条件路由（澄清追问短路 / 继续召回）
    g.add_conditional_edges(
        "confirm",
        _route_after_confirm,
        {"recall": "hybrid", "shortcut": END},
    )
    # 三路并行召回（Milvus 混合 / HyDE / 联网搜索）-> RRF
    g.add_edge("hybrid", "rrf")
    g.add_edge("hyde", "rrf")
    g.add_edge("web", "rrf")
    g.add_edge("rrf", "rerank")
    g.add_edge("rerank", "build_context")
    g.add_edge("build_context", END)
    return g.compile()


# 进程级单例（向量库/BM25 索引复用）
_query_app = None


def get_query_app():
    global _query_app
    if _query_app is None:
        _query_app = build_graph()
    return _query_app


def run_retrieval(query: str, session_id: str = "", history: list = None, tenant_id: str = "default") -> dict:
    """检索前半程（到 rerank 为止），返回 state；流式生成由调用方继续。"""
    state = get_query_app().invoke({
        "session_id": session_id,
        "query": query,
        "history": history or [],
        "tenant_id": tenant_id,
    })
    return state
