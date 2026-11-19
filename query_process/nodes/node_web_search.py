# -*- coding: utf-8 -*-
"""节点-联网搜索（node_web_search_mcp）：对齐原版掌柜智库检索流水线第 4 节点。

调用百炼 WebSearch MCP（Streamable HTTP，BaiLianMcpServer）的
bailian_web_search 工具，把搜索结果作为第三路召回并入 RRF + rerank。

为什么不用 openai-agents SDK 的 MCPServerStreamableHttp：
- 该 SDK 底层 mcp 库会先发 `server/discover` 且协议版本是 2026-07-28，
  而百炼网关 BaiLianMcpServer 只支持到 2024-11-05，遇到未知方法直接 500
  （content-length 0，空响应体）。curl 能通、SDK 报 500 的根因即在此。
- 因此这里手写一个极简 MCP 客户端：initialize → tools/call，协议锁定
  2024-11-05，用 httpx 同步发起，稳定可控、无协议漂移。

关键点：
- 原版 LangGraph 节点是同步的；本实现用 httpx 同步 POST，与检索链天然同构，
  无需 asyncio.run() 桥接。
- 未配置 MCP 地址 / 调用失败时静默跳过（返回空列表，不阻断检索链路）。
"""
import json

import httpx

from app.conf.settings import settings
from app.core.logger import logger
from query_process.state import QueryState

# 百炼网关只支持到 2024-11-05，锁定该协议避免 server/discover 漂移
_MCP_PROTOCOL_VERSION = "2024-11-05"


def _call_web_search(query: str, count: int = 5) -> list:
    """调用百炼 WebSearch MCP 的 bailian_web_search 工具，返回 [{title, url, snippet}]。"""
    url = settings.MCP_DASHSCOPE_BASE_URL
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "Authorization": f"Bearer {settings.DASHSCOPE_API_KEY}",
    }
    payload_init = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": _MCP_PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "travel-agent", "version": "1.0.0"},
        },
    }
    payload_call = {
        "jsonrpc": "2.0",
        "id": 2,
        "method": "tools/call",
        "params": {"name": "bailian_web_search", "arguments": {"query": query, "count": count}},
    }

    with httpx.Client(timeout=30.0) as client:
        # 1) 握手（百炼网关握手返回 200 即可，无需维护 session）
        client.post(url, headers=headers, json=payload_init)
        # 2) 调用工具
        resp = client.post(url, headers=headers, json=payload_call)
        resp.raise_for_status()
        data = resp.json()

    content = data.get("result", {}).get("content") or []
    if not content:
        return []
    try:
        pages = json.loads(content[0]["text"]).get("pages") or []
    except (KeyError, IndexError, TypeError, json.JSONDecodeError):
        return []

    docs = []
    for item in pages:
        snippet = (item.get("snippet") or "").strip()
        title = (item.get("title") or "").strip()
        url_ = (item.get("url") or "").strip()
        if not snippet:
            continue
        docs.append({"title": title, "url": url_, "snippet": snippet})
    return docs


def web_search(state: QueryState) -> dict:
    """第三路召回：联网搜索。失败/未配置静默跳过。"""
    if not settings.WEB_SEARCH_ENABLED or not settings.MCP_DASHSCOPE_BASE_URL:
        return {"web_hits": []}

    query = state.get("rewritten_query", "") or state.get("query", "")
    if not query:
        return {"web_hits": []}

    try:
        raw_docs = _call_web_search(query, count=5)
    except Exception as e:  # noqa: BLE001 —— 联网失败不阻断整体检索
        logger.warning("联网搜索失败，跳过该路：{}", e)
        return {"web_hits": []}

    # 统一转成与 chunk 检索一致的命中格式，供 RRF 融合
    hits = []
    for i, d in enumerate(raw_docs):
        hits.append({
            "id": f"web#{abs(hash(d['url']))}",  # 稳定 id（同一 url 去重）
            "content": f"{d['title']}：{d['snippet']}",
            "metadata": {
                "city": "", "category": "联网搜索",
                "file_title": d["title"], "source_path": d["url"], "part": 0,
            },
            "score": 1.0 - i * 0.05,  # 伪造一个递减分数，仅用于 RRF 排名
            "route": "web",
        })
    logger.info("路线③ 联网搜索召回：{} 条", len(hits))
    return {"web_hits": hits}
