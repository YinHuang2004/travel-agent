# -*- coding: utf-8 -*-
"""会话即时可见、公开回答边界和 Milvus 保活的确定性回归实验。"""
from __future__ import annotations

import argparse
import json
import platform
import sys
from datetime import datetime
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


LEAK_SAMPLE = """先说明一个关键情况：我刚检索了手里的旅行知识库，返回的内容是云南和三亚的玩法资料，没有桂林的可靠条目。所以我不会给你带价格、班次或精确日程的“定稿”，先给一个明确标注为常识性参考的框架。

## 大众版参考（属通用印象，并非来自知识库证据，细节需后续核实）

桂林适合用三天体验山水、市区夜景和阳朔周边。"""


def _source_order_checks() -> dict:
    backend = (ROOT / "app/web/main.py").read_text(encoding="utf-8")
    frontend = (ROOT / "app/web/frontend/src/pages/ChatPage.vue").read_text(encoding="utf-8")
    route_at = backend.index('with trace_span("agent_route")')
    persist_at = backend.index('history_store.add_message(session_id, "user", query')
    start_at = backend.index("yield sse_utils.event_start(session_id, query, query)")
    start_handler_at = frontend.index("start: data =>")
    handler_tail = frontend[start_handler_at:start_handler_at + 220]
    return {
        "user_persisted_before_agent": persist_at < route_at,
        "start_emitted_before_agent": start_at < route_at,
        "sidebar_refreshed_on_start": "loadSessions()" in handler_tail,
    }


def _public_answer_checks() -> dict:
    try:
        from query_process.nodes.node_answer import sanitize_public_answer
    except ImportError:
        return {
            "sanitizer_available": False,
            "forbidden_terms_absent": False,
            "useful_content_preserved": False,
            "output": LEAK_SAMPLE,
        }
    output = sanitize_public_answer(LEAK_SAMPLE)
    forbidden = ("知识库", "我刚检索", "工具调用", "知识库证据", "我不会给你")
    return {
        "sanitizer_available": True,
        "forbidden_terms_absent": not any(term in output for term in forbidden),
        "useful_content_preserved": "桂林适合用三天" in output,
        "output": output,
    }


def _milvus_checks() -> dict:
    from app.clients import milvus_store

    calls = []

    class FakeMilvusClient:
        def __init__(self, uri, **kwargs):
            calls.append({"uri": str(uri), "kwargs": kwargs})

        def close(self):
            return None

    original_factory = milvus_store.MilvusClient
    original_client = milvus_store._client
    try:
        milvus_store.MilvusClient = FakeMilvusClient
        milvus_store._client = None
        first = milvus_store.get_client()
        second = milvus_store.get_client()
        kwargs = calls[0]["kwargs"] if calls else {}
        grpc_options = kwargs.get("grpc_options", {})
        return {
            "single_client_reused": first is second and len(calls) == 1,
            "idle_ping_disabled": grpc_options.get("grpc.keepalive_permit_without_calls") is False,
            "keepalive_at_least_60s": int(grpc_options.get("grpc.keepalive_time_ms", 0)) >= 60_000,
            "constructor_kwargs": kwargs,
        }
    finally:
        milvus_store.MilvusClient = original_factory
        milvus_store._client = original_client


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True)
    parser.add_argument("--phase", choices=("baseline", "fixed"), required=True)
    args = parser.parse_args()

    import pymilvus

    checks = {
        "session_visibility": _source_order_checks(),
        "public_answer_boundary": _public_answer_checks(),
        "milvus_grpc": _milvus_checks(),
    }
    passed = all(
        value is True
        for group in checks.values()
        for key, value in group.items()
        if key not in {"output", "constructor_kwargs"}
    )
    result = {
        "experiment": "chat_ux_grpc_regression",
        "phase": args.phase,
        "recorded_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "run_mode": "deterministic local source-and-unit checks",
        "external_service_called": False,
        "model": None,
        "environment": {
            "python": platform.python_version(),
            "platform": platform.platform(),
            "pymilvus": pymilvus.__version__,
        },
        "checks": checks,
        "passed": passed,
    }
    output = ROOT / args.output
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
