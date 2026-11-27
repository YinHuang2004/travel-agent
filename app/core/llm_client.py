# -*- coding: utf-8 -*-
"""LLM 客户端：统一调用、重试、可观察性和供应商异常分类。"""
import time
from typing import AsyncIterator, Dict, List, Optional

from openai import AsyncOpenAI, OpenAI

from app.conf.settings import settings
from app.core.logger import logger
from app.core.observability import record_llm_call

_sync_client: Optional[OpenAI] = None
_async_client: Optional[AsyncOpenAI] = None


class LLMServiceError(RuntimeError):
    """可安全跨越业务边界的模型服务异常。

    ``user_message`` 可以返回给前端；``internal_detail`` 只允许写入服务端诊断日志。
    这样既保留排障能力，也不会暴露供应商响应、request_id 或内部实现。
    """

    def __init__(
        self,
        code: str,
        user_message: str,
        *,
        retryable: bool,
        internal_detail: str,
        status_code: Optional[int] = None,
    ) -> None:
        super().__init__(user_message)
        self.code = code
        self.user_message = user_message
        self.retryable = retryable
        self.internal_detail = internal_detail
        self.status_code = status_code


def _status_code(exc: Exception) -> Optional[int]:
    """尽量从 OpenAI 兼容异常中提取 HTTP 状态码。"""
    value = getattr(exc, "status_code", None)
    if value is None:
        response = getattr(exc, "response", None)
        value = getattr(response, "status_code", None)
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def classify_llm_error(exc: Exception) -> LLMServiceError:
    """把供应商异常映射为稳定错误码、公开文案和重试决策。"""
    if isinstance(exc, LLMServiceError):
        return exc

    detail = str(exc)
    normalized = detail.lower()
    status = _status_code(exc)

    # 配额耗尽有时以 403、有时以 429 返回，必须优先于通用状态码判断。
    if "insufficient_quota" in normalized or "free quota exhausted" in normalized:
        return LLMServiceError(
            "MODEL_QUOTA_EXHAUSTED",
            "AI 服务额度不足，请联系管理员处理。",
            retryable=False,
            internal_detail=detail,
            status_code=status,
        )
    if status == 401:
        return LLMServiceError(
            "MODEL_AUTH_FAILED",
            "AI 服务配置异常，请联系管理员处理。",
            retryable=False,
            internal_detail=detail,
            status_code=status,
        )
    if status == 403:
        return LLMServiceError(
            "MODEL_ACCESS_DENIED",
            "AI 服务暂不可用，请联系管理员处理。",
            retryable=False,
            internal_detail=detail,
            status_code=status,
        )
    if status in {400, 404, 405, 422}:
        return LLMServiceError(
            "MODEL_REQUEST_REJECTED",
            "AI 服务请求未被接受，请联系管理员处理。",
            retryable=False,
            internal_detail=detail,
            status_code=status,
        )
    if status == 429:
        return LLMServiceError(
            "MODEL_RATE_LIMITED",
            "AI 服务请求较多，请稍后重试。",
            retryable=True,
            internal_detail=detail,
            status_code=status,
        )
    return LLMServiceError(
        "MODEL_UNAVAILABLE",
        "AI 服务暂时不可用，请稍后重试。",
        retryable=True,
        internal_detail=detail,
        status_code=status,
    )


def _record_terminal_failure(
    purpose: str,
    model: str,
    started: float,
    retries: int,
    error: LLMServiceError,
) -> None:
    """记录终止失败；公开错误对象本身不携带供应商原始文案。"""
    record_llm_call(
        purpose,
        model,
        None,
        time.perf_counter() - started,
        success=False,
        retries=retries,
        error=error.internal_detail,
    )
    logger.error(
        "LLM 调用终止 purpose={} model={} code={} status={} retries={} detail={}",
        purpose,
        model,
        error.code,
        error.status_code,
        retries,
        error.internal_detail,
    )


def _retry_sync_or_raise(
    exc: Exception,
    *,
    operation: str,
    purpose: str,
    model: str,
    started: float,
    attempt_index: int,
    max_retries: int,
) -> None:
    """仅重试瞬时错误；永久性错误和最后一次错误立即抛出。"""
    error = classify_llm_error(exc)
    if not error.retryable or attempt_index >= max_retries:
        _record_terminal_failure(purpose, model, started, attempt_index, error)
        raise error from exc

    wait = 2 ** attempt_index
    logger.warning(
        "{} 调用失败（第 {} 次）code={} status={}，{}s 后重试",
        operation,
        attempt_index + 1,
        error.code,
        error.status_code,
        wait,
    )
    time.sleep(wait)


def get_sync_client() -> OpenAI:
    """延迟创建并复用同步 OpenAI 兼容客户端。"""
    global _sync_client
    if _sync_client is None:
        _sync_client = OpenAI(api_key=settings.DASHSCOPE_API_KEY, base_url=settings.DASHSCOPE_BASE)
    return _sync_client


def get_async_client() -> AsyncOpenAI:
    """延迟创建异步客户端，供 SSE 流式回答使用。"""
    global _async_client
    if _async_client is None:
        _async_client = AsyncOpenAI(api_key=settings.DASHSCOPE_API_KEY, base_url=settings.DASHSCOPE_BASE)
    return _async_client


def _normalize_messages(messages) -> List[Dict[str, str]]:
    """兼容字符串或标准 messages 列表两种输入。"""
    if isinstance(messages, str):
        return [{"role": "user", "content": messages}]
    return messages


def chat(
    messages,
    temperature: Optional[float] = None,
    max_retries: int = 3,
    purpose: str = "chat",
) -> str:
    """同步调用；用于导入、改写等非流式节点。"""
    messages = _normalize_messages(messages)
    started = time.perf_counter()
    for i in range(max_retries + 1):
        try:
            resp = get_sync_client().chat.completions.create(
                model=settings.LLM_MODEL,
                messages=messages,
                temperature=temperature if temperature is not None else settings.LLM_TEMPERATURE,
            )
            record_llm_call(
                purpose,
                settings.LLM_MODEL,
                _usage_to_dict(resp.usage),
                time.perf_counter() - started,
                retries=i,
            )
            return resp.choices[0].message.content or ""
        except Exception as exc:  # noqa: BLE001
            _retry_sync_or_raise(
                exc,
                operation="chat",
                purpose=purpose,
                model=settings.LLM_MODEL,
                started=started,
                attempt_index=i,
                max_retries=max_retries,
            )
    raise AssertionError("unreachable")


async def chat_stream(
    messages: List[Dict[str, str]],
    temperature: Optional[float] = None,
    purpose: str = "answer",
) -> AsyncIterator[str]:
    """流式调用；连接阶段仅对瞬时失败自动重试一次。"""
    import asyncio

    client = get_async_client()
    stream = None
    started = time.perf_counter()
    usage = None
    for i in range(2):
        try:
            stream = await client.chat.completions.create(
                model=settings.LLM_MODEL,
                messages=messages,
                temperature=temperature if temperature is not None else settings.LLM_TEMPERATURE,
                stream=True,
                stream_options={"include_usage": True},
            )
            break
        except Exception as exc:  # noqa: BLE001
            error = classify_llm_error(exc)
            if not error.retryable or i == 1:
                _record_terminal_failure(purpose, settings.LLM_MODEL, started, i, error)
                raise error from exc
            logger.warning(
                "chat_stream 建连失败（第 {} 次）code={} status={}，1s 后重试",
                i + 1,
                error.code,
                error.status_code,
            )
            await asyncio.sleep(1)

    if stream is None:
        raise AssertionError("stream should be initialized")
    try:
        async for chunk in stream:
            if getattr(chunk, "usage", None) is not None:
                usage = _usage_to_dict(chunk.usage)
            if chunk.choices and chunk.choices[0].delta and chunk.choices[0].delta.content:
                yield chunk.choices[0].delta.content
        record_llm_call(purpose, settings.LLM_MODEL, usage, time.perf_counter() - started)
    except Exception as exc:  # noqa: BLE001
        error = classify_llm_error(exc)
        _record_terminal_failure(purpose, settings.LLM_MODEL, started, 0, error)
        raise error from exc


def chat_json(messages, purpose: str = "json") -> str:
    """使用 JSON 模式进行同步调用，最多重试四次瞬时失败。"""
    messages = _normalize_messages(messages)
    started = time.perf_counter()
    for i in range(5):
        try:
            resp = get_sync_client().chat.completions.create(
                model=settings.LLM_MODEL,
                messages=messages,
                temperature=0.0,
                response_format={"type": "json_object"},
            )
            record_llm_call(
                purpose,
                settings.LLM_MODEL,
                _usage_to_dict(resp.usage),
                time.perf_counter() - started,
                retries=i,
            )
            return resp.choices[0].message.content or ""
        except Exception as exc:  # noqa: BLE001
            _retry_sync_or_raise(
                exc,
                operation="chat_json",
                purpose=purpose,
                model=settings.LLM_MODEL,
                started=started,
                attempt_index=i,
                max_retries=4,
            )
    raise AssertionError("unreachable")


def _usage_to_dict(usage) -> dict:
    """把 OpenAI usage 对象转换成普通字典。"""
    if usage is None:
        return {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    return {
        "prompt_tokens": getattr(usage, "prompt_tokens", 0) or 0,
        "completion_tokens": getattr(usage, "completion_tokens", 0) or 0,
        "total_tokens": getattr(usage, "total_tokens", 0) or 0,
    }


def chat_detailed(
    messages,
    temperature: Optional[float] = None,
    model: str = "",
    purpose: str = "chat_detailed",
) -> tuple:
    """同步调用并返回 ``(回答文本, usage)``，最多重试三次瞬时失败。"""
    messages = _normalize_messages(messages)
    use_model = model or settings.LLM_MODEL
    started = time.perf_counter()
    for i in range(4):
        try:
            resp = get_sync_client().chat.completions.create(
                model=use_model,
                messages=messages,
                temperature=temperature if temperature is not None else settings.LLM_TEMPERATURE,
            )
            usage = _usage_to_dict(resp.usage)
            record_llm_call(purpose, use_model, usage, time.perf_counter() - started, retries=i)
            return resp.choices[0].message.content or "", usage
        except Exception as exc:  # noqa: BLE001
            _retry_sync_or_raise(
                exc,
                operation="chat_detailed",
                purpose=purpose,
                model=use_model,
                started=started,
                attempt_index=i,
                max_retries=3,
            )
    raise AssertionError("unreachable")


def chat_json_detailed(messages, purpose: str = "json_detailed", model: str = "") -> tuple:
    """JSON 模式调用并返回 ``(回答文本, usage)``。"""
    messages = _normalize_messages(messages)
    use_model = model or settings.LLM_MODEL
    started = time.perf_counter()
    for i in range(5):
        try:
            resp = get_sync_client().chat.completions.create(
                model=use_model,
                messages=messages,
                temperature=0.0,
                response_format={"type": "json_object"},
            )
            usage = _usage_to_dict(resp.usage)
            record_llm_call(purpose, use_model, usage, time.perf_counter() - started, retries=i)
            return resp.choices[0].message.content or "", usage
        except Exception as exc:  # noqa: BLE001
            _retry_sync_or_raise(
                exc,
                operation="chat_json_detailed",
                purpose=purpose,
                model=use_model,
                started=started,
                attempt_index=i,
                max_retries=4,
            )
    raise AssertionError("unreachable")
