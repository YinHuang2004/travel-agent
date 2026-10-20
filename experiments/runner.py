# -*- coding: utf-8 -*-
"""A/B 实验执行器：按 registry 定义跑各变体，逐题结果矩阵落 JSON。

用法：
    uv run python -m experiments.runner --exp answer_prompt          # 跑单个实验全部变体
    uv run python -m experiments.runner --exp cliff_threshold --limit 4   # 冒烟（只跑前4题）
    uv run python -m experiments.runner --all                        # 顺序跑全部实验

结果落盘：data/eval/results_<实验名>_<变体名>.json（与 run_eval 输出同 schema，
供 report.py 聚合对比）。
"""
import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.conf.settings import settings  # noqa: E402
from app.core.logger import logger  # noqa: E402
from experiments.registry import EXPERIMENTS  # noqa: E402
from scripts.run_eval import RESULTS_DIR, aggregate, load_eval_set, run_one  # noqa: E402


def _apply_variant(variant_cfg: dict) -> dict:
    """应用变体参数（monkey-patch settings），返回恢复函数。单变量原则由 registry 保证。"""
    saved = {}

    def _restore():
        for key, val in saved.items():
            setattr(settings, key, val)

    if "cliff" in variant_cfg:
        saved["RERANK_DROP_THRESHOLD"] = settings.RERANK_DROP_THRESHOLD
        settings.RERANK_DROP_THRESHOLD = float(variant_cfg["cliff"])
    if "rewrite_limit" in variant_cfg:
        saved["REWRITE_HISTORY_LIMIT"] = settings.REWRITE_HISTORY_LIMIT
        settings.REWRITE_HISTORY_LIMIT = int(variant_cfg["rewrite_limit"])
    return _restore


def run_variant(exp_name: str, variant_name: str, variant_cfg: dict, items: list) -> str:
    """跑一个变体，落 results_<exp>_<variant>.json，返回文件路径。

    升级：逐题增量落盘（partial=true 标记）——配额耗尽/中断时已完成题目不丢失，
    report.py 按有效行聚合即可直接出报告，无需整变体重跑。
    """
    restore = _apply_variant(variant_cfg)
    prompt_path = variant_cfg.get("answer_prompt", "")
    out_path = os.path.join(RESULTS_DIR, f"results_{exp_name}_{variant_name}.json")
    results = []

    def _dump(final: bool) -> None:
        metrics = aggregate([r for r in results if r.get("behavior") != "error"] or results)
        out = {
            "exp": exp_name, "variant": variant_name, "config": variant_cfg,
            "n_questions": len(items), "completed": len(results), "partial": not final,
            "run_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "metrics": metrics, "results": results,
        }
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=2)

    try:
        logger.info("==== [{}] 变体 {} 开始：{} 题 ====", exp_name, variant_name, len(items))
        for i, item in enumerate(items, 1):
            try:
                r = run_one(item, answer_prompt_path=prompt_path)
            except Exception as e:  # noqa: BLE001 —— 单题失败不阻断实验
                logger.error("[{}] 变体 {} 题 {} 失败：{}", exp_name, variant_name, item["qid"], e)
                r = {"qid": item["qid"], "layer": item["layer"], "query": item["query"],
                     "behavior": "error", "answer": f"评估异常: {e}", "cited_docs": [],
                     "context_docs": [], "latency_s": 0, "total_tokens": 0, "behavior_correct": False}
            results.append(r)
            _dump(final=False)  # 逐题落盘：中断可续（report 按有效行聚合）
            logger.info("[{}] {} {}/{} 行为={} 正确={}", exp_name, variant_name, i, len(items),
                        r.get("behavior"), r.get("behavior_correct"))
    finally:
        restore()  # 无论成败都恢复 settings，绝不污染后续实验
        _dump(final=True)

    logger.info("==== [{}] 变体 {} 完成：{} ====", exp_name, variant_name,
                json.dumps(metrics_summary(out_path), ensure_ascii=False))
    return out_path


def metrics_summary(out_path: str) -> dict:
    """读取落盘 JSON 的整体指标（日志用）。"""
    try:
        with open(out_path, "r", encoding="utf-8") as f:
            return json.load(f)["metrics"]["overall"]
    except Exception:  # noqa: BLE001
        return {}


def run_experiment(exp_name: str, limit: int = 0, only_variants: list = None) -> list:
    """跑一个实验的（指定）变体，返回结果文件路径列表。"""
    exp = EXPERIMENTS[exp_name]
    items = load_eval_set()
    # 与 run_eval 一致：按扩展开关过滤层
    if not settings.VIDEO_RETRIEVAL_ENABLED:
        items = [it for it in items if it["layer"] != "video"]
    if not settings.MULTIMODAL_ENABLED:
        items = [it for it in items if it["layer"] != "multimodal"]
    if limit:
        items = items[:limit]
    paths = []
    for vname, vcfg in exp["variants"].items():
        if only_variants and vname not in only_variants:
            continue
        paths.append(run_variant(exp_name, vname, vcfg, items))
    return paths


def main() -> None:
    parser = argparse.ArgumentParser(description="A/B 实验执行器")
    parser.add_argument("--exp", default="", help="实验名（registry.EXPERIMENTS 的 key）")
    parser.add_argument("--all", action="store_true", help="顺序跑全部实验")
    parser.add_argument("--variants", default="", help="只跑指定变体，逗号分隔（如 B,C），用于补跑")
    parser.add_argument("--limit", type=int, default=0, help="只跑前 N 题（冒烟用）")
    args = parser.parse_args()

    only = [v.strip() for v in args.variants.split(",") if v.strip()] or None
    if args.all:
        for exp_name in EXPERIMENTS:
            run_experiment(exp_name, limit=args.limit, only_variants=only)
    elif args.exp:
        if args.exp not in EXPERIMENTS:
            raise SystemExit(f"未知实验：{args.exp}（可选：{list(EXPERIMENTS)}）")
        run_experiment(args.exp, limit=args.limit, only_variants=only)
    else:
        raise SystemExit("指定 --exp <名称> 或 --all")


if __name__ == "__main__":
    main()
