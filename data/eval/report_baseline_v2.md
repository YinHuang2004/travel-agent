# 评估报告：baseline_v2

- 时间：2026-10-19 13:46:13
- 口径：端到端（检索+生成，关流式，不含 judge）；BGE-M3 本地 CPU；qwen-flash；judge 与生成同模型（自评偏差风险），每题 judge 跑 2 次取均值
- rewrite/HyDE 等中间 LLM 调用的 token 未计入成本（只计 answer+judge）

## 整体指标

| 指标 | 值 |
|---|---|
| n | 30 |
| behavior_acc | 0.8 |
| citation_precision | 0.6435 |
| recall_at_5 | 0.9167 |
| faithfulness | 0.975 |
| rewrite_acc | 1.0 |
| clarify_acc | 0.0 |
| refuse_acc | 1.0 |
| p50_latency_s | 33.53 |
| p95_latency_s | 45.9 |
| avg_latency_s | 32.92 |
| total_tokens | 85575 |

## 分层指标

| 层 | n | behavior_acc | citation_precision | recall@5 | faithfulness | rewrite_acc | clarify_acc | refuse_acc | p50(s) |
|---|---|---|---|---|---|---|---|---|---|
| clarify | 6 | 0.0 | - | - | - | - | 0.0 | - | 38.76 |
| cross | 6 | 1.0 | 0.6667 | 0.75 | 0.9333 | 1.0 | - | - | 33.55 |
| multi | 6 | 1.0 | 0.6389 | 1.0 | 1.0 | 1.0 | - | - | 40.58 |
| out | 6 | 1.0 | - | - | - | - | - | 1.0 | 21.57 |
| single | 6 | 1.0 | 0.625 | 1.0 | 0.9917 | 1.0 | - | - | 38.54 |
