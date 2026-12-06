# -*- coding: utf-8 -*-
"""基于地图的确定性事实核验（复核增强层）。

三项校验：
1. 城市归属：POI 所在城市/省份与目标城市比对，识别跨城市、同名景点误匹配；
2. 营业时间：slot 时间是否落在 POI 营业区间（支持跨午夜）；
3. 相邻点车程：同日相邻地点的驾车时长是否超过排期时间差，识别"瞬移"安排。

降级纪律：地图未启用或调用失败时，本层不产生任何 issue，相关项统一进入
unverified——事实核验是增强信息而非主安全门，宁可标注"未验证"也不做误判。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Dict, List, Optional, Tuple

from app.clients import amap_client
from app.conf.settings import settings
from app.core.logger import logger

# 车程超过排期时间差该容差分钟数才判定不可行，避免边界抖动误报。
_TRANSIT_TOLERANCE_MINUTES = 5
# 交通连接段与占位词不做 POI 核验。
_PLACE_SKIP_MARKERS = ("—", "→", "–", "->", "资料未提及")
_TIME_RE = re.compile(r"([01]?\d|2[0-3]):([0-5]\d)")
# 分隔符覆盖半角连字符、en dash、em dash、波浪线与中文"至"（opentime2 多用 en dash）。
_HOURS_RE = re.compile(r"(\d{1,2}):(\d{2})\s*[-–—~至]\s*(\d{1,2}):(\d{2})")
_WEEKDAY_CN = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
# 日期范围（01/01-05/17）与单个特殊日期（05/18）前缀。
_DATE_RANGE_RE = re.compile(r"(\d{1,2})/(\d{1,2})\s*[-–—]\s*(\d{1,2})/(\d{1,2})")
_DATE_SINGLE_RE = re.compile(r"(?<!\d)(\d{1,2})/(\d{1,2})(?!\d)")
# 节假日关键词 -> 归一化名称；用关键词匹配以兼容"清明节/劳动节/国庆节"等带"节"写法。
_HOLIDAY_KEYWORDS = {
    "元旦": "元旦", "春节": "春节", "清明": "清明", "劳动": "劳动",
    "端午": "端午", "中秋": "中秋", "国庆": "国庆",
}


@dataclass
class FactCheckResult:
    available: bool = False
    issues: List[str] = field(default_factory=list)
    verified: List[str] = field(default_factory=list)
    unverified: List[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "available": self.available,
            "issues": list(self.issues),
            "verified": list(self.verified),
            "unverified": list(self.unverified),
        }


def _collect_places(itinerary: dict) -> List[str]:
    """按出现顺序收集去重后的具体地点，跳过交通连接段。"""
    places: List[str] = []
    for day in itinerary.get("days", []):
        for slot in day.get("time_slots") or []:
            place = str(slot.get("place", "")).strip()
            if not place or any(marker in place for marker in _PLACE_SKIP_MARKERS):
                continue
            if place not in places:
                places.append(place)
    return places


def _to_minutes(hhmm: str) -> Optional[int]:
    match = _TIME_RE.fullmatch(str(hhmm).strip())
    if not match:
        return None
    return int(match.group(1)) * 60 + int(match.group(2))


def _parse_business_hours(business_time: str) -> List[Tuple[int, int]]:
    """从营业描述中提取所有 (开门分钟, 关门分钟) 区间；无法提取返回空列表。"""
    intervals: List[Tuple[int, int]] = []
    for match in _HOURS_RE.finditer(str(business_time)):
        opening = int(match.group(1)) * 60 + int(match.group(2))
        closing = int(match.group(3)) * 60 + int(match.group(4))
        intervals.append((opening, closing))
    return intervals


def _within_hours(minutes: int, intervals: List[Tuple[int, int]]) -> bool:
    for opening, closing in intervals:
        if closing > opening and opening <= minutes <= closing:
            return True
        if closing <= opening and (minutes >= opening or minutes <= closing):
            # 跨午夜区间，如 20:00-02:00。
            return True
    return False


def _weekday_id(token: str) -> int:
    return _WEEKDAY_CN.index(token.replace("天", "日"))


# 法定节假日公历区间：农历节假日（春节/清明/端午/中秋）公历每年变动，
# 依据国务院放假通知按年维护；年份不在表中时不臆断，相关规则直接不生效。
_HOLIDAY_DATES: Dict[int, Dict[str, List[Tuple[Tuple[int, int], Tuple[int, int]]]]] = {
    2025: {
        "元旦": [((1, 1), (1, 1))],
        "春节": [((1, 28), (2, 4))],
        "清明": [((4, 4), (4, 6))],
        "劳动": [((5, 1), (5, 5))],
        "端午": [((5, 31), (6, 2))],
        "中秋": [((10, 1), (10, 8))],   # 2025 中秋与国庆连休
        "国庆": [((10, 1), (10, 8))],
    },
    2026: {
        "元旦": [((1, 1), (1, 3))],
        "春节": [((2, 15), (2, 23))],
        "清明": [((4, 4), (4, 6))],
        "劳动": [((5, 1), (5, 5))],
        "端午": [((6, 19), (6, 21))],
        "中秋": [((9, 25), (9, 27))],
        "国庆": [((10, 1), (10, 7))],
    },
    2027: {
        "元旦": [((1, 1), (1, 3))],
        "春节": [((2, 5), (2, 13))],
        "清明": [((4, 3), (4, 5))],
        "劳动": [((5, 1), (5, 5))],
        "端午": [((6, 9), (6, 9))],
        "中秋": [((9, 15), (9, 15))],
        "国庆": [((10, 1), (10, 7))],
    },
}


@dataclass
class ScheduleRule:
    """单条营业规则：适用条件（星期/日期区间/节假日）+ 动作（闭馆或时段）。"""
    closed: bool
    intervals: List[Tuple[int, int]]
    weekdays: Optional[set] = None
    date_start: Optional[Tuple[int, int]] = None
    date_end: Optional[Tuple[int, int]] = None
    holidays: Optional[set] = None
    special: bool = False       # 带日期/节假日条件的特殊规则，匹配时优先于普通星期规则


def _parse_weekdays(text: str) -> Optional[set]:
    """解析"周一"、"周二–周四"、"周二–周四, 周日"等星期条件；无星期返回 None。"""
    parts = re.findall(r"周[一二三四五六日天](?:\s*[-–—至]\s*周[一二三四五六日天])?", str(text))
    if not parts:
        return None
    result: set = set()
    for part in parts:
        ids = [_weekday_id(token) for token in re.findall(r"周[一二三四五六日天]", part)]
        if len(ids) == 2:
            result.update(range(ids[0], ids[1] + 1))
        else:
            result.add(ids[0])
    return result


def _parse_holidays(text: str) -> Optional[set]:
    """提取片段中出现的节假日归一化名称。"""
    found = {name for key, name in _HOLIDAY_KEYWORDS.items() if key in str(text)}
    return found or None


def _parse_rule(fragment: str) -> Optional[ScheduleRule]:
    """把单个分号片段解析为一条规则。"""
    date_start = date_end = None
    range_match = _DATE_RANGE_RE.search(fragment)
    if range_match:
        date_start = (int(range_match.group(1)), int(range_match.group(2)))
        date_end = (int(range_match.group(3)), int(range_match.group(4)))
    else:
        single_match = _DATE_SINGLE_RE.search(fragment)
        if single_match:
            date_start = date_end = (int(single_match.group(1)), int(single_match.group(2)))
    weekdays = _parse_weekdays(fragment)
    holidays = _parse_holidays(fragment)
    closed = ("全天不开放" in fragment) or ("全天关闭" in fragment)
    intervals = [] if closed else _parse_business_hours(fragment)
    if not closed and not intervals and weekdays is None:
        return None
    return ScheduleRule(
        closed=closed, intervals=intervals, weekdays=weekdays,
        date_start=date_start, date_end=date_end, holidays=holidays,
        special=(date_start is not None) or (holidays is not None),
    )


def _parse_schedule(text: str) -> List[ScheduleRule]:
    """按分号拆分整段营业描述，解析出全部规则。"""
    rules: List[ScheduleRule] = []
    for fragment in re.split(r"[;；]", str(text)):
        rule = _parse_rule(fragment.strip())
        if rule is not None:
            rules.append(rule)
    return rules


def _date_of(date_str: str) -> Optional[date]:
    """绝对日期字符串 → date；相对/非法日期返回 None。"""
    try:
        return datetime.strptime(str(date_str), "%Y-%m-%d").date()
    except ValueError:
        return None


def _holidays_of(day: date) -> set:
    """返回该绝对日期命中的节假日名称集合；年份未维护时返回空集合。"""
    year_table = _HOLIDAY_DATES.get(day.year, {})
    md = (day.month, day.day)
    return {
        name for name, ranges in year_table.items()
        if any(start <= md <= end for start, end in ranges)
    }


def _rule_matches(rule: ScheduleRule, day: date) -> bool:
    """判断规则的日期/星期/节假日条件是否都满足。"""
    md = (day.month, day.day)
    if rule.date_start is not None and not (rule.date_start <= md <= rule.date_end):
        return False
    if rule.weekdays is not None and day.weekday() not in rule.weekdays:
        return False
    if rule.holidays is not None and not (rule.holidays & _holidays_of(day)):
        return False
    return True


def _evaluate_slot(rules: List[ScheduleRule], day: date,
                   minutes: Optional[int]) -> str:
    """对单个 slot 返回 inside/outside/closed/unknown。特殊规则优先于普通星期规则。"""
    matched = [rule for rule in rules if _rule_matches(rule, day)]
    if not matched:
        return "unknown"
    chosen = [rule for rule in matched if rule.special] or matched
    if any(rule.closed for rule in chosen):
        return "closed"
    intervals = [interval for rule in chosen for interval in rule.intervals]
    if not intervals or minutes is None:
        return "unknown"
    return "inside" if _within_hours(minutes, intervals) else "outside"


def _region_norm(value: str) -> str:
    return re.sub(r"[\s市省自治区特别行政区壮族回族维吾尔]", "", str(value))


def _region_match(target: str, poi: dict) -> bool:
    """目标为城市时比 city，目标为省份（如云南）时回退比 province。"""
    target_n = _region_norm(target)
    candidates = [_region_norm(poi.get("city", "")), _region_norm(poi.get("province", ""))]
    return bool(
        target_n
        and any(c and (target_n in c or c in target_n) for c in candidates)
    )


def fact_check_itinerary(itinerary: dict, requirements: dict) -> FactCheckResult:
    """对完整行程执行地图事实核验；任何外部失败都降级为 unverified。"""
    result = FactCheckResult()
    places = _collect_places(itinerary)
    if not settings.AMAP_ENABLED:
        result.unverified.extend(places)
        return result

    target_city = str(
        requirements.get("destination")
        or itinerary.get("meta", {}).get("city", "")
    )
    poi_memo: Dict[str, Optional[dict]] = {}

    def resolve_poi(place: str) -> Optional[dict]:
        """同一地点只查询一次，异常或空结果都记 None 以便降级。"""
        if place not in poi_memo:
            try:
                rows = amap_client.search_poi(place, city=target_city)
            except amap_client.MapServiceError as exc:
                logger.warning("事实核验 POI 查询失败，降级 unverified：{} {}", place, exc)
                rows = []
            poi_memo[place] = rows[0] if rows else None
        return poi_memo[place]

    # ---- 1. 城市归属 + 2. 营业时间 ----
    # 记录每个地点对应的 (当天日期, slot)，闭馆日判断需要绝对日期算星期。
    slots_by_place: Dict[str, List[Tuple[str, dict]]] = {}
    for day in itinerary.get("days", []):
        day_date = str(day.get("date", ""))
        for slot in day.get("time_slots") or []:
            place = str(slot.get("place", "")).strip()
            if place in places:
                slots_by_place.setdefault(place, []).append((day_date, slot))

    for place in places:
        poi = resolve_poi(place)
        if poi is None:
            result.unverified.append(place)
            continue
        if not _region_match(target_city, poi):
            result.issues.append(
                f"{place} 归属地为 {poi.get('city') or poi.get('province')}，"
                f"与目标城市 {target_city} 不符，疑似跨城市误匹配"
            )
            continue
        business_text = poi.get("business_time", "")
        rules = _parse_schedule(business_text)
        if not rules:
            # 没有任何可用营业规则（如开放街区）：不臆断，标 unverified。
            result.unverified.append(f"{place} 营业时间")
            continue
        outside = []
        for day_date, slot in slots_by_place.get(place, []):
            slot_time = str(slot.get("time", ""))
            minutes = _to_minutes(slot_time)
            day = _date_of(day_date)
            if day is None:
                continue  # 相对日期无法做日期/节假日判断，不臆断
            status = _evaluate_slot(rules, day, minutes)
            if status == "closed":
                outside.append(f"{slot_time}(闭馆日)")
            elif status == "outside":
                outside.append(slot_time)
        if outside:
            result.issues.append(
                f"{place} 营业时间为 {business_text}，"
                f"排期 {('、'.join(outside))} 不满足营业要求"
            )
        else:
            result.verified.append(place)

    # ---- 3. 相邻点车程 ----
    for day in itinerary.get("days", []):
        slots = day.get("time_slots") or []
        for previous, current in zip(slots, slots[1:]):
            p_place = str(previous.get("place", "")).strip()
            c_place = str(current.get("place", "")).strip()
            p_min = _to_minutes(str(previous.get("time", "")))
            c_min = _to_minutes(str(current.get("time", "")))
            label = f"{p_place}→{c_place} 车程"
            if p_min is None or c_min is None or c_min <= p_min:
                continue
            p_poi, c_poi = resolve_poi(p_place), resolve_poi(c_place)
            if not p_poi or not c_poi or not p_poi.get("lng") or not c_poi.get("lng"):
                result.unverified.append(label)
                continue
            origin = f"{p_poi['lng']},{p_poi['lat']}"
            destination = f"{c_poi['lng']},{c_poi['lat']}"
            try:
                route = amap_client.driving(origin, destination)
            except amap_client.MapServiceError as exc:
                logger.warning("事实核验车程查询失败，降级 unverified：{} {}", label, exc)
                result.unverified.append(label)
                continue
            if route is None:
                result.unverified.append(label)
                continue
            drive_minutes = route["duration_s"] / 60
            gap = c_min - p_min
            if drive_minutes > gap + _TRANSIT_TOLERANCE_MINUTES:
                result.issues.append(
                    f"{p_place} 到 {c_place} 驾车约 {drive_minutes:.0f} 分钟，"
                    f"超过排期 {gap} 分钟，该安排不可行"
                )
            else:
                result.verified.append(label)

    result.available = True
    result.issues = list(dict.fromkeys(result.issues))
    result.verified = list(dict.fromkeys(result.verified))
    result.unverified = list(dict.fromkeys(result.unverified))
    return result
