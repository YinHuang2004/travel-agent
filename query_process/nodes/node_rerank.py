# -*- coding: utf-8 -*-
"""节点5-重排序裁决：gte-rerank-v2 精排 + 防断崖动态截断 Top-K。

防断崖算法：按相关性分数降序排列，分数出现"断崖式下跌"的位置（低于最高分的
DROP_THRESHOLD 比例）即为相关与无关的分界线，在那里截断——K 不是写死的，
而是由分数分布动态决定。
"""
from typing import List

from app.clients.siliconflow_rerank import rerank
from app.conf.settings import settings
from app.core.logger import logger
from query_process.state import QueryState


def rerank_nodes(state: QueryState) -> dict:
    """精排融合候选并按分数断崖动态截断，同时生成可追溯引用。"""
    fused = state["fused"]
    if not fused:
        return {"context": [], "citations": []}

    results = rerank(state["rewritten_query"], [f["content"] for f in fused],
                     top_n=min(len(fused), settings.RERANK_TOP_K_MAX * 3))
    ranked: List[dict] = []
    for r in results:
        item = dict(fused[r["index"]])
        item["rerank_score"] = float(r["relevance_score"])
        ranked.append(item)
    ranked.sort(key=lambda x: x["rerank_score"], reverse=True)

    # 首个低于最高分比例阈值的位置被视为相关性断崖。
    top_score = ranked[0]["rerank_score"] if ranked else 0.0
    cut = len(ranked)
    for i, item in enumerate(ranked):
        if item["rerank_score"] < top_score * settings.RERANK_DROP_THRESHOLD:
            cut = i
            break
    k = max(settings.RERANK_TOP_K_MIN, min(cut, settings.RERANK_TOP_K_MAX))
    selected = ranked[:k]

    context = [{
        "id": s["id"],
        "content": s["content"],
        "metadata": s["metadata"],
        "rerank_score": s["rerank_score"],
        "routes": s["routes"],
    } for s in selected]

    # 引用来源（去重，保证可追溯；视频片段扩展时间轴字段）
    seen, citations = set(), []
    image_citations = []
    for c in context:
        m = c["metadata"]
        key = m.get("file_title", "")
        if key and key not in seen:
            seen.add(key)
            cite = {
                "file_title": key,
                "city": m.get("city", ""),
                "category": m.get("category", ""),
                "source_path": m.get("source_path", ""),
            }
            # 视频引用保留时间轴，前端可直接定位到相关片段。
            if m.get("video_title"):
                cite.update({
                    "video_title": m.get("video_title", ""),
                    "scenic_area": m.get("scenic_area", ""),
                    "start_time": m.get("start_time", ""),
                    "end_time": m.get("end_time", ""),
                })
            citations.append(cite)
        # 图片引用单独发送，避免普通文本引用协议承载媒体展示字段。
        if m.get("chunk_type") == "image" or m.get("image_url"):
            image_citations.append({
                "file_title": m.get("file_title", ""),
                "image_url": m.get("image_url", ""),
                "description": c["content"][:120],
                "scenic_area": m.get("scenic_area", m.get("city", "")),
            })

    scores_str = ", ".join(f"{c['rerank_score']:.2f}" for c in context)
    logger.info("重排序：{} 候选 -> Top-{}（{}），断崖位={}，最高分={:.2f}",
                len(ranked), k, scores_str, cut, top_score)
    return {"context": context, "citations": citations, "image_citations": image_citations}
