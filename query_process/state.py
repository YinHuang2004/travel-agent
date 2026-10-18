# -*- coding: utf-8 -*-
"""查询流水线状态定义（LangGraph State）。"""
from typing import Annotated, Dict, List, TypedDict

from import_process.state import merge_list


class QueryState(TypedDict, total=False):
    # 输入
    session_id: str
    query: str
    history: List[dict]                 # 多轮历史 [{role, content}]
    tenant_id: str                      # 多租户行级隔离（v2 schema 下参与 Milvus expr 过滤）
    # 意图理解
    rewritten_query: str
    item_names: List[str]               # LLM 提取的目的地
    # 主体确认
    confirmed_cities: List[str]         # 高分确认（带 city 过滤检索）
    candidate_cities: List[str]         # 候选+疑似（宽泛参考，不过滤）
    clarify_question: str               # 澄清追问话术（候选未确信时触发）
    # 多路召回（并行节点，reducer 合并）
    dense_hits: Annotated[List[dict], merge_list]   # 路线①：Milvus 混合检索（稠密+稀疏）
    hyde_hits: Annotated[List[dict], merge_list]    # 路线②：HyDE 假设性文档
    web_hits: Annotated[List[dict], merge_list]     # 路线③：联网搜索（百炼 WebSearch MCP）
    hyde_text: str
    # 融合与精排
    fused: List[dict]
    context: List[dict]                 # 最终送入 LLM 的证据块
    citations: List[dict]               # 引用来源
    image_citations: List[dict]         # 图片引用（5.5-6 多模态命中）
