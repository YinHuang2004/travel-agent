# -*- coding: utf-8 -*-
"""接口限流测试：分桶键（用户/IP）与超限 429 行为。

注意：slowapi 按被装饰函数名注册 limit，测试 app 只构建一次（module 级 fixture），
避免重复定义同名函数导致同一端点累积多条 limit。
"""
import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded

from app.web.deps import create_access_token
from app.web.rate_limit import limiter, rate_limit_key


@pytest.fixture(scope="module")
def client():
    app = FastAPI()
    app.state.limiter = limiter

    @app.get("/who")
    def who(request: Request):
        return {"key": rate_limit_key(request)}

    @app.get("/limited")
    @limiter.limit("2/minute")
    def limited(request: Request):
        return {"ok": True}

    app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
    return TestClient(app)


def test_rate_limit_key_falls_back_to_client_ip(client):
    limiter.reset()
    resp = client.get("/who", headers={"X-Forwarded-For": "1.2.3.4"})
    assert resp.json()["key"] == "ip:1.2.3.4"


def test_rate_limit_key_uses_authenticated_user_id(client, monkeypatch):
    monkeypatch.setattr("app.web.deps.settings.JWT_SECRET", "test-secret" * 4)
    limiter.reset()
    user = {"id": 42, "username": "tester", "role": "user", "tenant_id": "default"}
    token = create_access_token(user)
    resp = client.get("/who", headers={"Authorization": f"Bearer {token}"})
    assert resp.json()["key"] == "user:42"


def test_endpoint_returns_429_after_threshold(client):
    limiter.reset()
    assert client.get("/limited").status_code == 200
    assert client.get("/limited").status_code == 200
    assert client.get("/limited").status_code == 429
