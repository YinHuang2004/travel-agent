# -*- coding: utf-8 -*-
"""知识库文件登记表（SQLite）：增量更新的事实来源。

- kb_files：(tenant_id, file_title) 复合主键 → file_hash / updated_at / chunk_count / path / status；
- 增量导入逻辑：hash 相同 → 跳过；hash 变化或新文件 → 重新解析入库并替换旧切片；
- 源文件消失 → status 标记 missing（管理页可见，删除由用户确认）。

注意：chunk 的 file_hash 不放 Milvus（标量字段改造成本高、无检索语义），
以本登记表为唯一事实源，Milvus 里靠 file_title 关联删除。
"""
import hashlib
import sqlite3
import threading
from typing import Dict, List, Optional

from app.conf.settings import settings

_lock = threading.Lock()
_conn: Optional[sqlite3.Connection] = None


def _get_conn() -> sqlite3.Connection:
    """延迟初始化登记表；自动把旧 file_title 单主键迁移为租户复合主键。"""
    global _conn
    if _conn is None:
        _conn = sqlite3.connect(settings.KB_REGISTRY_DB_PATH, check_same_thread=False)
        _conn.execute("""
            CREATE TABLE IF NOT EXISTS kb_files (
                tenant_id TEXT NOT NULL DEFAULT 'default',
                file_title TEXT NOT NULL,
                file_hash TEXT NOT NULL,
                path TEXT NOT NULL,
                chunk_count INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'active',
                updated_at TEXT NOT NULL,
                PRIMARY KEY (tenant_id, file_title)
            )
        """)
        pk_columns = [
            row[1] for row in sorted(
                (row for row in _conn.execute("PRAGMA table_info(kb_files)").fetchall() if row[5]),
                key=lambda row: row[5],
            )
        ]
        if pk_columns != ["tenant_id", "file_title"]:
            _conn.execute("BEGIN IMMEDIATE")
            try:
                _conn.execute("""
                    CREATE TABLE kb_files_v2 (
                        tenant_id TEXT NOT NULL DEFAULT 'default',
                        file_title TEXT NOT NULL,
                        file_hash TEXT NOT NULL,
                        path TEXT NOT NULL,
                        chunk_count INTEGER NOT NULL DEFAULT 0,
                        status TEXT NOT NULL DEFAULT 'active',
                        updated_at TEXT NOT NULL,
                        PRIMARY KEY (tenant_id, file_title)
                    )
                """)
                _conn.execute("""
                    INSERT INTO kb_files_v2
                        (tenant_id, file_title, file_hash, path, chunk_count, status, updated_at)
                    SELECT COALESCE(NULLIF(tenant_id, ''), 'default'), file_title,
                           file_hash, path, chunk_count, status, updated_at
                    FROM kb_files
                """)
                _conn.execute("DROP TABLE kb_files")
                _conn.execute("ALTER TABLE kb_files_v2 RENAME TO kb_files")
                _conn.commit()
            except Exception:
                _conn.rollback()
                raise
        _conn.execute("CREATE INDEX IF NOT EXISTS idx_kb_files_updated ON kb_files(tenant_id, updated_at DESC)")
        _conn.commit()
    return _conn


def file_hash_of(content: bytes) -> str:
    """内容指纹（sha256）：增量比对依据。"""
    return hashlib.sha256(content).hexdigest()


def get_file(file_title: str, tenant_id: str = "default") -> Optional[Dict]:
    """读取指定租户的文件指纹与导入状态，未登记时返回 ``None``。"""
    with _lock:
        row = _get_conn().execute(
            "SELECT file_title, tenant_id, file_hash, path, chunk_count, status, updated_at "
            "FROM kb_files WHERE file_title=? AND tenant_id=?", (file_title, tenant_id)
        ).fetchone()
    if not row:
        return None
    return {"file_title": row[0], "tenant_id": row[1], "file_hash": row[2], "path": row[3],
            "chunk_count": row[4], "status": row[5], "updated_at": row[6]}


def upsert_file(file_title: str, tenant_id: str, file_hash: str, path: str, chunk_count: int) -> None:
    """在导入成功后登记或更新文件，并把曾缺失的记录恢复为活动状态。"""
    from datetime import datetime
    with _lock:
        _get_conn().execute(
            "INSERT INTO kb_files (file_title, tenant_id, file_hash, path, chunk_count, status, updated_at) "
            "VALUES (?,?,?,?,?,'active',?) "
            "ON CONFLICT(tenant_id, file_title) DO UPDATE SET "
            "file_hash=?, path=?, chunk_count=?, status='active', updated_at=?",
            (file_title, tenant_id, file_hash, path, chunk_count,
             datetime.now().isoformat(timespec="seconds"),
             file_hash, path, chunk_count, datetime.now().isoformat(timespec="seconds")),
        )
        _get_conn().commit()


def delete_file(file_title: str, tenant_id: str = "default") -> None:
    """删除租户内的登记记录；向量数据删除由上层显式协调。"""
    with _lock:
        _get_conn().execute("DELETE FROM kb_files WHERE file_title=? AND tenant_id=?", (file_title, tenant_id))
        _get_conn().commit()


def list_files(tenant_id: str = "default") -> List[Dict]:
    """按更新时间倒序列出租户文件，并仅暴露便于展示的短哈希。"""
    with _lock:
        rows = _get_conn().execute(
            "SELECT file_title, file_hash, path, chunk_count, status, updated_at "
            "FROM kb_files WHERE tenant_id=? ORDER BY updated_at DESC", (tenant_id,)
        ).fetchall()
    return [{"file_title": r[0], "file_hash": r[1][:12], "path": r[2], "chunk_count": r[3],
             "status": r[4], "updated_at": r[5]} for r in rows]


def mark_missing(file_title: str, tenant_id: str = "default") -> None:
    """标记源文件已消失，保留记录等待管理员确认是否删除向量。"""
    with _lock:
        _get_conn().execute(
            "UPDATE kb_files SET status='missing' WHERE file_title=? AND tenant_id=?", (file_title, tenant_id))
        _get_conn().commit()


def list_missing(tenant_id: str = "default") -> List[Dict]:
    """返回租户内待人工处理的缺失文件。"""
    return [f for f in list_files(tenant_id) if f["status"] == "missing"]


def detect_changes(docs: List[dict], tenant_id: str = "default") -> Dict[str, list]:
    """增量比对：把扫描到的 docs 按 新增/变更/未变更 分类。

    docs 元素需含 path / file_title / raw_bytes（由 entry 节点补充）。
    """
    added, changed, unchanged = [], [], []
    for d in docs:
        h = file_hash_of(d["raw_bytes"])
        reg = get_file(d["file_title"], tenant_id)
        d["file_hash"] = h
        if reg is None:
            added.append(d)
        elif reg["file_hash"] != h:
            changed.append(d)
        else:
            unchanged.append(d)
    return {"added": added, "changed": changed, "unchanged": unchanged}
