# -*- coding: utf-8 -*-
"""多租户强隔离回归：默认租户、legacy、同名文档、任务归属和真实 Milvus Lite。"""
from __future__ import annotations

import importlib
import sqlite3

import pytest


def test_tenant_id_validation_and_auth_invariant(monkeypatch):
    from app.conf.settings import settings
    from app.utils.tenant_utils import validate_multi_tenant_settings, validate_tenant_id

    assert validate_tenant_id("tenant-a_01") == "tenant-a_01"
    for invalid in ("", "../outside", "a/b", 'a" or true', "空 间"):
        with pytest.raises(ValueError):
            validate_tenant_id(invalid)

    monkeypatch.setattr(settings, "MULTI_TENANT_ENABLED", True)
    monkeypatch.setattr(settings, "AUTH_ENABLED", False)
    with pytest.raises(RuntimeError, match="AUTH_ENABLED"):
        validate_multi_tenant_settings()

    monkeypatch.setattr(settings, "MULTI_TENANT_ENABLED", False)
    monkeypatch.setattr(settings, "AUTH_ENABLED", True)
    monkeypatch.setattr(settings, "JWT_SECRET", "too-short")
    with pytest.raises(RuntimeError, match="JWT_SECRET"):
        validate_multi_tenant_settings()

    monkeypatch.setattr(settings, "JWT_SECRET", "x" * 32)
    validate_multi_tenant_settings()


def test_default_tenant_filter_and_legacy_fail_closed(monkeypatch):
    from app.conf.settings import settings
    from app.clients import milvus_store
    from app.utils.tenant_utils import TenantIsolationError

    monkeypatch.setattr(settings, "MULTI_TENANT_ENABLED", True)
    monkeypatch.setattr(milvus_store, "_collection_fields", lambda _name: ["id", "tenant_id"])
    assert milvus_store._tenant_expr("chunks", "default") == 'tenant_id == "default"'
    assert milvus_store._tenant_expr("chunks", "tenant-a") == 'tenant_id == "tenant-a"'

    monkeypatch.setattr(milvus_store, "_collection_fields", lambda _name: ["id"])
    with pytest.raises(TenantIsolationError, match="v2"):
        milvus_store._tenant_expr("legacy_chunks", "tenant-a")
    with pytest.raises(TenantIsolationError, match="tenant_id"):
        milvus_store._tenant_expr("legacy_chunks", None)


def test_vector_ids_are_tenant_scoped_and_fixed_length():
    from import_process.nodes.node_import_milvus import make_chunk_id, make_item_name_id

    a = make_chunk_id("tenant-a", "同名攻略.md", 0)
    b = make_chunk_id("tenant-b", "同名攻略.md", 0)
    assert a != b
    assert a == make_chunk_id("tenant-a", "同名攻略.md", 0)
    assert len(a) < 256
    assert make_item_name_id("tenant-a", "成都", "景点") != \
        make_item_name_id("tenant-b", "成都", "景点")


def test_registry_migrates_legacy_pk_and_preserves_same_title(tmp_path):
    from app.conf.settings import settings
    from app.utils import kb_registry

    db_path = tmp_path / "registry.db"
    conn = sqlite3.connect(db_path)
    conn.execute("""
        CREATE TABLE kb_files (
            file_title TEXT PRIMARY KEY,
            tenant_id TEXT NOT NULL DEFAULT 'default',
            file_hash TEXT NOT NULL,
            path TEXT NOT NULL,
            chunk_count INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'active',
            updated_at TEXT NOT NULL
        )
    """)
    conn.execute(
        "INSERT INTO kb_files VALUES (?,?,?,?,?,?,?)",
        ("攻略.md", "tenant-a", "hash-a", "a/攻略.md", 1, "active", "2026-01-01"),
    )
    conn.commit()
    conn.close()

    old_path = settings.KB_REGISTRY_DB_PATH
    try:
        settings.KB_REGISTRY_DB_PATH = str(db_path)
        if kb_registry._conn is not None:
            kb_registry._conn.close()
        importlib.reload(kb_registry)
        assert kb_registry.get_file("攻略.md", "tenant-a")["file_hash"] == "hash-a"
        kb_registry.upsert_file("攻略.md", "tenant-b", "hash-b", "b/攻略.md", 2)
        assert kb_registry.get_file("攻略.md", "tenant-a")["file_hash"] == "hash-a"
        assert kb_registry.get_file("攻略.md", "tenant-b")["file_hash"] == "hash-b"
        pk = [
            row[1] for row in sorted(
                (row for row in kb_registry._get_conn().execute("PRAGMA table_info(kb_files)") if row[5]),
                key=lambda row: row[5],
            )
        ]
        assert pk == ["tenant_id", "file_title"]
    finally:
        if kb_registry._conn is not None:
            kb_registry._conn.close()
        kb_registry._conn = None
        settings.KB_REGISTRY_DB_PATH = old_path
        importlib.reload(kb_registry)


def test_import_tasks_are_scoped_to_tenant_and_owner():
    from app.utils import task_utils

    with task_utils._lock:
        task_utils._tasks.clear()
    task_a = task_utils.create_task(2, tenant_id="tenant-a", user_id="user-a")
    task_b = task_utils.create_task(3, tenant_id="tenant-b", user_id="user-b")

    assert task_utils.get_task(task_a, "tenant-a", "user-a") is not None
    assert task_utils.get_task(task_a, "tenant-b", "user-a") is None
    assert task_utils.get_task(task_a, "tenant-a", "user-b") is None
    assert [row["task_id"] for row in task_utils.list_tasks("tenant-a", "user-a")] == [task_a]
    assert [row["task_id"] for row in task_utils.list_tasks("tenant-b", "user-b")] == [task_b]


def test_import_tasks_reject_concurrent_job_for_same_tenant():
    from app.utils import task_utils

    with task_utils._lock:
        task_utils._tasks.clear()
    task_utils.create_task(2, tenant_id="tenant-a", user_id="user-a", exclusive=True)
    with pytest.raises(task_utils.TaskAlreadyRunningError):
        task_utils.create_task(3, tenant_id="tenant-a", user_id="user-b", exclusive=True)

    # 不同租户可以并行导入，避免把多租户操作错误地串行化为全局锁。
    task_utils.create_task(1, tenant_id="tenant-b", user_id="user-b", exclusive=True)


def test_real_milvus_lite_counts_and_deletes_by_tenant(tmp_path, monkeypatch):
    from app.conf.settings import settings
    from app.clients import milvus_store
    from import_process.nodes.node_import_milvus import make_chunk_id

    monkeypatch.setattr(settings, "MILVUS_DB_PATH", str(tmp_path / "tenant-milvus.db"))
    monkeypatch.setattr(settings, "CHUNKS_COLLECTION", "tenant_test_chunks")
    monkeypatch.setattr(settings, "ITEM_NAME_COLLECTION", "tenant_test_names")
    monkeypatch.setattr(settings, "MULTI_TENANT_ENABLED", True)
    milvus_store._client = None

    chunks = [
        {"id": make_chunk_id("default", "同名攻略.md", 0), "content": "default evidence",
         "file_title": "同名攻略.md", "part": 0, "tenant_id": "default"},
        {"id": make_chunk_id("tenant-a", "同名攻略.md", 0), "content": "tenant-a evidence",
         "file_title": "同名攻略.md", "part": 0, "tenant_id": "tenant-a"},
    ]
    dense = [[1.0] + [0.0] * 1023, [0.0, 1.0] + [0.0] * 1022]
    sparse = [{0: 1.0}, {1: 1.0}]
    try:
        milvus_store.upsert_chunks(chunks, dense, sparse)
        milvus_store.get_client().release_collection(settings.CHUNKS_COLLECTION)
        assert milvus_store.count_chunks("default") == 1
        assert milvus_store.count_chunks("tenant-a") == 1
        milvus_store.delete_by_file("同名攻略.md", "default")
        assert milvus_store.count_chunks("default") == 0
        assert milvus_store.count_chunks("tenant-a") == 1
    finally:
        if milvus_store._client is not None:
            milvus_store._client.close()
        milvus_store._client = None
