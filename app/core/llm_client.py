# -*- coding: utf-8 -*-
"""LLM 客户端：qwen-flash（OpenAI 兼容协议），同步 / 流式双模式。"""
import time
from typing import AsyncIterator, List, Dict, Optional

from openai import AsyncOpenAI, OpenAI

from app.conf.settings import settings
from app.core.logger import logger
from app.core.observability import record_llm_call

_sync_client: Optional[OpenAI] = None
_async_client: Optional[AsyncOpenAI] = None


def get_sync_client() -> OpenAI:
    """延迟创建并复用同步 OpenAI 兼容客户端，降低短调用的连接开销。"""
    global _sync_client
    if _sync_client is None:
        _sync_client = OpenAI(api_key=settings.DASHSCOPE_API_KEY, base_url=settings.DASHSCOPE_BASE)
    return _sync_client


def get_async_client() -> AsyncOpenAI:
    """延迟创建异步客户端，供 SSE 流式回答使用而不阻塞事件循环。"""
    global _async_client
    if _async_client is None:
        _async_client = AsyncOpenAI(api_key=settings.DASHSCOPE_API_KEY, base_url=settings.DASHSCOPE_BASE)
    return _async_client


def _normalize_messages(messages) -> List[Dict[str, str]]:
    """兼容两种入参：字符串（单条 user 消息）或 messages 列表。"""
    if isinstance(messages, str):
        return [{"role": "user", "content": messages}]
    return messages


def chat(messages, temperature: Optional[float] = None, max_retries: int = 3,
         purpose: str = "chat") -> str:
    """同步调用：用于导入流水线、改写、HyDE 等非流式节点（含指数退避重试）。

    messages 可为字符串（自动包装为单条 user 消息）或标准 messages 列表。
    """
    import time as _time
    messages = _normalize_messages(messages)
    last_err = None
    started = time.perf_counter()
    for i in range(max_retries + 1):
        try:
            resp = get_sync_client().chat.completions.create(
                model=settings.LLM_MODEL,
                messages=messages,
                temperature=temperature if temperature is not None else settings.LLM_TEMPERATURE,
            )
            record_llm_call(purpose, settings.LLM_MODEL, _usage_to_dict(resp.usage),
                            time.perf_counter() - started, retries=i)
            return resp.choices[0].message.content or ""
        except Exception as e:  # noqa: BLE001
            last_err = e
            if i < max_retries:
                wait = 2 ** i
                logger.warning("LLM 调用失败（第 {} 次）：{}，{}s 后重试", i + 1, str(e)[:120], wait)
                _time.sleep(wait)
    record_llm_call(purpose, settings.LLM_MODEL, None, time.perf_counter() - started,
                    success=False, retries=max_retries, error=str(last_err))
    raise RuntimeError(f"LLM 调用连续失败：{last_err}")


async def chat_stream(messages: List[Dict[str, str]], temperature: Optional[float] = None,
                      purpose: str = "answer") -> AsyncIterator[str]:
    """流式调用：SSE 逐 token 输出（建连失败自动重试一次）。"""
    import asyncio as _asyncio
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
        except Exception as e:  # noqa: BLE001
            if i == 1:
                raise
            logger.warning("流式建连失败，重试一次：{}", str(e)[:120])
            await _asyncio.sleep(1)
    try:
        async for chunk in stream:
            if getattr(chunk, "usage", None) is not None:
                usage = _usage_to_dict(chunk.usage)
            if chunk.choices and chunk.choices[0].delta and chunk.choices[0].delta.content:
                yield chunk.choices[0].delta.content
        record_llm_call(purpose, settings.LLM_MODEL, usage, time.perf_counter() - started)
    except Exception as exc:
        record_llm_call(purpose, settings.LLM_MODEL, usage, time.perf_counter() - started,
                        success=False, error=str(exc))
        raise


def chat_json(messages, purpose: str = "json") -> str:
    """要求模型输出 JSON 时使用（temperature=0 + response_format 保证稳定）。

    messages 可为字符串（自动包装）或 messages 列表。
    DashScope 偶发瞬时 400，这里做指数退避重试（1s/2s/4s/8s/16s）。
    """
    import time as _time
    messages = _normalize_messages(messages)
    last_err = None
    started = time.perf_counter()
    for i in range(5):
        try:
            resp = get_sync_client().chat.completions.create(
                model=settings.LLM_MODEL,
                messages=messages,
                temperature=0.0,
                response_format={"type": "json_object"},
            )
            record_llm_call(purpose, settings.LLM_MODEL, _usage_to_dict(resp.usage),
                            time.perf_counter() - started, retries=i)
            return resp.choices[0].message.content or ""
        except Exception as e:  # noqa: BLE001
            last_err = e
            wait = 2 ** i
            logger.warning("chat_json 调用失败（第 {} 次）：{}，{}s 后重试", i + 1, str(e)[:120], wait)
            _time.sleep(wait)
    record_llm_call(purpose, settings.LLM_MODEL, None, time.perf_counter() - started,
                    success=False, retries=4, error=str(last_err))
    raise RuntimeError(f"chat_json 连续失败：{last_err}")


def _usage_to_dict(usage) -> dict:
    """把 OpenAI usage 对象转成普通 dict（prompt/completion/total）。"""
    if usage is None:
        return {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    return {
        "prompt_tokens": getattr(usage, "prompt_tokens", 0) or 0,
        "completion_tokens": getattr(usage, "completion_tokens", 0) or 0,
        "total_tokens": getattr(usage, "total_tokens", 0) or 0,
    }


def chat_detailed(messages, temperature: Optional[float] = None, model: str = "",
                  purpose: str = "chat_detailed") -> tuple:
    """同步调用并返回 (回答文本, usage dict)：评估/实验需要 token 成本时使用。

    与 chat() 的区别仅在于返回 usage；重试策略一致（指数退避 3 次）。
    model 为空时用 settings.LLM_MODEL（Agent 化可传 AGENT_MODEL）。
    """
    import time as _time
    messages = _normalize_messages(messages)
    use_model = model or settings.LLM_MODEL
    last_err = None
    started = time.perf_counter()
    for i in range(3 + 1):
        try:
            resp = get_sync_client().chat.completions.create(
                model=use_model,
                messages=messages,
                temperature=temperature if temperature is not None else settings.LLM_TEMPERATURE,
            )
            usage = _usage_to_dict(resp.usage)
            record_llm_call(purpose, use_model, usage, time.perf_counter() - started, retries=i)
            return resp.choices[0].message.content or "", usage
        except Exception as e:  # noqa: BLE001
            last_err = e
            if i < 3:
                wait = 2 ** i
                logger.warning("chat_detailed 调用失败（第 {} 次）：{}，{}s 后重试", i + 1, str(e)[:120], wait)
                _time.sleep(wait)
    record_llm_call(purpose, use_model, None, time.perf_counter() - started,
                    success=False, retries=3, error=str(last_err))
    raise RuntimeError(f"chat_detailed 连续失败：{last_err}")


def chat_json_detailed(messages, purpose: str = "json_detailed", model: str = "") -> tuple:
    """JSON 模式调用并返回 (回答文本, usage dict)：评估 judge / Agent 工具循环使用。"""
    import time as _time
    messages = _normalize_messages(messages)
    last_err = None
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
        except Exception as e:  # noqa: BLE001
            last_err = e
            wait = 2 ** i
            logger.warning("chat_json_detailed 调用失败（第 {} 次）：{}，{}s 后重试", i + 1, str(e)[:120], wait)
            _time.sleep(wait)
    record_llm_call(purpose, use_model, None, time.perf_counter() - started,
                    success=False, retries=4, error=str(last_err))
    raise RuntimeError(f"chat_json_detailed 连续失败：{last_err}")
