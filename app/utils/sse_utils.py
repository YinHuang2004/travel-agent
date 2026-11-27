# -*- coding: utf-8 -*-
"""SSE 事件封装：统一流式输出事件格式（与前端约定）。"""
import json
from typing import List, Dict, Optional


def sse_event(event: str, data: dict) -> str:
    """构造一条 SSE 消息。"""
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def event_start(session_id: str, query: str, rewritten: str) -> str:
    """通知前端一次回答已建立，并同步会话 ID 与实际检索问题。"""
    return sse_event("start", {"session_id": session_id, "query": query, "rewritten_query": rewritten})


def event_citations(citations: List[Dict]) -> str:
    """检索引用来源：文件名 / 城市 / 类别 / 路径，保证可追溯。"""
    return sse_event("citations", {"citations": citations})


def event_token(token: str) -> str:
    """封装增量文本片段；前端应按到达顺序追加而非覆盖。"""
    return sse_event("token", {"token": token})


def event_done(session_id: str) -> str:
    """发送正常结束哨兵，使前端关闭流并保留当前会话。"""
    return sse_event("done", {"session_id": session_id})


def event_status(status: dict) -> str:
    """Agent 实时阶段/工具进度，不包含完整工具结果，避免把大块证据推给浏览器。"""
    return sse_event("status", status)


def event_metrics(metrics: dict) -> str:
    """单次请求的轮数、工具数、降级和完整 Token 分类账。"""
    return sse_event("metrics", {"metrics": metrics})


def event_error(
    message: str,
    *,
    code: str = "INTERNAL_ERROR",
    retryable: bool = False,
    error_id: str = "",
) -> str:
    """发送结构化公开错误；调用方不得传入供应商原始异常。"""
    payload = {"message": message, "code": code, "retryable": retryable}
    if error_id:
        payload["error_id"] = error_id
    return sse_event("error", payload)


def event_itinerary(itinerary: dict) -> str:
    """结构化行程事件：Agent 规划类任务的 JSON 行程（前端渲染行程卡片）。"""
    return sse_event("itinerary", {"itinerary": itinerary})


def event_image_citations(image_citations: List[Dict]) -> str:
    """图片引用事件：多模态命中图片类 chunk 时返回图片 URL + 语义描述。"""
    return sse_event("image_citations", {"image_citations": image_citations})


def event_verification(verification: List[Dict]) -> str:
    """事实核验事件：答案关键断言的证据支撑标注（receipts，学 voyant）。"""
    return sse_event("verification", {"verification": verification})
