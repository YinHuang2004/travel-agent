# -*- coding: utf-8 -*-
"""向量库：Milvus（本地内嵌引擎 milvus-lite，同一套 pymilvus API，可无缝切服务器版）。

与原版掌柜智库完全对齐的双集合设计：
- kb_chunks   : 切片集合，字段 = id/content/city/category/file_title/source_path/part + dense(1024) + sparse
- kb_item_names: 主体名集合，字段 = id/name/city/category/file_title + dense + sparse
检索 = hybrid_search(稠密 + 稀疏两路 AnnSearchRequest, RRFRanker(k=60))，支持标量 expr 过滤（范围检索）。
"""
from typing import Dict, List, Optional, Tuple

from pymilvus import AnnSearchRequest, DataType, MilvusClient, RRFRanker, WeightedRanker

from app.conf.settings import settings
from app.core.logger import logger

_client: Optional[MilvusClient] = None
DENSE_DIM = 1024  # BGE-M3 稠密维度


def get_client() -> MilvusClient:
    global _client
    if _client is None:
        _client = MilvusClient(settings.MILVUS_DB_PATH)
    return _client


def _has_collection(name: str) -> bool:
    return get_client().has_collection(name)


def _ensure_chunks_collection() -> None:
    client = get_client()
    if _has_collection(settings.CHUNKS_COLLECTION):
        # milvus-lite 集合重启后为 released，检索前需确保已 load
        try:
            client.load_collection(settings.CHUNKS_COLLECTION)
        except Exception:  # noqa: BLE001 —— 已加载会抛"already loaded"，忽略
            pass
        return
    schema = client.create_schema(auto_id=False)
    schema.add_field("id", DataType.VARCHAR, is_primary=True, max_length=256)
    schema.add_field("content", DataType.VARCHAR, max_length=65535)
    schema.add_field("city", DataType.VARCHAR, max_length=64)
    schema.add_field("category", DataType.VARCHAR, max_length=64)
    schema.add_field("file_title", DataType.VARCHAR, max_length=256)
    schema.add_field("source_path", DataType.VARCHAR, max_length=512)
    schema.add_field("part", DataType.INT64)
    schema.add_field("dense", DataType.FLOAT_VECTOR, dim=DENSE_DIM)
    schema.add_field("sparse", DataType.SPARSE_FLOAT_VECTOR)

    index_params = client.prepare_index_params()
    index_params.add_index(field_name="dense", index_type="FLAT", metric_type="IP")
    index_params.add_index(field_name="sparse", index_type="SPARSE_INVERTED_INDEX", metric_type="IP")
    client.create_collection(settings.CHUNKS_COLLECTION, schema=schema, index_params=index_params)
    client.load_collection(settings.CHUNKS_COLLECTION)
    logger.info("创建集合并加载 {}", settings.CHUNKS_COLLECTION)


def _ensure_names_collection() -> None:
    client = get_client()
    if _has_collection(settings.ITEM_NAME_COLLECTION):
        try:
            client.load_collection(settings.ITEM_NAME_COLLECTION)
        except Exception:  # noqa: BLE001
            pass
        return
    schema = client.create_schema(auto_id=False)
    schema.add_field("id", DataType.VARCHAR, is_primary=True, max_length=256)
    schema.add_field("name", DataType.VARCHAR, max_length=512)
    schema.add_field("city", DataType.VARCHAR, max_length=64)
    schema.add_field("category", DataType.VARCHAR, max_length=64)
    schema.add_field("file_title", DataType.VARCHAR, max_length=256)
    schema.add_field("dense", DataType.FLOAT_VECTOR, dim=DENSE_DIM)
    schema.add_field("sparse", DataType.SPARSE_FLOAT_VECTOR)

    index_params = client.prepare_index_params()
    index_params.add_index(field_name="dense", index_type="FLAT", metric_type="IP")
    index_params.add_index(field_name="sparse", index_type="SPARSE_INVERTED_INDEX", metric_type="IP")
    client.create_collection(settings.ITEM_NAME_COLLECTION, schema=schema, index_params=index_params)
    client.load_collection(settings.ITEM_NAME_COLLECTION)
    logger.info("创建集合并加载 {}", settings.ITEM_NAME_COLLECTION)


def reset_collections() -> None:
    """重建知识库前清空两个集合（导入幂等）。"""
    client = get_client()
    for name in (settings.CHUNKS_COLLECTION, settings.ITEM_NAME_COLLECTION):
        if _has_collection(name):
            client.drop_collection(name)
            logger.info("已删除集合 {}", name)


def upsert_chunks(chunks: List[Dict], dense: List[List[float]], sparse: List[Dict]) -> None:
    """批量写入切片（稠密+稀疏一并入库）。"""
    _ensure_chunks_collection()
    rows = [{
        "id": c["id"],
        "content": c["content"],
        "city": c.get("city", ""),
        "category": c.get("category", ""),
        "file_title": c.get("file_title", ""),
        "source_path": c.get("source_path", ""),
        "part": int(c.get("part", 0)),
        "dense": dense[i],
        "sparse": sparse[i],
    } for i, c in enumerate(chunks)]
    # milvus-lite 小批量插入
    for start in range(0, len(rows), 100):
        get_client().insert(settings.CHUNKS_COLLECTION, rows[start:start + 100])
    logger.info("切片入库：{} 条 -> {}", len(rows), settings.CHUNKS_COLLECTION)


def upsert_item_names(items: List[Dict], dense: List[List[float]], sparse: List[Dict]) -> None:
    """写入主体名集合。items 元素字段：id/name/city/category/file_title"""
    _ensure_names_collection()
    rows = [{
        "id": i["id"],
        "name": i["name"],
        "city": i.get("city", ""),
        "category": i.get("category", ""),
        "file_title": i.get("file_title", ""),
        "dense": dense[j],
        "sparse": sparse[j],
    } for j, i in enumerate(items)]
    get_client().insert(settings.ITEM_NAME_COLLECTION, rows)
    logger.info("主体名入库：{} 条 -> {}", len(rows), settings.ITEM_NAME_COLLECTION)


def _expr_for_cities(confirmed: List[str]) -> str:
    """确认目的地 -> Milvus 标量过滤表达式（单城市 ==，多城市 in）。"""
    if not confirmed:
        return ""
    if len(confirmed) == 1:
        return f'city == "{confirmed[0]}"'
    cities = ", ".join(f'"{c}"' for c in confirmed)
    return f"city in [{cities}]"


def hybrid_search_chunks(query_dense: List[float], query_sparse: Dict,
                         top_k: int = 10, confirmed_cities: Optional[List[str]] = None) -> List[Dict]:
    """混合检索：稠密+稀疏两路 -> Milvus 服务端 RRFRanker 融合，支持 city 范围过滤。"""
    _ensure_chunks_collection()
    expr = _expr_for_cities(confirmed_cities or [])
    req_dense = AnnSearchRequest(data=[query_dense], anns_field="dense",
                                 param={"metric_type": "IP"}, limit=top_k, expr=expr or None)
    req_sparse = AnnSearchRequest(data=[query_sparse], anns_field="sparse",
                                  param={"metric_type": "IP"}, limit=top_k, expr=expr or None)
    res = get_client().hybrid_search(
        settings.CHUNKS_COLLECTION,
        reqs=[req_dense, req_sparse],
        ranker=RRFRanker(settings.RRF_K),
        limit=top_k,
        output_fields=["content", "city", "category", "file_title", "source_path", "part"],
    )
    hits = []
    for r in res[0]:
        e = r["entity"]
        hits.append({
            "id": r["id"],
            "content": e.get("content", ""),
            "metadata": {
                "city": e.get("city", ""),
                "category": e.get("category", ""),
                "file_title": e.get("file_title", ""),
                "source_path": e.get("source_path", ""),
                "part": e.get("part", 0),
            },
            "score": float(r.get("distance", 0.0)),  # RRF 融合分
        })
    return hits


def hybrid_search_item_names(query_dense: List[float], query_sparse: Dict, top_k: int = 5) -> List[Dict]:
    """主体名混合检索（对应原版 kb_item_names 检索）：返回 [{name, city, category, score}]。"""
    _ensure_names_collection()
    req_dense = AnnSearchRequest(data=[query_dense], anns_field="dense",
                                 param={"metric_type": "IP"}, limit=top_k)
    req_sparse = AnnSearchRequest(data=[query_sparse], anns_field="sparse",
                                  param={"metric_type": "IP"}, limit=top_k)
    res = get_client().hybrid_search(
        settings.ITEM_NAME_COLLECTION,
        reqs=[req_dense, req_sparse],
        ranker=RRFRanker(settings.RRF_K),
        limit=top_k,
        output_fields=["name", "city", "category", "file_title"],
    )
    hits = []
    for r in res[0]:
        e = r["entity"]
        hits.append({
            "name": e.get("name", ""),
            "city": e.get("city", ""),
            "category": e.get("category", ""),
            "score": float(r.get("distance", 0.0)),
        })
    return hits


def count_chunks() -> int:
    if not _has_collection(settings.CHUNKS_COLLECTION):
        return 0
    return get_client().get_collection_stats(settings.CHUNKS_COLLECTION)["row_count"]


def hybrid_search_item_names_norm(query_dense: List[float], query_sparse: Dict, top_k: int = 5) -> List[Dict]:
    """主体名检索（归一化相似度 0~1）：与原版 node_item_name_confirm 完全对齐。

    区别：hybrid_search_item_names 用 RRFRanker（返回 RRF 分，用于排序）；
    本方法用 WeightedRanker(0.8, 0.2, norm_score=True) 返回归一化相似度，
    量纲对齐原版四级阈值（>0.95 确信 / 0.8~0.95 候选 / 0.6~0.8 疑似 / <0.6 丢弃）。
    注意：旅游场景"目的地"语义匹配归一化分数整体偏低（正确命中约 0.64~0.67），
    阈值已在 node_item_confirm 按实际分布标定，机制与原版一致。
    """
    _ensure_names_collection()
    req_dense = AnnSearchRequest(data=[query_dense], anns_field="dense",
                                 param={"metric_type": "IP"}, limit=top_k)
    req_sparse = AnnSearchRequest(data=[query_sparse], anns_field="sparse",
                                  param={"metric_type": "IP"}, limit=top_k)
    res = get_client().hybrid_search(
        settings.ITEM_NAME_COLLECTION,
        reqs=[req_dense, req_sparse],
        ranker=WeightedRanker(0.8, 0.2),
        limit=top_k,
        output_fields=["name", "city", "category", "file_title"],
    )
    hits = []
    for r in res[0]:
        e = r["entity"]
        hits.append({
            "name": e.get("name", ""),
            "city": e.get("city", ""),
            "category": e.get("category", ""),
            "score": float(r.get("distance", 0.0)),
        })
    return hits
