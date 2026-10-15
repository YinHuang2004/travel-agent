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
        _conn.commit()
    return _conn


def create_session(title: str = "") -> str:
    """新建会话，返回 session_id。title 默认取首条提问，此处先生成占位。"""
    session_id = uuid.uuid4().hex[:12]
    return session_id


def add_message(session_id: str, role: str, content: str, citations: str = "") -> None:
    with _lock:
        conn = _get_conn()
        conn.execute(
            "INSERT INTO messages (session_id, role, content, citations, created_at) VALUES (?,?,?,?,?)",
            (session_id, role, content, citations, datetime.now().isoformat(timespec="seconds")),
        )
        conn.commit()


def get_history(session_id: str, limit: int = 8) -> List[Dict]:
    """取最近 limit 条消息（按时间正序返回），供多轮改写用。"""
    with _lock:
        conn = _get_conn()
        rows = conn.execute(
            "SELECT role, content, citations, created_at FROM messages WHERE session_id=? ORDER BY id DESC LIMIT ?",
            (session_id, limit),
        ).fetchall()
    return [{"role": r[0], "content": r[1], "citations": r[2], "created_at": r[3]} for r in reversed(rows)]


def list_sessions() -> List[Dict]:
    """会话列表：session_id + 首条用户提问作为标题 + 最后活跃时间。"""
    with _lock:
        conn = _get_conn()
        rows = conn.execute("""
            SELECT session_id, MIN(CASE WHEN role='user' THEN content END) AS title,
                   MAX(created_at) AS last_at, COUNT(*) AS msg_count
            FROM messages GROUP BY session_id ORDER BY MAX(created_at) DESC
        """).fetchall()
    return [{"session_id": r[0], "title": (r[1] or "新会话")[:30], "last_at": r[2], "msg_count": r[3]} for r in rows]


def delete_session(session_id: str) -> None:
    with _lock:
        conn = _get_conn()
        conn.execute("DELETE FROM messages WHERE session_id=?", (session_id,))
        conn.commit()
