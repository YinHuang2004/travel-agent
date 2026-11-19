# -*- coding: utf-8 -*-
"""关键回归测试：真实图拓扑与 Agent 请求级隔离。"""
import threading
import time

import pytest


def test_query_graph_has_three_reachable_recall_branches_and_join():
    """confirm 必须同时可达 hybrid/hyde/web，且三路通过同一个 join 进入 RRF。"""
    from query_process.graph import build_graph

    graph = build_graph().get_graph().to_json()
    edges = {(edge["source"], edge["target"]) for edge in graph["edges"]}

    assert ("confirm", "hybrid") in edges
    assert ("confirm", "hyde") in edges
    assert ("confirm", "web") in edges
    assert ("hybrid", "rrf") in edges
    assert ("hyde", "rrf") in edges
    assert ("web", "rrf") in edges


def test_confirm_route_fans_out_or_shortcuts():
    """无澄清时必须扇出三路，有澄清时必须直接结束检索。"""
    from query_process.graph import _route_after_confirm

    assert set(_route_after_confirm({})) == {"hybrid", "hyde", "web"}
    assert _route_after_confirm({"clarify_question": "你指的是哪个城市？"}) == "shortcut"


@pytest.mark.parametrize("query", [
    "我想去看海，哪里比较合适？",
    "带老人孩子适合去哪玩？",
    "有没有适合避寒的地方？",
    "想吃辣的美食应该去哪个城市？",
    "夏天避暑去哪里比较好？",
    "想看山和水，推荐一个地方吧",
])
def test_ambiguous_destination_question_clarifies_without_vector_search(monkeypatch, query):
    """泛目的地需求应先澄清，不应浪费向量检索或产生伪确认。"""
    from query_process.nodes.node_item_confirm import item_confirm

    def should_not_call(*args, **kwargs):
        """一旦调用即让测试失败，用于证明澄清发生在向量化之前。"""
        raise AssertionError("泛需求澄清不应进入向量检索")

    monkeypatch.setattr("query_process.nodes.node_item_confirm.embed_queries", should_not_call)
    result = item_confirm({"query": query, "item_names": []})
    assert result["clarify_question"]
    assert not result["confirmed_cities"]


def test_agent_tool_context_is_request_and_tenant_isolated(monkeypatch):
    """并发请求不能清空彼此证据，也不能拿错 tenant_id。"""
    from query_process import graph as graph_module
    from query_process.tools import _tool_search_kb, create_tool_context

    barrier = threading.Barrier(2)

    def fake_retrieval(query, session_id="", history=None, tenant_id="default"):
        """同步两个线程并返回带租户标记的证据，放大串请求风险。"""
        barrier.wait(timeout=2)
        time.sleep(0.02)
        return {
            "context": [{
                "content": f"evidence-{tenant_id}",
                "metadata": {"file_title": f"{tenant_id}.md", "city": "测试城"},
            }],
            "citations": [{"file_title": f"{tenant_id}.md", "tenant": tenant_id}],
        }

    monkeypatch.setattr(graph_module, "run_retrieval", fake_retrieval)
    ctx_a = create_tool_context("tenant-a")
    ctx_b = create_tool_context("tenant-b")
    outputs = {}

    def worker(name, context):
        """在线程内执行一次工具搜索并保存结果。"""
        outputs[name] = _tool_search_kb("测试", context)

    a = threading.Thread(target=worker, args=("a", ctx_a))
    b = threading.Thread(target=worker, args=("b", ctx_b))
    a.start()
    b.start()
    a.join()
    b.join()

    assert "tenant-a" in outputs["a"] and "tenant-b" not in outputs["a"]
    assert "tenant-b" in outputs["b"] and "tenant-a" not in outputs["b"]
    assert ctx_a.get_citations() == [{"file_title": "tenant-a.md", "tenant": "tenant-a"}]
    assert ctx_b.get_citations() == [{"file_title": "tenant-b.md", "tenant": "tenant-b"}]
    assert all("tenant-b" not in item for item in ctx_a.get_evidence())
    assert all("tenant-a" not in item for item in ctx_b.get_evidence())
