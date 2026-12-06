# -*- coding: utf-8 -*-
"""节点2-主体确认：item_name 归一化相似度 -> kb_item_names 混合检索 -> 四级阈值 + 澄清追问。

完全对齐原版掌柜智库 node_item_name_confirm 的"先定范围、再查内容"范围检索思想，
并还原原版的**四级阈值分级 + 澄清追问中断**交互闭环：

    分级               原版(商品精确匹配)      本项目(目的地语义匹配)
    ------------------------------------------------  ----------------
    确信 CONFIRM       score > 0.95           score >= 0.64   -> 直接锁定，带 city 过滤检索
    候选 CANDIDATE     0.80 ~ 0.95            0.62 ~ 0.64     -> 反问用户"您想问哪个目的地"
    疑似 SUSPECT       0.60 ~ 0.80            0.60 ~ 0.62     -> 宽泛候选列表，供参考不做过滤
    丢弃 DROP          < 0.60                 < 0.60          -> 视为无关，全库检索

阈值差异说明：原版是"商品型号精确匹配"（同型号归一化相似度可达 0.95+），而旅游"目的地"
是语义匹配（"三亚" vs "三亚景点/三亚线路"均属同城，BGE-M3 归一化后正确命中约 0.64~0.67、
无关城市约 0.59~0.61）。阈值按实测分布标定，但四级分级机制与原版逐字一致。
"""
import re
from typing import List

from app.clients import milvus_store
from app.clients.bge_m3_embed import embed_queries
from app.conf.settings import settings
from app.core.logger import logger
from query_process.state import QueryState

# 旅游场景按 BGE-M3 归一化相似度标定的四级阈值（机制对齐原版 0.95/0.8/0.6）
CONFIRM_SCORE = 0.64    # 确信：直接锁定目的地
CANDIDATE_SCORE = 0.62  # 候选：反问用户确认
SUSPECT_SCORE = 0.60    # 疑似：宽泛候选（仅参考，不过滤）


def item_confirm(state: QueryState) -> dict:
    """主体确认主节点。

    返回状态字段：
    - confirmed_cities : 确信目的地（带 city 过滤检索）
    - candidate_cities : 疑似目的地（宽泛候选，不过滤，仅排序参考）
    - clarify_question : 澄清追问话术（有候选时触发，由 graph 条件边短路到答案输出）
    """
    item_names = state.get("item_names", [])
    raw_text = state.get("query", "")
    has_explicit_destination = any(city in raw_text for city in settings.DESTINATIONS)
    ambiguous_recommendation = bool(re.search(
        r"(哪里|去哪|去哪个|哪个城市|什么地方|推荐(?:一个|个)?地方|适合去|适合.{0,8}地方)", raw_text
    ))
    # “没有任何候选”也是需要澄清的状态。旧逻辑只处理 0.62~0.64 候选，导致
    # “看海去哪/带老人孩子去哪”等泛需求全部穿透到全库检索。
    if ambiguous_recommendation and not has_explicit_destination:
        question = (
            "您还没有明确目的地。请告诉我更偏好的区域、出发时间、预算和游玩偏好，"
            f"也可以先从这些热门方向中选择：{'、'.join(settings.DESTINATIONS)}。"
        )
        logger.info("主体确认：泛目的地推荐触发确定性澄清 | {}", raw_text)
        return {"confirmed_cities": [], "candidate_cities": [], "clarify_question": question}
    confirmed: List[str] = []
    candidates: List[str] = []   # 0.62~0.64 高概率候选（触发澄清追问）
    suspects: List[str] = []     # 0.60~0.62 疑似（宽泛参考，不追问）

    if item_names:
        dense, sparse = embed_queries(item_names)
        for name, d, s in zip(item_names, dense, sparse):
            hits = milvus_store.hybrid_search_item_names_norm(d, s, top_k=5,
                                                              tenant_id=state.get("tenant_id", "default"))
            if not hits:
                continue
            top = hits[0]
            score = top["score"]
            city = top["city"]
            if score >= CONFIRM_SCORE:
                confirmed.append(city)
            elif score >= CANDIDATE_SCORE:
                candidates.append(city)
            elif score >= SUSPECT_SCORE:
                suspects.append(city)
            # score < SUSPECT_SCORE -> 丢弃（视为无关，全库检索）

    # 去重保序
    confirmed = list(dict.fromkeys(confirmed))
    candidates = [c for c in dict.fromkeys(candidates) if c not in confirmed]
    suspects = [c for c in dict.fromkeys(suspects) if c not in confirmed and c not in candidates]

    # 澄清追问：有高概率候选但未确信 -> 生成反问话术（对应原版"分支B"）
    clarify_question = ""
    if not confirmed and candidates:
        clarify_question = "您是想了解以下哪个目的地：{}？请明确一下，我可以为您精准推荐。".format(
            "、".join(candidates[:3])
        )

    logger.info(
        "主体确认：确信={} 候选={} 疑似={} 澄清追问={}",
        confirmed, candidates, suspects, bool(clarify_question),
    )
    return {
        "confirmed_cities": confirmed,
        "candidate_cities": candidates + suspects,   # 候选+疑似合并为"参考目的地"
        "clarify_question": clarify_question,
    }
