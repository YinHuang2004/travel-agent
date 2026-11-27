# -*- coding: utf-8 -*-
"""通过本机受信任命令创建管理员，避免公开注册接口承担角色授予职责。"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from app.utils import auth_store


def main() -> None:
    parser = argparse.ArgumentParser(description="创建乐享旅途管理员账号")
    parser.add_argument("--username", required=True, help="管理员用户名；多租户可使用 name@tenant")
    parser.add_argument("--tenant-id", default="", help="显式租户 ID；省略时按项目配置推导")
    args = parser.parse_args()

    if not 3 <= len(args.username) <= 32:
        raise SystemExit("用户名长度必须为 3～32 位")
    if auth_store.get_user(args.username):
        raise SystemExit(f"用户已存在，未做任何修改：{args.username}")

    password = os.getenv("TRAVEL_ADMIN_PASSWORD") or getpass.getpass("管理员密码：")
    if len(password) < 12:
        raise SystemExit("管理员密码至少需要 12 位")

    user = auth_store.create_user(args.username, password, role="admin", tenant_id=args.tenant_id)
    print(json.dumps({"ok": True, "username": user["username"], "role": user["role"],
                      "tenant_id": user["tenant_id"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
