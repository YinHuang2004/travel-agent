# -*- coding: utf-8 -*-
"""高德地图 Web 服务客户端（外部系统适配层）。

提供三个事实核验能力：地理编码、POI 关键字搜索（含营业时间）、驾车路线（距离/时长）。

有限免费配额下的保护机制：
1. 响应按"接口 + 规范化参数"持久化到 ``AMAP_CACHE_DIR``，缓存命中不发起任何 HTTP；
2. 每日真实调用次数写入 ``usage.json``，超过 ``AMAP_DAILY_CALL_LIMIT`` 直接拒绝调用；
3. 权限/配额类业务错误码不重试，网络异常最多重试一次，避免无效消耗。
"""
from __future__ import annotations

import hashlib
import json
import os
from datetime import date
from typing import Dict, List, Optional

import httpx

from app.conf.settings import settings
from app.core.cache import FileCache
from app.core.logger import logger

# 权限、配额、平台绑定不符等永久性错误：禁止重试，避免在无效 Key 上反复消耗配额。
_NON_RETRYABLE_CODES = frozenset({
    "10001",  # Key 不正确或过期
    "10003",  # 日访问量超限
    "10004",  # 单位时间访问量超限
    "10009",  # 请求 Key 与绑定平台不符
    "10019",  # 使用了不支持的 https
    "10020", "10021",  # 安全码 / 数字签名相关
    "10044", "10045",  # 域名 / IP 白名单
})


class MapServiceError(RuntimeError):
    """地图服务不可用。调用方据此把事实核验降级为 unverified，而不是阻断主链路。"""


# ---------------------------------------------------------------- 缓存与配额

def _ensure_dir() -> None:
    os.makedirs(settings.AMAP_CACHE_DIR, exist_ok=True)


# 统一走缓存层：文件实现 + TTL + 容量治理；未来换 Redis 只需替换此实例。
_cache = FileCache(
    settings.AMAP_CACHE_DIR,
    max_entries=settings.AMAP_CACHE_MAX_ENTRIES,
    default_ttl=settings.AMAP_CACHE_TTL_SECONDS,
)


def _build_cache_key(endpoint: str, params: Dict) -> str:
    # Key 本身不参与缓存键：更换 Key 不影响地理数据，剔除后旧缓存可继续复用。
    public_params = {k: v for k, v in params.items() if k != "key"}
    canonical = json.dumps(public_params, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(f"{endpoint}\n{canonical}".encode("utf-8")).hexdigest()


def _read_usage() -> Dict:
    """读取当日真实调用计数；文件缺失或跨天时自动归零。"""
    _ensure_dir()
    today = date.today().isoformat()
    path = os.path.join(settings.AMAP_CACHE_DIR, "usage.json")
    if not os.path.exists(path):
        return {"date": today, "calls": 0}
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError):
        return {"date": today, "calls": 0}
    if data.get("date") != today:
        return {"date": today, "calls": 0}
    return data


def _write_usage(data: Dict) -> None:
    _ensure_dir()
    with open(os.path.join(settings.AMAP_CACHE_DIR, "usage.json"), "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def _record_call() -> None:
    usage = _read_usage()
    usage["calls"] = int(usage.get("calls", 0)) + 1
    _write_usage(usage)


def _guard_quota() -> None:
    """真实调用前的软护栏：达到每日上限即拒绝，防止调试死循环烧配额。"""
    usage = _read_usage()
    if int(usage.get("calls", 0)) >= settings.AMAP_DAILY_CALL_LIMIT:
        raise MapServiceError(
            f"地图真实调用已达每日软上限 {settings.AMAP_DAILY_CALL_LIMIT}，"
            "请改用本地缓存或在 .env 调高 AMAP_DAILY_CALL_LIMIT"
        )


# ---------------------------------------------------------------- 统一请求

def _request(endpoint: str, params: Dict, *, force_refresh: bool = False) -> Dict:
    """缓存优先 → 配额护栏 → 最多一次网络重试，返回高德原始响应。"""
    if not settings.AMAP_ENABLED or not settings.AMAP_API_KEY:
        raise MapServiceError("地图核验未启用或缺少 AMAP_API_KEY")

    cache_key = _build_cache_key(endpoint, params)
    if not force_refresh:
        cached = _cache.get(cache_key)
        if cached is not None:
            logger.debug("高德缓存命中：{} {}", endpoint, cache_key[:8])
            return cached

    full_params = {"key": settings.AMAP_API_KEY, **params}
    url = f"{settings.AMAP_BASE}{endpoint}"
    last_err: Optional[Exception] = None
    for attempt in range(2):  # 网络异常最多重试 1 次
        _guard_quota()
        try:
            resp = httpx.get(url, params=full_params, timeout=settings.AMAP_HTTP_TIMEOUT)
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:  # noqa: BLE001 —— 网络层异常：允许一次重试
            last_err = exc
            logger.warning("高德请求网络异常（第 {} 次）：{}", attempt + 1, exc)
            continue
        # 高德 HTTP 恒为 200，业务成败看 status / infocode。
        if str(data.get("status")) != "1":
            infocode = str(data.get("infocode", ""))
            if infocode in _NON_RETRYABLE_CODES:
                raise MapServiceError(
                    f"高德永久性错误 infocode={infocode} info={data.get('info')}"
                )
            last_err = MapServiceError(
                f"高德业务失败 infocode={infocode} info={data.get('info')}"
            )
            continue
        _cache.set(cache_key, data)
        _record_call()
        logger.info("高德真实调用成功：{}（今日累计 {} 次）",
                    endpoint, _read_usage()["calls"])
        return data

    raise MapServiceError(f"高德请求两次均失败：{last_err}")


# ---------------------------------------------------------------- 对外能力

def geocode(address: str, city: str = "") -> Optional[Dict]:
    """地址 → 坐标与行政区划；未查到时返回 None，调用方按 unverified 处理。"""
    params: Dict = {"address": address}
    if city:
        params["city"] = city
    data = _request("/geocode/geo", params)
    rows = data.get("geocodes") or []
    if not rows:
        return None
    row = rows[0]
    lng, lat = (str(row.get("location", "")).split(",", 1) + ["", ""])[:2]
    return {
        "formatted_address": row.get("formatted_address", ""),
        "lng": lng,
        "lat": lat,
        "province": row.get("province", ""),
        "city": row.get("city", ""),
        "district": row.get("district", ""),
        "adcode": str(row.get("adcode", "")),
        "citycode": str(row.get("citycode", "")),
    }


def search_poi(keywords: str, city: str = "") -> List[Dict]:
    """POI 关键字搜索（extensions=all 才返回 business_time），用于营业时间与城市归属核验。"""
    params: Dict = {"keywords": keywords, "extensions": "all", "offset": 10, "page": 1}
    if city:
        params["city"] = city
        params["citylimit"] = "true"
    data = _request("/place/text", params)
    result = []
    for poi in data.get("pois") or []:
        lng, lat = (str(poi.get("location", "")).split(",", 1) + ["", ""])[:2]
        biz_ext = poi.get("biz_ext") or {}
        # 实测顶层 business_time 普遍为空，真实营业时间文本在 biz_ext.opentime2。
        business_time = biz_ext.get("opentime2", "") or poi.get("business_time", "")
        result.append({
            "name": poi.get("name", ""),
            "lng": lng,
            "lat": lat,
            "province": poi.get("pname", ""),
            "city": poi.get("cityname", ""),
            "district": poi.get("adname", ""),
            "address": poi.get("address", ""),
            "business_time": business_time,
            "type": poi.get("type", ""),
        })
    return result


def driving(origin: str, destination: str) -> Optional[Dict]:
    """驾车路线，入参为 "经度,纬度"；返回距离（米）与时长（秒），无路径返回 None。"""
    data = _request("/direction/driving",
                    {"origin": origin, "destination": destination})
    paths = (data.get("route") or {}).get("paths") or []
    if not paths:
        return None
    path = paths[0]
    return {
        "distance_m": int(float(path.get("distance", 0))),
        "duration_s": int(float(path.get("duration", 0))),
        "strategy": str(path.get("strategy", "")),
    }
