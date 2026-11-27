# -*- coding: utf-8 -*-
"""离线执行用户/管理员权限边界 Case Base，不调用模型或外部服务。"""
from __future__ import annotations

import argparse
import json
import platform
import sys
import tempfile
from datetime import datetime
from pathlib import Path

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from app.conf.settings import BASE_DIR, settings
from app.utils import auth_store
from app.web import auth_routes
from app.web.deps import require_admin


CASE_BASE = Path(BASE_DIR) / "data" / "eval" / "rbac_case_base.jsonl"
LOGIN_PAGE = Path(BASE_DIR) / "app" / "web" / "frontend" / "src" / "pages" / "LoginPage.vue"
ROUTER = Path(BASE_DIR) / "app" / "web" / "frontend" / "src" / "router.js"


def _load_cases() -> dict[str, dict]:
    return {
        row["id"]: row
        for row in (
            json.loads(line)
            for line in CASE_BASE.read_text(encoding="utf-8").splitlines()
            if line.strip()
        )
    }


def _make_app() -> FastAPI:
    app = FastAPI()
    app.include_router(auth_routes.router)

    @app.get("/api/admin/probe")
    def admin_probe(_user: dict = Depends(require_admin)) -> dict:
        return {"ok": True}

    return app


def _login(client: TestClient, username: str, password: str) -> None:
    response = client.post("/api/auth/login", json={"username": username, "password": password})
    if response.status_code != 200:
        raise RuntimeError(f"测试账号登录失败：{username} status={response.status_code}")


def run(phase: str) -> dict:
    cases = _load_cases()
    old_values = {
        "AUTH_ENABLED": settings.AUTH_ENABLED,
        "AUTH_DB_PATH": settings.AUTH_DB_PATH,
        "JWT_SECRET": settings.JWT_SECRET,
    }
    results = []

    with tempfile.TemporaryDirectory(prefix="travel-rbac-") as temp_dir:
        settings.AUTH_ENABLED = True
        settings.AUTH_DB_PATH = str(Path(temp_dir) / "auth.db")
        settings.JWT_SECRET = "rbac-lab-only-secret-at-least-32-bytes"
        if auth_store._conn is not None:
            auth_store._conn.close()
            auth_store._conn = None

        app = _make_app()

        public_admin = TestClient(app)
        register_admin = public_admin.post(
            "/api/auth/register",
            json={"username": "case_admin", "password": "case-password", "role": "admin"},
        )
        registered_role = register_admin.json().get("role") if register_admin.status_code == 200 else None
        admin_probe_status = None
        if register_admin.status_code == 200:
            _login(public_admin, "case_admin", "case-password")
            admin_probe_status = public_admin.get("/api/admin/probe").status_code
        passed = registered_role == "user" and admin_probe_status == 403
        results.append({
            "case_id": "RBAC-001", "passed": passed,
            "actual": {"register_status": register_admin.status_code, "registered_role": registered_role,
                       "admin_probe_status": admin_probe_status},
            "failure_criteria": cases["RBAC-001"]["failure_criteria"],
        })

        user_client = TestClient(app)
        user_client.post(
            "/api/auth/register",
            json={"username": "case_user", "password": "case-password", "role": "user"},
        )
        _login(user_client, "case_user", "case-password")
        user_status = user_client.get("/api/admin/probe").status_code
        results.append({
            "case_id": "RBAC-002", "passed": user_status == 403,
            "actual": {"admin_probe_status": user_status},
            "failure_criteria": cases["RBAC-002"]["failure_criteria"],
        })

        auth_store.create_user("trusted_admin", "case-password", role="admin")
        trusted_admin = TestClient(app)
        _login(trusted_admin, "trusted_admin", "case-password")
        trusted_status = trusted_admin.get("/api/admin/probe").status_code
        results.append({
            "case_id": "RBAC-003", "passed": trusted_status == 200,
            "actual": {"admin_probe_status": trusted_status},
            "failure_criteria": cases["RBAC-003"]["failure_criteria"],
        })

        router_source = ROUTER.read_text(encoding="utf-8")
        has_admin_meta = "requiresRole: 'admin'" in router_source
        has_guard = "router.beforeEach" in router_source and "to.meta.requiresRole" in router_source
        results.append({
            "case_id": "RBAC-004", "passed": has_admin_meta and has_guard,
            "actual": {"admin_route_meta": has_admin_meta, "global_role_guard": has_guard},
            "failure_criteria": cases["RBAC-004"]["failure_criteria"],
        })

        login_source = LOGIN_PAGE.read_text(encoding="utf-8")
        has_public_admin_option = 'value="admin"' in login_source
        results.append({
            "case_id": "RBAC-005", "passed": not has_public_admin_option,
            "actual": {"public_admin_option": has_public_admin_option},
            "failure_criteria": cases["RBAC-005"]["failure_criteria"],
        })

        if auth_store._conn is not None:
            auth_store._conn.close()
            auth_store._conn = None

    settings.AUTH_ENABLED = old_values["AUTH_ENABLED"]
    settings.AUTH_DB_PATH = old_values["AUTH_DB_PATH"]
    settings.JWT_SECRET = old_values["JWT_SECRET"]

    return {
        "experiment": "用户/管理员 RBAC 权限边界",
        "phase": phase,
        "recorded_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "run_mode": "本地确定性接口与静态契约实验",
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
