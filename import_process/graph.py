# -*- coding: utf-8 -*-
"""导入流水线：entry -> split -> recognize -> embed&store（LangGraph 线性编排）。"""
import os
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
    """入口节点：支持租户目录与增量过滤（state 传入 tenant_id / only_paths）。"""
    from app.conf.settings import settings as _s
    tenant_id = state.get("tenant_id") or _s.DEFAULT_TENANT
    only_paths = state.get("only_paths") or None
    return {"docs": load_documents(tenant_id=tenant_id, only_paths=only_paths),
            "total_files": 0, "chunks": [], "item_names": [], "failed_files": []}


def node_split_and_recognize(state: ImportState) -> dict:
    """逐文档：切片 -> 主体识别。单文档失败记录后跳过（鲁棒性：导入失败不影响服务可用）。

    video/image 两类文档走规则化元数据与专用切片，不调用文本主体识别；
    每个切片统一补齐租户、内容指纹、更新时间和内容类型字段。
    """
    from datetime import datetime

    from app.conf.settings import settings as _s
    from import_process.nodes.node_video import split_video_doc

    all_chunks: List[dict] = []
    failed: List[dict] = []
    total = 0
    for doc in state["docs"]:
        total += 1
        try:
            now_str = datetime.now().isoformat(timespec="seconds")
            kind = doc.get("kind", "md")
            if kind == "video":
                # 视频：规则化元数据（city 从文件名，category 固定"视频"），时间轴切片
                doc.update({"city": doc["city_guess"], "category": doc["category"],
                            "item_name": f"{doc['city_guess']}视频讲解"})
                pieces = split_video_doc(doc)
                for p in pieces:
                    p.update({"chunk_type": "video", "video_title": doc["file_title"],
                              "scenic_area": doc["city_guess"]})
            elif kind == "image":
                # 图片：qwen-vl 语义描述 + OSS 上传，单 chunk（描述文本参与检索）
                from app.clients import oss_store, vl_client
                # 描述 prompt 注入文件名与地点上下文——VLM 只看画面不知道地点，
                # 而检索查询往往带地名（"三亚亚龙湾的图片"），没有地名就召不回
                desc = vl_client.describe_image(
                    doc["path"], f"这是旅游知识库「{doc['file_title']}」中的景区实拍图（地点：{doc['city_guess']}）。"
                                 f"请用中文描述照片内容与氛围，80字以内，必须提到地点。"
                ) or os.path.splitext(doc["file_title"])[0]
                doc.update({"city": doc["city_guess"], "category": doc["category"],
                            "item_name": f"{doc['city_guess']}图片", "content": desc})
                url = ""
                if oss_store.is_configured():
                    url = oss_store.upload_image(
                        doc["path"], f"{_s.OSS_IMG_DIR}/image_samples/{doc['file_title']}") or ""
                if not url:
                    url = f"file://{doc['path']}"  # OSS 未配置：本地标识（如实声明，不走公网）
                pieces = [{"parent_title": doc["file_title"], "part": 0, "content": desc,
                           "chunk_type": "image", "image_url": url, "scenic_area": doc["city_guess"]}]
            else:
                recognize(doc)  # 先识别主体，切片元数据继承 city/category
                pieces = split_markdown(doc["content"], doc["file_title"])
                for p in pieces:
                    p["chunk_type"] = "text"
            for p in pieces:
                p.update({"file_title": doc["file_title"], "category": doc["category"],
                          "city": doc["city"], "source_path": doc["path"],
                          "tenant_id": doc.get("tenant_id", "default"),
                          "file_hash": doc.get("file_hash", ""),
                          "updated_at": now_str})
                all_chunks.append(p)
            logger.info("[{}/{}] {}：{} 片，主体={}", total, len(state["docs"]), doc["file_title"], len(pieces), doc["item_name"])
        except Exception as e:  # noqa: BLE001
            logger.error("文档处理失败 {}：{}", doc["file_title"], e)
            failed.append({"file": doc["file_title"], "error": str(e)[:200]})
    return {"chunks": all_chunks, "failed_files": failed, "total_files": total}


def node_store(state: ImportState) -> dict:
    """过滤失败文档，并在变更文件删除旧数据后批量向量化入库。"""
    docs = [d for d in state["docs"] if d["file_title"] not in {f["file"] for f in state["failed_files"]}]
    # 增量替换：变更文件先删旧切片再插入新切片（幂等，不产生重复）
    replace_titles = state.get("replace_titles") or []
    tenant_id = state.get("tenant_id") or "default"
    embed_and_store(docs, state["chunks"], replace_titles=replace_titles, tenant_id=tenant_id)
    return {}


def build_graph():
    """编译导入图；节点保持线性顺序以确保图片处理先于文本切片。"""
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
