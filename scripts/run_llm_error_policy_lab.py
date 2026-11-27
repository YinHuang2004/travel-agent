# -*- coding: utf-8 -*-
"""LLM 异常边界离线实验；仅注入预置异常，不调用任何外部模型服务。"""
from __future__ import annotations

from datetime import datetime
import json
import os
import sys
from types import SimpleNamespace
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app.core import llm_client  # noqa: E402
from app.utils.sse_utils import event_error  # noqa: E402

OUTPUT = os.path.join(ROOT, "data", "eval", "llm_error_policy_results_fixed.json")


class InjectedProviderError(Exception):
    """模拟 OpenAI 兼容 SDK 的状态码异常。"""

    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code


class FakeCompletions:
    def __init__(self, outcomes: list):
        self.outcomes = outcomes
        self.calls = 0

    def create(self, **_kwargs):
        outcome = self.outcomes[self.calls]
        self.calls += 1
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def _fake_client(outcomes: list):
    return SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions(outcomes)))


def _response():
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content='{"ok": true}'))],
        usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1, total_tokens=2),
    )


def _sse_payload(frame: str) -> dict:
    line = next(item for item in frame.splitlines() if item.startswith("data: "))
    return json.loads(line[6:])


def run() -> dict:
    original_client = llm_client.get_sync_client
    original_sleep = llm_client.time.sleep
    try:
        quota_detail = (
            "Error code: 403 - Free quota exhausted - insufficient_quota - "
            "request_id: <synthetic>"
        )
        quota_client = _fake_client([InjectedProviderError(403, quota_detail)])
        quota_sleeps: list[int] = []
        llm_client.get_sync_client = lambda: quota_client
        llm_client.time.sleep = quota_sleeps.append
        try:
            llm_client.chat_json_detailed([{"role": "user", "content": "fault injection"}])
            raise AssertionError("quota injection should fail")
        except llm_client.LLMServiceError as exc:
            quota_payload = _sse_payload(event_error(
                exc.user_message,
                code=exc.code,
                retryable=exc.retryable,
                error_id="synthetic-error-id",
            ))

        transient_client = _fake_client([
            InjectedProviderError(500, "temporary upstream failure"),
            _response(),
        ])
        transient_sleeps: list[int] = []
        llm_client.get_sync_client = lambda: transient_client
        llm_client.time.sleep = transient_sleeps.append
        content, _usage = llm_client.chat_json_detailed(
            [{"role": "user", "content": "fault injection"}]
        )
    finally:
        llm_client.get_sync_client = original_client
        llm_client.time.sleep = original_sleep

    serialized = json.dumps(quota_payload, ensure_ascii=False)
    forbidden = ["Free quota exhausted", "insufficient_quota", "request_id", "Error code: 403"]
    quota_checks = {
        "single_provider_call": quota_client.chat.completions.calls == 1,
        "no_retry_sleep": quota_sleeps == [],
        "stable_code": quota_payload.get("code") == "MODEL_QUOTA_EXHAUSTED",
        "not_retryable": quota_payload.get("retryable") is False,
        "provider_detail_hidden": all(value not in serialized for value in forbidden),
    }
    transient_checks = {
        "two_provider_calls": transient_client.chat.completions.calls == 2,
        "one_second_backoff": transient_sleeps == [1],
        "second_attempt_succeeded": content == '{"ok": true}',
    }
    return {
        "experiment": "LLM 供应商异常公开边界与重试策略",
        "recorded_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds"),
        "runtime": "Windows PowerShell / uv / local deterministic fault injection",
        "model": llm_client.settings.LLM_MODEL,
        "external_service_called": False,
        "experiment_type": "deterministic_fault_injection",
        "quota_403": {
            "public_payload": quota_payload,
            "provider_calls": quota_client.chat.completions.calls,
            "retry_delays": quota_sleeps,
            "checks": quota_checks,
            "passed": all(quota_checks.values()),
        },
        "transient_500": {
            "provider_calls": transient_client.chat.completions.calls,
            "retry_delays": transient_sleeps,
            "checks": transient_checks,
            "passed": all(transient_checks.values()),
        },
        "passed": all(quota_checks.values()) and all(transient_checks.values()),
        "note": "所有异常均为预置故障注入；没有发起真实模型请求。",
    }


if __name__ == "__main__":
    result = run()
    with open(OUTPUT, "w", encoding="utf-8") as file:
        json.dump(result, file, ensure_ascii=False, indent=2)
        file.write("\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    raise SystemExit(0 if result["passed"] else 1)
