# -*- coding: utf-8 -*-
"""本地 BGE-M3 向量化（与原版掌柜智库一致）：稠密向量 + 稀疏向量（lexical weights）。

- 稠密：1024 维语义向量，负责"懂意思"的泛化检索；
- 稀疏：词项权重字典 {token_id: weight}，负责术语/关键词精确匹配；
- 两者一并写入 Milvus，检索时由 Milvus hybrid_search + RRFRanker 服务端融合。
模型懒加载（首次调用才加载约 2.3GB 权重），CPU 推理（BGE_FP16=0 关闭半精度）。
"""
import threading
from typing import Dict, List, Tuple

from app.conf.settings import settings
from app.core.logger import logger

_ef = None
_lock = threading.Lock()


def _get_ef():
    """按需创建进程级 BGE-M3 实例，并用双重检查避免并发重复加载大模型。"""
    global _ef
    if _ef is None:
        with _lock:
            if _ef is None:
                from pymilvus.model.hybrid import BGEM3EmbeddingFunction
                logger.info("加载本地 BGE-M3 模型：{}（device={}）", settings.BGE_M3_PATH, settings.BGE_DEVICE)
                _ef = BGEM3EmbeddingFunction(
                    model_name=settings.BGE_M3_PATH,
                    device=settings.BGE_DEVICE,
                    use_fp16=settings.BGE_FP16,
                )
                logger.info("BGE-M3 加载完成：dense_dim={}", _ef.dim["dense"])
    return _ef


def _sparse_csr_to_dicts(csr) -> List[Dict[int, float]]:
    """scipy 稀疏矩阵 -> Milvus 需要的 [{col: weight}, ...] 行字典列表。"""
    out = []
    csr = csr.tocsr()
    for row in range(csr.shape[0]):
        start, end = csr.indptr[row], csr.indptr[row + 1]
        out.append({int(col): float(val) for col, val in zip(csr.indices[start:end], csr.data[start:end])})
    return out


def embed_documents(texts: List[str]) -> Tuple[List[List[float]], List[Dict[int, float]]]:
    """文档批量编码：返回 (dense, sparse)。"""
    ef = _get_ef()
    result = ef.encode_documents(texts)
    return [list(map(float, v)) for v in result["dense"]], _sparse_csr_to_dicts(result["sparse"])


def embed_queries(texts: List[str]) -> Tuple[List[List[float]], List[Dict[int, float]]]:
    """查询编码：返回 (dense, sparse)。"""
    ef = _get_ef()
    result = ef.encode_queries(texts)
    return [list(map(float, v)) for v in result["dense"]], _sparse_csr_to_dicts(result["sparse"])
