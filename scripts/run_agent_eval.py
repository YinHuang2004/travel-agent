# -*- coding: utf-8 -*-
"""Agent 端到端评测：意图/槽位/工具循环/行程/复核/降级均在口径内。"""
from __future__ import annotations

import argparse
from collections import Counter
import json
import os
import statistics
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app.core.observability import trace_scope  # noqa: E402
from app.core.failure_diagnosis import diagnose_agent_case  # noqa: E402
from query_process.nodes.node_planner import route_and_plan  # noqa: E402
from scripts.run_eval import build_run_metadata  # noqa: E402

DEFAULT_SET = os.path.join(ROOT, "data", "eval", "agent_eval_set.jsonl")


def load_jsonl(path: str) -> list[dict]:
    """读取非空 JSONL 行，保留数据集顺序以便逐题复现。"""
    with open(path, encoding="utf-8") as file:
        return [json.loads(line) for line in file if line.strip()]


def score_case(item: dict, result: dict | None, latency_s: float, usage: dict) -> dict:
    """按样本期望模式计算补槽或规划成功条件，并保留原始运行指标。"""
    result = result or {"mode": "fallback", "metrics": {"fallback": True}}
    mode = result.get("mode", "fallback")
    itinerary = result.get("itinerary") or {}
    review = result.get("review") or {}
    metrics = result.get("metrics") or {}
    expected_mode = item["expected_mode"]
    row = {
        "qid": item["qid"], "expected_mode": expected_mode, "actual_mode": mode,
        "mode_correct": mode == expected_mode, "latency_s": round(latency_s, 3),
        "rounds": int(metrics.get("rounds", 0) or 0),
        "tool_calls": int(metrics.get("tool_calls", 0) or 0),
        "fallback": bool(metrics.get("fallback", mode == "fallback")),
        "fallback_reason": result.get("fallback_reason", ""),
        "review_pass": review.get("pass"),
        "evidence_ratio": (review.get("place_check") or {}).get("evidence_ratio"),
        "usage": usage,
        "missing_fields": result.get("missing_fields", []),
    }
    if expected_mode == "clarify":
        expected = set(item.get("expected_missing", []))
        actual = set(result.get("missing_fields", []))
        row["clarify_correct"] = mode == "clarify" and expected.issubset(actual)
        row["task_success"] = row["clarify_correct"]
        row["diagnosis"] = diagnose_agent_case(row) if not row["task_success"] else {
            "stage": "none", "failure_type": "not_a_bad_case",
            "evidence": "澄清行为符合预期", "next_action": "无需处理",
        }
        return row

    meta = itinerary.get("meta") or {}
    budget_summary = itinerary.get("budget_summary") or {}
    row["json_valid"] = bool(itinerary.get("days"))
    row["days_pass"] = len(itinerary.get("days") or []) == int(item.get("expected_days", 0))
    row["destination_pass"] = meta.get("city") == item.get("expected_destination")
    try:
        row["budget_pass"] = float(budget_summary.get("total")) <= float(item["max_budget"])
    except (TypeError, ValueError):
        row["budget_pass"] = False
    row["evidence_pass"] = float(row["evidence_ratio"] or 0) >= 0.8
    row["task_success"] = all([
        mode == "plan", row["json_valid"], row["days_pass"], row["destination_pass"],
        row["budget_pass"], row["evidence_pass"], review.get("pass") is True,
    ])
    row["diagnosis"] = diagnose_agent_case(row)
    return row


def aggregate(rows: list[dict]) -> dict:
    """聚合任务成功、降级、复核、成本和时延分位数。"""
    n = len(rows) or 1
    plan = [row for row in rows if row["expected_mode"] == "plan"]
    clarify = [row for row in rows if row["expected_mode"] == "clarify"]
    latencies = sorted(row["latency_s"] for row in rows)
    metrics = {
        "n": len(rows),
        "task_success_rate": round(sum(row["task_success"] for row in rows) / n, 4),
        "plan_success_rate": round(sum(row["task_success"] for row in plan) / len(plan), 4) if plan else None,
        "clarify_accuracy": round(sum(row.get("clarify_correct", False) for row in clarify) / len(clarify), 4) if clarify else None,
        "fallback_rate": round(sum(row["fallback"] for row in rows) / n, 4),
        "review_pass_rate": round(sum(row.get("review_pass") is True for row in plan) / len(plan), 4) if plan else None,
        "budget_pass_rate": round(sum(row.get("budget_pass", False) for row in plan) / len(plan), 4) if plan else None,
        "evidence_pass_rate": round(sum(row.get("evidence_pass", False) for row in plan) / len(plan), 4) if plan else None,
        "avg_rounds": round(statistics.mean(row["rounds"] for row in rows), 3),
        "avg_tool_calls": round(statistics.mean(row["tool_calls"] for row in rows), 3),
        "p50_latency_s": latencies[len(latencies) // 2],
        "p95_latency_s": latencies[min(int(len(latencies) * 0.95), len(latencies) - 1)],
        "total_tokens": sum(row["usage"].get("total_tokens", 0) for row in rows),
    }
    metrics["failure_distribution"] = dict(Counter(
        (row.get("diagnosis") or {}).get("failure_type", "unclassified")
        for row in rows if (row.get("diagnosis") or {}).get("failure_type") != "not_a_bad_case"
    ))
    return metrics


def main() -> None:
    """执行可重复的 Agent 评测并写入带运行元数据的 JSON 结果。"""
    parser = argparse.ArgumentParser(description="travel-agent Agent 端到端评测")
    parser.add_argument("--name", required=True)
    parser.add_argument("--dataset", default=DEFAULT_SET)
    parser.add_argument("--repeat", type=int, default=1)
    args = parser.parse_args()

    items = load_jsonl(args.dataset)
    rows = []
    for repeat_index in range(1, max(args.repeat, 1) + 1):
        for item in items:
            started = time.perf_counter()
            with trace_scope("agent_eval_case", {"qid": item["qid"]}) as trace:
                result = route_and_plan(item["query"], item.get("history", []), tenant_id="default")
                usage = trace.summary()["usage"]
            row = score_case(item, result, time.perf_counter() - started, usage)
            row["repeat_index"] = repeat_index
            rows.append(row)
            print(f"[{len(rows)}] {item['qid']} mode={row['actual_mode']} success={row['task_success']}")

    payload = {
        "name": args.name,
        "run_metadata": build_run_metadata(args.dataset, repeats=max(args.repeat, 1)),
        "metrics": aggregate(rows),
        "results": rows,
    }
    out = os.path.join(ROOT, "data", "eval", f"agent_results_{args.name}.json")
    with open(out, "w", encoding="utf-8") as file:
        json.dump(payload, file, ensure_ascii=False, indent=2)
    print(json.dumps(payload["metrics"], ensure_ascii=False, indent=2))
    print(f"[OK] {out}")


if __name__ == "__main__":
    main()
