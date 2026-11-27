"""LLM 供应商异常分类、重试和公开响应回归测试。"""
import json
from types import SimpleNamespace

import pytest

from app.core import llm_client
from app.utils import sse_utils


class ProviderError(Exception):
    """故障注入用的 OpenAI 兼容异常，不会调用真实外部服务。"""

    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code


class FakeCompletions:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = 0

    def create(self, **_kwargs):
        outcome = self.outcomes[self.calls]
        self.calls += 1
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def _client(outcomes):
    return SimpleNamespace(
        chat=SimpleNamespace(completions=FakeCompletions(outcomes))
    )


def _response(content: str = "{}"):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
        usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1, total_tokens=2),
    )


def _sse_data(frame: str) -> dict:
    data_line = next(line for line in frame.splitlines() if line.startswith("data: "))
    return json.loads(data_line.removeprefix("data: "))


def test_quota_403_fails_fast_and_public_sse_hides_provider_detail(monkeypatch):
    raw = "Error code: 403 - Free quota exhausted - insufficient_quota - request_id: provider-123"
    fake = _client([ProviderError(403, raw)])
    sleeps = []
    monkeypatch.setattr(llm_client, "get_sync_client", lambda: fake)
    monkeypatch.setattr(llm_client.time, "sleep", sleeps.append)

    with pytest.raises(llm_client.LLMServiceError) as caught:
        llm_client.chat_json_detailed([{"role": "user", "content": "test"}])

    error = caught.value
    assert fake.chat.completions.calls == 1
    assert sleeps == []
    assert error.code == "MODEL_QUOTA_EXHAUSTED"
    assert error.retryable is False

    payload = _sse_data(sse_utils.event_error(
        error.user_message,
        code=error.code,
        retryable=error.retryable,
        error_id="safe-error-id",
    ))
    serialized = json.dumps(payload, ensure_ascii=False)
    assert payload == {
        "message": "AI 服务额度不足，请联系管理员处理。",
        "code": "MODEL_QUOTA_EXHAUSTED",
        "retryable": False,
        "error_id": "safe-error-id",
    }
    for forbidden in ("Free quota exhausted", "insufficient_quota", "request_id", "provider-123"):
        assert forbidden not in serialized


def test_transient_500_retries_once_then_succeeds(monkeypatch):
    fake = _client([
        ProviderError(500, "temporary upstream failure"),
        _response('{"ok": true}'),
    ])
    sleeps = []
    monkeypatch.setattr(llm_client, "get_sync_client", lambda: fake)
    monkeypatch.setattr(llm_client.time, "sleep", sleeps.append)

    content, usage = llm_client.chat_json_detailed(
        [{"role": "user", "content": "test"}],
        purpose="llm_error_policy_test",
    )

    assert content == '{"ok": true}'
    assert usage["total_tokens"] == 2
    assert fake.chat.completions.calls == 2
    assert sleeps == [1]


@pytest.mark.parametrize("status", [401, 403, 400, 404, 422])
def test_permanent_http_errors_are_not_retryable(status):
    error = llm_client.classify_llm_error(ProviderError(status, "provider rejected request"))
    assert error.retryable is False


def test_rate_limit_without_quota_exhaustion_is_retryable():
    error = llm_client.classify_llm_error(ProviderError(429, "too many requests"))
    assert error.code == "MODEL_RATE_LIMITED"
    assert error.retryable is True

