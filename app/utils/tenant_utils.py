# -*- coding: utf-8 -*-
"""多租户安全边界：租户标识校验与启动配置不变量。"""
from __future__ import annotations

import re

TENANT_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


class TenantIsolationError(RuntimeError):
    """无法可靠执行租户隔离时抛出；调用方必须 fail-closed。"""


def validate_tenant_id(tenant_id: str) -> str:
    """返回规范租户 ID；拒绝路径穿越、空白和可注入过滤表达式的字符。"""
    value = str(tenant_id or "").strip()
    if not TENANT_ID_PATTERN.fullmatch(value):
        raise ValueError("tenant_id 必须为 1～64 位字母、数字、下划线或连字符，且以字母或数字开头")
    return value


def validate_multi_tenant_settings() -> None:
    """启动前校验租户与认证安全不变量。"""
    from app.conf.settings import settings

    validate_tenant_id(settings.DEFAULT_TENANT)
    if settings.MULTI_TENANT_ENABLED and not settings.AUTH_ENABLED:
        raise RuntimeError("MULTI_TENANT_ENABLED=1 时必须同时设置 AUTH_ENABLED=1")
    if settings.AUTH_ENABLED and len(settings.JWT_SECRET) < 32:
        raise RuntimeError("AUTH_ENABLED=1 时 JWT_SECRET 必须配置且长度不少于 32 个字符")
