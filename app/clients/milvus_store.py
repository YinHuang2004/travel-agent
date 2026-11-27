# -*- coding: utf-8 -*-
"""向量库：Milvus（本地内嵌引擎 milvus-lite，同一套 pymilvus API，可无缝切服务器版）。

与原版掌柜智库完全对齐的双集合设计：
- kb_chunks   : 切片集合，字段 = id/content/city/category/file_title/source_path/part + dense(1024) + sparse
- kb_item_names: 主体名集合，字段 = id/name/city/category/file_title + dense + sparse
检索 = hybrid_search(稠密 + 稀疏两路 AnnSearchRequest, RRFRanker(k=60))，支持标量 expr 过滤（范围检索）。
"""
import json
import threading
from typing import Dict, List, Optional, Tuple

from pymilvus import AnnSearchRequest, DataType, MilvusClient, RRFRanker, WeightedRanker

from app.conf.settings import settings
from app.core.logger import logger
from app.utils.tenant_utils import TenantIsolationError, validate_tenant_id

_client: Optional[MilvusClient] = None
_client_lock = threading.Lock()
_MILVUS_GRPC_OPTIONS = {
    # PyMilvus 3.0.2 默认频繁发送 keepalive，且允许空闲 ping；Milvus Lite 会以
    # ENHANCE_YOUR_CALM / too_many_pings 主动断开。空闲禁 ping，活动连接放宽到 2 分钟。
    "grpc.keepalive_time_ms": 120_000,
    "grpc.keepalive_timeout_ms": 20_000,
    "grpc.keepalive_permit_without_calls": False,
}
DENSE_DIM = 1024  # BGE-M3 稠密维度

# 扩展字段同时承载增量更新、租户隔离和多模态元数据；旧集合仍允许只读检索。
_V2_CHUNK_FIELDS = ["tenant_id", "file_hash", "updated_at", "chunk_type",
                    "start_time", "end_time", "video_title", "scenic_area", "image_url"]


def _collection_fields(name: str) -> List[str]:
    """读取集合字段；集合不存在或 Milvus 暂不可用时返回空列表供兼容逻辑判断。"""
    try:
        desc = get_client().describe_collection(name)
        return [f["name"] for f in desc.get("fields", [])]
    except Exception:  # noqa: BLE001
        return []


def is_chunks_v2() -> bool:
    """切片集合是否已是 v2 schema（含 tenant_id）。"""
    if not _has_collection(settings.CHUNKS_COLLECTION):
        return True  # 不存在时按"可创建 v2"处理
    return "tenant_id" in _collection_fields(settings.CHUNKS_COLLECTION)


def ensure_v2_collections() -> bool:
    """确保两个集合为 v2 schema；legacy 存在则 drop（由调用方负责随后重建数据）。

    返回 True=执行了迁移（数据被清空，需要重新导入）；False=无需迁移。
    触发时机：开启多租户 / 视频检索 / 多模态检索后的首次导入。
    """
    client = get_client()
    migrated = False
    for name in (settings.CHUNKS_COLLECTION, settings.ITEM_NAME_COLLECTION):
        if _has_collection(name) and "tenant_id" not in _collection_fields(name):
            client.drop_collection(name)
            logger.warning("检测到 legacy schema（无 tenant_id），已删除集合 {} 以迁移 v2（需重新导入）", name)
            migrated = True
    return migrated


def get_client() -> MilvusClient:
    """复用 Milvus 客户端，避免每次检索都重新打开本地数据库或网络连接。"""
    global _client
    if _client is None:
        with _client_lock:
            if _client is None:
                _client = MilvusClient(
                    settings.MILVUS_DB_PATH,
                    grpc_options=dict(_MILVUS_GRPC_OPTIONS),
                )
    return _client


def close_client() -> None:
    """在服务退出时关闭共享 gRPC channel，避免开发热重载残留连接。"""
    global _client
    with _client_lock:
        client, _client = _client, None
    if client is not None:
        client.close()


def _has_collection(name: str) -> bool:
    """统一集合存在性检查，便于创建、迁移和测试替换客户端。"""
    return get_client().has_collection(name)


def _tenant_expr(collection_name: str, tenant_id: Optional[str]) -> str:
    """生成强制租户过滤；多租户模式缺字段时拒绝查询，绝不降级为全库检索。"""
    if tenant_id is None:
        if settings.MULTI_TENANT_ENABLED:
            raise TenantIsolationError("多租户模式下查询必须显式提供 tenant_id")
        return ""
    tenant = validate_tenant_id(tenant_id)
    if "tenant_id" not in _collection_fields(collection_name):
        if settings.MULTI_TENANT_ENABLED:
            raise TenantIsolationError(
                f"集合 {collection_name} 缺少 tenant_id 字段，请完成 v2 迁移并重新导入"
            )
        return ""
    return f"tenant_id == {json.dumps(tenant, ensure_ascii=False)}"


def _ensure_chunks_collection() -> None:
    """创建并加载切片集合；已存在的集合只尝试恢复到可检索状态。"""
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
    # 默认值允许迁移后的旧文档与新文档共用同一读取路径。
    schema.add_field("tenant_id", DataType.VARCHAR, max_length=64, default_value="default")
    schema.add_field("file_hash", DataType.VARCHAR, max_length=64, default_value="")
    schema.add_field("updated_at", DataType.VARCHAR, max_length=32, default_value="")
    schema.add_field("chunk_type", DataType.VARCHAR, max_length=16, default_value="text")   # text|video|image
    schema.add_field("start_time", DataType.VARCHAR, max_length=16, default_value="")       # 视频片段起
    schema.add_field("end_time", DataType.VARCHAR, max_length=16, default_value="")         # 视频片段止
    schema.add_field("video_title", DataType.VARCHAR, max_length=256, default_value="")     # 视频标题
    schema.add_field("scenic_area", DataType.VARCHAR, max_length=256, default_value="")     # 所属景区
    schema.add_field("image_url", DataType.VARCHAR, max_length=512, default_value="")       # 图片公网地址
    schema.add_field("dense", DataType.FLOAT_VECTOR, dim=DENSE_DIM)
    schema.add_field("sparse", DataType.SPARSE_FLOAT_VECTOR)

    index_params = client.prepare_index_params()
    index_params.add_index(field_name="dense", index_type="FLAT", metric_type="IP")
    index_params.add_index(field_name="sparse", index_type="SPARSE_INVERTED_INDEX", metric_type="IP")
    client.create_collection(settings.CHUNKS_COLLECTION, schema=schema, index_params=index_params)
    client.load_collection(settings.CHUNKS_COLLECTION)
    logger.info("创建集合并加载 {}", settings.CHUNKS_COLLECTION)


def _ensure_names_collection() -> None:
    """创建并加载主体名集合，用于目的地确认阶段的轻量混合检索。"""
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
    # v2：租户隔离字段（主体名集合同样按租户过滤）
    schema.add_field("tenant_id", DataType.VARCHAR, max_length=64, default_value="default")
    schema.add_field("dense", DataType.FLOAT_VECTOR, dim=DENSE_DIM)
    schema.add_field("sparse", DataType.SPARSE_FLOAT_VECTOR)

    index_params = client.prepare_index_params()
    index_params.add_index(field_name="dense", index_type="FLAT", metric_type="IP")
    index_params.add_index(field_name="sparse", index_type="SPARSE_INVERTED_INDEX", metric_type="IP")
    client.create_collection(settings.ITEM_NAME_COLLECTION, schema=schema, index_params=index_params)
    client.load_collection(settings.ITEM_NAME_COLLECTION)
    logger.info("创建集合并加载 {}", settings.ITEM_NAME_COLLECTION)


def reset_collections(tenant_id: str = None) -> None:
    """清空知识库（导入幂等）。

    升级修复（多租户正确性）：tenant_id 给定且集合为 v2 schema 时，只删该租户的
    数据（按 expr 删除），**绝不能 drop 整个集合**——否则租户 B 的重建会把
    租户 A 和 default 的数据全部清掉（冒烟真实踩坑）。legacy schema 无租户
    字段，保持升级前"drop 重建"行为。
    """
    client = get_client()
    for name in (settings.CHUNKS_COLLECTION, settings.ITEM_NAME_COLLECTION):
        if not _has_collection(name):
            continue
        if tenant_id:
            expr = _tenant_expr(name, tenant_id)
            if not expr:
                client.drop_collection(name)
                logger.info("已删除 legacy 集合 {}", name)
                continue
            client.delete(name, filter=expr)
            logger.info("已清空租户数据：{}（tenant={}，集合保留）", name, tenant_id)
        else:
            if settings.MULTI_TENANT_ENABLED:
                raise TenantIsolationError("多租户模式禁止无 tenant_id 清空整个集合")
            client.drop_collection(name)
            logger.info("已删除集合 {}", name)


def upsert_chunks(chunks: List[Dict], dense: List[List[float]], sparse: List[Dict]) -> None:
    """批量写入切片（稠密+稀疏一并入库；v2 schema 额外写入租户/增量/视频/图片字段）。"""
    _ensure_chunks_collection()
    v2 = is_chunks_v2()
    rows = []
    for i, c in enumerate(chunks):
        row = {
            "id": c["id"],
            "content": c["content"],
            "city": c.get("city", ""),
            "category": c.get("category", ""),
            "file_title": c.get("file_title", ""),
            "source_path": c.get("source_path", ""),
            "part": int(c.get("part", 0)),
            "dense": dense[i],
            "sparse": sparse[i],
        }
        if v2:
            row.update({
                "tenant_id": c.get("tenant_id", "default"),
                "file_hash": c.get("file_hash", ""),
                "updated_at": c.get("updated_at", ""),
                "chunk_type": c.get("chunk_type", "text"),
                "start_time": c.get("start_time", ""),
                "end_time": c.get("end_time", ""),
                "video_title": c.get("video_title", ""),
                "scenic_area": c.get("scenic_area", ""),
                "image_url": c.get("image_url", ""),
            })
        rows.append(row)
    # milvus-lite 小批量插入
    for start in range(0, len(rows), 100):
        get_client().insert(settings.CHUNKS_COLLECTION, rows[start:start + 100])
    logger.info("切片入库：{} 条 -> {}（schema={}）", len(rows), settings.CHUNKS_COLLECTION, "v2" if v2 else "legacy")


def upsert_item_names(items: List[Dict], dense: List[List[float]], sparse: List[Dict]) -> None:
    """写入主体名集合。items 元素字段：id/name/city/category/file_title（v2 增 tenant_id）。"""
    _ensure_names_collection()
    v2 = "tenant_id" in _collection_fields(settings.ITEM_NAME_COLLECTION)
    rows = []
    for j, i in enumerate(items):
        row = {
            "id": i["id"],
            "name": i["name"],
            "city": i.get("city", ""),
            "category": i.get("category", ""),
            "file_title": i.get("file_title", ""),
            "dense": dense[j],
            "sparse": sparse[j],
        }
        if v2:
            row["tenant_id"] = i.get("tenant_id", "default")
        rows.append(row)
    get_client().insert(settings.ITEM_NAME_COLLECTION, rows)
    logger.info("主体名入库：{} 条 -> {}", len(rows), settings.ITEM_NAME_COLLECTION)


def delete_by_file(file_title: str, tenant_id: str = "default") -> int:
    """按 file_title 删除切片与主体名（增量替换 / 管理页删除文档）。返回被删除集合数。"""
    client = get_client()
    deleted = 0
    if _has_collection(settings.CHUNKS_COLLECTION):
        expr = _and_expr([
            f"file_title == {json.dumps(file_title, ensure_ascii=False)}",
            _tenant_expr(settings.CHUNKS_COLLECTION, tenant_id),
        ])
        client.delete(settings.CHUNKS_COLLECTION, filter=expr)
        deleted += 1
    if _has_collection(settings.ITEM_NAME_COLLECTION):
        expr = _and_expr([
            f"file_title == {json.dumps(file_title, ensure_ascii=False)}",
            _tenant_expr(settings.ITEM_NAME_COLLECTION, tenant_id),
        ])
        client.delete(settings.ITEM_NAME_COLLECTION, filter=expr)
        deleted += 1
    logger.info("按文档删除切片：{}（tenant={}）", file_title, tenant_id)
    return deleted


def _expr_for_cities(confirmed: List[str]) -> str:
    """确认目的地 -> Milvus 标量过滤表达式（单城市 ==，多城市 in）。"""
    if not confirmed:
        return ""
    if len(confirmed) == 1:
        return f"city == {json.dumps(confirmed[0], ensure_ascii=False)}"
    cities = ", ".join(json.dumps(c, ensure_ascii=False) for c in confirmed)
    return f"city in [{cities}]"


def _and_expr(exprs: List[str]) -> str:
    """拼接多个过滤表达式（AND），跳过空串。"""
    parts = [e for e in exprs if e]
    return " and ".join(f"({e})" for e in parts)


def hybrid_search_chunks(query_dense: List[float], query_sparse: Dict,
                         top_k: int = 10, confirmed_cities: Optional[List[str]] = None,
                         tenant_id: Optional[str] = None) -> List[Dict]:
    """混合检索：稠密+稀疏两路 -> Milvus 服务端 RRFRanker 融合。

    标量过滤：city（范围检索）+ tenant_id。多租户模式遇到 legacy schema 时 fail-closed。
    """
    _ensure_chunks_collection()
    exprs = [_expr_for_cities(confirmed_cities or []),
             _tenant_expr(settings.CHUNKS_COLLECTION, tenant_id)]
    expr = _and_expr(exprs) or None
    req_dense = AnnSearchRequest(data=[query_dense], anns_field="dense",
                                 param={"metric_type": "IP"}, limit=top_k, expr=expr)
    req_sparse = AnnSearchRequest(data=[query_sparse], anns_field="sparse",
                                  param={"metric_type": "IP"}, limit=top_k, expr=expr)
    # v2 schema 才有扩展字段；legacy 集合请求不存在字段会报错，需条件化
    if is_chunks_v2():
        output_fields = ["content", "city", "category", "file_title", "source_path", "part", "tenant_id",
                         "chunk_type", "start_time", "end_time", "video_title", "scenic_area", "image_url"]
    else:
        output_fields = ["content", "city", "category", "file_title", "source_path", "part"]
    res = get_client().hybrid_search(
        settings.CHUNKS_COLLECTION,
        reqs=[req_dense, req_sparse],
        ranker=RRFRanker(settings.RRF_K),
        limit=top_k,
        output_fields=output_fields,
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
                "tenant_id": e.get("tenant_id", settings.DEFAULT_TENANT),
                # v2 扩展字段（视频/图片/租户）——legacy 集合取不到时为默认值
                "chunk_type": e.get("chunk_type", "text"),
                "start_time": e.get("start_time", ""),
                "end_time": e.get("end_time", ""),
                "video_title": e.get("video_title", ""),
                "scenic_area": e.get("scenic_area", ""),
                "image_url": e.get("image_url", ""),
            },
            "score": float(r.get("distance", 0.0)),  # RRF 融合分
        })
    return hits


def hybrid_search_item_names(query_dense: List[float], query_sparse: Dict, top_k: int = 5,
                             tenant_id: Optional[str] = None) -> List[Dict]:
    """主体名混合检索（对应原版 kb_item_names 检索）：返回 [{name, city, category, score}]。"""
    _ensure_names_collection()
    expr = _tenant_expr(settings.ITEM_NAME_COLLECTION, tenant_id)
    req_dense = AnnSearchRequest(data=[query_dense], anns_field="dense",
                                 param={"metric_type": "IP"}, limit=top_k, expr=expr or None)
    req_sparse = AnnSearchRequest(data=[query_sparse], anns_field="sparse",
                                  param={"metric_type": "IP"}, limit=top_k, expr=expr or None)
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


def count_chunks(tenant_id: Optional[str] = None) -> int:
    """返回当前租户切片行数；多租户模式禁止返回无范围的全局计数。"""
    if not _has_collection(settings.CHUNKS_COLLECTION):
        return 0
    # Milvus Lite 重启后集合可能处于 released；统计接口也必须先 load，
    # 否则管理页会把查询异常误显示成 0 条。
    _ensure_chunks_collection()
    expr = _tenant_expr(settings.CHUNKS_COLLECTION, tenant_id)
    if expr:
        rows = get_client().query(settings.CHUNKS_COLLECTION, filter=expr, output_fields=["count(*)"])
        return int(rows[0].get("count(*)", 0)) if rows else 0
    return get_client().get_collection_stats(settings.CHUNKS_COLLECTION)["row_count"]


def hybrid_search_item_names_norm(query_dense: List[float], query_sparse: Dict, top_k: int = 5,
                                  tenant_id: Optional[str] = None) -> List[Dict]:
    """主体名检索（归一化相似度 0~1）：与原版 node_item_name_confirm 完全对齐。

    区别：hybrid_search_item_names 用 RRFRanker（返回 RRF 分，用于排序）；
    本方法用 WeightedRanker(0.8, 0.2, norm_score=True) 返回归一化相似度，
    量纲对齐原版四级阈值（>0.95 确信 / 0.8~0.95 候选 / 0.6~0.8 疑似 / <0.6 丢弃）。
    注意：旅游场景"目的地"语义匹配归一化分数整体偏低（正确命中约 0.64~0.67），
    阈值已在 node_item_confirm 按实际分布标定，机制与原版一致。
    v2：支持 tenant_id 过滤（多租户行级隔离）。
    """
    _ensure_names_collection()
    expr = _tenant_expr(settings.ITEM_NAME_COLLECTION, tenant_id) or None
    req_dense = AnnSearchRequest(data=[query_dense], anns_field="dense",
                                 param={"metric_type": "IP"}, limit=top_k, expr=expr)
    req_sparse = AnnSearchRequest(data=[query_sparse], anns_field="sparse",
                                  param={"metric_type": "IP"}, limit=top_k, expr=expr)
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
