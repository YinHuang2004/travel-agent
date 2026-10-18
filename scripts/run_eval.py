# -*- coding: utf-8 -*-
"""离线评估脚本：对评估集跑完整问答链（关闭流式），产出基线/变体指标。

用法：
    uv run python scripts/run_eval.py --name baseline            # 基线
    uv run python scripts/run_eval.py --name exp1_A --answer-prompt prompts/answer_v1.txt
    uv run python scripts/run_eval.py --name exp2_A --cliff 0.50
    uv run python scripts/run_eval.py --name exp3_A --rewrite-limit 6

指标口径（报告必须注明）：
- 引用准确率（Citation Precision）= |引用文档 ∩ 标注相关文档| / |引用文档|，程序化判定（answer 题）；
- Recall@5 = |标注相关文档 ∩ 最终上下文前5个去重文档| / |标注相关文档|，程序化判定；
- Faithfulness = LLM-as-Judge 0~1，每题跑 2 次取均值（judge=qwen-flash 与生成同模型，自评偏差风险）；
- 澄清触发正确率 = clarify 层实际触发反问的比例；
- 拒答/兜底正确率 = out 层（答案含"暂无相关" OR 引用全为联网搜索 OR 无引用）比例；
- 指代消解正确率 = multi/cross 层改写后 item_names 覆盖 expected_item_names 的比例；
- 行为正确率 = expected_behavior 与实际行为一致的比例；
- P50/P95 时延 = 检索+生成端到端（不含 judge；预热后；BGE-M3 本地 CPU）；
- token 成本 = answer + judge 的 usage 总和（rewrite/HyDE 内部调用未计入，口径见下）。
"""
import argparse
import json
import os
import statistics
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.clients.eval_judge import append_bad_cases, judge_faithfulness  # noqa: E402
from app.conf.settings import settings  # noqa: E402
from app.core.llm_client import chat_detailed  # noqa: E402
from app.core.logger import logger  # noqa: E402
from query_process.graph import run_retrieval  # noqa: E402
from query_process.nodes.node_answer import build_answer_messages  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EVAL_SET_PATH = os.path.join(ROOT, "data", "eval", "eval_set.jsonl")
RESULTS_DIR = os.path.join(ROOT, "data", "eval")


def load_eval_set(path: str = EVAL_SET_PATH) -> list:
    items = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                items.append(json.loads(line))
    return items


def run_one(item: dict, answer_prompt_path: str = "") -> dict:
    """对单题跑完整链路（检索→生成→打分），返回逐题结果 dict。

    answer_prompt_path 非空时临时切换 answer prompt（A/B 实验的"只换 prompt"单变量），
    通过替换 node_answer 的模块级模板路径实现，跑完恢复。
    """
    from query_process.nodes import node_answer  # 延迟导入，便于 monkey-patch

    qid, query, layer = item["qid"], item["query"], item["layer"]
    history = item.get("history", []) or []
    expected_behavior = item.get("expected_behavior", "answer")
    expected_docs = item.get("expected_docs", []) or []
    expected_names = item.get("expected_item_names", []) or []

    # ---- 单变量：临时替换 answer prompt（仅影响答案生成模板）----
    saved_prompt = node_answer._ANSWER_PROMPT
    if answer_prompt_path:
        node_answer._ANSWER_PROMPT = os.path.join(ROOT, answer_prompt_path) if not os.path.isabs(answer_prompt_path) else answer_prompt_path
    try:
        t0 = time.perf_counter()
        state = run_retrieval(query, session_id=f"eval-{qid}", history=history)
        t_retrieval = time.perf_counter() - t0

        result = {
            "qid": qid, "layer": layer, "query": query,
            "rewritten_query": state.get("rewritten_query", ""),
            "item_names_extracted": state.get("item_names", []),
            "confirmed_cities": state.get("confirmed_cities", []),
            "behavior": "answer", "answer": "", "cited_docs": [], "context_docs": [],
            "latency_s": 0.0, "total_tokens": 0, "faithfulness": None, "faith_reasons": [],
        }

        # ---- 澄清短路：未进入检索，直接记行为 ----
        if state.get("clarify_question"):
            result["behavior"] = "clarify"
            result["answer"] = state["clarify_question"]
            result["latency_s"] = round(time.perf_counter() - t0, 2)
            result["behavior_correct"] = expected_behavior == "clarify"
            return result

        # ---- 正常生成（离线：关闭流式，chat_detailed 同步调用）----
        t1 = time.perf_counter()
        messages = build_answer_messages(query, state.get("context", []), history)
        answer, usage = chat_detailed(messages)
        result["answer"] = answer
        result["latency_s"] = round(time.perf_counter() - t0, 2)
        result["total_tokens"] = usage.get("total_tokens", 0)
        logger.info("[eval {}] 检索 {:.1f}s 生成 {:.1f}s", qid, t_retrieval, time.perf_counter() - t1)
    finally:
        node_answer._ANSWER_PROMPT = saved_prompt  # 恢复，绝不污染线上路径

    # ---- 逐题指标 ----
    cited_docs = [c.get("file_title", "") for c in state.get("citations", [])]
    context_docs = list(dict.fromkeys(c.get("metadata", {}).get("file_title", "") for c in state.get("context", [])))
    result["cited_docs"] = cited_docs
    result["context_docs"] = context_docs
    ctx_categories = [c.get("metadata", {}).get("category", "") for c in state.get("context", [])]
    cited_categories = {c.get("category", "") for c in state.get("citations", [])}

    if expected_behavior == "answer":
        # 引用准确率（程序化）：引用文档与标注相关文档的交集占比
        result["citation_precision"] = (
            round(len(set(cited_docs) & set(expected_docs)) / len(cited_docs), 4) if cited_docs else 0.0
        )
        # Recall@5：标注相关文档被最终上下文（前5去重）覆盖的比例
        hit = len(set(expected_docs) & set(context_docs[:5]))
        result["recall_at_5"] = round(hit / len(expected_docs), 4) if expected_docs else None
        # Faithfulness：LLM judge，2 次均值
        faith, reasons = judge_faithfulness(answer, [c["content"] for c in state.get("context", [])])
        result["faithfulness"] = faith
        result["faith_reasons"] = reasons
    elif expected_behavior == "refuse":
        # 诚实拒答 / 联网兜底：答案声明无相关 OR 引用不含知识库文档（全是联网/空）
        kb_cited = bool(cited_docs) and "联网搜索" not in cited_categories
        refuse_ok = ("暂无相关" in answer) or (not cited_docs) or (not kb_cited)
        result["refuse_ok"] = refuse_ok
    elif expected_behavior == "clarify":
        result["behavior_correct"] = result["behavior"] == "clarify"

    # 指代消解正确率（multi/cross 层）：expected_item_names 是否全部出现在改写结果中
    if expected_names:
        combined = result["rewritten_query"] + "".join(result["item_names_extracted"])
        result["rewrite_ok"] = all(n in combined for n in expected_names)

    # 行为正确率：clarify 题看是否触发反问；refuse 题看是否诚实拒答/联网兜底（refuse_ok）；
    # answer 题（single/multi/cross）看是否正常作答
    if expected_behavior == "clarify":
        result["behavior_correct"] = result["behavior"] == "clarify"
    elif expected_behavior == "refuse":
        result["behavior_correct"] = bool(result.get("refuse_ok"))
    else:
        result["behavior_correct"] = result["behavior"] == expected_behavior
    return result


def aggregate(results: list) -> dict:
    """聚合成指标 dict（整体 + 分层）。"""
    def _agg(rows: list) -> dict:
        if not rows:
            return {}
        m: dict = {"n": len(rows)}
        m["behavior_acc"] = round(sum(1 for r in rows if r.get("behavior_correct")) / len(rows), 4)

        ans = [r for r in rows if r.get("citation_precision") is not None]
        if ans:
            m["citation_precision"] = round(statistics.mean(r["citation_precision"] for r in ans), 4)
            m["recall_at_5"] = round(statistics.mean(r["recall_at_5"] for r in ans if r.get("recall_at_5") is not None), 4)
            m["faithfulness"] = round(statistics.mean(r["faithfulness"] for r in ans), 4)
        mul = [r for r in rows if r.get("rewrite_ok") is not None]
        if mul:
            m["rewrite_acc"] = round(sum(1 for r in mul if r["rewrite_ok"]) / len(mul), 4)
        ref = [r for r in rows if r.get("refuse_ok") is not None]
        if ref:
            m["refuse_acc"] = round(sum(1 for r in ref if r["refuse_ok"]) / len(ref), 4)
        cla = [r for r in rows if r["layer"] == "clarify"]
        if cla:
            m["clarify_acc"] = round(sum(1 for r in cla if r["behavior"] == "clarify") / len(cla), 4)
        lat = [r["latency_s"] for r in rows]
        lat_sorted = sorted(lat)
        m["p50_latency_s"] = round(lat_sorted[len(lat_sorted) // 2], 2) if lat_sorted else 0
        m["p95_latency_s"] = round(lat_sorted[int(len(lat_sorted) * 0.95)], 2) if lat_sorted else 0
        m["avg_latency_s"] = round(statistics.mean(lat), 2)
        m["total_tokens"] = sum(r.get("total_tokens", 0) for r in rows)
        return m

    overall = _agg(results)
    by_layer = {layer: _agg([r for r in results if r["layer"] == layer])
                for layer in sorted({r["layer"] for r in results})}
    return {"overall": overall, "by_layer": by_layer}


def results_to_markdown(name: str, metrics: dict, variant_note: str = "") -> str:
    """指标 dict -> markdown 报告（供 baseline.md 与 experiments 报告复用）。"""
    o = metrics["overall"]
    lines = [
        f"# 评估报告：{name}",
        "",
        f"- 时间：{time.strftime('%Y-%m-%d %H:%M:%S')}",
        f"- 口径：端到端（检索+生成，关流式，不含 judge）；BGE-M3 本地 CPU；qwen-flash；"
        f"judge 与生成同模型（自评偏差风险），每题 judge 跑 2 次取均值",
        f"- rewrite/HyDE 等中间 LLM 调用的 token 未计入成本（只计 answer+judge）",
    ]
    if variant_note:
        lines.append(f"- 变体说明：{variant_note}")
    lines += ["", "## 整体指标", "", "| 指标 | 值 |", "|---|---|"]
    for k in ["n", "behavior_acc", "citation_precision", "recall_at_5", "faithfulness",
              "rewrite_acc", "clarify_acc", "refuse_acc", "p50_latency_s", "p95_latency_s",
              "avg_latency_s", "total_tokens"]:
        if k in o:
            lines.append(f"| {k} | {o[k]} |")
    lines += ["", "## 分层指标", "", "| 层 | n | behavior_acc | citation_precision | recall@5 | faithfulness | rewrite_acc | clarify_acc | refuse_acc | p50(s) |", "|---|---|---|---|---|---|---|---|---|---|"]
    for layer, m in metrics["by_layer"].items():
        lines.append("| {} | {} | {} | {} | {} | {} | {} | {} | {} | {} |".format(
            layer, m.get("n", 0), m.get("behavior_acc", "-"), m.get("citation_precision", "-"),
            m.get("recall_at_5", "-"), m.get("faithfulness", "-"), m.get("rewrite_acc", "-"),
            m.get("clarify_acc", "-"), m.get("refuse_acc", "-"), m.get("p50_latency_s", "-")))
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description="travel_rag 离线评估")
    parser.add_argument("--name", required=True, help="本次评估名称（如 baseline / exp1_A）")
    parser.add_argument("--answer-prompt", default="", help="覆盖 answer prompt 路径（相对项目根，A/B 实验①用）")
    parser.add_argument("--cliff", type=float, default=None, help="覆盖 RERANK_DROP_THRESHOLD（实验②用）")
    parser.add_argument("--rewrite-limit", type=int, default=None, help="覆盖 REWRITE_HISTORY_LIMIT（实验③用）")
    args = parser.parse_args()

    # ---- 实验变量覆盖（单变量原则：每次只允许覆盖一个）----
    overrides = []
    saved_cliff = settings.RERANK_DROP_THRESHOLD
    saved_limit = settings.REWRITE_HISTORY_LIMIT
    if args.cliff is not None:
        settings.RERANK_DROP_THRESHOLD = args.cliff
        overrides.append(f"RERANK_DROP_THRESHOLD={args.cliff}")
    if args.rewrite_limit is not None:
        settings.REWRITE_HISTORY_LIMIT = args.rewrite_limit
        overrides.append(f"REWRITE_HISTORY_LIMIT={args.rewrite_limit}")

    items = load_eval_set()
    # 视频/多模态层按开关过滤（未启用时跳过并在报告中注明）
    skipped_layers = []
    if not settings.VIDEO_RETRIEVAL_ENABLED:
        skipped_layers.append("video")
    if not settings.MULTIMODAL_ENABLED:
        skipped_layers.append("multimodal")
    items = [it for it in items if it["layer"] not in skipped_layers]

    logger.info("==== 评估开始：{}（{} 题，覆盖 {}）====", args.name, len(items), overrides or "无（基线/原配置）")
    results = []
    bad_rows = []
    bad_cases_path = os.path.join(RESULTS_DIR, "bad_cases.md")
    for i, item in enumerate(items, 1):
        try:
            r = run_one(item, answer_prompt_path=args.answer_prompt)
        except Exception as e:  # noqa: BLE001 —— 单题失败不阻断评估整体
            logger.error("[eval {}] 评估失败：{}", item["qid"], e)
            r = {"qid": item["qid"], "layer": item["layer"], "query": item["query"],
                 "behavior": "error", "answer": f"评估异常: {e}", "cited_docs": [],
                 "context_docs": [], "latency_s": 0, "total_tokens": 0,
                 "behavior_correct": False}
        results.append(r)
        # bad case 收集：faithfulness 低 / 引用不准 / 行为不符
        reasons = []
        if r.get("faithfulness") is not None and r["faithfulness"] < 0.6:
            reasons.append(f"faithfulness 低（{r['faithfulness']}）")
        if r.get("citation_precision") is not None and r["citation_precision"] < 0.5:
            reasons.append(f"引用准确率低（{r['citation_precision']}）")
        if not r.get("behavior_correct", True):
            reasons.append(f"行为不符（实际 {r.get('behavior')} / 预期 {item.get('expected_behavior')}）")
        if reasons:
            bad_rows.append({"qid": r["qid"], "layer": r["layer"], "query": r["query"],
                             "reason": "；".join(reasons), "behavior": r.get("behavior"),
                             "expected": item.get("expected_behavior"),
                             "cited_docs": r.get("cited_docs"), "expected_docs": item.get("expected_docs"),
                             "faithfulness": r.get("faithfulness"), "faith_reason": "; ".join(r.get("faith_reasons", [])[:1]),
                             "answer": r.get("answer")})
        logger.info("[{}/{}] {} 完成：行为={} 正确={}", i, len(items), r["qid"], r.get("behavior"), r.get("behavior_correct"))

    # 恢复配置
    settings.RERANK_DROP_THRESHOLD = saved_cliff
    settings.REWRITE_HISTORY_LIMIT = saved_limit

    metrics = aggregate(results)
    # 落 JSON（A/B runner 直接读这里的矩阵）
    out_json = os.path.join(RESULTS_DIR, f"results_{args.name}.json")
    with open(out_json, "w", encoding="utf-8") as f:
        json.dump({"name": args.name, "overrides": overrides, "metrics": metrics, "results": results},
                  f, ensure_ascii=False, indent=2)
    # 落 markdown
    variant_note = "；".join(overrides) if overrides else ""
    if args.answer_prompt:
        variant_note = (variant_note + "；" if variant_note else "") + f"answer_prompt={args.answer_prompt}"
    md = results_to_markdown(args.name, metrics, variant_note)
    out_md = os.path.join(RESULTS_DIR, f"report_{args.name}.md")
    with open(out_md, "w", encoding="utf-8") as f:
        f.write(md)
    # bad cases
    if os.path.exists(bad_cases_path):
        os.remove(bad_cases_path)  # 每次评估重写，避免历史混淆
    append_bad_cases(bad_cases_path, bad_rows)

    logger.info("==== 评估完成：{} ====\n指标：{}", args.name, json.dumps(metrics["overall"], ensure_ascii=False))
    print(f"[OK] 结果：{out_json}\n[OK] 报告：{out_md}")


if __name__ == "__main__":
    main()
