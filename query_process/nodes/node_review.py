# -*- coding: utf-8 -*-
"""复核节点（RoadMan 的"复核-修复"思想）：对 Agent 生成的行程做自检。

两级检查：
1. 程序化检查（确定性，零成本）：行程里每个 place 是否出现在证据池文本中
   —— 防止规划师"编造资料里没有的景点"（幻觉的第一现场）；
2. LLM 复核（一次调用）：时间安排是否合理、有没有明显的路线倒错。

返回 {"pass": bool, "issues": [...], "place_check": {...}}；不合格由 planner
带着 issues 重算一次 plan_itinerary（修复闭环），重算结果不再二次复核（防死循环）。
"""
import json
from typing import Dict, List

from app.core.llm_client import chat_json_detailed
from app.core.logger import logger

REVIEW_PROMPT = """你是旅游行程质检员。请检查【行程JSON】是否合格：

检查项：
1. 每天的 time_slots 是否为空或过少（少于 2 个为不合格）；
2. 时间安排是否合理（如 09:00 出发前不该有 18:00 的活动、同一天行程是否过载）；
3. 是否存在明显路线倒错（同一天上午在城市A下午在相距极远的城市B且无交通说明）。

只输出 JSON：{"pass": true/false, "issues": ["问题1", "问题2"]}

【行程JSON】
{itinerary}
"""


def _check_places_in_evidence(itinerary: dict, evidence: List[str]) -> Dict:
    """程序化检查：行程中的 place 是否有证据支撑（子串匹配证据池）。"""
    evidence_text = "\n".join(evidence)
    places, missing = [], []
    for day in itinerary.get("days", []):
        for slot in day.get("time_slots", []):
            place = str(slot.get("place", "")).strip()
            if place and place not in places:
                places.append(place)
    for p in places:
        if p not in evidence_text and p != "资料未提及":
            missing.append(p)
    covered = len(places) - len(missing)
    ratio = round(covered / len(places), 4) if places else 1.0
    return {"places": places, "missing": missing, "evidence_ratio": ratio}


def review_itinerary(itinerary: dict, evidence: List[str]) -> Dict:
    """复核行程：程序化 place 检查 + LLM 合理性检查，返回裁决结果。"""
    issues: List[str] = []

    # ---- 1. 程序化：place 证据覆盖率（<80% 判不合格）----
    place_check = _check_places_in_evidence(itinerary, evidence)
    if place_check["places"] and place_check["evidence_ratio"] < 0.8:
        issues.append(f"以下地点在知识库/联网资料中未找到出处，疑似编造：{'、'.join(place_check['missing'])}")

    # ---- 2. LLM：时间与路线合理性 ----
    llm_pass, llm_issues = True, []
    try:
        raw, _usage = chat_json_detailed(
            REVIEW_PROMPT.replace("{itinerary}", json.dumps(itinerary, ensure_ascii=False)[:3000])
        )
        raw = raw.strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
        data = json.loads(raw)
        llm_pass = bool(data.get("pass", True))
        llm_issues = [str(x)[:120] for x in (data.get("issues") or [])][:5]
    except Exception as e:  # noqa: BLE001 —— 复核失败不阻断（放行并记录）
        logger.warning("复核 LLM 调用失败，默认放行：{}", e)
        llm_pass = True

    issues.extend(llm_issues)
    passed = (not issues) and llm_pass
    result = {"pass": passed, "issues": issues, "place_check": {
        "evidence_ratio": place_check["evidence_ratio"], "missing": place_check["missing"]}}
    logger.info("行程复核：pass={} issues={}", passed, issues)
    return result
