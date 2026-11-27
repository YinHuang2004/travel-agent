# -*- coding: utf-8 -*-
"""模糊旅行需求探索实验；用固定模型响应和工具结果验证 Agent Loop，不访问外部服务。"""
from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
import sys
from types import SimpleNamespace
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app.conf.settings import settings  # noqa: E402
from query_process.nodes import node_planner  # noqa: E402

DETERMINISTIC_OUTPUT = os.path.join(
    ROOT, "data", "eval", "progressive_trip_discovery_results_fixed.json"
)
LIVE_OUTPUT = os.path.join(
    ROOT, "data", "eval", "progressive_trip_discovery_results_live.json"
)
WEB_LIVE_OUTPUT = os.path.join(
    ROOT, "data", "eval", "progressive_trip_discovery_results_web_live.json"
)


class ToolCall:
    def __init__(self):
        self.id = "synthetic-call-1"
        self.function = SimpleNamespace(
            name="search_kb", arguments='{"query":"南宁初次旅游景点美食"}'
        )

    def model_dump(self):
        return {
            "id": self.id,
            "type": "function",
            "function": {"name": self.function.name, "arguments": self.function.arguments},
        }


class FakeClient:
    def __init__(self):
        self.requests = []
        self.responses = iter([
            SimpleNamespace(content="", tool_calls=[ToolCall()]),
            SimpleNamespace(
                content=(
                    "先给你一个南宁大众版参考：可以从城市风貌、本地美食和周边自然体验中选择。"
                    "以下只是 2～3 天参考方向，不是最终可执行行程。"
                    "你从哪里出发、什么时候去和玩几天？几个人、预算大概多少？"
                ),
                tool_calls=[],
            ),
        ])
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        self.requests.append(kwargs)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=next(self.responses))], usage=None
        )


def intent_fixture() -> dict:
    missing = ["出发地", "出发日期", "行程天数", "出行人数（成人/儿童/老人）", "总预算和币种"]
    return {
        "intent": "plan",
        "city": "南宁",
        "days": 0,
        "requirements": {
            "destination": "南宁",
            "origin": "",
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


def run_deterministic() -> dict:
    client = FakeClient()
    executed_tools = []
    originals = {
        "client": node_planner.get_sync_client,
        "executor": node_planner._execute_tool_with_timeout,
        "record_call": node_planner.record_llm_call,
        "record_event": node_planner.record_event,
    }
    try:
        node_planner.get_sync_client = lambda: client
        node_planner._execute_tool_with_timeout = (
            lambda name, arguments, _context, _timeout: (
                executed_tools.append({"name": name, "arguments": arguments})
                or "南宁知识库：代表性城市风貌、本地美食和周边自然资料",
                False,
            )
        )
        node_planner.record_llm_call = lambda *args, **kwargs: None
        node_planner.record_event = lambda *args, **kwargs: None
        result = node_planner.run_agent("我想去南宁", [], intent_fixture())
    finally:
        node_planner.get_sync_client = originals["client"]
        node_planner._execute_tool_with_timeout = originals["executor"]
        node_planner.record_llm_call = originals["record_call"]
        node_planner.record_event = originals["record_event"]

    first_tool_names = [tool["function"]["name"] for tool in client.requests[0]["tools"]]
    checks = {
        "mode_is_discover": result.get("mode") == "discover",
        "agent_used_multiple_rounds": result.get("metrics", {}).get("rounds", 0) >= 2,
        "search_tool_called": executed_tools and executed_tools[0]["name"] == "search_kb",
        "plan_tool_not_available": "plan_itinerary" not in first_tool_names,
        "no_executable_itinerary": result.get("itinerary") is None,
        "helpful_reference_first": "南宁" in result.get("answer_text", "") and "参考" in result.get("answer_text", ""),
        "asks_for_next_details": "从哪里出发" in result.get("answer_text", "") and "预算" in result.get("answer_text", ""),
    }
    return {
        "experiment": "模糊旅行需求的渐进式 Agent 探索",
        "recorded_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds"),
        "runtime": "Windows PowerShell / uv / deterministic fault fixture",
        "model": settings.AGENT_MODEL or settings.LLM_MODEL,
        "external_service_called": False,
        "experiment_type": "deterministic_agent_loop_simulation",
        "input": {"query": "我想去南宁", "known": ["destination"], "missing_count": 5},
        "output": {
            "mode": result.get("mode"),
            "agent_rounds": result.get("metrics", {}).get("rounds"),
            "tool_calls": result.get("metrics", {}).get("tool_calls"),
            "tool_names": [row["name"] for row in executed_tools],
            "itinerary_generated": result.get("itinerary") is not None,
            "answer_text": result.get("answer_text"),
        },
        "checks": checks,
        "passed": all(checks.values()),
        "note": "模型响应与检索结果均为预置样本；没有调用真实模型、Milvus 或联网服务。",
    }


def run_live() -> dict:
    """真实调用当前模型与本地知识库，验证生产入口；结果单独标记。"""
    result = node_planner.route_and_plan("我想去南宁", [], tenant_id="default")
    metrics = (result or {}).get("metrics", {})
    trace = (result or {}).get("tool_trace", [])
    answer = (result or {}).get("answer_text", "")
    checks = {
        "mode_is_discover": (result or {}).get("mode") == "discover",
        "agent_used_multiple_rounds": metrics.get("rounds", 0) >= 2,
        "search_tool_called": any(row.get("tool") == "search_kb" for row in trace),
        "no_executable_itinerary": (result or {}).get("itinerary") is None,
        "helpful_reference_first": "南宁" in answer and "参考" in answer,
        "asks_for_next_details": any(word in answer for word in ("出发", "几天", "预算")),
    }
    return {
        "experiment": "模糊旅行需求的渐进式 Agent 探索（真实联调）",
        "recorded_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds"),
        "runtime": "Windows PowerShell / uv / current local configuration",
        "model": settings.AGENT_MODEL or settings.LLM_MODEL,
        "external_service_called": True,
        "experiment_type": "live_model_and_local_kb",
        "input": {"query": "我想去南宁", "tenant_id": "default"},
        "output": {
            "mode": (result or {}).get("mode"),
            "agent_rounds": metrics.get("rounds"),
            "tool_calls": metrics.get("tool_calls"),
            "tool_names": [row.get("tool") for row in trace],
            "itinerary_generated": (result or {}).get("itinerary") is not None,
            "answer_text": answer,
        },
        "checks": checks,
        "passed": all(checks.values()),
        "note": "该模式会真实调用当前配置的模型，并通过 search_kb 使用本地知识库。",
    }


def run_web_live() -> dict:
    """通过正在运行的 FastAPI 进程验证，避免另一个进程争抢 Milvus Lite 文件锁。"""
    import sqlite3

    import httpx

    headers = {}
    if settings.AUTH_ENABLED:
        from app.utils import auth_store
        from app.web.deps import create_access_token

        with sqlite3.connect(settings.AUTH_DB_PATH) as conn:
            row = conn.execute("SELECT id FROM users ORDER BY id LIMIT 1").fetchone()
        if not row:
            raise RuntimeError("认证已开启，但 auth.db 中没有可用于本地联调的用户")
        user = auth_store.get_user_by_id(int(row[0]))
        headers["Authorization"] = f"Bearer {create_access_token(user)}"

    base_url = os.getenv("TRAVEL_AGENT_BASE_URL", "http://127.0.0.1:8200").rstrip("/")
    events = []
    event_name = "message"
    data_lines = []
    # 本地验证不能继承系统 HTTP_PROXY，否则 localhost 可能被错误送到代理服务器。
    with httpx.Client(timeout=240.0, trust_env=False) as client:
        with client.stream(
            "POST",
            f"{base_url}/api/chat",
            headers=headers,
            json={"query": "我想去南宁", "session_id": ""},
        ) as response:
            response.raise_for_status()
            for line in response.iter_lines():
                if not line:
                    if data_lines:
                        events.append({"event": event_name, "data": json.loads("\n".join(data_lines))})
                    event_name, data_lines = "message", []
                    continue
                if line.startswith("event:"):
                    event_name = line[6:].strip()
                elif line.startswith("data:"):
                    data_lines.append(line[5:].strip())

    answer = "".join(
        item["data"].get("token", "") for item in events if item["event"] == "token"
    )
    metrics_events = [item["data"].get("metrics", {}) for item in events if item["event"] == "metrics"]
    metrics = metrics_events[-1] if metrics_events else {}
    status_names = [
        item["data"].get("event") for item in events if item["event"] == "status"
    ]
    error_events = [item["data"] for item in events if item["event"] == "error"]
    itinerary_events = [item for item in events if item["event"] == "itinerary"]
    checks = {
        "http_sse_completed": any(item["event"] == "done" for item in events),
        "mode_is_discover": metrics.get("mode") == "discover",
        "agent_started": "agent_started" in status_names,
        "search_tool_called": "tool_started" in status_names,
        "no_executable_itinerary": not itinerary_events,
        "no_error_event": not error_events,
        "helpful_reference_first": "南宁" in answer and "参考" in answer,
        "asks_for_next_details": any(word in answer for word in ("出发", "几天", "预算")),
    }
    return {
        "experiment": "模糊旅行需求的渐进式 Agent 探索（运行中 Web 服务联调）",
        "recorded_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds"),
        "runtime": f"Windows PowerShell / FastAPI SSE / {base_url}",
        "model": settings.AGENT_MODEL or settings.LLM_MODEL,
        "external_service_called": True,
        "experiment_type": "live_web_model_and_in_process_kb",
        "input": {"query": "我想去南宁", "transport": "HTTP SSE"},
        "output": {
            "mode": metrics.get("mode"),
            "agent_rounds": metrics.get("rounds"),
            "tool_calls": metrics.get("tool_calls"),
            "status_events": [name for name in status_names if name],
            "itinerary_generated": bool(itinerary_events),
            "error_events": error_events,
            "answer_text": answer,
        },
        "checks": checks,
        "passed": all(checks.values()),
        "note": "使用短期内存 access token 调用本地 Web 服务；token 不写入结果或日志。",
    }


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--mode", choices=("deterministic", "live", "web-live"), default="deterministic"
    )
    args = parser.parse_args()
    if args.mode == "live":
        report, output = run_live(), LIVE_OUTPUT
    elif args.mode == "web-live":
        report, output = run_web_live(), WEB_LIVE_OUTPUT
    else:
        report, output = run_deterministic(), DETERMINISTIC_OUTPUT
    with open(output, "w", encoding="utf-8") as file:
        json.dump(report, file, ensure_ascii=False, indent=2)
        file.write("\n")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    raise SystemExit(0 if report["passed"] else 1)
