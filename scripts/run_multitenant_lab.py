# -*- coding: utf-8 -*-
"""离线执行多租户边界 Case Base；不调用模型、向量服务或外部网络。"""
from __future__ import annotations

import argparse
import importlib
import json
import platform
import sys
import tempfile
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from app.conf.settings import settings


CASE_BASE = PROJECT_ROOT / "data" / "eval" / "multitenant_case_base.jsonl"


def _source(relative: str) -> str:
    return (PROJECT_ROOT / relative).read_text(encoding="utf-8")


def _result(case_id: str, passed: bool, actual: dict, cases: dict) -> dict:
    return {
        "case_id": case_id,
        "passed": passed,
        "actual": actual,
        "failure_criteria": cases[case_id]["failure_criteria"],
    }


def _registry_same_title_experiment() -> tuple[bool, dict]:
    old_path = settings.KB_REGISTRY_DB_PATH
    from app.utils import kb_registry

    with tempfile.TemporaryDirectory(prefix="travel-tenant-registry-") as temp_dir:
        try:
            settings.KB_REGISTRY_DB_PATH = str(Path(temp_dir) / "registry.db")
            if kb_registry._conn is not None:
                kb_registry._conn.close()
            importlib.reload(kb_registry)
            kb_registry.upsert_file("攻略.md", "tenant-a", "hash-a", "a/攻略.md", 1)
            kb_registry.upsert_file("攻略.md", "tenant-b", "hash-b", "b/攻略.md", 2)
            a = kb_registry.get_file("攻略.md", "tenant-a")
            b = kb_registry.get_file("攻略.md", "tenant-b")
            passed = bool(a and b and a["file_hash"] == "hash-a" and b["file_hash"] == "hash-b")
            return passed, {"tenant_a": a, "tenant_b": b}
        finally:
            if kb_registry._conn is not None:
                kb_registry._conn.close()
            kb_registry._conn = None
            settings.KB_REGISTRY_DB_PATH = old_path
            importlib.reload(kb_registry)


def run(phase: str) -> dict:
    cases = {
        row["id"]: row
        for row in (
            json.loads(line) for line in CASE_BASE.read_text(encoding="utf-8").splitlines() if line.strip()
        )
    }
    milvus = _source("app/clients/milvus_store.py")
    importer = _source("import_process/nodes/node_import_milvus.py")
    tasks = _source("app/utils/task_utils.py")
    main = _source("app/web/main.py")
    tenant_utils_path = PROJECT_ROOT / "app" / "utils" / "tenant_utils.py"
    tenant_utils = tenant_utils_path.read_text(encoding="utf-8") if tenant_utils_path.exists() else ""
    results = []

    default_skip = 'tenant_id != "default"' in milvus
    results.append(_result("MT-001", not default_skip,
                           {"default_filter_skipped": default_skip}, cases))

    fail_open = "本次请求忽略租户隔离" in milvus
    has_fail_closed = "TenantIsolationError" in milvus
    results.append(_result("MT-002", has_fail_closed and not fail_open,
                           {"fail_closed_error": has_fail_closed, "fail_open_warning": fail_open}, cases))

    tenant_chunk_id = "make_chunk_id" in importer and "tenant_id" in importer
    results.append(_result("MT-003", tenant_chunk_id,
                           {"tenant_scoped_chunk_id": tenant_chunk_id}, cases))

    registry_passed, registry_actual = _registry_same_title_experiment()
    results.append(_result("MT-004", registry_passed, registry_actual, cases))

    task_model_scoped = "def create_task(total_files: int, tenant_id:" in tasks and '"tenant_id": tenant_id' in tasks
    task_api_scoped = "def import_status(task_id: str, user: dict = Depends(require_admin)" in main
    results.append(_result("MT-005", task_model_scoped and task_api_scoped,
                           {"task_model_scoped": task_model_scoped, "task_api_scoped": task_api_scoped}, cases))

    kb_status_scoped = "def kb_status(tenant: str = Depends(current_tenant))" in main and "count_chunks(tenant)" in main
    results.append(_result("MT-006", kb_status_scoped,
                           {"kb_status_tenant_scoped": kb_status_scoped}, cases))

    invariant_defined = "validate_multi_tenant_settings" in tenant_utils
    invariant_called = "validate_multi_tenant_settings()" in main
    results.append(_result("MT-007", invariant_defined and invariant_called,
                           {"invariant_defined": invariant_defined, "startup_check": invariant_called}, cases))

    validation_defined = "def validate_tenant_id" in tenant_utils and "TENANT_ID_PATTERN" in tenant_utils
    validation_used = "validate_tenant_id" in milvus and "validate_tenant_id" in _source("app/utils/auth_store.py")
    results.append(_result("MT-008", validation_defined and validation_used,
                           {"validation_defined": validation_defined, "validation_used": validation_used}, cases))

    return {
        "experiment": "多租户强隔离边界",
        "phase": phase,
        "recorded_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "run_mode": "本地确定性代码契约与临时 SQLite 实验",
        "python": platform.python_version(),
        "model": "不适用",
        "external_service_called": False,
        "summary": {"passed": sum(item["passed"] for item in results), "total": len(results)},
        "results": results,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--phase", choices=("baseline", "fixed"), required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    report = run(args.phase)
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report["summary"], ensure_ascii=False))


if __name__ == "__main__":
    main()
