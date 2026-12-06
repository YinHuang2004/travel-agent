# -*- coding: utf-8 -*-
"""认证路由：注册、登录、令牌刷新、退出和当前用户查询。

- 登录/刷新成功通过 Set-Cookie 下发 httpOnly 令牌（浏览器主路径）；
- 响应体同时返回 access token（CLI/评估脚本用 Bearer 兼容路径）；
- refresh 落库可吊销：logout 吊销 + 清 cookie；被吊销/过期的 refresh 一律 401；
- 登录失败限流：同账号 5 次失败锁 10 分钟（进程内，防公网暴力破解）。
"""
import threading
import time

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from app.conf.settings import settings
from app.core.logger import logger
from app.utils import auth_store
from app.web.deps import (ACCESS_COOKIE, REFRESH_COOKIE, check_csrf, clear_auth_cookies,
                          create_access_token, create_refresh_token, decode_token, get_current_user,
                          set_auth_cookies)
from app.web.rate_limit import limiter

router = APIRouter(prefix="/api/auth", tags=["auth"])

# ---- 登录失败限流（进程内；多副本部署时应改用共享存储或反代限流）----
_login_limit_lock = threading.Lock()
_login_failures: dict = {}          # username -> [fail_count, locked_until_epoch]
_LOGIN_MAX_FAILS = 5
_LOGIN_LOCK_SECONDS = 600


def _login_locked(username: str) -> int:
    """返回该账号剩余锁定秒数；未锁定返回 0。"""
    with _login_limit_lock:
        entry = _login_failures.get(username)
        if not entry:
            return 0
        fail_count, locked_until = entry
        remaining = int(locked_until - time.time())
        if remaining <= 0 and fail_count >= _LOGIN_MAX_FAILS:
            # 锁定期结束：清零重新计数
            _login_failures.pop(username, None)
            return 0
        return max(0, remaining)


def _register_login_failure(username: str) -> None:
    """记录一次登录失败；达到阈值即锁定。"""
    with _login_limit_lock:
        entry = _login_failures.setdefault(username, [0, 0.0])
        entry[0] += 1
        if entry[0] >= _LOGIN_MAX_FAILS:
            entry[1] = time.time() + _LOGIN_LOCK_SECONDS
            logger.warning("登录限流触发：{} 失败 {} 次，锁定 {} 秒", username, entry[0], _LOGIN_LOCK_SECONDS)


def _clear_login_failures(username: str) -> None:
    """登录成功后清零失败计数。"""
    with _login_limit_lock:
        _login_failures.pop(username, None)


class RegisterReq(BaseModel):
    # 兼容旧客户端：即使仍发送 role/tenant_id 也会被服务端忽略，不能参与授权。
    model_config = ConfigDict(extra="ignore")

    username: str = Field(min_length=3, max_length=32)
    password: str = Field(min_length=6, max_length=64)


class LoginReq(BaseModel):
    username: str
    password: str


@router.post("/register")
@limiter.limit(settings.RATE_LIMIT_AUTH)
def register(req: RegisterReq, response: Response, request: Request):
    """公开注册固定创建普通用户；管理员只能由服务端受信任初始化流程创建。"""
    check_csrf(request)
    if not settings.JWT_SECRET:
        raise HTTPException(500, "服务端未配置 JWT_SECRET，认证不可用")
    try:
        # 角色与租户均为服务端授权属性，绝不能信任公开请求中的同名字段。
        user = auth_store.create_user(
            req.username, req.password, role="user", tenant_id=settings.DEFAULT_TENANT,
        )
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "username": user["username"], "role": user["role"], "tenant_id": user["tenant_id"]}


@router.post("/login")
@limiter.limit(settings.RATE_LIMIT_LOGIN)
def login(req: LoginReq, response: Response, request: Request):
    """登录：校验密码 → 签发 access+refresh → httpOnly Cookie 下发。失败 5 次锁定 10 分钟。"""
    check_csrf(request)
    locked = _login_locked(req.username)
    if locked:
        raise HTTPException(429, f"登录失败次数过多，请 {max(1, locked // 60)} 分钟后再试")
    user = auth_store.authenticate(req.username, req.password)
    if not user:
        _register_login_failure(req.username)
        logger.warning("登录失败：{}", req.username)
        raise HTTPException(401, "用户名或密码错误")
    _clear_login_failures(req.username)
    access = create_access_token(user)
    refresh = create_refresh_token(user)
    set_auth_cookies(response, access, refresh)
    logger.info("登录成功：{} tenant={}", user["username"], user["tenant_id"])
    return {"ok": True, "access_token": access, "token_type": "bearer",
            "username": user["username"], "role": user["role"], "tenant_id": user["tenant_id"]}


@router.post("/refresh")
@limiter.limit(settings.RATE_LIMIT_AUTH)
def refresh(request: Request, response: Response):
    """刷新 access：校验 refresh cookie/Bearer（未过期且未吊销）→ 换发新 access + 新 refresh（旋转）。"""
    check_csrf(request)
    token = request.cookies.get(REFRESH_COOKIE)
    if not token:
        auth = request.headers.get("authorization", "")
        if auth.lower().startswith("bearer "):
            token = auth[7:].strip()
    if not token:
        raise HTTPException(401, "缺少 refresh token")
    payload = decode_token(token, "refresh")
    stored = auth_store.get_refresh_token(token) if payload else None
    if not payload or not stored:
        raise HTTPException(401, "refresh token 无效或已吊销")
    user = auth_store.get_user_by_id(int(payload["sub"]))
    if not user:
        raise HTTPException(401, "用户不存在")
    # 旋转：吊销旧 refresh，签发新 access+refresh（降低重放风险）
    auth_store.revoke_refresh_token(token)
    access = create_access_token(user)
    new_refresh = create_refresh_token(user)
    set_auth_cookies(response, access, new_refresh)
    return {"ok": True, "access_token": access, "token_type": "bearer"}


@router.post("/logout")
def logout(request: Request, response: Response):
    """退出：吊销 refresh（落库）+ 清除两个 cookie。"""
    check_csrf(request)
    token = request.cookies.get(REFRESH_COOKIE)
    if not token:
        auth = request.headers.get("authorization", "")
        if auth.lower().startswith("bearer "):
            token = auth[7:].strip()
    if token:
        auth_store.revoke_refresh_token(token)
    clear_auth_cookies(response)
    return {"ok": True}


@router.get("/me")
def me(user: dict = Depends(get_current_user)):
    """当前登录用户信息（前端登录态展示；AUTH 关闭时返回匿名）。"""
    return {"username": user["username"], "role": user["role"], "tenant_id": user.get("tenant_id", "")}
