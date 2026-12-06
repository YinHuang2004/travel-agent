# -*- coding: utf-8 -*-
"""FastAPI Web 服务：导入、SSE 问答、Agent 运行、会话、认证和管理接口。

可选能力由配置开关控制；普通问答保持固定 RAG 快路径，行程规划才进入 Agent
循环。所有持久化读写都携带当前用户或租户信息，流式协议由 ``sse_utils`` 统一封装。
"""
import asyncio
import json
import os
import threading
import uuid
from collections import Counter
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.conf.settings import settings, BASE_DIR
from app.core.failure_diagnosis import retrieval_snapshot
from app.core.llm_client import LLMServiceError, chat_detailed, chat_stream
from app.core.logger import logger
from app.core.observability import record_event, trace_scope, trace_span
from app.utils import agent_run_store, history_store, sse_utils, task_utils
from app.utils import auth_store, kb_registry
from app.utils.tenant_utils import TenantIsolationError, validate_multi_tenant_settings
from app.web.deps import (check_csrf, current_tenant, get_current_user, require_admin)
from app.web import auth_routes
from app.web.rate_limit import limiter
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from query_process.graph import run_retrieval
from query_process.nodes.node_answer import (
    build_answer_messages,
    filter_citations_for_context,
    finalize_grounded_answer,
    select_context,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """启动时预热：预加载 BGE-M3 模型 + 预热一次编码 + 预加载 Milvus 集合。

    避免首个问答请求承担 ~24s 的模型冷启动开销（torch 模型加载 + 推理预热），
    让第一个问题也能秒级响应。
    """
    validate_multi_tenant_settings()

    def _warmup():
        """在守护线程预热模型和集合；失败只影响首请求延迟，不阻止服务启动。"""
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
    # 仅在显式配置种子账号时创建管理员，避免默认凭据进入生产环境。
    try:
        auth_store.seed_admin()
    except Exception as e:  # noqa: BLE001
        logger.warning("管理员播种失败：{}", e)
    try:
        yield
    finally:
        from app.clients import milvus_store
        milvus_store.close_client()
        logger.info("服务关闭：Milvus 客户端已释放")


app = FastAPI(title="乐享旅途 - AI 智能旅行规划系统", version="2.0.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=list(settings.TRUSTED_ORIGINS),
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization"],
    allow_credentials=True,
)
app.include_router(auth_routes.router)
# 注册限流：slowapi 通过 app.state.limiter 取实例，超限统一转 429 响应。
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)


class ChatRequest(BaseModel):
    query: str = Field(min_length=1, max_length=4000)
    session_id: str = Field(default="", max_length=128)
    agent_run_id: str = Field(default="", max_length=128)  # 非空时继续同一个已暂停/澄清的 Agent 任务


class ImportRequest(BaseModel):
    rebuild: bool = True  # True=全量重建；False=只处理新增或内容变化的文件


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
@limiter.limit(settings.RATE_LIMIT_IMPORT)
def start_import(req: ImportRequest, request: Request,
                 user: dict = Depends(require_admin), tenant: str = Depends(current_tenant)):
    """启动知识库导入（异步任务，通过 /api/import/{task_id} 轮询状态）。RBAC：仅 admin。"""
    check_csrf(request)
    from import_process.nodes.node_entry import load_documents
    docs = load_documents(tenant_id=tenant)
    if not docs:
        raise HTTPException(400, f"数据目录为空：{settings.DOCS_DIR}")
    try:
        task_id = task_utils.create_task(
            len(docs), tenant_id=tenant, user_id=str(user["id"]), exclusive=True,
        )
    except task_utils.TaskAlreadyRunningError as exc:
        raise HTTPException(409, "当前租户已有导入任务运行中，请等待完成后再试") from exc
    threading.Thread(target=_do_import, args=(task_id, req.rebuild, tenant), daemon=True).start()
    return {"task_id": task_id, "mode": "rebuild" if req.rebuild else "incremental", "tenant_id": tenant}


@app.get("/api/import/{task_id}")
def import_status(task_id: str, user: dict = Depends(require_admin),
                  tenant: str = Depends(current_tenant)):
    """返回当前租户、当前管理员创建的导入任务；越权统一表现为不存在。"""
    task = task_utils.get_task(task_id, tenant_id=tenant, user_id=str(user["id"]))
    if not task:
        raise HTTPException(404, "任务不存在或无权访问")
    return task


@app.get("/api/kb/status")
def kb_status(tenant: str = Depends(current_tenant)):
    """返回当前租户的知识库切片数；认证开启时未登录请求返回 401。"""
    try:
        from app.clients import milvus_store
        return {"tenant_id": tenant, "chunks": milvus_store.count_chunks(tenant)}
    except TenantIsolationError as e:
        raise HTTPException(503, str(e)) from e
    except Exception as exc:  # noqa: BLE001
        logger.exception("读取知识库状态失败 tenant={}", tenant)
        raise HTTPException(503, "知识库状态暂不可用") from exc


@app.post("/api/chat")
@limiter.limit(settings.RATE_LIMIT_CHAT)
async def chat(req: ChatRequest, request: Request,
               user: dict = Depends(get_current_user), tenant: str = Depends(current_tenant)):
    """建立问答 SSE 流，并在同一请求内完成权限、追踪和会话持久化。"""
    query = req.query.strip()
    if not query:
        raise HTTPException(400, "问题不能为空")
    check_csrf(request)
    session_id = req.session_id or history_store.create_session()

    async def gen():
        """按 Agent 或固定 RAG 路径逐事件产出响应，并把异常转为 SSE error。"""
        with trace_scope("web_chat", {"session_id": session_id, "tenant_id": tenant}, persist=True) as run_trace:
          try:
            # 只有行程规划进入 Agent；普通问答返回 None 后继续固定 RAG 路径。
            history = history_store.get_history(
                session_id,
                user_id=user["id"] if settings.AUTH_ENABLED else None,
                tenant_id=tenant,
            )
            # 先读取旧历史，再立即持久化本轮用户消息并通知前端。即使模型仍在生成或失败，
            # 新会话也应马上出现在侧栏，且当前问题不会重复进入本轮历史上下文。
            history_store.add_message(session_id, "user", query, user_id=user["id"], tenant_id=tenant)
            yield sse_utils.event_start(session_id, query, query)
            plan_result = None
            agent_run_id = ""
            if settings.AGENT_ENABLED:
                from query_process.nodes.node_planner import route_and_plan
                progress_queue: asyncio.Queue = asyncio.Queue()
                loop = asyncio.get_running_loop()
                owner_id = str(user["id"])
                resume_checkpoint = {}
                if req.agent_run_id:
                    existing = agent_run_store.get_run(req.agent_run_id, tenant, owner_id)
                    if not existing:
                        raise ValueError("要继续的 Agent 任务不存在或无权访问")
                    agent_run_id = req.agent_run_id
                    resume_checkpoint = existing.get("checkpoint") or {}
                    agent_run_store.update_run(agent_run_id, status="running")
                else:
                    agent_run_id = agent_run_store.create_run(session_id, tenant, owner_id, query)
                yield sse_utils.event_status({
                    "event": "run_created", "run_id": agent_run_id, "message": "Agent 任务已创建，可随时取消或恢复",
                })

                def on_progress(event: dict) -> None:
                    """从 Agent 工作线程线程安全地投递阶段事件到异步生成器。"""
                    event["run_id"] = agent_run_id
                    loop.call_soon_threadsafe(progress_queue.put_nowait, event)

                def on_checkpoint(data: dict) -> None:
                    """在每轮工具调用后保存可恢复状态。"""
                    agent_run_store.update_run(agent_run_id, checkpoint=data)

                with trace_span("agent_route"):
                    plan_task = asyncio.create_task(
                        asyncio.to_thread(
                            route_and_plan, query, history, tenant, on_progress, on_checkpoint,
                            lambda: agent_run_store.should_cancel(agent_run_id), resume_checkpoint,
                        )
                    )
                    while not plan_task.done():
                        try:
                            progress_event = await asyncio.wait_for(progress_queue.get(), timeout=0.1)
                            yield sse_utils.event_status(progress_event)
                        except asyncio.TimeoutError:
                            pass
                    plan_result = await plan_task
                    while not progress_queue.empty():
                        yield sse_utils.event_status(progress_queue.get_nowait())
                if plan_result:
                    status = {
                        "clarify": "awaiting_input", "discover": "awaiting_input", "plan": "completed",
                        "approval_required": "awaiting_approval",
                        "fallback": "fallback", "cancelled": "cancelled",
                    }.get(plan_result.get("mode"), "failed")
                    if plan_result.get("mode") in {"clarify", "discover"}:
                        checkpoint_data = {
                            "intent": plan_result.get("intent", {}),
                            "missing_fields": plan_result.get("missing_fields", []),
                        }
                        agent_run_store.update_run(agent_run_id, status=status,
                                                   checkpoint=checkpoint_data, result=plan_result)
                    else:
                        # fallback/cancelled 保留工具回合写入的完整 checkpoint，供恢复使用。
                        agent_run_store.update_run(agent_run_id, status=status, result=plan_result)
                elif agent_run_id:
                    # 普通 QA 不属于 Agent 规划任务，避免运行记录永久停留在 running。
                    agent_run_store.update_run(agent_run_id, status="not_applicable", result={"mode": "qa"})

            if plan_result is not None and plan_result.get("mode") != "fallback":
                # ---- Agent 规划路径：citations + 行程JSON + 分块推送答案（前端协议不变）----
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
                metrics = {**plan_result.get("metrics", {}), "mode": plan_result.get("mode"),
                           "agent_run_id": agent_run_id,
                           "trace": run_trace.summary()}
                yield sse_utils.event_metrics(metrics)
                yield sse_utils.event_done(session_id)
                return
            if plan_result and plan_result.get("mode") == "fallback":
                yield sse_utils.event_status({
                    "event": "agent_fallback", "message": "Agent 未收敛，继续使用固定 RAG 链路",
                    "reason": plan_result.get("fallback_reason", "unknown"),
                })

            # 1. 检索前半程（LangGraph：改写->确认->三路召回->RRF->重排）——原有固定流水线
            with trace_span("rag_retrieval"):
                state = await asyncio.to_thread(run_retrieval, query, session_id, history, tenant)
            retrieval_report = retrieval_snapshot(state)
            record_event(
                "retrieval_quality",
                retrieval_report,
                severity="warning" if retrieval_report["status"] != "healthy" else "info",
            )
            # 1.5 澄清追问短路：主体确认"有候选但未确信"，直接返回反问话术（对齐原版交互闭环）
            clarify = state.get("clarify_question", "")
            if clarify:
                history_store.add_message(session_id, "assistant", clarify,
                                          user_id=user["id"], tenant_id=tenant)
                yield sse_utils.event_token(clarify)
                yield sse_utils.event_metrics({"mode": "clarify", "trace": run_trace.summary()})
                yield sse_utils.event_done(session_id)
                return

            answer_context = select_context(state.get("context", []))
            answer_citations = filter_citations_for_context(state.get("citations", []), answer_context)
            yield sse_utils.event_citations(answer_citations)
            # 图片引用使用独立事件，避免改变普通 citations 的前端契约。
            if state.get("image_citations"):
                yield sse_utils.event_image_citations(state["image_citations"])

            # 2. 流式生成答案
            messages = build_answer_messages(query, answer_context, state.get("history", []))
            answer_guard = {"status": "disabled"}
            if settings.ANSWER_GUARD_ENABLED:
                # 稳定性优先：完整生成后先做确定性证据守卫，再分块发送，避免错误内容已展示才发现。
                raw_answer, _usage = await asyncio.to_thread(chat_detailed, messages, purpose="answer")
                # 守卫必须校验模型实际看到的同一份上下文，避免被预算裁掉的证据
                # 仍替答案背书，同时保证引用、生成与校验三者口径一致。
                final_answer, answer_guard = finalize_grounded_answer(
                    query, raw_answer, answer_context, answer_citations
                )
                record_event(
                    "answer_grounding_guard",
                    answer_guard,
                    severity="warning" if answer_guard["status"] != "passed" else "info",
                )
                for i in range(0, len(final_answer), 24):
                    yield sse_utils.event_token(final_answer[i:i + 24])
            else:
                answer_parts = []
                async for token in chat_stream(messages, purpose="answer"):
                    answer_parts.append(token)
                    yield sse_utils.event_token(token)
                final_answer = "".join(answer_parts)
            history_store.add_message(session_id, "assistant", final_answer,
                                      json.dumps(answer_citations, ensure_ascii=False),
                                      user_id=user["id"], tenant_id=tenant)
            fallback_metrics = plan_result.get("metrics", {}) if plan_result else {}
            if agent_run_id:
                fallback_metrics["agent_run_id"] = agent_run_id
            yield sse_utils.event_metrics({
                **fallback_metrics,
                "mode": "rag",
                "quality": {"retrieval": retrieval_report, "answer_guard": answer_guard},
                "trace": run_trace.summary(),
            })
            yield sse_utils.event_done(session_id)
          except LLMServiceError as exc:
            error_id = uuid.uuid4().hex[:12]
            logger.error(
                "问答链路模型异常 error_id={} code={} retryable={} detail={}",
                error_id,
                exc.code,
                exc.retryable,
                exc.internal_detail,
            )
            yield sse_utils.event_error(
                exc.user_message,
                code=exc.code,
                retryable=exc.retryable,
                error_id=error_id,
            )
          except Exception:  # noqa: BLE001
            error_id = uuid.uuid4().hex[:12]
            logger.exception("问答链路未处理异常 error_id={}", error_id)
            yield sse_utils.event_error(
                "服务暂时不可用，请稍后重试。",
                code="INTERNAL_ERROR",
                retryable=True,
                error_id=error_id,
            )

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/api/agent/runs/{run_id}")
def agent_run_status(run_id: str, user: dict = Depends(get_current_user),
                     tenant: str = Depends(current_tenant)):
    """查询当前用户所属的 Agent 运行；跨租户或跨用户统一返回 404。"""
    run = agent_run_store.get_run(run_id, tenant, str(user["id"]))
    if not run:
        raise HTTPException(404, "Agent 任务不存在或无权访问")
    return run


@app.post("/api/agent/runs/{run_id}/cancel")
def cancel_agent_run(run_id: str, request: Request, user: dict = Depends(get_current_user),
                     tenant: str = Depends(current_tenant)):
    """请求协作式取消运行；Agent 会在下一个安全轮次边界停止。"""
    check_csrf(request)
    if not agent_run_store.request_cancel(run_id, tenant, str(user["id"])):
        raise HTTPException(409, "任务不存在、无权访问或已经结束")
    return {"ok": True, "run_id": run_id, "status": "cancel_requested"}


@app.get("/api/sessions")
def sessions(user: dict = Depends(get_current_user), tenant: str = Depends(current_tenant)):
    """列出当前用户在当前租户中的会话。"""
    uid = user["id"] if settings.AUTH_ENABLED else None
    return history_store.list_sessions(tenant_id=tenant, user_id=uid)


@app.get("/api/sessions/{session_id}/history")
def session_history(session_id: str, user: dict = Depends(get_current_user),
                    tenant: str = Depends(current_tenant)):
    """读取会话完整历史，并在启用认证时约束到当前所有者。"""
    uid = user["id"] if settings.AUTH_ENABLED else None
    return history_store.get_history(session_id, limit=100, user_id=uid, tenant_id=tenant)


@app.delete("/api/sessions/{session_id}")
def delete_session(session_id: str, request: Request, user: dict = Depends(get_current_user),
                   tenant: str = Depends(current_tenant)):
    """删除所属会话；归属校验失败时拒绝而不是泄露会话内容。"""
    check_csrf(request)
    uid = user["id"] if settings.AUTH_ENABLED else None
    ok = history_store.delete_session(session_id, tenant_id=tenant, user_id=uid)
    if not ok:
        raise HTTPException(403, "无权删除该会话（仅能删除自己的会话）")
    return {"ok": True}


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
def admin_tasks(user: dict = Depends(require_admin), tenant: str = Depends(current_tenant)):
    """当前租户、当前管理员的导入任务历史（内存态，重启清空）。"""
    return task_utils.list_tasks(tenant_id=tenant, user_id=str(user["id"]))


# ---------- 静态页面（Vue3+Vite 构建产物挂载） ----------
app.mount("/", StaticFiles(directory=os.path.join(BASE_DIR, "app", "web", "static"), html=True), name="static")
