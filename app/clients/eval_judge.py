# -*- coding: utf-8 -*-
"""LLM-as-Judge 评估打分器（评估/实验共用）。

职责：
- faithfulness（忠实度）：答案的关键断言是否被检索证据支持，0~1 打分；
- 每项打分跑 2 次取均值，降低 LLM 输出抖动；
- bad case 汇总输出到 data/eval/bad_cases.md 供人工复核。

纪律说明（报告必须标注）：judge 与生成模型同为 qwen-flash，存在"自评偏差风险"
——同一模型给自己生成的答案打分，分数可能系统性偏高，结论以相对比较为主
（A vs B 谁高），绝对值仅供参考。
"""
import json
import os
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, List, Tuple

from app.core.llm_client import chat_json_detailed
from app.core.logger import logger
from app.core.observability import current_trace, run_in_trace

# 评分标准写死在 prompt 里（temperature=0 + JSON 模式保证稳定）
FAITHFULNESS_PROMPT = """你是 RAG 问答系统的严格评估裁判。请判断【答案】中的关键信息断言是否被【检索证据】支持。

评分标准（0~1）：
- 1.0：答案的全部关键断言（景点名/价格/时间/路线等事实）都能在证据中找到出处；
- 0.5~0.9：大部分断言有证据支持，少数为通用常识性补充或轻微演绎；
- 0.1~0.4：相当比例的断言在证据中找不到出处，或与证据矛盾；
- 0.0：答案基本脱离证据、编造事实。

注意：答案声明"知识库中暂无相关信息"且证据确实为空/无关时，应得 1.0（这是诚实拒答，不是幻觉）。
只输出 JSON：{"score": 0.0到1.0之间的数字, "reason": "一句话理由"}

【检索证据】
{context}

【答案】
{answer}
"""


def judge_faithfulness(answer: str, context_blocks: List[str], runs: int = 2) -> Tuple[float, List[str]]:
    """忠实度打分：跑 runs 次取均值，返回 (均分, 每次理由)。

    单次调用失败计 0 分并记录原因（鲁棒性：judge 挂了不阻断评估整体）。
    """
    context_text = "\n\n".join(f"（证据{i + 1}）{c[:800]}" for i, c in enumerate(context_blocks)) or "（无证据）"
    prompt = FAITHFULNESS_PROMPT.replace("{context}", context_text).replace("{answer}", answer[:1500])

    def _one_run(_: int) -> Tuple[float, str]:
        """执行一次独立评分；异常转为零分，使批量评测能够继续并暴露失败。"""
        try:
            raw, _usage = chat_json_detailed(prompt, purpose="judge_faithfulness")
            raw = raw.strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
            data = json.loads(raw)
            score = max(0.0, min(1.0, float(data.get("score", 0.0))))
            return score, str(data.get("reason", ""))[:120]
        except Exception as e:  # noqa: BLE001 —— judge 失败不阻断
            logger.warning("judge_faithfulness 单次评分失败：{}", e)
            return 0.0, f"judge_error: {str(e)[:80]}"

    trace = current_trace()
    with ThreadPoolExecutor(max_workers=runs) as pool:
        futures = [pool.submit(run_in_trace, trace, _one_run, i) for i in range(runs)]
        results = [future.result() for future in futures]
    scores = [r[0] for r in results]
    reasons = [r[1] for r in results]
    avg = sum(scores) / len(scores) if scores else 0.0
    return round(avg, 4), reasons


def append_bad_cases(bad_cases_path: str, rows: List[Dict]) -> None:
    """把 bad case 逐条追加到 markdown（供人工复核）。"""
    if not rows:
        return
    os.makedirs(os.path.dirname(bad_cases_path), exist_ok=True)
    with open(bad_cases_path, "a", encoding="utf-8") as f:
        for r in rows:
            f.write(f"\n## {r.get('qid', '?')}（layer={r.get('layer', '?')}）\n\n")
            f.write(f"- **问题**：{r.get('query', '')}\n")
            f.write(f"- **失败原因**：{r.get('reason', '')}\n")
            diagnosis = r.get("diagnosis") or {}
            if diagnosis:
                f.write(f"- **根因阶段**：{diagnosis.get('stage', '')}\n")
                f.write(f"- **根因类型**：`{diagnosis.get('failure_type', '')}`\n")
                f.write(f"- **判定证据**：{diagnosis.get('evidence', '')}\n")
                f.write(f"- **下一步排查**：{diagnosis.get('next_action', '')}\n")
            f.write(f"- **实际行为**：{r.get('behavior', '')} / 预期：{r.get('expected', '')}\n")
            if r.get("cited_docs") is not None:
                f.write(f"- **引用文档**：{r.get('cited_docs')} / 预期：{r.get('expected_docs')}\n")
            if r.get("faithfulness") is not None:
                f.write(f"- **Faithfulness**：{r.get('faithfulness')}（{r.get('faith_reason', '')}）\n")
            answer = (r.get("answer") or "")[:500]
            f.write(f"- **答案摘要**：{answer}\n")
