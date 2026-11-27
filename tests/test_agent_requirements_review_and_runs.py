# -*- coding: utf-8 -*-
import importlib


def test_trip_requirements_complete_and_missing():
    """完整需求应无缺槽，简略需求必须准确列出执行规划所缺字段。"""
    from query_process.trip_requirements import extract_trip_requirements

    complete = extract_trip_requirements(
        "从上海出发，2026年12月5日去成都3天，2位成人1位儿童，总预算8000元，高铁，亲子酒店，不吃辣"
    )
    assert complete.missing_required() == []
    assert complete.origin == "上海"
    assert complete.destination == "成都"
    assert complete.days == 3
    assert complete.adults == 2 and complete.children == 1
    assert complete.budget == 8000
    assert "不吃辣" in complete.hard_constraints

    incomplete = extract_trip_requirements("帮我规划成都3天亲子行程")
    assert set(incomplete.missing_required()) == {
        "出发地", "出发日期", "出行人数（成人/儿童/老人）", "总预算和币种",
    }


def test_planner_enters_discovery_agent_before_requesting_missing_details(monkeypatch):
    """需求不完整时仍进入探索 Agent；它先给参考，但不能伪装成可执行行程。"""
    from query_process.nodes import node_planner

    called = []

    def fake_run_agent(_query, _history, intent, **_kwargs):
        called.append(intent)
        return {
            "mode": "discover",
            "answer_text": "先给你一个成都大众版参考，再补充出发地和预算。",
            "missing_fields": intent["requirements"]["missing_required"],
            "itinerary": None,
            "citations": [],
            "review": None,
            "tool_trace": [{"tool": "search_kb"}],
            "metrics": {"rounds": 2, "tool_calls": 1, "fallback": False,
                        "review_pass": None, "planning_ready": False},
        }

    monkeypatch.setattr(node_planner, "run_agent", fake_run_agent)
    result = node_planner.route_and_plan("帮我规划成都3天亲子行程", [], tenant_id="tenant-a")
    assert result["mode"] == "discover"
    assert "出发地" in result["missing_fields"]
    assert result["metrics"]["tool_calls"] == 1
    assert result["itinerary"] is None
    assert len(called) == 1


def test_review_fails_closed_when_reviewer_is_unavailable(monkeypatch):
    """LLM 复核不可用不能被误报为已通过。"""
    from query_process.nodes import node_review

    monkeypatch.setattr(node_review, "chat_json_detailed", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("offline")))
    itinerary = {
        "days": [{"day": 1, "time_slots": [
            {"time": "09:00", "place": "武侯祠"},
            {"time": "13:00", "place": "锦里"},
        ]}],
        "budget_summary": {"total": 500},
        "meta": {"city": "成都", "days": 1, "budget": 1000},
    }
    evidence = ["[search_kb] 成都武侯祠和锦里旅游资料"]
    result = node_review.review_itinerary(itinerary, evidence, {"destination": "成都", "days": 1, "budget": 1000})
    assert result["pass"] is False
    assert result["reviewer_available"] is False
    assert any("复核不可用" in issue for issue in result["issues"])


def test_agent_run_store_owner_isolation_and_cancel(tmp_path, monkeypatch):
    """运行查询必须同时校验租户和用户，且活动任务支持协作式取消。"""
    from app.conf.settings import settings
    monkeypatch.setattr(settings, "AGENT_RUN_DB_PATH", str(tmp_path / "agent_runs.db"))
    from app.utils import agent_run_store
    importlib.reload(agent_run_store)

    run_id = agent_run_store.create_run("s1", "tenant-a", "user-a", "query")
    assert agent_run_store.get_run(run_id, "tenant-a", "user-a") is not None
    assert agent_run_store.get_run(run_id, "tenant-b", "user-a") is None
    assert agent_run_store.get_run(run_id, "tenant-a", "user-b") is None
    assert agent_run_store.request_cancel(run_id, "tenant-a", "user-a") is True
    assert agent_run_store.should_cancel(run_id) is True


def test_history_read_is_scoped_to_user_and_tenant(tmp_path, monkeypatch):
    """相同会话 ID 的读取、列表和删除都必须满足用户与租户归属。"""
    from app.conf.settings import settings
    monkeypatch.setattr(settings, "HISTORY_DB_PATH", str(tmp_path / "history.db"))
    from app.utils import history_store
    importlib.reload(history_store)

    history_store.add_message("shared", "user", "tenant-a-message", user_id=1, tenant_id="tenant-a")
    history_store.add_message("shared", "user", "tenant-b-message", user_id=2, tenant_id="tenant-b")

    own = history_store.get_history("shared", limit=10, user_id=1, tenant_id="tenant-a")
    cross_tenant = history_store.get_history("shared", limit=10, user_id=1, tenant_id="tenant-b")
    assert [row["content"] for row in own] == ["tenant-a-message"]
    assert cross_tenant == []

    sessions_a = history_store.list_sessions(tenant_id="tenant-a", user_id=1)
    sessions_b = history_store.list_sessions(tenant_id="tenant-b", user_id=2)
    assert [row["session_id"] for row in sessions_a] == ["shared"]
    assert [row["session_id"] for row in sessions_b] == ["shared"]

    assert history_store.delete_session("shared", tenant_id="tenant-a", user_id=1) is True
    assert history_store.get_history("shared", limit=10, user_id=1, tenant_id="tenant-a") == []
    remaining_b = history_store.get_history("shared", limit=10, user_id=2, tenant_id="tenant-b")
    assert [row["content"] for row in remaining_b] == ["tenant-b-message"]
