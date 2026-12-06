# -*- coding: utf-8 -*-
"""高德 client 单测：全程 mock HTTP，不产生任何真实 API 调用。"""
import json

import pytest

from app.clients import amap_client
from app.conf.settings import settings


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload

    def raise_for_status(self):
        return None


_GEO_PAYLOAD = {
    "status": "1", "info": "OK", "infocode": "10000",
    "geocodes": [{
        "formatted_address": "四川省成都市武侯区锦里",
        "location": "104.040000,30.640000",
        "province": "四川省", "city": "成都市", "district": "武侯区",
        "adcode": "510107", "citycode": "028",
    }],
}
_POI_PAYLOAD = {
    "status": "1", "infocode": "10000",
    "pois": [{
        "name": "锦里古街", "location": "104.040000,30.640000",
        "pname": "四川省", "cityname": "成都市", "adname": "武侯区",
        "address": "武侯祠大街", "business_time": "09:00-22:00",
        "type": "风景名胜;风景名胜相关",
    }],
}
_DRIVING_PAYLOAD = {
    "status": "1", "infocode": "10000",
    "route": {"paths": [{"distance": "12345", "duration": "1800", "strategy": "0"}]},
}


@pytest.fixture
def isolated(monkeypatch, tmp_path):
    """隔离缓存目录并启用 client，配额软上限设为 3。"""
    from app.core.cache import FileCache
    monkeypatch.setattr(settings, "AMAP_CACHE_DIR", str(tmp_path))
    # 模块级 _cache 在导入时已绑定真实目录，这里替换为指向 tmp_path 的实例，保证缓存隔离。
    monkeypatch.setattr(
        amap_client, "_cache",
        FileCache(str(tmp_path),
                  max_entries=settings.AMAP_CACHE_MAX_ENTRIES,
                  default_ttl=settings.AMAP_CACHE_TTL_SECONDS),
    )
    monkeypatch.setattr(settings, "AMAP_ENABLED", True)
    monkeypatch.setattr(settings, "AMAP_API_KEY", "test-key")
    monkeypatch.setattr(settings, "AMAP_DAILY_CALL_LIMIT", 3)
    return tmp_path


def _patch_http(monkeypatch, payload, counter):
    def fake_get(url, params=None, timeout=None):
        counter["calls"] += 1
        return FakeResponse(payload)
    monkeypatch.setattr(amap_client.httpx, "get", fake_get)


def test_geocode_parses_and_caches(isolated, monkeypatch):
    counter = {"calls": 0}
    _patch_http(monkeypatch, _GEO_PAYLOAD, counter)

    first = amap_client.geocode("锦里", city="成都")
    assert first["lng"] == "104.040000"
    assert first["lat"] == "30.640000"
    assert first["district"] == "武侯区"
    assert first["adcode"] == "510107"

    # 第二次相同参数命中本地缓存：HTTP 不再发起。
    second = amap_client.geocode("锦里", city="成都")
    assert second == first
    assert counter["calls"] == 1


def test_search_poi_business_time(isolated, monkeypatch):
    counter = {"calls": 0}
    _patch_http(monkeypatch, _POI_PAYLOAD, counter)

    pois = amap_client.search_poi("锦里古街", city="成都")
    assert len(pois) == 1
    assert pois[0]["business_time"] == "09:00-22:00"
    assert pois[0]["city"] == "成都市"
    assert pois[0]["lng"] == "104.040000"


def test_driving_distance(isolated, monkeypatch):
    counter = {"calls": 0}
    _patch_http(monkeypatch, _DRIVING_PAYLOAD, counter)

    route = amap_client.driving("104.04,30.64", "104.07,30.66")
    assert route["distance_m"] == 12345
    assert route["duration_s"] == 1800


_POI_OPENTIME_PAYLOAD = {
    "status": "1", "infocode": "10000",
    "pois": [{
        "name": "成都博物馆", "location": "104.060000,30.650000",
        "pname": "四川省", "cityname": "成都市", "adname": "青羊区",
        "business_time": "",
        "biz_ext": {"opentime2": "周二–周日 09:00–17:00开放；周一 全天不开放"},
    }],
}


def test_search_poi_prefers_opentime2(isolated, monkeypatch):
    counter = {"calls": 0}
    _patch_http(monkeypatch, _POI_OPENTIME_PAYLOAD, counter)

    pois = amap_client.search_poi("成都博物馆", city="成都")
    assert "09:00–17:00" in pois[0]["business_time"]
    assert "全天不开放" in pois[0]["business_time"]


def test_quota_guard_blocks_without_http(isolated, monkeypatch):
    # 把当日计数直接写到软上限：随后调用必须被拦截且不发 HTTP。
    usage_path = isolated / "usage.json"
    usage_path.write_text(json.dumps({"date": amap_client.date.today().isoformat(),
                                      "calls": 3}), encoding="utf-8")
    counter = {"calls": 0}
    _patch_http(monkeypatch, _GEO_PAYLOAD, counter)

    with pytest.raises(amap_client.MapServiceError, match="软上限"):
        amap_client.geocode("锦里", city="成都")
    assert counter["calls"] == 0


def test_permanent_infocode_not_retried(isolated, monkeypatch):
    counter = {"calls": 0}
    _patch_http(monkeypatch,
                {"status": "0", "infocode": "10003", "info": "CUQPS_HAS_EXCEEDED_THE_LIMIT"},
                counter)

    with pytest.raises(amap_client.MapServiceError, match="10003"):
        amap_client.geocode("锦里", city="成都")
    # 配额类永久错误：只调用一次，绝不重试。
    assert counter["calls"] == 1


def test_network_error_retries_once(monkeypatch, isolated):
    counter = {"calls": 0}

    def fake_get(url, params=None, timeout=None):
        counter["calls"] += 1
        if counter["calls"] == 1:
            raise amap_client.httpx.ConnectError("connection reset")
        return FakeResponse(_GEO_PAYLOAD)

    monkeypatch.setattr(amap_client.httpx, "get", fake_get)
    result = amap_client.geocode("锦里", city="成都")
    assert result["adcode"] == "510107"
    assert counter["calls"] == 2


def test_disabled_raises(monkeypatch, isolated):
    monkeypatch.setattr(settings, "AMAP_ENABLED", False)
    with pytest.raises(amap_client.MapServiceError, match="未启用"):
        amap_client.geocode("锦里", city="成都")
