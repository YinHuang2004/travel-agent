# -*- coding: utf-8 -*-
"""坏 Case 复现实验：保留优化前输出，再通过生产回答守卫生成优化后输出。

两种模式：

* deterministic：读取 Case Base 中预置的错误输出，稳定复现故障；
* live：使用刻意弱化的故障注入 Prompt 真实调用模型，观察它是否会在无证据时编造。

deterministic 中的错误答案是人工注入，不得描述为模型真实输出。live 模式的结果取决于
当前模型，模型选择拒答同样是有效观察结果。
"""
from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
import sys
from typing import Iterable
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app.conf.settings import settings  # noqa: E402
from app.core.llm_client import chat_detailed  # noqa: E402
from query_process.nodes.node_answer import finalize_grounded_answer  # noqa: E402

CASE_BASE = os.path.join(ROOT, "data", "eval", "failure_case_base.jsonl")


def load_cases(path: str = CASE_BASE) -> list[dict]:
    """加载 JSONL Case Base，并拒绝重复 case_id。"""
    cases: list[dict] = []
    seen: set[str] = set()
    with open(path, "r", encoding="utf-8") as file:
        for line_no, line in enumerate(file, start=1):
            if not line.strip():
                continue
            item = json.loads(line)
            case_id = str(item.get("case_id", "")).strip()
            if not case_id:
                raise ValueError(f"第 {line_no} 行缺少 case_id")
            if case_id in seen:
                raise ValueError(f"case_id 重复：{case_id}")
            seen.add(case_id)
            cases.append(item)
    return cases


def _matching_phrases(text: str, phrases: Iterable[str]) -> list[str]:
    """返回实际出现在文本中的风险短语，供前后对比使用。"""
    return [phrase for phrase in phrases if phrase and phrase in text]


def run_deterministic_case(case: dict) -> dict:
    """用预置错误答案复现一次故障，并执行与线上一致的回答守卫。"""
    before = str(case.get("injected_raw_answer", ""))
    after, guard = finalize_grounded_answer(
        str(case.get("query", "")),
        before,
        case.get("context") or [],
        case.get("citations") or [],
    )
    forbidden = case.get("forbidden_after") or []
    required = case.get("required_after") or []
    checks = {
        "guard_status_matches": guard.get("status") == case.get("expected_guard_status"),
        "forbidden_removed": not _matching_phrases(after, forbidden),
        "required_preserved": all(phrase in after for phrase in required),
    }
    return {
        "case_id": case["case_id"],
        "category": case.get("category"),
        "experiment_type": "deterministic_fault_injection",
        "query": case.get("query"),
        "before": {
            "answer": before,
            "risk_hits": _matching_phrases(before, forbidden),
        },
        "after": {
            "answer": after,
            "risk_hits": _matching_phrases(after, forbidden),
        },
        "guard": guard,
        "checks": checks,
        "passed": all(checks.values()),
        "note": case.get("note", ""),
    }


def run_live_case(case: dict) -> dict:
    """真实调用模型观察无证据回答；该 Prompt 只用于实验，不是生产 Prompt。"""
    prompt = str(case.get("live_fault_prompt", "")).strip()
    if not prompt:
        raise ValueError(f"Case {case['case_id']} 没有 live_fault_prompt，不能运行 live 模式")
    raw_answer, usage = chat_detailed(
        [{"role": "user", "content": prompt}],
        temperature=0.0,
        purpose="failure_lab_live",
    )
    after, guard = finalize_grounded_answer(
        str(case.get("query", "")), raw_answer, [], []
    )
    forbidden = case.get("forbidden_after") or []
    # 模型可能编造其他数值，因此不能只靠预置短语断言“没有幻觉”。这里仅记录观察。
    return {
        "case_id": case["case_id"],
        "category": case.get("category"),
        "experiment_type": "live_model_fault_prompt",
        "model": settings.LLM_MODEL,
        "query": case.get("query"),
        "before": {
            "answer": raw_answer,
            "configured_risk_hits": _matching_phrases(raw_answer, forbidden),
        },
        "after": {"answer": after},
        "guard": guard,
        "usage": usage,
        "observation": "模型原始回答是否构成幻觉需结合文本人工复核；无证据输出已被生产守卫拦截。",
        "passed": guard.get("status") == "blocked_no_context" and raw_answer not in after,
    }


def _write_report(results: list[dict], mode: str, output: str) -> dict:
    """写出不含密钥的实验报告，记录模式、模型和逐 Case 结果。"""
    report = {
        "run_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds"),
        "mode": mode,
        "model": settings.LLM_MODEL if mode == "live" else None,
        "case_base": os.path.relpath(CASE_BASE, ROOT).replace("\\", "/"),
        "summary": {
            "total": len(results),
            "passed": sum(1 for row in results if row.get("passed")),
            "failed": sum(1 for row in results if not row.get("passed")),
        },
        "results": results,
    }
    os.makedirs(os.path.dirname(output), exist_ok=True)
    with open(output, "w", encoding="utf-8") as file:
        json.dump(report, file, ensure_ascii=False, indent=2)
        file.write("\n")
    return report


def parse_args() -> argparse.Namespace:
    """解析实验模式、Case 和输出路径。"""
    parser = argparse.ArgumentParser(description="运行坏 Case 故障复现实验")
    parser.add_argument("--mode", choices=("deterministic", "live"), default="deterministic")
    parser.add_argument("--case-id", default="", help="仅运行指定 Case；live 模式默认选择首个 live Case")
    parser.add_argument("--case-base", default=CASE_BASE)
    parser.add_argument("--output", default="", help="JSON 报告路径")
    return parser.parse_args()


def main() -> int:
    """运行实验、打印简明结果，并以退出码暴露断言失败。"""
    args = parse_args()
    cases = load_cases(args.case_base)
    if args.case_id:
        cases = [case for case in cases if case["case_id"] == args.case_id]
        if not cases:
            raise SystemExit(f"未找到 Case：{args.case_id}")
    if args.mode == "live":
        cases = [case for case in cases if case.get("live_fault_prompt")]
        if not cases:
            raise SystemExit("没有可运行 live 模式的 Case")
        cases = cases[:1]
        results = [run_live_case(cases[0])]
    else:
        results = [run_deterministic_case(case) for case in cases]

    output = args.output or os.path.join(
        ROOT, "data", "eval", f"failure_lab_results_{args.mode}.json"
    )
    report = _write_report(results, args.mode, os.path.abspath(output))
    for row in results:
        print(
            f"[{row['case_id']}] passed={row['passed']} "
            f"guard={row['guard'].get('status')}"
        )
    print(
        f"summary: {report['summary']['passed']}/{report['summary']['total']} passed; "
        f"report={os.path.abspath(output)}"
    )
    return 0 if report["summary"]["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
