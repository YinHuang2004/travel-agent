# -*- coding: utf-8 -*-
"""Rerank 客户端：SiliconFlow BAAI/bge-reranker-v2-m3（与原版掌柜智库同一重排模型）。"""
from typing import List, Dict

import httpx

from app.conf.settings import settings
from app.core.logger import logger

MAX_RETRIES = 3


def rerank(query: str, documents: List[str], top_n: int = 10) -> List[Dict]:
    """
    对候选文档按与 query 的相关性精排。

    :return: [{"index": 原文档下标, "relevance_score": float}, ...] 按分数降序
    """
    if not documents:
        return []
    url = f"{settings.SILICONFLOW_BASE}/rerank"
    headers = {"Authorization": f"Bearer {settings.SILICONFLOW_API_KEY}", "Content-Type": "application/json"}
    payload = {
        "model": "BAAI/bge-reranker-v2-m3",
        "query": query,
        "documents": [d[:6000] for d in documents],
        "top_n": top_n,
        "return_documents": False,
    }
    last_err = None
    for attempt in range(MAX_RETRIES):
        try:
            resp = httpx.post(url, headers=headers, timeout=60, json=payload)
            resp.raise_for_status()
            results = resp.json()["results"]
            logger.debug("Rerank 完成：{} 个候选 -> {} 个结果", len(documents), len(results))
            return results
        except Exception as e:  # noqa: BLE001
            last_err = e
            logger.warning("Rerank 失败（第 {} 次）：{}", attempt + 1, e)
    # 鲁棒性：重排失败不阻断链路，降级为"按原顺序返回"
    logger.error("Rerank 连续失败，降级返回原始顺序：{}", last_err)
    return [{"index": i, "relevance_score": 0.0} for i in range(min(top_n, len(documents)))]
