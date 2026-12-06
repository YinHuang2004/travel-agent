# -*- coding: utf-8 -*-
import asyncio


def test_public_answer_removes_internal_process_language_but_keeps_advice():
    from query_process.nodes.node_answer import sanitize_public_answer

    raw = (
        "先说明一个关键情况：我刚检索了手里的旅行知识库，没有桂林的可靠条目。"
        "所以我不会给你精确日程的定稿。\n\n"
        "## 大众版参考（并非来自知识库证据，细节需后续核实）\n\n"
        "桂林适合用三天体验山水、市区夜景和阳朔周边。"
    )
    result = sanitize_public_answer(raw)

    assert "桂林适合用三天" in result
    assert "以官方实时信息为准" in result
    for forbidden in ("知识库", "我刚检索", "工具调用", "证据", "我不会给你"):
        assert forbidden not in result


def test_milvus_client_uses_calm_idle_keepalive_and_is_reused(monkeypatch):
    from app.clients import milvus_store

    calls = []

    class FakeMilvusClient:
        def __init__(self, uri, **kwargs):
            calls.append((uri, kwargs))

        def close(self):
            return None

    monkeypatch.setattr(milvus_store, "MilvusClient", FakeMilvusClient)
    monkeypatch.setattr(milvus_store, "_client", None)

    assert milvus_store.get_client() is milvus_store.get_client()
    assert len(calls) == 1
    options = calls[0][1]["grpc_options"]
    assert options["grpc.keepalive_permit_without_calls"] is False
    assert options["grpc.keepalive_time_ms"] >= 60_000


def test_milvus_collection_ensure_can_initialize_client_without_self_deadlock(monkeypatch):
    from app.clients import milvus_store

    class FakeMilvusClient:
        def __init__(self, *_args, **_kwargs):
            pass

        def has_collection(self, _name):
            return True

        def load_collection(self, _name):
            return None

        def close(self):
            return None

    monkeypatch.setattr(milvus_store, "MilvusClient", FakeMilvusClient)
    monkeypatch.setattr(milvus_store, "_client", None)
    milvus_store._ensure_chunks_collection(allow_create=False)
    assert milvus_store._client is not None


def test_chat_persists_user_and_emits_start_before_agent_work(monkeypatch):
    from app.web import main

    persisted = []
    agent_started = False

    monkeypatch.setattr(main, "check_csrf", lambda _request: None)
    monkeypatch.setattr(main.history_store, "create_session", lambda: "session-now")
    monkeypatch.setattr(main.history_store, "get_history", lambda *args, **kwargs: [])
    monkeypatch.setattr(
        main.history_store,
        "add_message",
        lambda session_id, role, content, *args, **kwargs: persisted.append((session_id, role, content)),
    )
    monkeypatch.setattr(main.settings, "AGENT_ENABLED", True)

    from query_process.nodes import node_planner

    def fake_route_and_plan(*_args, **_kwargs):
        nonlocal agent_started
        agent_started = True
        return {
            "mode": "discover", "answer_text": "大众版参考", "citations": [],
            "metrics": {}, "intent": {}, "missing_fields": [], "itinerary": None,
        }

    monkeypatch.setattr(node_planner, "route_and_plan", fake_route_and_plan)
    monkeypatch.setattr(main.agent_run_store, "create_run", lambda *args, **kwargs: "run-1")
    monkeypatch.setattr(main.agent_run_store, "update_run", lambda *args, **kwargs: None)
    monkeypatch.setattr(main.agent_run_store, "should_cancel", lambda *_args: False)

    async def exercise():
        from starlette.requests import Request
        request = Request({
            "type": "http", "method": "POST", "scheme": "http",
            "path": "/api/chat", "headers": [], "query_string": b"",
        })
        response = await main.chat(
            main.ChatRequest(query="我想去桂林"),
            request,
            user={"id": 7},
            tenant="default",
        )
        first_event = await anext(response.body_iterator)
        assert persisted == [("session-now", "user", "我想去桂林")]
        assert agent_started is False
        assert "event: start" in first_event
        assert '"session_id": "session-now"' in first_event
        await response.body_iterator.aclose()

    asyncio.run(exercise())
