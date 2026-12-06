# -*- coding: utf-8 -*-
"""接口级限流：基于 slowapi，按"已认证用户 / 客户端 IP"分桶。

- 已认证请求解析 access token 取用户 ID 作为桶键，未认证回退到客户端 IP；
- 各端点按敏感度在路由上用装饰器显式声明阈值，超限统一抛 429；
- 默认内存存储，单进程即可工作；多副本水平扩展时需把 Limiter 的 storage_uri
  指向 Redis，否则每个副本各自计数、限流上限会按副本数放大。
"""
from fastapi import Request
from slowapi import Limiter

from app.conf.settings import settings
from app.web.deps import ACCESS_COOKIE, decode_token


def client_ip(request: Request) -> str:
    """取客户端真实 IP；服务部署在 Nginx 等反代后时读取 X-Forwarded-For 首段。"""
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def rate_limit_key(request: Request) -> str:
    """分桶键：能解析出合法 access token 就按用户 ID，否则按客户端 IP。"""
    token = request.cookies.get(ACCESS_COOKIE)
    if not token:
        auth = request.headers.get("authorization", "")
        if auth.lower().startswith("bearer "):
            token = auth[7:].strip()
    payload = decode_token(token, "access") if token else None
    if payload:
        return f"user:{payload.get('sub')}"
    return f"ip:{client_ip(request)}"


limiter = Limiter(key_func=rate_limit_key, enabled=settings.RATE_LIMIT_ENABLED)
