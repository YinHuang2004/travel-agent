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
- token 成本 = 当前请求内所有模型调用（rewrite/HyDE/answer/judge）之和，并按 purpose 拆分。
"""
import argparse
from collections import Counter
import hashlib
import json
import os
import platform
import statistics
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.clients.eval_judge import append_bad_cases, judge_faithfulness  # noqa: E402
from app.conf.settings import settings  # noqa: E402
from app.core.failure_diagnosis import diagnose_rag_case, retrieval_snapshot  # noqa: E402
from app.core.llm_client import chat_detailed  # noqa: E402
from app.core.logger import logger  # noqa: E402
from app.core.observability import trace_scope  # noqa: E402
from query_process.graph import run_retrieval  # noqa: E402
from query_process.nodes.node_answer import (  # noqa: E402
    build_answer_messages,
    filter_citations_for_context,
    finalize_grounded_answer,
    select_context,
)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EVAL_SET_PATH = os.path.join(ROOT, "data", "eval", "eval_set.jsonl")
RESULTS_DIR = os.path.join(ROOT, "data", "eval")


def load_eval_set(path: str = EVAL_SET_PATH) -> list:
    """从 JSONL 加载 RAG 评测样本，忽略空行。"""
    items = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                items.append(json.loads(line))
    return items


def _run_one(item: dict, answer_prompt_path: str = "") -> dict:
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
            "retrieval_health": retrieval_snapshot(state),
        }

        # ---- 澄清短路：未进入检索，直接记行为 ----
        if state.get("clarify_question"):
            result["behavior"] = "clarify"
            result["answer"] = state["clarify_question"]
            result["latency_s"] = round(time.perf_counter() - t0, 2)
            result["behavior_correct"] = expected_behavior == "clarify"
            result["diagnosis"] = diagnose_rag_case(result, item)
            return result

        # ---- 正常生成（离线：关闭流式，chat_detailed 同步调用）----
        t1 = time.perf_counter()
        answer_context = select_context(state.get("context", []))
        answer_citations = filter_citations_for_context(state.get("citations", []), answer_context)
        messages = build_answer_messages(query, answer_context, history)
        raw_answer, usage = chat_detailed(messages, purpose="answer")
        if settings.ANSWER_GUARD_ENABLED:
            answer, answer_guard = finalize_grounded_answer(query, raw_answer, answer_context, answer_citations)
        else:
            answer, answer_guard = raw_answer, {"status": "disabled"}
        state["context"] = answer_context
        state["citations"] = answer_citations
        result["answer"] = answer
        result["answer_guard"] = answer_guard
        result["latency_s"] = round(time.perf_counter() - t0, 2)
        result["total_tokens"] = usage.get("total_tokens", 0)
        logger.info("[eval {}] 检索 {:.1f}s 生成 {:.1f}s", qid, t_retrieval, time.perf_counter() - t1)
    finally:
        node_answer._ANSWER_PROMPT = saved_prompt  # 恢复，绝不污染线上路径

    # ---- 逐题指标 ----
    cited_docs = [c.get("file_title", "") for c in state.get("citations", [])]
    context_docs = list(dict.fromkeys(c.get("metadata", {}).get("file_title", "") for c in state.get("context", [])))
    candidate_rows = (state.get("dense_hits", []) + state.get("hyde_hits", []) +
                      state.get("web_hits", []) + state.get("fused", []))
    candidate_docs = list(dict.fromkeys(
        c.get("metadata", {}).get("file_title", "") for c in candidate_rows
        if c.get("metadata", {}).get("file_title", "")
    ))
    result["cited_docs"] = cited_docs
    result["context_docs"] = context_docs
    result["candidate_docs"] = candidate_docs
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
    result["diagnosis"] = diagnose_rag_case(result, item)
    return result


def run_one(item: dict, answer_prompt_path: str = "") -> dict:
    """为单题建立完整用量账本，包含检索内部调用和两次 Judge。"""
    with trace_scope("rag_eval_case", {"qid": item["qid"]}) as trace:
        result = _run_one(item, answer_prompt_path=answer_prompt_path)
        summary = trace.summary()
    judge_tokens = sum(
        call["total_tokens"] for call in summary["llm_calls"]
        if call["purpose"].startswith("judge_")
    )
    result["usage"] = summary["usage"]
    result["usage_by_purpose"] = summary["by_purpose"]
    result["online_tokens"] = summary["usage"]["total_tokens"] - judge_tokens
    result["judge_tokens"] = judge_tokens
    result["total_tokens"] = summary["usage"]["total_tokens"]
    return result


def aggregate(results: list) -> dict:
    """聚合成指标 dict（整体 + 分层）。"""
    def _agg(rows: list) -> dict:
        """计算一个样本分组的准确率、质量、成本、时延和近似置信区间。"""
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
        m["online_tokens"] = sum(r.get("online_tokens", 0) for r in rows)
        m["judge_tokens"] = sum(r.get("judge_tokens", 0) for r in rows)
        if len(rows) > 1:
            acc_values = [1.0 if r.get("behavior_correct") else 0.0 for r in rows]
            acc_half = 1.96 * statistics.stdev(acc_values) / (len(rows) ** 0.5)
            lat_half = 1.96 * statistics.stdev(lat) / (len(rows) ** 0.5)
            m["behavior_acc_ci95"] = [round(max(0, m["behavior_acc"] - acc_half), 4),
                                      round(min(1, m["behavior_acc"] + acc_half), 4)]
            m["avg_latency_ci95_s"] = [round(max(0, m["avg_latency_s"] - lat_half), 2),
                                       round(m["avg_latency_s"] + lat_half, 2)]
        failures = Counter(
            (r.get("diagnosis") or {}).get("failure_type", "unclassified")
            for r in rows if (r.get("diagnosis") or {}).get("failure_type") != "not_a_bad_case"
        )
        m["failure_distribution"] = dict(failures)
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
        f"- Token 已覆盖 rewrite、HyDE、answer 和 judge，并同时报告线上口径（不含 judge）",
    ]
    if variant_note:
        lines.append(f"- 变体说明：{variant_note}")
    lines += ["", "## 整体指标", "", "| 指标 | 值 |", "|---|---|"]
    for k in ["n", "behavior_acc", "citation_precision", "recall_at_5", "faithfulness",
              "rewrite_acc", "clarify_acc", "refuse_acc", "p50_latency_s", "p95_latency_s",
              "avg_latency_s", "online_tokens", "judge_tokens", "total_tokens",
              "behavior_acc_ci95", "avg_latency_ci95_s"]:
        if k in o:
            lines.append(f"| {k} | {o[k]} |")
    lines += ["", "## 失败根因分布", "", "| failure_type | 数量 |", "|---|---:|"]
    failure_distribution = o.get("failure_distribution") or {}
    if failure_distribution:
        for failure_type, count in sorted(failure_distribution.items()):
            lines.append(f"| `{failure_type}` | {count} |")
    else:
        lines.append("| （无） | 0 |")
    lines += ["", "## 分层指标", "", "| 层 | n | behavior_acc | citation_precision | recall@5 | faithfulness | rewrite_acc | clarify_acc | refuse_acc | p50(s) |", "|---|---|---|---|---|---|---|---|---|---|"]
    for layer, m in metrics["by_layer"].items():
        lines.append("| {} | {} | {} | {} | {} | {} | {} | {} | {} | {} |".format(
            layer, m.get("n", 0), m.get("behavior_acc", "-"), m.get("citation_precision", "-"),
            m.get("recall_at_5", "-"), m.get("faithfulness", "-"), m.get("rewrite_acc", "-"),
            m.get("clarify_acc", "-"), m.get("refuse_acc", "-"), m.get("p50_latency_s", "-")))
    return "\n".join(lines) + "\n"


def _sha256(path: str) -> str:
    """计算数据集或提示词内容哈希，用于定位实验输入版本。"""
    with open(path, "rb") as file:
        return hashlib.sha256(file.read()).hexdigest()


def build_run_metadata(dataset_path: str, answer_prompt_path: str = "", repeats: int = 1) -> dict:
    """记录复现实验所需的代码、数据、Prompt、模型和环境指纹。"""
    def git(*args) -> str:
        """读取 Git 元数据；非仓库或命令不可用时显式记录 unknown。"""
        try:
            return subprocess.check_output(["git", *args], cwd=ROOT, text=True,
                                           stderr=subprocess.DEVNULL).strip()
        except Exception:
            return "unknown"

    prompt_path = answer_prompt_path or os.path.join(ROOT, "prompts", "answer.txt")
    if answer_prompt_path and not os.path.isabs(prompt_path):
        prompt_path = os.path.join(ROOT, prompt_path)
    return {
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "git_commit": git("rev-parse", "HEAD"),
        "git_dirty": bool(git("status", "--porcelain")),
        "python": sys.version,
        "platform": platform.platform(),
        "llm_model": settings.LLM_MODEL,
        "agent_model": settings.AGENT_MODEL or settings.LLM_MODEL,
        "temperature": settings.LLM_TEMPERATURE,
        "dataset_path": os.path.relpath(dataset_path, ROOT),
        "dataset_sha256": _sha256(dataset_path),
        "answer_prompt_sha256": _sha256(prompt_path) if os.path.exists(prompt_path) else "missing",
        "repeats": repeats,
        "retrieval": {
            "recall_top_k": settings.RECALL_TOP_K,
            "rrf_k": settings.RRF_K,
            "rerank_drop_threshold": settings.RERANK_DROP_THRESHOLD,
            "rewrite_history_limit": settings.REWRITE_HISTORY_LIMIT,
            "hyde_enabled": settings.HYDE_ENABLED,
            "web_search_enabled": settings.WEB_SEARCH_ENABLED,
        },
    }


def main() -> None:
    """应用单变量覆盖、逐题评测，并输出 JSON、Markdown 与 bad cases。"""
    parser = argparse.ArgumentParser(description="travel-agent 离线评估")
    parser.add_argument("--name", required=True, help="本次评估名称（如 baseline / exp1_A）")
    parser.add_argument("--answer-prompt", default="", help="覆盖 answer prompt 路径（相对项目根，A/B 实验①用）")
    parser.add_argument("--cliff", type=float, default=None, help="覆盖 RERANK_DROP_THRESHOLD（实验②用）")
    parser.add_argument("--rewrite-limit", type=int, default=None, help="覆盖 REWRITE_HISTORY_LIMIT（实验③用）")
    parser.add_argument("--repeat", type=int, default=1, help="每个样本重复次数，用于估计波动与置信区间")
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

    repeat_count = max(args.repeat, 1)
    expanded = [(run_index, item) for run_index in range(1, repeat_count + 1) for item in items]
    logger.info("==== 评估开始：{}（{} 题 x {} 次，覆盖 {}）====", args.name, len(items), repeat_count,
                overrides or "无（基线/原配置）")
    results = []
    bad_rows = []
    bad_cases_path = os.path.join(RESULTS_DIR, "bad_cases.md")
    for i, (run_index, item) in enumerate(expanded, 1):
        try:
            r = run_one(item, answer_prompt_path=args.answer_prompt)
            r["repeat_index"] = run_index
        except Exception as e:  # noqa: BLE001 —— 单题失败不阻断评估整体
            logger.error("[eval {}] 评估失败：{}", item["qid"], e)
            r = {"qid": item["qid"], "layer": item["layer"], "query": item["query"],
                 "behavior": "error", "answer": f"评估异常: {e}", "cited_docs": [],
                 "context_docs": [], "latency_s": 0, "total_tokens": 0,
                 "behavior_correct": False}
        r["diagnosis"] = r.get("diagnosis") or diagnose_rag_case(r, item)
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
            diagnosis = r.get("diagnosis") or {}
            bad_rows.append({"qid": r["qid"], "layer": r["layer"], "query": r["query"],
                             "reason": "；".join(reasons), "behavior": r.get("behavior"),
                             "expected": item.get("expected_behavior"),
                             "cited_docs": r.get("cited_docs"), "expected_docs": item.get("expected_docs"),
                             "faithfulness": r.get("faithfulness"), "faith_reason": "; ".join(r.get("faith_reasons", [])[:1]),
                             "answer": r.get("answer"), "diagnosis": diagnosis})
        logger.info("[{}/{}] {}#{} 完成：行为={} 正确={}", i, len(expanded), r["qid"], run_index,
                    r.get("behavior"), r.get("behavior_correct"))

    # 恢复配置
    settings.RERANK_DROP_THRESHOLD = saved_cliff
    settings.REWRITE_HISTORY_LIMIT = saved_limit

    metrics = aggregate(results)
    # 落 JSON（A/B runner 直接读这里的矩阵）
    out_json = os.path.join(RESULTS_DIR, f"results_{args.name}.json")
    with open(out_json, "w", encoding="utf-8") as f:
        json.dump({"name": args.name, "overrides": overrides,
                   "run_metadata": build_run_metadata(EVAL_SET_PATH, args.answer_prompt, repeat_count),
                   "metrics": metrics, "results": results},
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
