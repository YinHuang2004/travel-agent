# -*- coding: utf-8 -*-
"""节点4/5-向量化与入库：BGE-M3 稠密+稀疏向量化 -> Milvus 双集合（kb_chunks / kb_item_names）。"""
from typing import List

from app.clients import milvus_store
from app.clients.bge_m3_embed import embed_documents
from app.core.logger import logger


def embed_and_store(docs: List[dict], chunks: List[dict],
                    replace_titles: List[str] = None, tenant_id: str = "default") -> int:
    """全量向量化并入库，返回 chunk 数量。

    ``replace_titles`` 用于增量替换前删除旧切片，``tenant_id`` 贯穿两类集合。
    """
    replace_titles = replace_titles or []
    for title in replace_titles:
        milvus_store.delete_by_file(title, tenant_id)

    # 1. chunk 唯一 id
    for c in chunks:
        c["id"] = f"{c['file_title']}#chunk_{c['part']:03d}"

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
            "id": f"{doc['item_name']}@{tenant_id}",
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
