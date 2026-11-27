# -*- coding: utf-8 -*-
"""RAG/Agent 失败归因：先定位故障阶段，再决定改 Prompt、检索还是规划逻辑。

线上诊断只使用可观察信号，不假装知道“标准答案”；离线评测拥有 expected_docs
等标注时，才能进一步区分召回漏失、融合/重排丢失和生成不忠实。
"""
from __future__ import annotations

from typing import Iterable


def _doc_names(rows: Iterable[dict]) -> list[str]:
    """从召回、融合或上下文条目中提取去重后的文档名。"""
    names: list[str] = []
    for row in rows or []:
        metadata = row.get("metadata") or {}
        name = str(metadata.get("file_title", "")).strip()
        if name and name not in names:
            names.append(name)
    return names


def retrieval_snapshot(state: dict) -> dict:
    """生成不含正文的检索健康快照，可安全写入请求 Trace。"""
    dense = state.get("dense_hits") or []
    hyde = state.get("hyde_hits") or []
    web = state.get("web_hits") or []
    fused = state.get("fused") or []
    context = state.get("context") or []
    top_score = max((float(row.get("rerank_score", 0) or 0) for row in context), default=0.0)

    if state.get("clarify_question"):
        stage, status = "routing", "clarification_required"
    elif not dense and not hyde and not web:
        stage, status = "retrieval", "all_routes_empty"
    elif not fused:
        stage, status = "fusion", "fusion_empty"
    elif not context:
        stage, status = "rerank", "rerank_empty"
    else:
        stage, status = "retrieval", "healthy"

    return {
        "stage": stage,
        "status": status,
        "route_counts": {"hybrid": len(dense), "hyde": len(hyde), "web": len(web)},
        "fused_count": len(fused),
        "context_count": len(context),
        "citation_count": len(state.get("citations") or []),
        "top_rerank_score": round(top_score, 4),
    }


def diagnose_rag_case(result: dict, item: dict) -> dict:
    """利用评测标注给 bad case 归因，并给出下一步排查动作。"""
    expected_behavior = item.get("expected_behavior", "answer")
    actual_behavior = result.get("behavior", "error")
    expected_docs = set(item.get("expected_docs") or [])
    candidate_docs = set(result.get("candidate_docs") or [])
    context_docs = set(result.get("context_docs") or [])
    cited_docs = set(result.get("cited_docs") or [])

    if actual_behavior == "error":
        return _diagnosis("execution", "pipeline_error", "链路抛出异常", "先查看异常与阶段 Trace，不要先改 Prompt")
    if expected_behavior == "clarify" and actual_behavior != "clarify":
        return _diagnosis("routing", "clarification_missed", "需要澄清但链路继续回答", "检查主体确认阈值与条件边")
    expected_names = item.get("expected_item_names") or []
    if expected_names and result.get("rewrite_ok") is False:
        return _diagnosis("rewrite", "query_rewrite_error", "改写结果没有保留标注主体", "检查历史窗口、改写 Prompt 和规则降级")
    if expected_docs and not (expected_docs & candidate_docs):
        return _diagnosis("retrieval", "retrieval_miss", "所有召回候选均未包含标注文档", "检查数据入库、查询改写、过滤条件和各路召回")
    if expected_docs and (expected_docs & candidate_docs) and not (expected_docs & context_docs):
        return _diagnosis("rerank", "fusion_or_rerank_drop", "候选中存在标注文档，但最终上下文丢失", "检查 RRF 排名、重排分数和动态截断阈值")
    if result.get("faithfulness") is not None and float(result["faithfulness"]) < 0.6:
        return _diagnosis("generation", "generation_unsupported", "上下文已提供，但答案存在无证据断言", "检查生成守卫与回答 Prompt，再分析模型输出")
    if result.get("citation_precision") is not None and float(result["citation_precision"]) < 0.5:
        detail = "答案引用与标注文档不一致" if cited_docs else "答案没有输出可追溯引用"
        return _diagnosis("citation", "citation_mismatch", detail, "使用服务端引用而不是让模型自由生成来源")
    if not result.get("behavior_correct", True):
        return _diagnosis("policy", "behavior_or_policy_error", "实际行为与评测预期不一致", "检查路由、拒答和降级策略")
    return _diagnosis("none", "not_a_bad_case", "未发现满足规则的失败信号", "无需处理")


def diagnose_agent_case(row: dict) -> dict:
    """根据 Agent 运行指标区分工具、证据和约束规划问题。"""
    reason = str(row.get("fallback_reason", ""))
    if reason in {"tool_timeout", "agent_failed_or_exhausted"}:
        return _diagnosis("tool", "agent_tool_failure", f"Agent 降级原因：{reason}", "检查具体工具状态、超时和降级日志")
    if reason in {"repeated_tool_call", "no_progress", "tool_call_budget_exceeded", "max_rounds_exceeded"}:
        return _diagnosis("planning", "agent_planning_divergence", f"Agent 未收敛：{reason}", "检查工具轨迹和规划策略，不要只增加轮数")
    if row.get("evidence_pass") is False:
        return _diagnosis("evidence", "agent_evidence_gap", "行程地点证据覆盖不足", "补充检索或减少无证据地点")
    failed = [name for name in ("days_pass", "destination_pass", "budget_pass") if row.get(name) is False]
    if failed:
        return _diagnosis("planning", "agent_constraint_violation", f"未满足约束：{', '.join(failed)}", "优先修复确定性约束求解与复核")
    if row.get("review_pass") is False:
        return _diagnosis("review", "agent_review_failed", "行程复核未通过", "查看 review issues 和未核验项")
    return _diagnosis("none", "not_a_bad_case", "未发现满足规则的失败信号", "无需处理")


def _diagnosis(stage: str, failure_type: str, evidence: str, next_action: str) -> dict:
    """统一归因结构，便于 JSON 统计和 Markdown 展示。"""
    return {
        "stage": stage,
        "failure_type": failure_type,
        "evidence": evidence,
        "next_action": next_action,
    }
