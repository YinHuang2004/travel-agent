"""CSRF Origin 策略回归测试。"""

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from app.conf.settings import settings
from app.web.deps import check_csrf


def _request(*, origin: str = "", host: str = "127.0.0.1:8200",
             site: str = "same-origin", cookie: str = "") -> Request:
    headers = [(b"host", host.encode())]
    if origin:
        headers.append((b"origin", origin.encode()))
    if site:
        headers.append((b"sec-fetch-site", site.encode()))
    if cookie:
        headers.append((b"cookie", cookie.encode()))
    return Request({
        "type": "http",
        "method": "POST",
        "scheme": "http",
        "path": "/api/chat",
        "query_string": b"",
        "headers": headers,
        "server": ("127.0.0.1", 8200),
        "client": ("127.0.0.1", 50000),
    })


@pytest.fixture(autouse=True)
def _csrf_settings(monkeypatch):
    monkeypatch.setattr(settings, "AUTH_ENABLED", True)
    monkeypatch.setattr(settings, "TRUSTED_ORIGINS", (
        "http://127.0.0.1:5173",
        "http://localhost:5173",
        "http://127.0.0.1:8200",
    ))


def test_vite_proxy_origin_is_allowed_even_when_backend_host_differs():
    check_csrf(_request(origin="http://localhost:5173", host="127.0.0.1:8200"))


@pytest.mark.parametrize("origin", [
    "http://evil.example.com",
    "http://evil-127.0.0.1:8200",
    "http://127.0.0.1:9999",
])
def test_untrusted_origin_is_rejected_by_exact_match(origin):
    with pytest.raises(HTTPException) as exc:
        check_csrf(_request(origin=origin))
    assert exc.value.status_code == 403
    assert exc.value.detail == "CSRF 校验失败：Origin 不可信"


def test_cookie_authenticated_write_without_origin_is_rejected():
    with pytest.raises(HTTPException) as exc:
        check_csrf(_request(origin="", cookie="tr_access=token"))
    assert exc.value.status_code == 403
    assert exc.value.detail == "CSRF 校验失败：缺少 Origin"


def test_originless_bearer_client_remains_compatible():
    check_csrf(_request(origin="", site=""))


def test_cross_site_fetch_metadata_is_rejected_after_origin_check():
    with pytest.raises(HTTPException) as exc:
        check_csrf(_request(origin="http://127.0.0.1:5173", site="cross-site"))
    assert exc.value.status_code == 403
    assert exc.value.detail == "CSRF 校验失败：Sec-Fetch-Site=cross-site"
