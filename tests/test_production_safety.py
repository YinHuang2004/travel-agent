# -*- coding: utf-8 -*-
"""生产化安全能力：失败归因、证据守卫、上下文预算、工具脏数据与权责边界。"""


def test_rag_failure_diagnosis_distinguishes_retrieval_rerank_and_generation():
    from app.core.failure_diagnosis import diagnose_rag_case

    item = {"expected_behavior": "answer", "expected_docs": ["成都攻略"]}
    retrieval = diagnose_rag_case({
        "behavior": "answer", "candidate_docs": [], "context_docs": [],
        "behavior_correct": False,
    }, item)
    assert retrieval["failure_type"] == "retrieval_miss"

    rerank = diagnose_rag_case({
        "behavior": "answer", "candidate_docs": ["成都攻略"], "context_docs": [],
        "behavior_correct": False,
    }, item)
    assert rerank["failure_type"] == "fusion_or_rerank_drop"

    generation = diagnose_rag_case({
        "behavior": "answer", "candidate_docs": ["成都攻略"], "context_docs": ["成都攻略"],
        "faithfulness": 0.2, "behavior_correct": False,
    }, item)
    assert generation["failure_type"] == "generation_unsupported"


def test_answer_guard_hides_unsupported_numbers_and_rebuilds_sources():
    from query_process.nodes.node_answer import finalize_grounded_answer

    context = [{"content": "景区门票为108元，建议游览2小时。", "metadata": {"file_title": "成都攻略"}}]
    answer = "景区门票为999元。建议安排2小时。\n来源：模型编造来源"
    safe, report = finalize_grounded_answer(
        "成都景区怎么玩", answer, context, [{"file_title": "成都攻略"}]
    )

    assert "999元" not in safe
    assert "2小时" in safe
    assert "来源：成都攻略" in safe
    assert "模型编造来源" not in safe
    assert report["status"] == "guarded"
    assert report["unsupported_numeric_claims"] == ["999元"]


def test_answer_guard_refuses_when_context_is_empty():
    from query_process.nodes.node_answer import finalize_grounded_answer

    safe, report = finalize_grounded_answer("问题", "模型自由回答", [], [])
    assert "暂无足够" in safe
    assert "模型自由回答" not in safe
    assert report["status"] == "blocked_no_context"


def test_answer_guard_accepts_arithmetically_derivable_numbers():
    from query_process.nodes.node_answer import finalize_grounded_answer

    # 2300 逐字有证据；1150 = 2300 / 2（人数 2 来自 query）；9999 无任何依据。
    context = [{
        "content": "总价2300元，交通1000元，门票500元，住宿800元。",
        "metadata": {"file_title": "成都预算"},
    }]
    answer = "本次总费用2300元。人均1150元。另收9999元。"
    safe, report = finalize_grounded_answer(
        "2人去成都", answer, context, [{"file_title": "成都预算"}]
    )

    assert "2300元" in safe
    assert "1150元" in safe
    assert "9999元" not in safe
    assert "9999元" in report["unsupported_numeric_claims"]
    assert report["status"] == "guarded"


def test_context_and_history_have_hard_budgets(monkeypatch):
    from app.conf.settings import settings
    from query_process.nodes.node_answer import compact_history, select_context

    context = [
        {"content": "甲" * 400, "metadata": {"file_title": "A"}},
        {"content": "乙" * 400, "metadata": {"file_title": "B"}},
    ]
    selected = select_context(context, max_chars=500)
    assert sum(len(row["content"]) for row in selected) <= 500

    monkeypatch.setattr(settings, "ANSWER_HISTORY_MAX_MESSAGES", 2)
    monkeypatch.setattr(settings, "ANSWER_HISTORY_MAX_CHARS", 10)
    history = [
        {"role": "user", "content": "旧消息" * 10},
        {"role": "assistant", "content": "较新消息" * 10},
        {"role": "user", "content": "最新问题" * 10},
    ]
    compacted = compact_history(history)
    assert len(compacted) <= 2
    assert sum(len(row["content"]) for row in compacted) <= 10
    assert "最新问题" in compacted[-1]["content"]


def test_tool_output_validation_rejects_dirty_plan_data(monkeypatch):
    from query_process.tools import _validate_tool_output, tool_result_status

    wrong_type = _validate_tool_output("search_kb", {"not": "text"})
    invalid_plan = _validate_tool_output("plan_itinerary", '{"days": []}')
    assert tool_result_status(wrong_type) == "error"
    assert "缺少非空 days" in invalid_plan
    assert tool_result_status(invalid_plan) == "error"


def test_high_risk_transaction_request_never_enters_agent(monkeypatch):
    from app.conf.settings import settings
    from query_process.nodes.node_planner import route_and_plan

    monkeypatch.setattr(settings, "AGENT_ENABLED", True)
    result = route_and_plan("请直接帮我预订酒店并付款", [])
    assert result["mode"] == "approval_required"
    assert result["metrics"]["tool_calls"] == 0
    assert result["risk"]["requires_human_approval"] is True
    assert set(result["risk"]["risk_types"]) == {"booking", "payment"}


def test_booking_information_question_is_not_misclassified_as_transaction():
    from query_process.nodes.node_planner import assess_action_risk

    risk = assess_action_risk("请问如何预订酒店，有哪些注意事项？")
    assert risk["requires_human_approval"] is False
    assert risk["risk_types"] == []


def test_quality_events_are_written_to_request_trace():
    from app.core.observability import record_event, trace_scope

    with trace_scope("test") as trace:
        record_event("retrieval_quality", {"status": "all_routes_empty"}, severity="warning")
        summary = trace.summary()
    assert summary["events"][0]["name"] == "retrieval_quality"
    assert summary["events"][0]["severity"] == "warning"


def test_tool_timeout_thread_inherits_request_trace(monkeypatch):
    from app.core.observability import record_event, trace_scope
    from query_process.nodes import node_planner

    def fake_tool(*_args):
        record_event("inside_tool")
        return "ok"

    monkeypatch.setattr(node_planner, "execute_tool", fake_tool)
    with trace_scope("test") as trace:
        result, timed_out = node_planner._execute_tool_with_timeout("fake", "{}", object(), 1)
        summary = trace.summary()
    assert result == "ok" and timed_out is False
    assert any(event["name"] == "inside_tool" for event in summary["events"])
