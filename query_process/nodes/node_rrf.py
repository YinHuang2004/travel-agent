# -*- coding: utf-8 -*-
"""节点4-RRF 融合：三路召回结果去重合并（"同源数据"合并）+ 倒数排名融合粗排。

RRF 公式：score(chunk) = Σ_routes 1 / (k + rank_i)，k 默认 60。
某 chunk 被越多路线命中、且在各路排名越靠前，融合分越高。
"""
from app.conf.settings import settings
from app.core.logger import logger
from query_process.state import QueryState


def rrf_fusion(state: QueryState) -> dict:
    """按文档 ID 去重三路结果并累加倒数排名分，输出有限精排候选集。"""
    k = settings.RRF_K
    route_scores: dict[str, float] = {}   # chunk_id -> rrf 分
    route_hits: dict[str, int] = {}       # chunk_id -> 命中路线数
    best: dict[str, dict] = {}            # chunk_id -> 最优原文（去重，"同源合并"）

    for route_name in ("dense_hits", "hyde_hits", "web_hits"):
        hits = sorted(state.get(route_name, []), key=lambda x: x["score"], reverse=True)
        for rank, h in enumerate(hits, start=1):
            cid = h["id"]
            route_scores[cid] = route_scores.get(cid, 0.0) + 1.0 / (k + rank)
            route_hits[cid] = route_hits.get(cid, 0) + 1
            if cid not in best or h["score"] > best[cid]["score"]:
                best[cid] = h

    fused = []
    for cid, score in sorted(route_scores.items(), key=lambda x: x[1], reverse=True):
        item = dict(best[cid])
        item["rrf_score"] = score
        item["routes"] = route_hits[cid]
        fused.append(item)

    fused = fused[: settings.RERANK_CANDIDATES]
    logger.info("RRF 融合：{} chunk（多路命中 {} 条）", len(fused), sum(1 for f in fused if f["routes"] > 1))
    return {"fused": fused}
