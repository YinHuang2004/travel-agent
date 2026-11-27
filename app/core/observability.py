# -*- coding: utf-8 -*-
"""请求级可观测性：LLM 用量、阶段耗时和可复现运行元数据。

ContextVar 只保存当前请求的 ``RunTrace`` 引用；实际记录对象带锁，因此 LangGraph
并行分支和 ``asyncio.to_thread`` 共享同一请求账本时仍可安全追加。没有开启 trace
scope 时记录函数为空操作，不影响导入流水线和命令行脚本。
"""
from __future__ import annotations

import contextvars
import json
import os
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, Iterator, Optional

from app.conf.settings import BASE_DIR


@dataclass
class RunTrace:
    run_id: str
    kind: str
    metadata: Dict[str, Any] = field(default_factory=dict)
    started_at: float = field(default_factory=time.time)
    llm_calls: list[dict] = field(default_factory=list)
    spans: list[dict] = field(default_factory=list)
    events: list[dict] = field(default_factory=list)
    lock: threading.RLock = field(default_factory=threading.RLock, repr=False)

    def add_llm_call(self, row: dict) -> None:
        """原子追加一次模型调用，支持同一请求的并行分支共同记账。"""
        with self.lock:
            self.llm_calls.append(row)

    def add_span(self, row: dict) -> None:
        """原子追加阶段耗时记录。"""
        with self.lock:
            self.spans.append(row)

    def add_event(self, row: dict) -> None:
        """追加质量、降级或安全事件，供线上 bad case 按阶段检索。"""
        with self.lock:
            self.events.append(row)

    def summary(self) -> dict:
        """生成请求快照，并按调用目的汇总 Token、次数和延迟。"""
        with self.lock:
            calls = list(self.llm_calls)
            spans = list(self.spans)
            events = list(self.events)
        usage = {
            "prompt_tokens": sum(c.get("prompt_tokens", 0) for c in calls),
            "completion_tokens": sum(c.get("completion_tokens", 0) for c in calls),
            "total_tokens": sum(c.get("total_tokens", 0) for c in calls),
        }
        by_purpose: dict[str, dict] = {}
        for call in calls:
            bucket = by_purpose.setdefault(call["purpose"], {
                "calls": 0, "prompt_tokens": 0, "completion_tokens": 0,
                "total_tokens": 0, "latency_ms": 0,
            })
            bucket["calls"] += 1
            for key in ("prompt_tokens", "completion_tokens", "total_tokens", "latency_ms"):
                bucket[key] += call.get(key, 0)
        return {
            "run_id": self.run_id,
            "kind": self.kind,
            "started_at": datetime.fromtimestamp(self.started_at, timezone.utc).isoformat(),
            "duration_ms": round((time.time() - self.started_at) * 1000, 2),
            "usage": usage,
            "by_purpose": by_purpose,
            "llm_calls": calls,
            "spans": spans,
            "events": events,
            "metadata": dict(self.metadata),
        }


_current_trace: contextvars.ContextVar[Optional[RunTrace]] = contextvars.ContextVar(
    "travel_agent_run_trace", default=None
)
_persist_lock = threading.Lock()


def current_trace() -> Optional[RunTrace]:
    """返回当前上下文绑定的请求账本；未启用追踪时返回 ``None``。"""
    return _current_trace.get()


def run_in_trace(trace: Optional[RunTrace], func, *args, **kwargs):
    """在线程池中显式继承请求 trace；每个线程拥有独立 ContextVar token。"""
    if trace is None:
        return func(*args, **kwargs)
    token = _current_trace.set(trace)
    try:
        return func(*args, **kwargs)
    finally:
        _current_trace.reset(token)


@contextmanager
def trace_scope(kind: str, metadata: Optional[dict] = None, *, persist: bool = False) -> Iterator[RunTrace]:
    """在当前上下文创建请求级 trace，并可在退出时持久化完整快照。"""
    trace = RunTrace(run_id=uuid.uuid4().hex, kind=kind, metadata=metadata or {})
    token = _current_trace.set(trace)
    try:
        yield trace
    finally:
        _current_trace.reset(token)
        if persist:
            persist_trace(trace)


def record_llm_call(purpose: str, model: str, usage: Optional[dict], latency_s: float,
                    *, success: bool = True, retries: int = 0, error: str = "") -> None:
    """把一次模型调用归入当前 trace；无 trace 时保持为空操作。"""
    trace = current_trace()
    if trace is None:
        return
    usage = usage or {}
    trace.add_llm_call({
        "purpose": purpose,
        "model": model,
        "prompt_tokens": int(usage.get("prompt_tokens", 0) or 0),
        "completion_tokens": int(usage.get("completion_tokens", 0) or 0),
        "total_tokens": int(usage.get("total_tokens", 0) or 0),
        "latency_ms": round(latency_s * 1000, 2),
        "success": success,
        "retries": retries,
        "error": error[:300],
    })


def record_event(name: str, payload: Optional[dict] = None, *, severity: str = "info") -> None:
    """记录结构化运行事件；不保存完整 Prompt、证据正文或用户敏感信息。"""
    trace = current_trace()
    if trace is None:
        return
    trace.add_event({
        "name": name,
        "severity": severity,
        "at_ms": round((time.time() - trace.started_at) * 1000, 2),
        "payload": payload or {},
    })


@contextmanager
def trace_span(name: str, attributes: Optional[dict] = None) -> Iterator[None]:
    """记录代码块耗时和异常状态，同时保持原异常继续向上抛出。"""
    trace = current_trace()
    started = time.perf_counter()
    error = ""
    try:
        yield
    except Exception as exc:
        error = str(exc)[:300]
        raise
    finally:
        if trace is not None:
            trace.add_span({
                "name": name,
                "latency_ms": round((time.perf_counter() - started) * 1000, 2),
                "success": not bool(error),
                "error": error,
                "attributes": attributes or {},
            })


def persist_trace(trace: RunTrace) -> str:
    """按天追加 JSONL；每行是完整请求，便于离线统计且不会跨请求覆盖。"""
    trace_dir = os.path.join(BASE_DIR, "data", "traces")
    os.makedirs(trace_dir, exist_ok=True)
    path = os.path.join(trace_dir, datetime.now().strftime("%Y-%m-%d") + ".jsonl")
    with _persist_lock, open(path, "a", encoding="utf-8") as file:
        file.write(json.dumps(trace.summary(), ensure_ascii=False) + "\n")
    return path
