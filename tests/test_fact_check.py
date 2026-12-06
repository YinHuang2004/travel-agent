# -*- coding: utf-8 -*-
"""地图事实核验单测：mock amap_client，不产生任何真实调用。"""
import pytest

from app.clients import amap_client
from app.conf.settings import settings
from query_process.nodes.fact_check import fact_check_itinerary

REQUIREMENTS = {"destination": "成都", "days": 1, "budget": 2000}


def _itinerary(first_time="10:00", second_time="13:00"):
    return {
        "days": [
            {
                "day": 1, "date": "2026-12-10",
                "time_slots": [
                    {"time": first_time, "place": "锦里古街", "activity": "逛古街"},
                    {"time": second_time, "place": "宽窄巷子", "activity": "逛巷子"},
                ],
            }
        ],
        "budget_summary": {"total": 1000, "currency": "CNY"},
        "meta": {"city": "成都", "days": 1},
    }


def _poi(name, lng="104.04", lat="30.64", city="成都市",
         province="四川省", business_time="09:00-22:00"):
    return {"name": name, "lng": lng, "lat": lat, "city": city,
            "province": province, "business_time": business_time}


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setattr(settings, "AMAP_ENABLED", True)
    return monkeypatch


def _patch(monkeypatch, poi_map=None, route_duration=600, raises=False):
    # 显式 None 判断：空字典表示"所有 POI 都查不到"，不能被 or 回退成默认值。
    if poi_map is None:
        poi_map = {
            "锦里古街": _poi("锦里古街"),
            "宽窄巷子": _poi("宽窄巷子", lng="104.06", lat="30.67"),
        }

    def fake_search(keywords, city=""):
        if raises:
            raise amap_client.MapServiceError("quota exceeded")
        return [poi_map[keywords]] if keywords in poi_map else []

    def fake_driving(origin, destination):
        return {"distance_m": 3000, "duration_s": route_duration, "strategy": "0"}

    monkeypatch.setattr(amap_client, "search_poi", fake_search)
    monkeypatch.setattr(amap_client, "driving", fake_driving)


def test_all_pass(enabled, monkeypatch):
    _patch(monkeypatch)
    result = fact_check_itinerary(_itinerary(), REQUIREMENTS)

    assert result.available is True
    assert result.issues == []
    assert "锦里古街" in result.verified
    assert "宽窄巷子" in result.verified
    assert "锦里古街→宽窄巷子 车程" in result.verified


def test_city_mismatch(enabled, monkeypatch):
    _patch(monkeypatch, poi_map={
        "锦里古街": _poi("锦里古街", city="西安市", province="陕西省"),
        "宽窄巷子": _poi("宽窄巷子", lng="104.06", lat="30.67"),
    })
    result = fact_check_itinerary(_itinerary(), REQUIREMENTS)

    assert any("跨城市误匹配" in issue for issue in result.issues)
    assert "锦里古街" not in result.verified


def test_outside_business_hours(enabled, monkeypatch):
    _patch(monkeypatch, poi_map={
        "锦里古街": _poi("锦里古街", business_time="14:00-18:00"),
        "宽窄巷子": _poi("宽窄巷子", lng="104.06", lat="30.67"),
    })
    result = fact_check_itinerary(_itinerary(), REQUIREMENTS)

    assert any("营业" in issue and "锦里古街" in issue for issue in result.issues)


def test_cross_midnight_hours(enabled, monkeypatch):
    _patch(monkeypatch, poi_map={
        "锦里古街": _poi("锦里古街", business_time="20:00-02:00"),
        "宽窄巷子": _poi("宽窄巷子", lng="104.06", lat="30.67"),
    })
    # 21:00 落在跨午夜营业区间内；车程默认 10 分钟，gap 仍充足。
    result = fact_check_itinerary(_itinerary(first_time="21:00"), REQUIREMENTS)

    assert "锦里古街" in result.verified
    assert result.issues == []


def test_drive_infeasible(enabled, monkeypatch):
    # 车程 200 分钟，排期 gap=180，超过 185 容差阈值。
    _patch(monkeypatch, route_duration=12000)
    result = fact_check_itinerary(_itinerary(), REQUIREMENTS)

    assert any("不可行" in issue for issue in result.issues)


def test_poi_not_found_degrades(enabled, monkeypatch):
    _patch(monkeypatch, poi_map={})  # 所有 POI 均查不到
    result = fact_check_itinerary(_itinerary(), REQUIREMENTS)

    assert result.issues == []
    assert "锦里古街" in result.unverified
    assert "宽窄巷子" in result.unverified


def test_service_error_degrades(enabled, monkeypatch):
    _patch(monkeypatch, raises=True)
    result = fact_check_itinerary(_itinerary(), REQUIREMENTS)

    assert result.issues == []
    assert "锦里古街" in result.unverified


def test_missing_business_time_degrades(enabled, monkeypatch):
    _patch(monkeypatch, poi_map={
        "锦里古街": _poi("锦里古街", business_time=""),
        "宽窄巷子": _poi("宽窄巷子", lng="104.06", lat="30.67"),
    })
    result = fact_check_itinerary(_itinerary(), REQUIREMENTS)

    assert result.issues == []
    assert "锦里古街 营业时间" in result.unverified


def test_disabled_returns_unverified(monkeypatch):
    monkeypatch.setattr(settings, "AMAP_ENABLED", False)
    result = fact_check_itinerary(_itinerary(), REQUIREMENTS)

    assert result.available is False
    assert result.issues == []
    assert "锦里古街" in result.unverified
    assert "宽窄巷子" in result.unverified


def test_endash_hours_pass(enabled, monkeypatch):
    # opentime2 风格使用 en dash 分隔，验证正则可解析且时间点通过。
    _patch(monkeypatch, poi_map={
        "锦里古街": _poi("锦里古街", business_time="09:00–22:00"),
        "宽窄巷子": _poi("宽窄巷子", lng="104.05", lat="30.66"),
    })
    result = fact_check_itinerary(_itinerary(), REQUIREMENTS)

    assert "锦里古街" in result.verified
    assert result.issues == []


def test_closed_weekday_issue(enabled, monkeypatch):
    from datetime import datetime, timedelta

    # 动态取本周一的绝对日期，保证测试稳定。
    monday = datetime.today() - timedelta(days=datetime.today().weekday())
    monday_str = monday.strftime("%Y-%m-%d")
    itinerary = {
        "days": [{
            "day": 1, "date": monday_str,
            "time_slots": [
                {"time": "10:00", "place": "成都博物馆", "activity": "参观"},
                {"time": "13:00", "place": "宽窄巷子", "activity": "逛"},
            ],
        }],
        "meta": {"city": "成都", "days": 1},
    }
    _patch(monkeypatch, poi_map={
        "成都博物馆": _poi(
            "成都博物馆", lng="104.06", lat="30.65",
            business_time="周二–周日 09:00–17:00开放；周一 全天不开放",
        ),
        "宽窄巷子": _poi("宽窄巷子", lng="104.05", lat="30.66"),
    })
    result = fact_check_itinerary(itinerary, REQUIREMENTS)

    assert any("闭馆日" in issue for issue in result.issues)
    assert "成都博物馆" not in result.verified


_RANGE_SCHEDULE = (
    "01/01-05/17 周一 全天不开放；"
    "05/18 09:00–17:00开放；"
    "05/19-12/31 周一 全天不开放"
)


def test_date_range_special_open_day_not_misclosed(enabled, monkeypatch):
    # 5/18 是周一但属于特殊开放日，不应被周一闭馆规则误判。
    itinerary = {
        "days": [{"day": 1, "date": "2026-05-18",
                  "time_slots": [{"time": "10:00", "place": "四川博物院", "activity": "参观"}]}],
        "meta": {"city": "成都"},
    }
    _patch(monkeypatch, poi_map={
        "四川博物院": _poi("四川博物院", lng="104.06", lat="30.65", business_time=_RANGE_SCHEDULE),
    })
    result = fact_check_itinerary(itinerary, REQUIREMENTS)
    assert "四川博物院" in result.verified
    assert result.issues == []


def test_date_range_normal_monday_closed(enabled, monkeypatch):
    # 普通周一 5/11 落在闭馆日期区间内，应判闭馆。
    itinerary = {
        "days": [{"day": 1, "date": "2026-05-11",
                  "time_slots": [{"time": "10:00", "place": "四川博物院", "activity": "参观"}]}],
        "meta": {"city": "成都"},
    }
    _patch(monkeypatch, poi_map={
        "四川博物院": _poi("四川博物院", lng="104.06", lat="30.65", business_time=_RANGE_SCHEDULE),
    })
    result = fact_check_itinerary(itinerary, REQUIREMENTS)
    assert any("闭馆日" in issue for issue in result.issues)
    assert "四川博物院" not in result.verified


def test_holiday_rule_overrides_weekday_closing(enabled, monkeypatch):
    # 10/5 周一在国庆假期，节假日规则优先使其开放。
    schedule = "周一 全天不开放；国庆节 09:00–17:00开放"
    itinerary = {
        "days": [{"day": 1, "date": "2026-10-05",
                  "time_slots": [{"time": "10:00", "place": "成都博物馆", "activity": "参观"}]}],
        "meta": {"city": "成都"},
    }
    _patch(monkeypatch, poi_map={
        "成都博物馆": _poi("成都博物馆", lng="104.06", lat="30.65", business_time=schedule),
    })
    result = fact_check_itinerary(itinerary, REQUIREMENTS)
    assert "成都博物馆" in result.verified
    assert result.issues == []


def test_holidays_of_and_unknown_year_degrades():
    from datetime import date as date_type
    from query_process.nodes.fact_check import _holidays_of
    assert "国庆" in _holidays_of(date_type(2026, 10, 1))
    assert "端午" in _holidays_of(date_type(2026, 6, 19))
    assert _holidays_of(date_type(2030, 10, 1)) == set()  # 未维护年份不臆断
