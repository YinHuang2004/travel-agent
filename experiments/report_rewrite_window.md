# 实验③ 改写历史窗口 REWRITE_HISTORY_LIMIT：6（现状） vs 8

- 生成时间：2026-10-19 14:11:21
- 评估集：data/eval/eval_set.jsonl（30 题，五层覆盖）
- 设计原则（对标 promptfoo）：单变量 / 矩阵对比 / LLM-as-Judge 断言 / 回归门禁（降幅>5%判不通过）
- 口径注：变体A/B 均运行于 qwen3.7-plus（2026-10-19/20），A/B 对比同模型有效。
- 生成/judge 模型（当前配置）：qwen-max，存在自评偏差风险，结论以相对比较为主；⚠️ 各变体若分属不同时段/模型运行（见 results JSON 的 run_at），跨变体的绝对值仅作参考

## 一、整体指标对比

| 指标 | 变体A | 变体B |
|---|---|---|
| 行为正确率 | 0.7667 | 0.8 |
| 引用准确率 | 0.6435 | 0.6435 |
| Recall@5 | 0.9167 | 0.9167 |
| Faithfulness | 1.0 | 0.9444 |
| 指代消解正确率 | 1.0 | 1.0 |
| 澄清触发正确率 | 0.0 | 0.0 |
| 拒答/兜底正确率 | 0.8333 | 1.0 |
| P50时延(s) | 35.81 | 10.61 |
| token成本(题均×n) | 91056 | 53952 |

**主指标**：rewrite_acc、total_tokens（实验前定义，禁止事后挑选）

## 二、主指标逐题矩阵

### 指代消解正确率（逐题）

| qid | layer | 变体A | 变体B |
|---|---|---|---|
| L1-01 | single | - | - |
| L1-02 | single | - | - |
| L1-03 | single | - | - |
| L1-04 | single | - | - |
| L1-05 | single | - | - |
| L1-06 | single | - | - |
| L2-01 | multi | - | - |
| L2-02 | multi | - | - |
| L2-03 | multi | - | - |
| L2-04 | multi | - | - |
| L2-05 | multi | - | - |
| L2-06 | multi | - | - |
| L3-01 | clarify | - | - |
| L3-02 | clarify | - | - |
| L3-03 | clarify | - | - |
| L3-04 | clarify | - | - |
| L3-05 | clarify | - | - |
| L3-06 | clarify | - | - |
| L4-01 | cross | - | - |
| L4-02 | cross | - | - |
| L4-03 | cross | - | - |
| L4-04 | cross | - | - |
| L4-05 | cross | - | - |
| L4-06 | cross | - | - |
| L5-01 | out | - | - |
| L5-02 | out | - | - |
| L5-03 | out | - | - |
| L5-04 | out | - | - |
| L5-05 | out | - | - |
| L5-06 | out | - | - |

## 三、回归门禁

- 变体B：**未通过**（Faithfulness: 0.9444 < 基线 1.0 ×(1-0.05)）

## 四、结论

主指标结果：指代消解正确率：变体A=1.0、变体B=1.0（极差 0.0，最优=变体A）；token成本(题均×n)：变体A=91056、变体B=53952（极差 37104，最优=变体A）。
**结论：维持现状（变体A）**。有变体未通过回归门禁，禁止切换。

## 五、复现方式

```bash
# 1) 基线（对照）
uv run python scripts/run_eval.py --name baseline
# 2) 本实验（2 个变体顺序跑，单变量）
uv run python -m experiments.runner --exp rewrite_window
# 3) 生成本报告
uv run python -m experiments.report --exp rewrite_window
```

- 每变体跑 30 题 × 1 次，judge 每题 2 次取均值；
- 变体结果 JSON：data/eval/results_rewrite_window_<变体>.json；
- 时延口径：端到端（检索+生成，关流式，不含 judge），BGE-M3 本地 CPU，qwen-flash。
