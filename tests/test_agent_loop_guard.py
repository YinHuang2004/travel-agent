# -*- coding: utf-8 -*-
import time
from types import SimpleNamespace


class _FakeToolCall:
    """构造与 OpenAI SDK tool_call 兼容的最小测试对象。"""

    def __init__(self, call_id: str, name: str, arguments: str):
        self.id = call_id
        self.function = SimpleNamespace(name=name, arguments=arguments)

    def model_dump(self):
        return {
            "id": self.id,
            "type": "function",
            "function": {"name": self.function.name, "arguments": self.function.arguments},
        }


class _FakeClient:
    """按顺序返回预设的模型响应，避免单测访问真实模型。"""

    def __init__(self, rounds):
        self._rounds = iter(rounds)
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **_kwargs):
        message = next(self._rounds)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=None)


def test_loop_guard_limits_total_repeats_and_no_progress():
    """三个维度分别阻止无限增加调用、重复参数调用和相同结果空转。"""
    from query_process.nodes.node_planner import AgentLoopGuard

    budget_guard = AgentLoopGuard(max_tool_calls=1, max_same_tool_calls=2, max_no_progress=2)
    assert budget_guard.reserve("search_kb", '{"query":"成都"}')[0] == ""
    assert budget_guard.reserve("web_search", '{"query":"成都"}')[0] == "tool_call_budget_exceeded"

    repeat_guard = AgentLoopGuard(max_tool_calls=8, max_same_tool_calls=1, max_no_progress=2)
    assert repeat_guard.reserve("search_kb", '{"query": "成都"}')[0] == ""
    # JSON 空格不同但语义相同，必须生成同一个规范化指纹。
    assert repeat_guard.reserve("search_kb", '{"query":"成都"}')[0] == "repeated_tool_call"

    progress_guard = AgentLoopGuard(max_tool_calls=8, max_same_tool_calls=2, max_no_progress=1)
    assert progress_guard.observe_result("相同结果")[0] == ""
    assert progress_guard.observe_result("相同结果")[0] == "no_progress"


def test_loop_guard_checkpoint_keeps_budget(monkeypatch):
    """任务恢复后必须沿用原调用计数，不能通过恢复绕过安全预算。"""
    from app.conf.settings import settings
    from query_process.nodes.node_planner import AgentLoopGuard

    monkeypatch.setattr(settings, "AGENT_MAX_TOOL_CALLS", 2)
    monkeypatch.setattr(settings, "AGENT_MAX_SAME_TOOL_CALLS", 2)
    monkeypatch.setattr(settings, "AGENT_MAX_NO_PROGRESS", 2)
    guard = AgentLoopGuard.restore(None, [])
    assert guard.reserve("search_kb", '{"query":"成都"}')[0] == ""

    restored = AgentLoopGuard.restore(guard.snapshot(), [])
    assert restored.reserve("web_search", '{"query":"成都天气"}')[0] == ""
    assert restored.reserve("get_weather", '{"city":"成都"}')[0] == "tool_call_budget_exceeded"


def test_run_agent_falls_back_before_repeated_tool_executes(monkeypatch):
    """模型反复给出相同调用时，第二次执行前应终止并返回明确降级原因。"""
    from app.conf.settings import settings
    from query_process.nodes import node_planner

    first = SimpleNamespace(content="", tool_calls=[
        _FakeToolCall("call-1", "search_kb", '{"query":"成都景点"}')
    ])
    second = SimpleNamespace(content="", tool_calls=[
        _FakeToolCall("call-2", "search_kb", '{"query": "成都景点"}')
    ])
    calls = []
    monkeypatch.setattr(node_planner, "get_sync_client", lambda: _FakeClient([first, second]))
    monkeypatch.setattr(node_planner, "execute_tool",
                        lambda name, arguments, context: calls.append((name, arguments)) or "知识库结果")
    monkeypatch.setattr(node_planner, "record_llm_call", lambda *args, **kwargs: None)
    monkeypatch.setattr(settings, "AGENT_MAX_ROUNDS", 4)
    monkeypatch.setattr(settings, "AGENT_MAX_TOOL_CALLS", 8)
    monkeypatch.setattr(settings, "AGENT_MAX_SAME_TOOL_CALLS", 1)
    monkeypatch.setattr(settings, "AGENT_MAX_NO_PROGRESS", 2)
    monkeypatch.setattr(settings, "AGENT_TOOL_TIMEOUT_SECONDS", 1)
    monkeypatch.setattr(settings, "AGENT_REVIEW_ENABLED", False)

    result = node_planner.run_agent(
        "规划成都行程", [],
        {"intent": "plan", "city": "成都", "days": 3, "requirements": {}},
    )

    assert result["mode"] == "fallback"
    assert result["fallback_reason"] == "repeated_tool_call"
    assert len(calls) == 1
    assert result["metrics"]["tool_calls"] == 1


def test_tool_execution_timeout_returns_control():
    """同步工具阻塞时，包装器应在配置时间附近返回超时结果。"""
    from query_process.nodes import node_planner

    original = node_planner.execute_tool
    node_planner.execute_tool = lambda *_args, **_kwargs: (time.sleep(0.05) or "late")
    started = time.perf_counter()
    try:
        result, timed_out = node_planner._execute_tool_with_timeout("slow", "{}", object(), 0.01)
    finally:
        node_planner.execute_tool = original

    assert timed_out is True
    assert "工具执行超时" in result
    assert time.perf_counter() - started < 0.05
