# -*- coding: utf-8 -*-
"""FastAPI Web 服务：知识库导入 / SSE 流式问答 / 会话历史管理 / 管理接口 / 认证。

升级新增（本轮）：
- 认证路由（/api/auth/*，5.5-3）+ httpOnly Cookie 鉴权 + CSRF(Origin) 校验；
- 管理接口（/api/admin/*，5.5-1）：文档列表 / 删除文档 / 任务历史；
- 增量导入（5.5-2）：file_hash 比对，未变更跳过，变更替换，缺失标记；
- 行程规划 Agent 路由（P1-A）+ itinerary/image_citations SSE 事件；
- 智能推荐接口（/api/recommend，5.5-4，规则型）。
所有新能力默认开关关闭（AUTH_ENABLED=0 / 视频+多模态=0），
关闭状态下行为与升级前一致（Agent 化默认开但 qa 意图走原快路径）。
"""
import asyncio
import json
import os
import threading
from collections import Counter
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app.conf.settings import settings, BASE_DIR
from app.core.llm_client import chat_stream
from app.core.logger import logger
from app.utils import history_store, sse_utils, task_utils
from app.utils import auth_store, kb_registry
from app.web.deps import (check_csrf, current_tenant, get_current_user, require_admin)
from app.web import auth_routes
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
    # ---- 5.5-3：认证开启时播种管理员（.env 配置才生效）----
    try:
        auth_store.seed_admin()
    except Exception as e:  # noqa: BLE001
        logger.warning("管理员播种失败：{}", e)
    yield
    logger.info("服务关闭")


app = FastAPI(title="智游智库 - 旅游知识库 RAG 问答系统", version="2.0.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"],
                   allow_credentials=True)
app.include_router(auth_routes.router)


# ---------- 请求/响应模型 ----------
class ChatRequest(BaseModel):
    query: str
    session_id: str = ""


class ImportRequest(BaseModel):
    rebuild: bool = True  # True=全量重建（升级前行为）；False=增量（只处理新增/变更文件）


# ---------- 知识库导入（支持增量，5.5-2） ----------
def _do_import(task_id: str, rebuild: bool, tenant_id: str) -> None:
    """后台线程执行导入。rebuild=True 全量重建；False=增量（hash 比对，只处理新增/变更）。

    单文件失败不阻断（鲁棒性要求）；登记表（kb_registry）记录每个文件的 hash 与切片数。
    """
    from import_process.graph import build_graph
    from import_process.nodes.node_entry import load_documents
    from app.clients import milvus_store
    try:
        need_v2 = settings.MULTI_TENANT_ENABLED or settings.VIDEO_RETRIEVAL_ENABLED or settings.MULTIMODAL_ENABLED
        force_full = rebuild
        if not rebuild and need_v2 and not milvus_store.is_chunks_v2():
            # legacy schema 首次增量：先迁移 v2（清空集合），再全量重导
            milvus_store.ensure_v2_collections()
            force_full = True
            logger.warning("legacy schema 触发 v2 迁移，本次导入自动转为全量重建")

        docs_all = load_documents(tenant_id=tenant_id)
        if not docs_all:
            task_utils.finish_task(task_id, "failed")
            task_utils.mark_file_error(task_id, "pipeline", f"数据目录为空：{settings.DOCS_DIR}")
            return

        if force_full:
            # 多租户正确性：按租户清数据而非 drop 整个集合（否则租户B重建会清掉别人）
            milvus_store.reset_collections(tenant_id=tenant_id if settings.MULTI_TENANT_ENABLED else None)
            state = build_graph().invoke({"tenant_id": tenant_id})
            processed_docs = state.get("docs", [])
            # 重建路径也要落 file_hash：否则登记表 hash 为空，增量比对会把全部文件误判为变更
            for d in processed_docs:
                if not d.get("file_hash"):
                    d["file_hash"] = kb_registry.file_hash_of(d.get("raw_bytes", b""))
        else:
            # ---- 增量：hash 比对，未变更跳过；缺失文件标记 missing ----
            changes = kb_registry.detect_changes(docs_all, tenant_id)
            disk_paths = {d["path"] for d in docs_all}
            for f in kb_registry.list_files(tenant_id):
                if f["path"] not in disk_paths:
                    kb_registry.mark_missing(f["file_title"], tenant_id)
                    logger.info("增量扫描：源文件缺失 {}", f["file_title"])
            to_process = changes["added"] + changes["changed"]
            replace_titles = [d["file_title"] for d in changes["changed"]]
            task_utils.update_task(task_id, total=len(to_process),
                                   note=f"新增 {len(changes['added'])} / 变更 {len(changes['changed'])} / "
                                        f"未变更跳过 {len(changes['unchanged'])}")
            if not to_process:
                state = {"chunks": [], "docs": [], "failed_files": [], "total_files": 0}
            else:
                state = build_graph().invoke({
                    "tenant_id": tenant_id,
                    "only_paths": [d["path"] for d in to_process],
                    "replace_titles": replace_titles,
                })
            processed_docs = changes["added"] + changes["changed"]

        failed = state.get("failed_files", [])
        failed_names = {f["file"] for f in failed}
        task_utils.update_task(task_id, total=state["total_files"], chunks=len(state["chunks"]))
        for f in failed:
            task_utils.mark_file_error(task_id, f["file"], f["error"])
        # ---- 登记表更新（增量元数据：hash/切片数/更新时间）----
        counts = Counter(c["file_title"] for c in state.get("chunks", []))
        for d in processed_docs:
            if d["file_title"] in failed_names:
                continue
            kb_registry.upsert_file(d["file_title"], tenant_id, d.get("file_hash", ""),
                                    d["path"], counts.get(d["file_title"], 0))
        task_utils.finish_task(task_id, "success")
        logger.info("导入任务 {} 完成：{} 切片，失败 {}（tenant={}，rebuild={}）",
                    task_id, len(state.get("chunks", [])), len(failed), tenant_id, rebuild)
    except Exception as e:  # noqa: BLE001
        logger.error("导入任务 {} 失败：{}", task_id, e)
        task_utils.finish_task(task_id, "failed")
        task_utils.mark_file_error(task_id, "pipeline", str(e)[:200])


@app.post("/api/import")
def start_import(req: ImportRequest, request: Request,
                 user: dict = Depends(require_admin), tenant: str = Depends(current_tenant)):
    """启动知识库导入（异步任务，通过 /api/import/{task_id} 轮询状态）。RBAC：仅 admin。"""
    check_csrf(request)
    from import_process.nodes.node_entry import load_documents
    docs = load_documents(tenant_id=tenant)
    if not docs:
        raise HTTPException(400, f"数据目录为空：{settings.DOCS_DIR}")
    task_id = task_utils.create_task(len(docs))
    threading.Thread(target=_do_import, args=(task_id, req.rebuild, tenant), daemon=True).start()
    return {"task_id": task_id, "mode": "rebuild" if req.rebuild else "incremental", "tenant_id": tenant}


@app.get("/api/import/{task_id}")
def import_status(task_id: str):
    task = task_utils.get_task(task_id)
    if not task:
        raise HTTPException(404, "任务不存在")
    return task


@app.get("/api/kb/status")
def kb_status():
    """知识库概览：切片数（前端判断是否需要先导入）。未登录可访问（需求允许）。"""
    try:
        from app.clients import milvus_store
        return {"chunks": milvus_store.count_chunks()}
    except Exception:  # noqa: BLE001
        return {"chunks": 0}


# ---------- 问答（SSE 流式；Agent 任务路由；多租户隔离） ----------
@app.post("/api/chat")
async def chat(req: ChatRequest, request: Request,
               user: dict = Depends(get_current_user), tenant: str = Depends(current_tenant)):
    query = req.query.strip()
    if not query:
        raise HTTPException(400, "问题不能为空")
    check_csrf(request)
    session_id = req.session_id or history_store.create_session()

    async def gen():
        try:
            # ---- Agent 任务路由（P1-A 新增）：qa 意图/总开关关闭时返回 None，走原有固定流水线 ----
            history = history_store.get_history(session_id)
            plan_result = None
            if settings.AGENT_ENABLED:
                from query_process.nodes.node_planner import route_and_plan
                plan_result = await asyncio.to_thread(route_and_plan, query, history, tenant)

            if plan_result is not None:
                # ---- Agent 规划路径：citations + 行程JSON + 分块推送答案（前端协议不变）----
                history_store.add_message(session_id, "user", query, user_id=user["id"], tenant_id=tenant)
                yield sse_utils.event_start(session_id, query, query)
                yield sse_utils.event_citations(plan_result.get("citations", []))
                if plan_result.get("itinerary"):
                    yield sse_utils.event_itinerary(plan_result["itinerary"])
                text = plan_result["answer_text"]
                chunk_size = 24
                for i in range(0, len(text), chunk_size):
                    yield sse_utils.event_token(text[i:i + chunk_size])
                history_store.add_message(session_id, "assistant", text,
                                          json.dumps(plan_result.get("citations", []), ensure_ascii=False),
                                          user_id=user["id"], tenant_id=tenant)
                yield sse_utils.event_done(session_id)
                return

            # 1. 检索前半程（LangGraph：改写->确认->三路召回->RRF->重排）——原有固定流水线
            state = await asyncio.to_thread(run_retrieval, query, session_id, history, tenant)
            history_store.add_message(session_id, "user", query, user_id=user["id"], tenant_id=tenant)

            # 1.5 澄清追问短路：主体确认"有候选但未确信"，直接返回反问话术（对齐原版交互闭环）
            clarify = state.get("clarify_question", "")
            if clarify:
                history_store.add_message(session_id, "assistant", clarify,
                                          user_id=user["id"], tenant_id=tenant)
                yield sse_utils.event_start(session_id, query, state.get("rewritten_query", query))
                yield sse_utils.event_token(clarify)
                yield sse_utils.event_done(session_id)
                return

            yield sse_utils.event_start(session_id, query, state.get("rewritten_query", query))
            yield sse_utils.event_citations(state.get("citations", []))
            # 5.5-6 多模态：命中图片类 chunk 时推送图片引用
            if state.get("image_citations"):
                yield sse_utils.event_image_citations(state["image_citations"])

            # 2. 流式生成答案
            messages = build_answer_messages(query, state.get("context", []), state.get("history", []))
            answer_parts = []
            async for token in chat_stream(messages):
                answer_parts.append(token)
                yield sse_utils.event_token(token)
            history_store.add_message(session_id, "assistant", "".join(answer_parts),
                                      json.dumps(state.get("citations", []), ensure_ascii=False),
                                      user_id=user["id"], tenant_id=tenant)
            yield sse_utils.event_done(session_id)
        except Exception as e:  # noqa: BLE001
            logger.error("问答链路异常：{}", e)
            yield sse_utils.event_error(f"服务内部错误：{e}")

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ---------- 会话历史（行级权限：只能看/删自己的） ----------
@app.get("/api/sessions")
def sessions(user: dict = Depends(get_current_user), tenant: str = Depends(current_tenant)):
    uid = user["id"] if settings.AUTH_ENABLED else None
    return history_store.list_sessions(tenant_id=tenant, user_id=uid)


@app.get("/api/sessions/{session_id}/history")
def session_history(session_id: str, user: dict = Depends(get_current_user),
                    tenant: str = Depends(current_tenant)):
    uid = user["id"] if settings.AUTH_ENABLED else None
    return history_store.get_history(session_id, limit=100, user_id=uid, tenant_id=tenant)


@app.delete("/api/sessions/{session_id}")
def delete_session(session_id: str, request: Request, user: dict = Depends(get_current_user),
                   tenant: str = Depends(current_tenant)):
    check_csrf(request)
    uid = user["id"] if settings.AUTH_ENABLED else None
    ok = history_store.delete_session(session_id, tenant_id=tenant, user_id=uid)
    if not ok:
        raise HTTPException(403, "无权删除该会话（仅能删除自己的会话）")
    return {"ok": True}


# ---------- 智能推荐（5.5-4，规则型轻量推荐，非协同过滤） ----------
@app.get("/api/recommend")
def recommend(session_id: str = "", user: dict = Depends(get_current_user),
              tenant: str = Depends(current_tenant)):
    """从会话历史提取已访问城市与偏好，按城市过滤 + 类别聚合返回推荐列表。"""
    import re as _re
    from app.clients import milvus_store
    from app.clients.bge_m3_embed import embed_queries

    uid = user["id"] if settings.AUTH_ENABLED else None
    history = history_store.get_history(session_id, limit=100, user_id=uid, tenant_id=tenant) \
        if session_id else []
    hist_text = " ".join(h.get("content", "") for h in history)
    cities = [c for c in settings.DESTINATIONS if _re.search(c, hist_text)]
    if not cities:
        return {"cities": [], "items": [], "note": "会话中未识别到目的地，先聊一个城市吧"}
    query = f"{'、'.join(cities[:2])} 旅游 景点 美食 推荐"
    dense, sparse = embed_queries([query])
    hits = milvus_store.hybrid_search_chunks(dense[0], sparse[0], top_k=12,
                                             confirmed_cities=cities[:2], tenant_id=tenant)
    # 类别聚合：每类取最高分的 1~2 条，共 6 条
    by_cat: dict = {}
    for h in hits:
        cat = h["metadata"].get("category", "其他")
        by_cat.setdefault(cat, []).append(h)
    items = []
    for cat, hs in sorted(by_cat.items(), key=lambda kv: -kv[1][0]["score"]):
        for h in hs[:2]:
            items.append({
                "category": cat,
                "file_title": h["metadata"].get("file_title", ""),
                "city": h["metadata"].get("city", ""),
                "snippet": h["content"][:120],
                "score": round(h["score"], 4),
            })
            if len(items) >= 6:
                break
        if len(items) >= 6:
            break
    return {"cities": cities, "items": items, "note": "规则型推荐（城市过滤+类别聚合），非协同过滤"}


# ---------- 管理接口（5.5-1，RBAC：仅 admin；行级：仅本租户文档） ----------
@app.get("/api/admin/kb/docs")
def admin_kb_docs(user: dict = Depends(require_admin), tenant: str = Depends(current_tenant)):
    """知识库文档列表：file_title / 切片数 / 更新时间 / 状态（active|missing）。"""
    return {"tenant_id": tenant, "docs": kb_registry.list_files(tenant)}


@app.get("/api/admin/kb/missing")
def admin_kb_missing(user: dict = Depends(require_admin), tenant: str = Depends(current_tenant)):
    """源文件缺失的文档列表（删除由用户在管理页确认）。"""
    return {"tenant_id": tenant, "missing": kb_registry.list_missing(tenant)}


@app.delete("/api/admin/kb/docs/{file_title}")
def admin_kb_delete(file_title: str, request: Request, user: dict = Depends(require_admin),
                    tenant: str = Depends(current_tenant)):
    """删除单文档及其全部切片（与增量更新联动；检索立即不再命中）。"""
    check_csrf(request)
    from app.clients import milvus_store
    deleted_collections = milvus_store.delete_by_file(file_title, tenant)
    kb_registry.delete_file(file_title, tenant)
    return {"ok": True, "file_title": file_title, "tenant_id": tenant,
            "deleted_collections": deleted_collections}


@app.get("/api/admin/tasks")
def admin_tasks(user: dict = Depends(require_admin)):
    """导入任务历史（task_utils 内存态，重启清空——文档如实说明）。"""
    return task_utils.list_tasks()


# ---------- 静态页面（Vue3+Vite 构建产物挂载） ----------
app.mount("/", StaticFiles(directory=os.path.join(BASE_DIR, "app", "web", "static"), html=True), name="static")
