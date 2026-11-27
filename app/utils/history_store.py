# -*- coding: utf-8 -*-
"""会话历史存储：SQLite（多轮对话 + 历史记录管理）。"""
import sqlite3
import threading
import uuid
from datetime import datetime
from typing import Dict, List

from app.conf.settings import settings

_lock = threading.Lock()
_conn: sqlite3.Connection = None


def _get_conn() -> sqlite3.Connection:
    """延迟初始化会话库，并为旧库补齐用户与租户列以保持向后兼容。"""
    global _conn
    if _conn is None:
        _conn = sqlite3.connect(settings.HISTORY_DB_PATH, check_same_thread=False)
        _conn.execute("""
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                role TEXT NOT NULL,          -- user / assistant
                content TEXT NOT NULL,
                citations TEXT,              -- 引用来源 JSON 字符串（仅 assistant）
                created_at TEXT NOT NULL
            )
        """)
        # 启动时幂等补列，使已有单用户数据库可以直接迁移到行级权限模型。
        for col, ddl in [("user_id", "INTEGER DEFAULT 0"), ("tenant_id", "TEXT DEFAULT 'default'")]:
            try:
                _conn.execute(f"ALTER TABLE messages ADD COLUMN {col} {ddl}")
            except Exception:  # noqa: BLE001 —— 列已存在
                pass
        _conn.commit()
    return _conn


def create_session(title: str = "") -> str:
    """新建会话，返回 session_id。title 默认取首条提问，此处先生成占位。"""
    session_id = uuid.uuid4().hex[:12]
    return session_id


def add_message(session_id: str, role: str, content: str, citations: str = "",
                user_id: int = 0, tenant_id: str = "default") -> None:
    """原子追加一条会话消息，同时保存归属字段供后续行级权限校验。"""
    with _lock:
        conn = _get_conn()
        conn.execute(
            "INSERT INTO messages (session_id, role, content, citations, created_at, user_id, tenant_id) VALUES (?,?,?,?,?,?,?)",
            (session_id, role, content, citations, datetime.now().isoformat(timespec="seconds"),
             int(user_id or 0), tenant_id or "default"),
        )
        conn.commit()


def get_history(session_id: str, limit: int = 8, user_id: int = None,
                tenant_id: str = "default") -> List[Dict]:
    """按时间正序返回最近消息；启用用户过滤时只读取所属租户的本人会话。"""
    with _lock:
        conn = _get_conn()
        if user_id:
            rows = conn.execute(
                "SELECT role, content, citations, created_at FROM messages "
                "WHERE session_id=? AND user_id=? AND tenant_id=? ORDER BY id DESC LIMIT ?",
                (session_id, int(user_id), tenant_id, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT role, content, citations, created_at FROM messages "
                "WHERE session_id=? ORDER BY id DESC LIMIT ?",
                (session_id, limit),
            ).fetchall()
    return [{"role": r[0], "content": r[1], "citations": r[2], "created_at": r[3]} for r in reversed(rows)]


def list_sessions(tenant_id: str = "default", user_id: int = None) -> List[Dict]:
    """会话列表：session_id + 首条用户提问作为标题 + 最后活跃时间。

    user_id 传入时只返回该用户自己的会话，管理员也不跨用户读取聊天内容。
    """
    with _lock:
        conn = _get_conn()
        if user_id:
            rows = conn.execute("""
                SELECT session_id, MIN(CASE WHEN role='user' THEN content END) AS title,
                       MAX(created_at) AS last_at, COUNT(*) AS msg_count
                FROM messages WHERE user_id=? AND tenant_id=?
                GROUP BY session_id ORDER BY MAX(created_at) DESC
            """, (int(user_id), tenant_id)).fetchall()
        else:
            rows = conn.execute("""
                SELECT session_id, MIN(CASE WHEN role='user' THEN content END) AS title,
                       MAX(created_at) AS last_at, COUNT(*) AS msg_count
                FROM messages GROUP BY session_id ORDER BY MAX(created_at) DESC
            """).fetchall()
    return [{"session_id": r[0], "title": (r[1] or "新会话")[:30], "last_at": r[2], "msg_count": r[3]} for r in rows]


def _session_owner_ok(conn: sqlite3.Connection, session_id: str, tenant_id: str, user_id: int) -> bool:
    """校验当前用户是否为该会话的归属者（行级权限）。user_id=0（匿名/鉴权关闭）放行。"""
    if not user_id:
        return True
    row = conn.execute(
        "SELECT 1 FROM messages WHERE session_id=? AND tenant_id=? AND user_id=? LIMIT 1",
        (session_id, tenant_id, int(user_id)),
    ).fetchone()
    return bool(row)


def delete_session(session_id: str, tenant_id: str = "default", user_id: int = None) -> bool:
    """删除会话（带行级权限校验：只能删自己的会话）。返回是否执行了删除。"""
    with _lock:
        conn = _get_conn()
        if not _session_owner_ok(conn, session_id, tenant_id, user_id or 0):
            return False
        if user_id:
            conn.execute(
                "DELETE FROM messages WHERE session_id=? AND tenant_id=? AND user_id=?",
                (session_id, tenant_id, int(user_id)),
            )
        else:
            conn.execute("DELETE FROM messages WHERE session_id=?", (session_id,))
        conn.commit()
    return True
