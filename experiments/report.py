# -*- coding: utf-8 -*-
"""A/B 实验报告生成器：聚合各变体结果 → 对比表 + 回归门禁 + 结论。

用法：
    uv run python -m experiments.report --exp answer_prompt

产出：experiments/report_<实验名>.md
- A/B 对比表（逐指标，整体 + 主指标逐题矩阵）；
- 回归门禁：变体任一质量指标低于基线（或对照变体）超过 5% 判"未通过"（可在常量调整）；
- 结论模板：按主指标优劣给出"建议切换 / 维持现状"，无显著差异时如实写"无明显差异"。
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.conf.settings import settings  # noqa: E402
from app.core.logger import logger  # noqa: E402
from experiments.registry import EXPERIMENTS  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RESULTS_DIR = os.path.join(ROOT, "data", "eval")
REPORT_DIR = os.path.join(ROOT, "experiments")

# 回归门禁：相对降幅超过该比例判不通过（对标 promptfoo 的 regression gate 思想）
GATE_DROP_RATIO = 0.05
# 全部质量指标（越高越好；total_tokens 单列，越低越好，只展示不进门禁）
QUALITY_METRICS = ["behavior_acc", "citation_precision", "recall_at_5", "faithfulness",
                   "rewrite_acc", "clarify_acc", "refuse_acc"]
METRIC_LABELS = {
    "n": "题数", "behavior_acc": "行为正确率", "citation_precision": "引用准确率",
    "recall_at_5": "Recall@5", "faithfulness": "Faithfulness", "rewrite_acc": "指代消解正确率",
    "clarify_acc": "澄清触发正确率", "refuse_acc": "拒答/兜底正确率",
    "p50_latency_s": "P50时延(s)", "p95_latency_s": "P95时延(s)",
    "avg_latency_s": "平均时延(s)", "total_tokens": "token成本(题均×n)",
}


def _load(exp: str, variant: str) -> dict | None:
    path = os.path.join(RESULTS_DIR, f"results_{exp}_{variant}.json")
    if not os.path.exists(path):
        return None
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _gate(variant_metrics: dict, base_metrics: dict) -> list:
    """回归门禁：variant 任一质量指标比 base 低超 5% → 返回不通过项列表。"""
    failures = []
    for k in QUALITY_METRICS:
        v, b = variant_metrics.get(k), base_metrics.get(k)
        if v is None or b is None:
            continue
        if b > 0 and v < b * (1 - GATE_DROP_RATIO):
            failures.append(f"{METRIC_LABELS.get(k, k)}: {v} < 基线 {b} ×(1-{GATE_DROP_RATIO})")
    return failures


def generate_report(exp_name: str) -> str:
    exp = EXPERIMENTS[exp_name]
    variant_names = list(exp["variants"].keys())
    payloads = {v: _load(exp_name, v) for v in variant_names}
    missing = [v for v, p in payloads.items() if p is None]
    if missing:
        raise SystemExit(f"缺少变体结果文件：{missing}（先跑 experiments.runner）")

    # ---- 重新聚合：剔除 LLM 故障行（behavior=error，配额耗尽等基础设施原因，不属于变体性能）----
    from scripts.run_eval import aggregate as _aggregate
    excluded_note = []
    for v in variant_names:
        rows = payloads[v]["results"]
        valid = [r for r in rows if r.get("behavior") != "error"]
        if len(valid) < len(rows):
            payloads[v]["metrics"] = _aggregate(valid)
            excluded_note.append(f"变体{v} 剔除 {len(rows) - len(valid)} 条 LLM 故障行（按有效 {len(valid)} 题聚合）")
        if payloads[v].get("partial") and payloads[v].get("completed", 0) < payloads[v].get("n_questions", 0):
            excluded_note.append(
                f"变体{v} 为部分完成：{payloads[v]['completed']}/{payloads[v]['n_questions']} 题"
                f"（运行中断，逐题落盘保留；补齐后重跑 runner --variants {v} 覆盖）")
    primary = exp["primary"]
    lines = [
        f"# {exp['title']}",
        "",
        f"- 生成时间：{payloads[variant_names[0]]['run_at']}",
        f"- 评估集：data/eval/eval_set.jsonl（{payloads[variant_names[0]]['n_questions']} 题，五层覆盖）",
        f"- 设计原则（对标 promptfoo）：单变量 / 矩阵对比 / LLM-as-Judge 断言 / 回归门禁（降幅>{int(GATE_DROP_RATIO * 100)}%判不通过）",
        f"- 生成/judge 模型（当前配置）：{settings.LLM_MODEL}，存在自评偏差风险，结论以相对比较为主；"
        f"⚠️ 各变体若分属不同时段/模型运行（见 results JSON 的 run_at），跨变体的绝对值仅作参考",
    ]
    if excluded_note:
        lines += [f"- ⚠️ {note}" for note in excluded_note]
    lines += ["", "## 一、整体指标对比", ""]

    # ---- 指标对比表 ----
    all_metrics = QUALITY_METRICS + ["p50_latency_s", "total_tokens"]
    header = "| 指标 | " + " | ".join(f"变体{v}" for v in variant_names) + " |"
    sep = "|---|" + "---|" * len(variant_names)
    lines += [header, sep]
    for k in all_metrics:
        row = [METRIC_LABELS.get(k, k)]
        for v in variant_names:
            val = payloads[v]["metrics"]["overall"].get(k, "-")
            row.append(str(val))
        lines.append("| " + " | ".join(row) + " |")
    lines += ["", f"**主指标**：{('、'.join(primary))}（实验前定义，禁止事后挑选）", ""]

    # ---- 逐题主指标矩阵（promptfoo 的矩阵对比）----
    lines += ["## 二、主指标逐题矩阵", ""]
    for metric in primary:
        if metric not in ("citation_precision", "faithfulness", "rewrite_acc"):
            continue
        lines += [f"### {METRIC_LABELS.get(metric, metric)}（逐题）", "",
                  "| qid | layer | " + " | ".join(f"变体{v}" for v in variant_names) + " |",
                  "|---|---|" + "---|" * len(variant_names)]
        first = payloads[variant_names[0]]["results"]
        for idx, row0 in enumerate(first):
            qid, layer = row0["qid"], row0["layer"]
            vals = []
            for v in variant_names:
                val = payloads[v]["results"][idx].get(metric, "-")
                vals.append(str(val))
            lines.append(f"| {qid} | {layer} | " + " | ".join(vals) + " |")
        lines.append("")

    # ---- 回归门禁 ----
    lines += ["## 三、回归门禁", ""]
    base = payloads[variant_names[0]]["metrics"]["overall"]  # 以 A（现状）为基准
    gate_all_pass = True
    for v in variant_names[1:]:
        failures = _gate(payloads[v]["metrics"]["overall"], base)
        if failures:
            gate_all_pass = False
            lines.append(f"- 变体{v}：**未通过**（{'；'.join(failures)}）")
        else:
            lines.append(f"- 变体{v}：通过（无质量指标较变体A 降幅超 {int(GATE_DROP_RATIO * 100)}%）")
    lines.append("")

    # ---- 结论（按主指标，如实）----
    lines += ["## 四、结论", ""]

    def _pick(v: str, metric: str):
        return payloads[v]["metrics"]["overall"].get(metric)

    winner = None
    diffs = []
    for metric in primary:
        vals = {v: _pick(v, metric) for v in variant_names}
        if any(v is None for v in vals.values()):
            continue
        best = max(vals, key=lambda k: vals[k])
        spread = max(vals.values()) - min(vals.values())
        diffs.append(f"{METRIC_LABELS.get(metric, metric)}：" +
                     "、".join(f"变体{v}={vals[v]}" for v in variant_names) +
                     f"（极差 {round(spread, 4)}，最优=变体{best}）")
    if diffs:
        lines.append("主指标结果：" + "；".join(diffs) + "。")
    # 显著性简易判据：主指标极差 < 0.03 视为无明显差异（样本量 30，噪声量级）
    significant = any(
        (max((_pick(v, m) or 0) for v in variant_names) - min((_pick(v, m) or 0) for v in variant_names)) >= 0.03
        for m in primary if _pick(variant_names[0], m) is not None
    )
    if not gate_all_pass:
        best_v = variant_names[0]
        lines.append(f"**结论：维持现状（变体A）**。有变体未通过回归门禁，禁止切换。")
    elif not significant:
        lines.append("**结论：无明显差异，建议维持现状。**（主指标极差 < 0.03，在本评估集样本量下属于噪声量级；"
                     "如需进一步分辨需扩大评估集样本量。）")
    else:
        winner = max(variant_names, key=lambda v: sum(_pick(v, m) or 0 for m in primary))
        if winner == variant_names[0]:
            lines.append("**结论：建议维持现状（变体A 为主指标最优）。**")
        else:
            lines.append(f"**结论：建议切换到变体{winner}**（主指标最优且通过回归门禁）；"
                         f"切换前建议扩大评估集复核一次，防止偶发。")

    # ---- 复现方式 ----
    lines += [
        "",
        "## 五、复现方式",
        "",
        "```bash",
        "# 1) 基线（对照）",
        "uv run python scripts/run_eval.py --name baseline",
        f"# 2) 本实验（{len(variant_names)} 个变体顺序跑，单变量）",
        "uv run python -m experiments.runner --exp " + exp_name,
        "# 3) 生成本报告",
        "uv run python -m experiments.report --exp " + exp_name,
        "```",
        "",
        f"- 每变体跑 {payloads[variant_names[0]]['n_questions']} 题 × 1 次，judge 每题 2 次取均值；",
        "- 变体结果 JSON：data/eval/results_" + exp_name + "_<变体>.json；",
        "- 时延口径：端到端（检索+生成，关流式，不含 judge），BGE-M3 本地 CPU，qwen-flash。",
    ]

    report_path = os.path.join(REPORT_DIR, f"report_{exp_name}.md")
    with open(report_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    logger.info("实验报告已生成：{}", report_path)
    return report_path


def main() -> None:
    parser = argparse.ArgumentParser(description="A/B 实验报告生成")
    parser.add_argument("--exp", required=True, help="实验名")
    args = parser.parse_args()
    if args.exp not in EXPERIMENTS:
        raise SystemExit(f"未知实验：{args.exp}（可选：{list(EXPERIMENTS)}）")
    path = generate_report(args.exp)
    print(f"[OK] 报告：{path}")


if __name__ == "__main__":
    main()
