# -*- coding: utf-8 -*-
"""Agent 运行与检查点持久化（SQLite，线程安全）。"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
import uuid
from typing import Optional

from app.conf.settings import settings

_lock = threading.RLock()
_conn: Optional[sqlite3.Connection] = None


def _get_conn() -> sqlite3.Connection:
    """延迟初始化 WAL 模式数据库；RLock 允许写操作在锁内安全复用连接。"""
    global _conn
    with _lock:
        if _conn is None:
            os.makedirs(os.path.dirname(settings.AGENT_RUN_DB_PATH), exist_ok=True)
            _conn = sqlite3.connect(settings.AGENT_RUN_DB_PATH, check_same_thread=False)
            _conn.row_factory = sqlite3.Row
            _conn.execute("PRAGMA journal_mode=WAL")
            _conn.execute("""
                CREATE TABLE IF NOT EXISTS agent_runs (
                    run_id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    tenant_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    query TEXT NOT NULL,
                    status TEXT NOT NULL,
                    checkpoint_json TEXT NOT NULL DEFAULT '{}',
                    result_json TEXT NOT NULL DEFAULT '{}',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                )
            """)
            _conn.execute("CREATE INDEX IF NOT EXISTS idx_agent_session ON agent_runs(session_id, tenant_id, updated_at)")
            _conn.commit()
        return _conn


def create_run(session_id: str, tenant_id: str, user_id: str, query: str,
               run_id: str = "") -> str:
    """创建可恢复的 Agent 运行记录，并返回调用方可轮询的运行 ID。"""
    run_id = run_id or uuid.uuid4().hex
    now = time.time()
    with _lock:
        _get_conn().execute(
            "INSERT OR REPLACE INTO agent_runs(run_id,session_id,tenant_id,user_id,query,status,checkpoint_json,result_json,created_at,updated_at) VALUES(?,?,?,?,?,'running','{}','{}',?,?)",
            (run_id, session_id, tenant_id, str(user_id), query, now, now),
        )
        _get_conn().commit()
    return run_id


def update_run(run_id: str, *, status: Optional[str] = None,
               checkpoint: Optional[dict] = None, result: Optional[dict] = None) -> None:
    """部分更新状态、检查点或结果；未提供字段时不触发数据库写入。"""
    fields, values = [], []
    if status is not None:
        fields.append("status=?")
        values.append(status)
    if checkpoint is not None:
        fields.append("checkpoint_json=?")
        values.append(json.dumps(checkpoint, ensure_ascii=False))
    if result is not None:
        fields.append("result_json=?")
        values.append(json.dumps(result, ensure_ascii=False))
    if not fields:
        return
    fields.append("updated_at=?")
    values.append(time.time())
    values.append(run_id)
    with _lock:
        _get_conn().execute(f"UPDATE agent_runs SET {','.join(fields)} WHERE run_id=?", values)
        _get_conn().commit()


def get_run(run_id: str, tenant_id: str = "", user_id: str = "") -> Optional[dict]:
    """读取运行并执行可选的租户、用户归属校验，越权访问表现为不存在。"""
    with _lock:
        row = _get_conn().execute("SELECT * FROM agent_runs WHERE run_id=?", (run_id,)).fetchone()
    if not row:
        return None
    data = dict(row)
    if tenant_id and data["tenant_id"] != tenant_id:
        return None
    if user_id and data["user_id"] != str(user_id):
        return None
    data["checkpoint"] = json.loads(data.pop("checkpoint_json") or "{}")
    data["result"] = json.loads(data.pop("result_json") or "{}")
    return data


def request_cancel(run_id: str, tenant_id: str, user_id: str) -> bool:
    """为所属用户的活动任务设置协作式取消标记；终态任务不可再次取消。"""
    run = get_run(run_id, tenant_id, user_id)
    if not run or run["status"] in {"completed", "failed", "cancelled"}:
        return False
    update_run(run_id, status="cancel_requested")
    return True


def should_cancel(run_id: str) -> bool:
    """供 Agent 在轮次边界轮询取消状态，不在工具执行中途强行终止线程。"""
    run = get_run(run_id)
    return bool(run and run["status"] in {"cancel_requested", "cancelled"})
