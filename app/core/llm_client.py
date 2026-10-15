# -*- coding: utf-8 -*-
"""LLM 客户端：qwen-flash（OpenAI 兼容协议），同步 / 流式双模式。"""
from typing import AsyncIterator, List, Dict, Optional

from openai import AsyncOpenAI, OpenAI

from app.conf.settings import settings
from app.core.logger import logger

_sync_client: Optional[OpenAI] = None
_async_client: Optional[AsyncOpenAI] = None


def get_sync_client() -> OpenAI:
    global _sync_client
    if _sync_client is None:
        _sync_client = OpenAI(api_key=settings.DASHSCOPE_API_KEY, base_url=settings.DASHSCOPE_BASE)
    return _sync_client


def get_async_client() -> AsyncOpenAI:
    global _async_client
    if _async_client is None:
        _async_client = AsyncOpenAI(api_key=settings.DASHSCOPE_API_KEY, base_url=settings.DASHSCOPE_BASE)
    return _async_client


def _normalize_messages(messages) -> List[Dict[str, str]]:
    """兼容两种入参：字符串（单条 user 消息）或 messages 列表。"""
    if isinstance(messages, str):
        return [{"role": "user", "content": messages}]
    return messages


def chat(messages, temperature: Optional[float] = None, max_retries: int = 3) -> str:
    """同步调用：用于导入流水线、改写、HyDE 等非流式节点（含指数退避重试）。

    messages 可为字符串（自动包装为单条 user 消息）或标准 messages 列表。
    """
    import time as _time
    messages = _normalize_messages(messages)
    last_err = None
    for i in range(max_retries + 1):
        try:
            resp = get_sync_client().chat.completions.create(
                model=settings.LLM_MODEL,
                messages=messages,
                temperature=temperature if temperature is not None else settings.LLM_TEMPERATURE,
            )
            return resp.choices[0].message.content or ""
        except Exception as e:  # noqa: BLE001
            last_err = e
            if i < max_retries:
                wait = 2 ** i
                logger.warning("LLM 调用失败（第 {} 次）：{}，{}s 后重试", i + 1, str(e)[:120], wait)
                _time.sleep(wait)
    raise RuntimeError(f"LLM 调用连续失败：{last_err}")


async def chat_stream(messages: List[Dict[str, str]], temperature: Optional[float] = None) -> AsyncIterator[str]:
    """流式调用：SSE 逐 token 输出（建连失败自动重试一次）。"""
    import asyncio as _asyncio
    client = get_async_client()
    stream = None
    for i in range(2):
        try:
            stream = await client.chat.completions.create(
                model=settings.LLM_MODEL,
                messages=messages,
                temperature=temperature if temperature is not None else settings.LLM_TEMPERATURE,
                stream=True,
            )
            break
        except Exception as e:  # noqa: BLE001
            if i == 1:
                raise
            logger.warning("流式建连失败，重试一次：{}", str(e)[:120])
            await _asyncio.sleep(1)
    async for chunk in stream:
        if chunk.choices and chunk.choices[0].delta and chunk.choices[0].delta.content:
            yield chunk.choices[0].delta.content


def chat_json(messages) -> str:
    """要求模型输出 JSON 时使用（temperature=0 + response_format 保证稳定）。

    messages 可为字符串（自动包装）或 messages 列表。
    DashScope 偶发瞬时 400，这里做指数退避重试（1s/2s/4s/8s/16s）。
    """
    import time as _time
    messages = _normalize_messages(messages)
    last_err = None
    for i in range(5):
        try:
            resp = get_sync_client().chat.completions.create(
                model=settings.LLM_MODEL,
                messages=messages,
                temperature=0.0,
                response_format={"type": "json_object"},
            )
            return resp.choices[0].message.content or ""
        except Exception as e:  # noqa: BLE001
            last_err = e
            wait = 2 ** i
            logger.warning("chat_json 调用失败（第 {} 次）：{}，{}s 后重试", i + 1, str(e)[:120], wait)
            _time.sleep(wait)
    raise RuntimeError(f"chat_json 连续失败：{last_err}")
