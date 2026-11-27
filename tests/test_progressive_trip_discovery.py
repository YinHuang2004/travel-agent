"""模糊旅行需求先探索、后渐进澄清的回归测试。"""
from types import SimpleNamespace


class FakeToolCall:
    def __init__(self, call_id: str, name: str, arguments: str):
        self.id = call_id
        self.function = SimpleNamespace(name=name, arguments=arguments)

    def model_dump(self):
        return {
            "id": self.id,
            "type": "function",
            "function": {"name": self.function.name, "arguments": self.function.arguments},
        }


class RecordingClient:
    """两轮固定响应：先检索，再基于证据给大众版参考。"""

    def __init__(self):
        self.requests = []
        self.messages = iter([
            SimpleNamespace(content="", tool_calls=[
                FakeToolCall("call-1", "search_kb", '{"query":"南宁初次旅游景点美食"}')
            ]),
            SimpleNamespace(
                content=(
                    "先给你一个南宁大众版参考：可以从城市风貌、本地美食和周边自然体验中选择。"
                    "下面只是 2～3 天的参考方向，不是最终可执行行程。"
                    "你从哪里出发、何时去和玩几天？几个人、预算大概多少？"
                ),
                tool_calls=[],
            ),
        ])
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        self.requests.append(kwargs)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=next(self.messages))],
            usage=None,
        )


def _intent():
    missing = ["出发地", "出发日期", "行程天数", "出行人数（成人/儿童/老人）", "总预算和币种"]
    return {
        "intent": "plan",
        "city": "南宁",
        "days": 0,
        "requirements": {
            "origin": "",
            "destination": "南宁",
            "start_date": "",
            "days": 0,
            "adults": 0,
            "children": 0,
            "seniors": 0,
            "budget": None,
            "currency": "CNY",
            "travelers": "",
            "missing_required": missing,
        },
    }


def test_vague_destination_runs_search_agent_then_returns_reference(monkeypatch):
    from app.conf.settings import settings
    from query_process.nodes import node_planner

    client = RecordingClient()
    tool_calls = []
    monkeypatch.setattr(node_planner, "get_sync_client", lambda: client)
    monkeypatch.setattr(
        node_planner,
        "_execute_tool_with_timeout",
        lambda name, arguments, _context, _timeout: (
            tool_calls.append((name, arguments)) or "南宁知识库：代表性城市风貌、本地美食和周边自然资料",
            False,
        ),
    )
    monkeypatch.setattr(node_planner, "record_llm_call", lambda *args, **kwargs: None)
    monkeypatch.setattr(node_planner, "record_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(settings, "AGENT_MAX_ROUNDS", 4)
    monkeypatch.setattr(settings, "AGENT_MAX_TOOL_CALLS", 8)
    monkeypatch.setattr(settings, "AGENT_MAX_SAME_TOOL_CALLS", 2)
    monkeypatch.setattr(settings, "AGENT_MAX_NO_PROGRESS", 2)
    monkeypatch.setattr(settings, "AGENT_TOOL_TIMEOUT_SECONDS", 1)

    result = node_planner.run_agent("我想去南宁", [], _intent())

    assert result["mode"] == "discover"
    assert result["itinerary"] is None
    assert result["metrics"]["rounds"] == 2
    assert result["metrics"]["tool_calls"] == 1
    assert result["metrics"]["planning_ready"] is False
    assert tool_calls == [("search_kb", '{"query":"南宁初次旅游景点美食"}')]
    assert "南宁" in result["answer_text"]
    assert "参考" in result["answer_text"]

    first_request = client.requests[0]
    tool_names = [tool["function"]["name"] for tool in first_request["tools"]]
    assert tool_names == ["search_kb"]
    assert first_request["tool_choice"]["function"]["name"] == "search_kb"


def test_destination_desire_uses_deterministic_discovery_intent(monkeypatch):
    from app.core import llm_client
    from query_process.nodes import node_planner

    def must_not_call_model(*_args, **_kwargs):
        raise AssertionError("明确的‘想去 + 已知目的地’不应调用 LLM 意图分类")

    monkeypatch.setattr(llm_client, "chat_json_detailed", must_not_call_model)
    result = node_planner.classify_intent("我想去南宁", [])

    assert result["intent"] == "plan"
    assert result["by"] == "regex_discovery"
    assert result["requirements"]["destination"] == "南宁"
    assert result["requirements"]["missing_required"]


def test_discovery_fallback_is_helpful_without_claiming_executable_plan():
    from query_process.trip_requirements import clarification_for

    text = clarification_for(["出发地", "行程天数", "总预算和币种"], "南宁")
    assert "南宁" in text
    assert "大众版参考" in text
    assert "不是最终可执行行程" in text
    assert "从哪里出发" in text
    assert "槽位" not in text


def test_discovery_tool_no_progress_returns_helpful_reference(monkeypatch):
    from app.conf.settings import settings
    from query_process.nodes import node_planner

    responses = iter([
        SimpleNamespace(content="", tool_calls=[
            FakeToolCall("call-1", "search_kb", '{"query":"南宁景点"}')
        ]),
        SimpleNamespace(content="", tool_calls=[
            FakeToolCall("call-2", "search_kb", '{"query":"南宁美食"}')
        ]),
    ])
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
        create=lambda **_kwargs: SimpleNamespace(
            choices=[SimpleNamespace(message=next(responses))], usage=None
        )
    )))
    monkeypatch.setattr(node_planner, "get_sync_client", lambda: client)
    monkeypatch.setattr(
        node_planner,
        "_execute_tool_with_timeout",
        lambda *_args, **_kwargs: ("相同的工具错误", False),
    )
    monkeypatch.setattr(node_planner, "record_llm_call", lambda *args, **kwargs: None)
    monkeypatch.setattr(node_planner, "record_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(settings, "AGENT_MAX_ROUNDS", 4)
    monkeypatch.setattr(settings, "AGENT_MAX_TOOL_CALLS", 8)
    monkeypatch.setattr(settings, "AGENT_MAX_SAME_TOOL_CALLS", 2)
    monkeypatch.setattr(settings, "AGENT_MAX_NO_PROGRESS", 1)
    monkeypatch.setattr(settings, "AGENT_TOOL_TIMEOUT_SECONDS", 1)

    result = node_planner.run_agent("我想去南宁", [], _intent())

    assert result["mode"] == "discover"
    assert result["metrics"]["fallback"] is True
    assert result["fallback_reason"] == "no_progress"
    assert "大众版参考" in result["answer_text"]
    assert result["itinerary"] is None
