# -*- coding: utf-8 -*-
"""JWT 签发/校验 + FastAPI 鉴权依赖 + CSRF(Origin) 校验（5.5-3 生产级方案）。

- 令牌：access（2h，HS256）+ refresh（7d，落库可吊销，见 auth_store）；
- 传输：httpOnly Cookie（浏览器主路径）+ Authorization: Bearer（CLI/评估脚本兼容路径）；
- 依赖：get_current_user（401 语义）/ require_admin（403 语义）；
- CSRF：SameSite=Strict 之外，对全部写操作校验 Origin / Sec-Fetch-Site（双保险）；
- AUTH_ENABLED=False：所有依赖直接放行匿名用户（行为与升级前一致）。
"""
import hashlib
import uuid
from datetime import datetime, timedelta
from typing import Dict, Optional

import jwt
from fastapi import Depends, HTTPException, Request, Response

from app.conf.settings import settings
from app.core.logger import logger
from app.utils import auth_store

ACCESS_COOKIE = "tr_access"
REFRESH_COOKIE = "tr_refresh"


# ==================== JWT 签发与校验 ====================

def _issue_token(user: Dict, token_type: str, expires_delta: timedelta) -> str:
    now = datetime.utcnow()
    payload = {
        "sub": str(user["id"]),
        "username": user["username"],
        "role": user["role"],
        "tenant_id": user.get("tenant_id") or settings.DEFAULT_TENANT,
        "type": token_type,
        "iat": now,
        "exp": now + expires_delta,
        "jti": uuid.uuid4().hex,
    }
    return jwt.encode(payload, settings.JWT_SECRET, algorithm=settings.JWT_ALGORITHM)


def create_access_token(user: Dict) -> str:
    return _issue_token(user, "access", timedelta(hours=settings.JWT_ACCESS_EXPIRE_HOURS))


def create_refresh_token(user: Dict) -> str:
    token = _issue_token(user, "refresh", timedelta(days=settings.JWT_REFRESH_EXPIRE_DAYS))
    auth_store.save_refresh_token(token, user["id"], datetime.now() + timedelta(days=settings.JWT_REFRESH_EXPIRE_DAYS))
    return token


def decode_token(token: str, expected_type: str = "access") -> Optional[Dict]:
    """解码并校验 JWT；失败/类型不符返回 None（不抛异常，由依赖层决定 401）。"""
    try:
        payload = jwt.decode(token, settings.JWT_SECRET, algorithms=[settings.JWT_ALGORITHM])
        if payload.get("type") != expected_type:
            return None
        return payload
    except Exception:  # noqa: BLE001 —— 过期/签名错误/格式错误统一 401
        return None


# ==================== Cookie 下发与清除 ====================

def set_auth_cookies(response: Response, access: str, refresh: str) -> None:
    """httpOnly Cookie 下发（HttpOnly + SameSite=Strict；Secure 由 COOKIE_SECURE 配置）。

    refresh cookie 路径限定 /api/auth（只在认证接口自动携带，缩小暴露面）。
    """
    common = {"httponly": True, "samesite": "strict", "secure": settings.COOKIE_SECURE}
    response.set_cookie(ACCESS_COOKIE, access, max_age=settings.JWT_ACCESS_EXPIRE_HOURS * 3600, path="/", **common)
    response.set_cookie(REFRESH_COOKIE, refresh, max_age=settings.JWT_REFRESH_EXPIRE_DAYS * 86400,
                        path="/api/auth", **common)


def clear_auth_cookies(response: Response) -> None:
    response.delete_cookie(ACCESS_COOKIE, path="/")
    response.delete_cookie(REFRESH_COOKIE, path="/api/auth")


# ==================== CSRF（cookie 方案必配） ====================

def check_csrf(request: Request) -> None:
    """写操作 CSRF 校验：Origin（若有）必须同源；Sec-Fetch-Site 不得为 cross-site。

    SameSite=Strict 已拦截绝大多数跨站携带，此处为双保险（对应任务书 5.5-3）。
    非浏览器客户端（CLI/curl）通常不带这两个头 → 放行（其鉴权靠 Bearer）。
    """
    if not settings.AUTH_ENABLED:
        return
    origin = request.headers.get("origin")
    if origin:
        host = request.headers.get("host", "")
        if host and not origin.endswith(host):
            raise HTTPException(403, "CSRF 校验失败：Origin 与站点不匹配")
    site = request.headers.get("sec-fetch-site")
    if site and site not in ("same-origin", "same-site", "none"):
        raise HTTPException(403, f"CSRF 校验失败：Sec-Fetch-Site={site}")


# ==================== FastAPI 依赖 ====================

def _extract_token(request: Request, cookie_name: str) -> Optional[str]:
    """取 token：优先 httpOnly cookie，兼容 Authorization: Bearer（CLI/脚本路径）。"""
    token = request.cookies.get(cookie_name)
    if token:
        return token
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return None


def get_current_user(request: Request) -> Dict:
    """鉴权依赖：AUTH 关闭 → 匿名放行（tenant=default）；开启 → 401/用户信息。"""
    if not settings.AUTH_ENABLED:
        return {"id": 0, "username": "anonymous", "role": "admin", "tenant_id": settings.DEFAULT_TENANT}
    token = _extract_token(request, ACCESS_COOKIE)
    payload = decode_token(token, "access") if token else None
    if not payload:
        raise HTTPException(401, "未认证或令牌已过期")
    return {"id": int(payload["sub"]), "username": payload["username"], "role": payload["role"],
            "tenant_id": payload.get("tenant_id", settings.DEFAULT_TENANT)}


def require_admin(user: Dict = Depends(get_current_user)) -> Dict:
    """管理员依赖：非 admin 角色 403（RBAC）。"""
    if user["role"] != "admin":
        raise HTTPException(403, "需要管理员权限")
    return user


def current_tenant(user: Dict = Depends(get_current_user)) -> str:
    """当前租户：多租户开关关闭时恒为 default（行级隔离只在开启后生效）。"""
    if not settings.MULTI_TENANT_ENABLED:
        return settings.DEFAULT_TENANT
    return user.get("tenant_id") or settings.DEFAULT_TENANT


def get_optional_user(request: Request) -> Optional[Dict]:
    """可选鉴权（推荐接口等）：有合法 token 就带上，没有也不 401。"""
    try:
        return get_current_user(request)
    except HTTPException:
        return None
