# -*- coding: utf-8 -*-
"""节点4/5-向量化与入库：BGE-M3 稠密+稀疏向量化 -> Milvus 双集合（kb_chunks / kb_item_names）。"""
import hashlib
from typing import List

from app.clients import milvus_store
from app.clients.bge_m3_embed import embed_documents
from app.core.logger import logger
from app.utils.tenant_utils import validate_tenant_id


def _stable_vector_id(kind: str, tenant_id: str, *parts: object) -> str:
    """生成租户域内自然键的固定长度主键，避免同名文档跨租户冲突。"""
    raw = "\0".join([kind, validate_tenant_id(tenant_id), *(str(part) for part in parts)])
    return f"{kind}_{hashlib.sha256(raw.encode('utf-8')).hexdigest()}"


def make_chunk_id(tenant_id: str, file_title: str, part: int) -> str:
    """切片主键包含租户、文件名和分片序号。"""
    return _stable_vector_id("chunk", tenant_id, file_title, int(part))


def make_item_name_id(tenant_id: str, item_name: str, category: str) -> str:
    """主体名主键包含租户，允许不同租户维护同名目的地。"""
    return _stable_vector_id("item", tenant_id, item_name, category)


def embed_and_store(docs: List[dict], chunks: List[dict],
                    replace_titles: List[str] = None, tenant_id: str = "default") -> int:
    """全量向量化并入库，返回 chunk 数量。

    ``replace_titles`` 用于增量替换前删除旧切片，``tenant_id`` 贯穿两类集合。
    """
    tenant_id = validate_tenant_id(tenant_id)
    replace_titles = replace_titles or []
    for title in replace_titles:
        milvus_store.delete_by_file(title, tenant_id)

    # 1. chunk 唯一 id
    for c in chunks:
        c["tenant_id"] = tenant_id
        c["id"] = make_chunk_id(tenant_id, c["file_title"], c["part"])

    # 2. BGE-M3 稠密 + 稀疏向量化
    logger.info("开始 BGE-M3 向量化 {} 条切片（稠密+稀疏）...", len(chunks))
    chunk_dense, chunk_sparse = embed_documents([c["content"] for c in chunks])
    milvus_store.upsert_chunks(chunks, chunk_dense, chunk_sparse)

    # 3. 主体名集合（每篇文档一条，名称 = item_name，与原版 kb_item_names 对齐）
    seen, name_items = set(), []
    for doc in docs:
        if doc["item_name"] in seen:
            continue
        seen.add(doc["item_name"])
        name_items.append({
            "id": make_item_name_id(tenant_id, doc["item_name"], doc["category"]),
            "name": f"{doc['item_name']} 旅游 {doc['category']}",
            "city": doc["city"],
            "category": doc["category"],
            "file_title": doc["file_title"],
            "tenant_id": tenant_id,
        })
    name_dense, name_sparse = embed_documents([i["name"] for i in name_items])
    milvus_store.upsert_item_names(name_items, name_dense, name_sparse)

    logger.info("入库完成：{} 切片 / {} 主体名（tenant={}）", len(chunks), len(name_items), tenant_id)
    return len(chunks)
