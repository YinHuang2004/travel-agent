# -*- coding: utf-8 -*-
"""意图启发式、槽位正则与草案构造的回归测试（固化 11-26 / 12-03 核心改动）。"""
import json

from query_process.nodes import node_planner
from query_process.nodes.node_answer import _INTERNAL_PROCESS_RE
from query_process.trip_requirements import extract_trip_requirements


# ---------- 意图分类：要素组合启发式 ----------

def test_constraint_combo_routes_statement_to_plan():
    """纯陈述式出行要素组合（无规划动词）必须进 Agent 链。"""
    result = node_planner.classify_intent("从武汉去北海，3人、8k预算、三天，天气不好就换天走", [])
    assert result["intent"] == "plan"
    assert result["by"] == "regex_plan"
    assert result["requirements"]["destination"] == "北海"
    assert result["requirements"]["origin"] == "武汉"
    assert result["requirements"]["budget"] == 8000
    assert result["requirements"]["days"] == 3


def test_transport_only_query_stays_qa(monkeypatch):
    """出发地+目的地齐备但无天数/预算/人数 → 不触发启发式，落 LLM 分类判 qa。"""
    monkeypatch.setattr("app.core.llm_client.chat_json_detailed",
                        lambda *a, **k: ('{"intent":"qa"}', None))
    result = node_planner.classify_intent("从三亚到厦门需要多久", [])
    assert result["intent"] == "qa"


def test_plan_regex_variants_hit_fast_path():
    """快捷问题四条文案必须命中正则快路径（零 LLM 分类延迟）。"""
    for query in ("帮我规划一个三日游", "这周末从南宁出发，安排个两天短途",
                  "1月1日带 1 个孩子出发玩三天，安排行程",
                  "两个人预算 6000 元，帮我推荐个目的地并安排行程"):
        result = node_planner.classify_intent(query, [])
        assert result["intent"] == "plan", query
        assert result["by"].startswith("regex"), query


# ---------- 预算抽取：三模式 ----------

def test_budget_extraction_variants():
    cases = {
        "大概8k预算": 8000,
        "预算 8000 元": 8000,
        "预算大概8k": 8000,
        "2万预算": 20000,
        "两个人预算 6000 元": 6000,
        "预算8000": 8000,
        "总预算1万美元": None,  # 币种断言单独做
    }
    for text, expected in cases.items():
        req = extract_trip_requirements(text)
        if expected is None:
            assert req.budget == 10000 and req.currency == "USD", text
        else:
            assert req.budget == expected and req.currency == "CNY", text


def test_budget_extraction_rejects_plain_numbers():
    """无预算语境的普通数字（如"3 天"）不得误判为预算。"""
    assert extract_trip_requirements("玩3天").budget is None


# ---------- 人数抽取：量词与中文数字 ----------

def test_people_extraction_variants():
    cases = {"我大概2个人，从桂林出发": 2, "两个人去大理": 2, "我们 3 个人想去成都": 3,
             "带 1 个孩子出发": 0}  # "1 个孩子"走儿童分支，成人兜底不触发
    for text, expected in cases.items():
        req = extract_trip_requirements(text)
        assert req.adults == expected, text


def test_child_slot_untouched_by_people_fallback():
    req = extract_trip_requirements("带 1 个孩子出发玩三天")
    assert req.children == 1 and req.adults == 0


# ---------- 草案构造与工具参数 ----------

def test_build_draft_requirements_fills_only_empty_slots():
    """假设只填空槽；missing_required 保留用户真实缺口（用于末尾追问）。"""
    result = node_planner._build_draft_requirements({
        "destination": "厦门", "days": 0, "adults": 0, "children": 0, "seniors": 0,
        "origin": "", "budget": None, "missing_required": ["出发地", "行程天数"],
    })
    assert result["origin"] == "待确认"
    assert result["days"] == 3
    assert result["travelers"] == "2位成人"
    assert result["budget"] == 0
    assert result["assumptions"]
    assert result["missing_required"] == ["出发地", "行程天数"]


def test_build_draft_requirements_never_overrides_user_values():
    result = node_planner._build_draft_requirements({
        "destination": "厦门", "days": 5, "adults": 4, "budget": 9000, "origin": "上海",
    })
    assert result["days"] == 5 and result["adults"] == 4
    assert result["budget"] == 9000 and result["origin"] == "上海"
    assert "默认" not in result["assumptions"]


def test_itinerary_tool_args_joins_preference_list():
    args = json.loads(node_planner._itinerary_tool_args({
        "destination": "北海", "days": 3, "preferences": ["海鲜", "看海豚"],
        "budget": 8000, "origin": "武汉",
    }))
    assert args["preferences"] == "海鲜、看海豚"
    assert args["budget"] == 8000 and args["days"] == 3


def test_itinerary_tool_args_appends_review_issues():
    args = json.loads(node_planner._itinerary_tool_args(
        {"destination": "北海", "days": 3, "preferences": "亲子"},
        extra_preferences="注意规避以下问题：超预算"))
    assert "亲子" in args["preferences"] and "注意规避以下问题" in args["preferences"]


# ---------- 公开答案清洗：内部叙述正则收紧 ----------

def test_internal_process_regex_keeps_normal_advice():
    """正常建议里偶然出现"检索/知识库/攻略"字样不得整段误杀。"""
    normal = "你可以在各大攻略平台进一步查找美食推荐，出发前再检索一次最新营业时间。"
    assert not _INTERNAL_PROCESS_RE.search(normal)


def test_internal_process_regex_still_catches_meta_narration():
    """真正的实现叙述（描述系统内部工作方式）必须被清除。"""
    for text in ("根据检索结果，三亚湾酒店性价比高。", "我刚检索了知识库里的攻略。",
                 "工具调用已完成，以下是我的行程建议。"):
        assert _INTERNAL_PROCESS_RE.search(text), text
