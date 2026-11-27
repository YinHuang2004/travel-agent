# -*- coding: utf-8 -*-
"""旅行规划槽位抽取与确定性完整性检查。"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Optional

from app.conf.settings import settings


_CN_NUM = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
           "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


@dataclass
class TripRequirements:
    origin: str = ""
    destination: str = ""
    start_date: str = ""
    days: int = 0
    adults: int = 0
    children: int = 0
    seniors: int = 0
    budget: Optional[float] = None
    currency: str = "CNY"
    transport_preference: str = ""
    hotel_level: str = ""
    preferences: list[str] = field(default_factory=list)
    hard_constraints: list[str] = field(default_factory=list)

    def travelers_text(self) -> str:
        """把非零人数槽位格式化为规划提示词可直接使用的中文。"""
        parts = []
        if self.adults:
            parts.append(f"{self.adults}位成人")
        if self.children:
            parts.append(f"{self.children}位儿童")
        if self.seniors:
            parts.append(f"{self.seniors}位老人")
        return "、".join(parts)

    def missing_required(self) -> list[str]:
        """返回执行规划前必须补齐的槽位，不把偏好等软约束列为必填。"""
        missing = []
        if not self.origin:
            missing.append("出发地")
        if not self.destination:
            missing.append("目的地")
        if not self.start_date:
            missing.append("出发日期")
        if self.days <= 0:
            missing.append("行程天数")
        if self.adults + self.children + self.seniors <= 0:
            missing.append("出行人数（成人/儿童/老人）")
        if self.budget is None or self.budget <= 0:
            missing.append("总预算和币种")
        return missing

    def to_dict(self) -> dict:
        """序列化槽位，并附带派生的人数文本和缺失字段清单。"""
        data = asdict(self)
        data["travelers"] = self.travelers_text()
        data["missing_required"] = self.missing_required()
        return data


def _number(raw: str) -> int:
    """解析规则支持范围内的阿拉伯数字或一到十中文数字。"""
    if raw.isdigit():
        return int(raw)
    return _CN_NUM.get(raw, 0)


def _budget_from(value_text: str, unit: str, currency: str) -> tuple[float, str]:
    """把预算数字和万/千/k 单位换算成数值与币种。"""
    value = float(value_text)
    normalized = (unit or "").lower()
    if normalized == "万":
        value *= 10000
    elif normalized in ("千", "k"):
        value *= 1000
    cur = "USD" if (currency or "").upper() in ("美元", "USD") else "CNY"
    return value, cur


def _extract_budget(text: str) -> tuple[Optional[float], str]:
    """从文本抽取总预算与币种，支持“8000元”“预算8000”“预算大概8k”“8k预算”“2万预算”等表达。"""
    # 数字在前、币种单位结尾（如“8000元”“总预算8000元”）。
    match = re.search(
        r"(?:总?预算(?:为|是|约|控制在|大概)?\s*)?[¥￥]?\s*(\d+(?:\.\d+)?)\s*(万|千|[kK])?\s*(元|人民币|RMB|美元|USD)",
        text, re.I)
    if match:
        return _budget_from(match.group(1), match.group(2), match.group(3))
    # “预算 8000 / 预算大概8k”：预算词在前，单位可选。
    match = re.search(
        r"(?:总?预算|预算)(?:为|是|约|控制在|大概|差不多)?\s*[¥￥]?\s*(\d+(?:\.\d+)?)\s*(万|千|[kK])?",
        text, re.I)
    if match:
        return _budget_from(match.group(1), match.group(2), "")
    # “8k预算 / 2万预算”：预算词在后，必须带万/千/k 单位，避免把普通数字误判成预算。
    match = re.search(
        r"(\d+(?:\.\d+)?)\s*(万|千|[kK])\s*(?:元|人民币|RMB)?\s*(?:左右|以内|上下)?\s*(?:的)?预算",
        text, re.I)
    if match:
        return _budget_from(match.group(1), match.group(2), "")
    return None, "CNY"


def extract_trip_requirements(query: str, history: list | None = None,
                              llm_data: dict | None = None) -> TripRequirements:
    """从本轮+最近用户历史抽取槽位；LLM 结果只补空，不覆盖确定性规则。"""
    history_text = " ".join(
        str(row.get("content", "")) for row in (history or [])[-8:] if row.get("role") == "user"
    )
    text = f"{history_text} {query}".strip()
    llm_data = llm_data or {}
    req = TripRequirements()

    origin_match = re.search(r"从\s*([\u4e00-\u9fa5A-Za-z]{2,12}?)(?:出发|前往|去|到)", text)
    if origin_match:
        req.origin = origin_match.group(1)

    for city in settings.DESTINATIONS:
        if city in text:
            req.destination = city
    if not req.destination:
        destination_match = re.search(
            r"(?:去|到|前往)\s*([\u4e00-\u9fa5A-Za-z]{2,12}?)(?=\s*(?:旅游|旅行|游玩|玩|出差|[，。！？,.!?]|$))",
            text,
        )
        if destination_match:
            candidate = destination_match.group(1).strip()
            if candidate not in {"哪里", "哪儿", "一个地方", "某个地方", "一个城市", "某个城市"}:
                req.destination = candidate
    if not req.destination:
        req.destination = str(llm_data.get("destination") or llm_data.get("city") or "").strip()

    day_match = re.search(r"(\d{1,2}|[一二两三四五六七八九十])\s*天", text)
    if day_match:
        req.days = _number(day_match.group(1))
    else:
        req.days = int(llm_data.get("days", 0) or 0)

    date_patterns = [
        r"(20\d{2}[-/.年]\d{1,2}[-/.月]\d{1,2}日?)",
        r"(\d{1,2}月\d{1,2}日)",
        r"(今天|明天|后天|本周末|这周末|下周末|下周|国庆|春节|五一)",
    ]
    for pattern in date_patterns:
        match = re.search(pattern, text)
        if match:
            req.start_date = match.group(1)
            break

    group = re.search(r"(\d+)\s*大(?:人)?\s*(\d+)\s*小", text)
    if group:
        req.adults, req.children = int(group.group(1)), int(group.group(2))
    else:
        adult = re.search(r"(\d+)\s*(?:位|个)?成人", text)
        child = re.search(r"(\d+)\s*(?:位|个)?(?:儿童|孩子|小孩)", text)
        senior = re.search(r"(\d+)\s*(?:位|个)?(?:老人|老年人)", text)
        req.adults = int(adult.group(1)) if adult else 0
        req.children = int(child.group(1)) if child else 0
        req.seniors = int(senior.group(1)) if senior else 0
        if not (req.adults or req.children or req.seniors):
            # 口语人数表达：“2个人”“两个人”“我们 3 位”。“个/位”量词可省略或被空格分隔。
            people = re.search(r"(\d+|[一二两三四五六七八九十])\s*(?:位|个)?\s*(?:人|位)", text)
            if people:
                req.adults = _number(people.group(1))

    budget, budget_currency = _extract_budget(text)
    if budget:
        req.budget = budget
        req.currency = budget_currency

    for keyword in ("高铁", "飞机", "自驾", "公共交通", "打车", "步行优先"):
        if keyword in text:
            req.transport_preference = keyword
            break
    hotel = re.search(r"(青旅|经济型|舒适型|三星|四星|五星|豪华|亲子酒店|民宿)", text)
    if hotel:
        req.hotel_level = hotel.group(1)
    for keyword in ("亲子", "美食", "人文", "自然", "摄影", "购物", "轻松", "小众"):
        if keyword in text and keyword not in req.preferences:
            req.preferences.append(keyword)
    for keyword in ("无障碍", "轮椅", "素食", "清真", "过敏", "不吃辣", "低强度", "不能爬山"):
        if keyword in text and keyword not in req.hard_constraints:
            req.hard_constraints.append(keyword)

    # LLM 只用于规则未识别时补空，避免模型结果覆盖用户明确数字。
    req.origin = req.origin or str(llm_data.get("origin", "")).strip()
    req.start_date = req.start_date or str(llm_data.get("start_date", "")).strip()
    if req.budget is None and llm_data.get("budget"):
        try:
            req.budget = float(llm_data["budget"])
        except (TypeError, ValueError):
            pass
    return req


def clarification_for(missing: list[str], destination: str = "") -> str:
    """模型或检索不可用时的渐进式兜底：先给方向，再追问关键约束。"""
    place = destination or "这个目的地"
    return (
        f"可以，先按第一次去{place}给你一个大众版参考：优先从城市代表性地标、"
        "本地美食和一条周边特色路线中选择；如果安排 2～3 天，通常可以用一天认识核心城区、"
        "一天体验最感兴趣的主题，再留半天到一天机动。这个只是选方向，不是最终可执行行程。\n\n"
        "为了下一步把路线、交通和预算算得更贴合，你先告诉我两组信息就行："
        "① 从哪里出发、准备什么时候去和大概玩几天；② 几个人、预算大概在哪个范围。"
        f"目前还缺少：{'、'.join(missing)}。偏好可以之后再慢慢补。"
    )
