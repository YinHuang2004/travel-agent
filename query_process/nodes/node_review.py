# -*- coding: utf-8 -*-
"""行程复核：确定性约束优先，LLM 只补充语义质检，失败时不再放行。"""
import json
import re
from datetime import datetime, timedelta
from typing import Dict, List, Optional

from app.core.llm_client import chat_json_detailed
from app.core.logger import logger
from query_process.nodes.fact_check import fact_check_itinerary

REVIEW_PROMPT = """你是旅游行程质检员。请结合用户约束和证据检查行程。

重点检查：日期/天数、预算、同日路线顺序、交通时长、营业时间、目标城市、儿童/老人/无障碍/饮食硬约束。
证据没有坐标、营业时间或票价时，不得声称已经验证；应给出明确的待核验项。
只输出 JSON：{"pass": true/false, "issues": ["问题"], "unverified_items": ["待核验项"]}

【用户约束】
{requirements}

【证据】
{evidence}

【行程JSON】
{itinerary}
"""


def _normalize(value: str) -> str:
    """移除常见标点与空白，降低地点别名格式差异对证据匹配的影响。"""
    return re.sub(r"[\s·•，。、“”‘’（）()\-—_]", "", str(value)).lower()


def _check_places_in_evidence(itinerary: dict, evidence: List[str]) -> Dict:
    """规范化匹配地点并保留证据编号；避免简单原始子串造成大量误判。"""
    normalized_evidence = [_normalize(item) for item in evidence]
    places, missing, support = [], [], {}
    for day in itinerary.get("days", []):
        for slot in day.get("time_slots", []):
            place = str(slot.get("place", "")).strip()
            # 交通段（机场—机场、码头—岛这类连接性描述）天然无证据精确匹配，跳过证据校验。
            if place and place not in places and place != "资料未提及" \
                    and not any(sep in place for sep in ("—", "→", "–", "->")):
                places.append(place)
    for place in places:
        needle = _normalize(place)
        refs = [i + 1 for i, text in enumerate(normalized_evidence) if needle and needle in text]
        if refs:
            support[place] = refs
        else:
            missing.append(place)
    covered = len(places) - len(missing)
    return {
        "places": places,
        "missing": missing,
        "support": support,
        "evidence_ratio": round(covered / len(places), 4) if places else 1.0,
    }


def _deterministic_checks(itinerary: dict, requirements: dict, place_check: dict) -> List[str]:
    """检查无需模型即可判定的天数、时间、日期、证据覆盖与预算约束。"""
    issues: List[str] = []
    days = itinerary.get("days")
    if not isinstance(days, list) or not days:
        return ["行程缺少 days 或 days 为空"]

    expected_days = int(requirements.get("days", 0) or itinerary.get("meta", {}).get("days", 0) or 0)
    if expected_days and len(days) != expected_days:
        issues.append(f"行程天数为 {len(days)}，与需求 {expected_days} 天不一致")

    for index, day in enumerate(days, 1):
        slots = day.get("time_slots") or []
        if len(slots) < 2:
            issues.append(f"第{index}天安排少于2项，无法形成完整日程")
        previous = -1
        for slot in slots:
            raw_time = str(slot.get("time", ""))
            match = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", raw_time)
            if not match:
                issues.append(f"第{index}天存在无效时间：{raw_time or '空'}")
                continue
            minutes = int(match.group(1)) * 60 + int(match.group(2))
            if minutes < previous:
                issues.append(f"第{index}天时间顺序倒置：{raw_time}")
            previous = minutes

    # 明确日期时校验每天日期连续；相对日期由 LLM/用户后续确认，不伪造绝对日期。
    start_date = str(requirements.get("start_date", ""))
    normalized_start = start_date.replace("年", "-").replace("月", "-").replace("日", "").replace("/", "-").replace(".", "-")
    try:
        start = datetime.strptime(normalized_start, "%Y-%m-%d").date()
    except ValueError:
        start = None
    if start:
        for index, day in enumerate(days):
            actual = str(day.get("date", ""))
            expected = (start + timedelta(days=index)).isoformat()
            if actual != expected:
                issues.append(f"第{index + 1}天日期应为 {expected}，实际为 {actual or '空'}")

    if place_check["places"] and place_check["evidence_ratio"] < 0.8:
        issues.append(f"地点证据覆盖率仅 {place_check['evidence_ratio']:.0%}，缺少：{'、'.join(place_check['missing'])}")

    requested_budget = requirements.get("budget") or itinerary.get("meta", {}).get("budget")
    summary = itinerary.get("budget_summary") or {}
    total = summary.get("total")
    component_values = []
    for key, value in summary.items():
        if key in {"total", "currency"}:
            continue
        try:
            component_values.append(float(value))
        except (TypeError, ValueError):
            issues.append(f"预算分项 {key} 不是有效数字")
    if total not in (None, "") and component_values:
        try:
            total_value = float(total)
            component_sum = sum(component_values)
            if abs(total_value - component_sum) > max(1.0, total_value * 0.03):
                issues.append(f"预算分项合计 {component_sum:.2f} 与 total {total_value:.2f} 不一致")
        except (TypeError, ValueError):
            pass
    if requested_budget:
        if total in (None, ""):
            issues.append("缺少可计算的 budget_summary.total，无法验证是否超预算")
        else:
            try:
                if float(total) > float(requested_budget):
                    issues.append(f"预计总费用 {total} 超过预算 {requested_budget}")
            except (TypeError, ValueError):
                issues.append("budget_summary.total 不是有效数字")

    destination = str(requirements.get("destination") or itinerary.get("meta", {}).get("city", ""))
    if destination:
        evidence_text = _normalize("\n".join(str(x) for x in place_check.get("support", {})))
        if place_check["places"] and not evidence_text:
            issues.append(f"无法确认行程地点属于目标城市 {destination}")
    return list(dict.fromkeys(issues))


def review_itinerary(itinerary: dict, evidence: List[str],
                     requirements: Optional[dict] = None) -> Dict:
    """返回可审计裁决；复核服务不可用时 ``pass=False`` 并注明原因。"""
    requirements = requirements or itinerary.get("meta", {}) or {}
    place_check = _check_places_in_evidence(itinerary, evidence)
    issues = _deterministic_checks(itinerary, requirements, place_check)
    unverified = [str(x)[:160] for x in (itinerary.get("unverified_items") or [])][:10]
    reviewer_available = True

    try:
        raw, _usage = chat_json_detailed(
            REVIEW_PROMPT.replace("{requirements}", json.dumps(requirements, ensure_ascii=False)[:1600])
            .replace("{evidence}", "\n\n".join(evidence)[:5000])
            .replace("{itinerary}", json.dumps(itinerary, ensure_ascii=False)[:5000]),
            purpose="itinerary_review",
        )
        raw = raw.strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
        data = json.loads(raw)
        if not bool(data.get("pass", False)):
            issues.extend(str(x)[:160] for x in (data.get("issues") or [])[:8])
        unverified.extend(str(x)[:160] for x in (data.get("unverified_items") or [])[:8])
    except Exception as exc:  # fail closed：不能把“没复核”写成“已通过”
        reviewer_available = False
        issues.append(f"LLM复核不可用，结果未通过完整质检：{str(exc)[:100]}")
        logger.warning("复核 LLM 调用失败，标记为未通过：{}", exc)

    # 地图事实核验为增强层：未启用或外部失败时只产生 unverified，不产生误判 issue。
    fact = fact_check_itinerary(itinerary, requirements)
    issues.extend(fact.issues)
    unverified.extend(fact.unverified)

    issues = list(dict.fromkeys(issues))
    unverified = list(dict.fromkeys(unverified))
    passed = reviewer_available and not issues
    result = {
        "pass": passed,
        "reviewer_available": reviewer_available,
        "issues": issues,
        "unverified_items": unverified,
        "place_check": {
            "evidence_ratio": place_check["evidence_ratio"],
            "missing": place_check["missing"],
            "support": place_check["support"],
        },
        "fact_check": fact.as_dict(),
    }
    logger.info("行程复核：pass={} issues={} unverified={}", passed, issues, unverified)
    return result
