# -*- coding: utf-8 -*-
"""查询流水线：rewrite -> confirm -> {hybrid, hyde, web 并行召回} -> rrf -> rerank。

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


def _route_after_confirm(state: QueryState):
    """条件边路由：澄清时短路，否则同时扇出三条召回支路。

    LangGraph 只有在路由函数返回多个目标时才会并行调度多个节点。之前这里
    只返回 ``recall -> hybrid``，虽然图上声明了 hyde/web 到 rrf 的边，但这
    两个节点没有入口，实际是死节点。
    """
    if state.get("clarify_question"):
        return "shortcut"
    return ["hybrid", "hyde", "web"]


def build_graph():
    """编译查询图，并用多起点汇合边保证三路召回完成后只融合一次。"""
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
        {"hybrid": "hybrid", "hyde": "hyde", "web": "web", "shortcut": END},
    )
    # 三路并行召回（Milvus 混合 / HyDE / 联网搜索）-> RRF
    # 列表起点表示 join barrier：三路全部完成后，rrf 只执行一次。
    g.add_edge(["hybrid", "hyde", "web"], "rrf")
    g.add_edge("rrf", "rerank")
    g.add_edge("rerank", "build_context")
    g.add_edge("build_context", END)
    return g.compile()


# 进程级单例（向量库/BM25 索引复用）
_query_app = None


def get_query_app():
    """复用已编译的查询图，避免每次请求重复构建节点和边。"""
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
