# -*- coding: utf-8 -*-
"""FastAPI Web 服务：知识库导入 / SSE 流式问答 / 会话历史管理。"""
import asyncio
import json
import os
import threading
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app.conf.settings import settings, BASE_DIR
from app.core.llm_client import chat_stream
from app.core.logger import logger
from app.utils import history_store, sse_utils, task_utils
from query_process.graph import run_retrieval
from query_process.nodes.node_answer import build_answer_messages


@asynccontextmanager
async def lifespan(app: FastAPI):
    """启动时预热：预加载 BGE-M3 模型 + 预热一次编码 + 预加载 Milvus 集合。

    避免首个问答请求承担 ~24s 的模型冷启动开销（torch 模型加载 + 推理预热），
    让第一个问题也能秒级响应。
    """
    def _warmup():
        try:
            from app.clients.bge_m3_embed import embed_queries
            from app.clients import milvus_store
            logger.info("启动预热：加载 BGE-M3 模型...")
            embed_queries(["预热"])  # 触发模型加载 + torch 推理预热
            milvus_store._ensure_chunks_collection()   # 预加载 Milvus 集合（释放 released 状态）
            milvus_store._ensure_names_collection()
            logger.info("启动预热完成：BGE-M3 + Milvus 就绪，首问可秒级响应")
        except Exception as e:  # noqa: BLE001 —— 预热失败不影响服务启动，首个请求会兜底触发
            logger.warning("启动预热失败（首个请求将自行触发加载）：{}", e)

    threading.Thread(target=_warmup, daemon=True).start()
    yield
    logger.info("服务关闭")


app = FastAPI(title="智游智库 - 旅游知识库 RAG 问答系统", version="1.0.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


# ---------- 请求/响应模型 ----------
class ChatRequest(BaseModel):
    query: str
    session_id: str = ""


class ImportRequest(BaseModel):
    rebuild: bool = True  # 是否清空重建知识库


# ---------- 知识库导入 ----------
def _do_import(task_id: str, rebuild: bool) -> None:
    """后台线程执行导入：单文件失败不阻断（鲁棒性要求）。"""
    try:
        from import_process.graph import build_graph
        if rebuild:
            from app.clients import milvus_store
            milvus_store.reset_collections()
        state = build_graph().invoke({})
        failed = state.get("failed_files", [])
        task_utils.update_task(task_id, total=state["total_files"], chunks=len(state["chunks"]))
        for f in failed:
            task_utils.mark_file_error(task_id, f["file"], f["error"])
        task_utils.finish_task(task_id, "success")
        logger.info("导入任务 {} 完成：{} 切片，失败 {}", task_id, len(state["chunks"]), len(failed))
    except Exception as e:  # noqa: BLE001
        logger.error("导入任务 {} 失败：{}", task_id, e)
        task_utils.finish_task(task_id, "failed")
        task_utils.mark_file_error(task_id, "pipeline", str(e)[:200])


@app.post("/api/import")
def start_import(req: ImportRequest):
    """启动知识库导入（异步任务，通过 /api/import/{task_id} 轮询状态）。"""
    from import_process.nodes.node_entry import load_documents
    docs = load_documents()
    if not docs:
        raise HTTPException(400, f"数据目录为空：{settings.DOCS_DIR}")
    task_id = task_utils.create_task(len(docs))
    threading.Thread(target=_do_import, args=(task_id, req.rebuild), daemon=True).start()
    return {"task_id": task_id}


@app.get("/api/import/{task_id}")
def import_status(task_id: str):
    task = task_utils.get_task(task_id)
    if not task:
        raise HTTPException(404, "任务不存在")
    return task


@app.get("/api/kb/status")
def kb_status():
    """知识库概览：切片数（前端判断是否需要先导入）。"""
    try:
        from app.clients import milvus_store
        return {"chunks": milvus_store.count_chunks()}
    except Exception:  # noqa: BLE001
        return {"chunks": 0}


# ---------- 问答（SSE 流式） ----------
@app.post("/api/chat")
async def chat(req: ChatRequest):
    query = req.query.strip()
    if not query:
        raise HTTPException(400, "问题不能为空")
    session_id = req.session_id or history_store.create_session()

    async def gen():
        try:
            # 1. 检索前半程（LangGraph：改写->确认->三路召回->RRF->重排）
            state = await asyncio.to_thread(
                run_retrieval, query, session_id, history_store.get_history(session_id)
            )
            history_store.add_message(session_id, "user", query)

            # 1.5 澄清追问短路：主体确认"有候选但未确信"，直接返回反问话术（对齐原版交互闭环）
            clarify = state.get("clarify_question", "")
            if clarify:
                history_store.add_message(session_id, "assistant", clarify)
                yield sse_utils.event_start(session_id, query, state.get("rewritten_query", query))
                yield sse_utils.event_token(clarify)
                yield sse_utils.event_done(session_id)
                return

            yield sse_utils.event_start(session_id, query, state.get("rewritten_query", query))
            yield sse_utils.event_citations(state.get("citations", []))

            # 2. 流式生成答案
            messages = build_answer_messages(query, state.get("context", []), state.get("history", []))
            answer_parts = []
            async for token in chat_stream(messages):
                answer_parts.append(token)
                yield sse_utils.event_token(token)
            history_store.add_message(session_id, "assistant", "".join(answer_parts),
                                      json.dumps(state.get("citations", []), ensure_ascii=False))
            yield sse_utils.event_done(session_id)
        except Exception as e:  # noqa: BLE001
            logger.error("问答链路异常：{}", e)
            yield sse_utils.event_error(f"服务内部错误：{e}")

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ---------- 会话历史 ----------
@app.get("/api/sessions")
def sessions():
    return history_store.list_sessions()


@app.get("/api/sessions/{session_id}/history")
def session_history(session_id: str):
    return history_store.get_history(session_id, limit=100)


@app.delete("/api/sessions/{session_id}")
def delete_session(session_id: str):
    history_store.delete_session(session_id)
    return {"ok": True}


# ---------- 静态页面 ----------
app.mount("/", StaticFiles(directory=os.path.join(BASE_DIR, "app", "web", "static"), html=True), name="static")
