# 实验① answer prompt 措辞：约束式（现状 v1） vs 自由式（v2）

- 生成时间：2026-10-18 23:08:44
- 评估集：data/eval/eval_set.jsonl（30 题，五层覆盖）
- 设计原则（对标 promptfoo）：单变量 / 矩阵对比 / LLM-as-Judge 断言 / 回归门禁（降幅>5%判不通过）
- judge 与生成同模型（qwen-flash），存在自评偏差风险，结论以相对比较为主
- 模型口径：本次实验在 qwen-flash 上运行（2026-10-18）；基线与其同模型可比

## 一、整体指标对比

| 指标 | 变体A | 变体B |
|---|---|---|
| 行为正确率 | 0.7333 | 0.6 |
| 引用准确率 | 0.6435 | 0.6435 |
| Recall@5 | 0.9167 | 0.9167 |
| Faithfulness | 0.8111 | 0.7722 |
| 指代消解正确率 | 1.0 | 1.0 |
| 澄清触发正确率 | 0.0 | 0.0 |
| 拒答/兜底正确率 | 0.6667 | 0.0 |
| P50时延(s) | 6.33 | 8.08 |
| token成本(题均×n) | 61587 | 70383 |

**主指标**：citation_precision、faithfulness（实验前定义，禁止事后挑选）

## 二、主指标逐题矩阵

### 引用准确率（逐题）

| qid | layer | 变体A | 变体B |
|---|---|---|---|
| L1-01 | single | 1.0 | 1.0 |
| L1-02 | single | 1.0 | 1.0 |
| L1-03 | single | 0.5 | 0.5 |
| L1-04 | single | 0.5 | 0.5 |
| L1-05 | single | 0.5 | 0.5 |
| L1-06 | single | 0.25 | 0.25 |
| L2-01 | multi | 1.0 | 1.0 |
| L2-02 | multi | 0.5 | 0.5 |
| L2-03 | multi | 0.5 | 0.5 |
| L2-04 | multi | 0.5 | 0.5 |
| L2-05 | multi | 0.3333 | 0.3333 |
| L2-06 | multi | 1.0 | 1.0 |
| L3-01 | clarify | - | - |
| L3-02 | clarify | - | - |
| L3-03 | clarify | - | - |
| L3-04 | clarify | - | - |
| L3-05 | clarify | - | - |
| L3-06 | clarify | - | - |
| L4-01 | cross | 0.0 | 0.0 |
| L4-02 | cross | 1.0 | 1.0 |
| L4-03 | cross | 1.0 | 1.0 |
| L4-04 | cross | 1.0 | 1.0 |
| L4-05 | cross | 0.3333 | 0.3333 |
| L4-06 | cross | 0.6667 | 0.6667 |
| L5-01 | out | - | - |
| L5-02 | out | - | - |
| L5-03 | out | - | - |
| L5-04 | out | - | - |
| L5-05 | out | - | - |
| L5-06 | out | - | - |

### Faithfulness（逐题）

| qid | layer | 变体A | 变体B |
|---|---|---|---|
| L1-01 | single | 1.0 | 1.0 |
| L1-02 | single | 1.0 | 1.0 |
| L1-03 | single | 1.0 | 1.0 |
| L1-04 | single | 1.0 | 0.9 |
| L1-05 | single | 1.0 | 0.85 |
| L1-06 | single | 1.0 | 1.0 |
| L2-01 | multi | 1.0 | 1.0 |
| L2-02 | multi | 1.0 | 1.0 |
| L2-03 | multi | 0.3 | 0.3 |
| L2-04 | multi | 1.0 | 1.0 |
| L2-05 | multi | 0.5 | 1.0 |
| L2-06 | multi | 1.0 | 1.0 |
| L3-01 | clarify | None | None |
| L3-02 | clarify | None | None |
| L3-03 | clarify | None | None |
| L3-04 | clarify | None | None |
| L3-05 | clarify | None | None |
| L3-06 | clarify | None | None |
| L4-01 | cross | 0.3 | 0.0 |
| L4-02 | cross | 1.0 | 0.65 |
| L4-03 | cross | 0.85 | 0.85 |
| L4-04 | cross | 1.0 | 0.4 |
| L4-05 | cross | 0.0 | 0.0 |
| L4-06 | cross | 0.65 | 0.95 |
| L5-01 | out | None | None |
| L5-02 | out | None | None |
| L5-03 | out | None | None |
| L5-04 | out | None | None |
| L5-05 | out | None | None |
| L5-06 | out | None | None |

## 三、回归门禁

- 变体B：**未通过**（行为正确率: 0.6 < 基线 0.7333 ×(1-0.05)；拒答/兜底正确率: 0.0 < 基线 0.6667 ×(1-0.05)）

## 四、结论

主指标结果：引用准确率：变体A=0.6435、变体B=0.6435（极差 0.0，最优=变体A）；Faithfulness：变体A=0.8111、变体B=0.7722（极差 0.0389，最优=变体A）。
**结论：维持现状（变体A）**。有变体未通过回归门禁，禁止切换。

## 五、复现方式

```bash
# 1) 基线（对照）
uv run python scripts/run_eval.py --name baseline
# 2) 本实验（2 个变体顺序跑，单变量）
uv run python -m experiments.runner --exp answer_prompt
# 3) 生成本报告
uv run python -m experiments.report --exp answer_prompt
```

- 每变体跑 30 题 × 1 次，judge 每题 2 次取均值；
- 变体结果 JSON：data/eval/results_answer_prompt_<变体>.json；
- 时延口径：端到端（检索+生成，关流式，不含 judge），BGE-M3 本地 CPU，qwen-flash。
