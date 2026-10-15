# -*- coding: utf-8 -*-
"""导入流水线：entry -> split -> recognize -> embed&store（LangGraph 线性编排）。"""
import time
from typing import List

from langgraph.graph import END, START, StateGraph

from app.core.logger import logger
from import_process.nodes.node_document_split import split_markdown
from import_process.nodes.node_entry import load_documents
from import_process.nodes.node_import_milvus import embed_and_store
from import_process.nodes.node_item_name_recognition import recognize
from import_process.nodes.node_md_img import node_md_img
from import_process.state import ImportState


def node_entry(state: ImportState) -> dict:
    return {"docs": load_documents(), "total_files": 0, "chunks": [], "item_names": [], "failed_files": []}


def node_split_and_recognize(state: ImportState) -> dict:
    """逐文档：切片 -> 主体识别。单文档失败记录后跳过（鲁棒性：导入失败不影响服务可用）。"""
    all_chunks: List[dict] = []
    failed: List[dict] = []
    total = 0
    for doc in state["docs"]:
        total += 1
        try:
            recognize(doc)  # 先识别主体，切片元数据继承 city/category
            pieces = split_markdown(doc["content"], doc["file_title"])
            for p in pieces:
                p.update({"file_title": doc["file_title"], "category": doc["category"],
                          "city": doc["city"], "source_path": doc["path"]})
                all_chunks.append(p)
            logger.info("[{}/{}] {}：{} 片，主体={}", total, len(state["docs"]), doc["file_title"], len(pieces), doc["item_name"])
        except Exception as e:  # noqa: BLE001
            logger.error("文档处理失败 {}：{}", doc["file_title"], e)
            failed.append({"file": doc["file_title"], "error": str(e)[:200]})
    return {"chunks": all_chunks, "failed_files": failed, "total_files": total}


def node_store(state: ImportState) -> dict:
    docs = [d for d in state["docs"] if d["file_title"] not in {f["file"] for f in state["failed_files"]}]
    embed_and_store(docs, state["chunks"])
    return {}


def build_graph():
    g = StateGraph(ImportState)
    g.add_node("entry", node_entry)
    g.add_node("md_img", node_md_img)
    g.add_node("split_recognize", node_split_and_recognize)
    g.add_node("store", node_store)
    g.add_edge(START, "entry")
    g.add_edge("entry", "md_img")
    g.add_edge("md_img", "split_recognize")
    g.add_edge("split_recognize", "store")
    g.add_edge("store", END)
    return g.compile()


def run_import():
    """独立入口：命令行直接执行知识库导入。"""
    start = time.time()
    app = build_graph()
    final = app.invoke({})
    cost = time.time() - start
    failed = final.get("failed_files", [])
    logger.info("==== 导入完成：{} 篇文档，{} 条切片，耗时 {:.1f}s，失败 {} 篇 ====",
                final["total_files"], len(final["chunks"]), cost, len(failed))
    for f in failed:
        logger.warning("失败明细：{} -> {}", f["file"], f["error"])
    return final
