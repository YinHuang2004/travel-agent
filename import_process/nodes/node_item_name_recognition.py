# -*- coding: utf-8 -*-
"""节点3-主体识别与元数据提取：LLM 从文档头部提取 city/category/item_name（对应原版"主体识别"节点）。

LLM 失败时降级为文件名规则解析（鲁棒性：单文件失败不阻断导入）。
"""
import json
import os

from app.conf.settings import BASE_DIR, settings
from app.core.llm_client import chat_json
from app.core.logger import logger

_PROMPT_PATH = os.path.join(BASE_DIR, "prompts", "meta_extract.txt")
VALID_CATEGORIES = {"景点介绍", "线路推荐", "酒店信息", "美食推荐", "交通指南", "文化民俗"}


def _load_prompt() -> str:
    """每次读取提示词文件，使开发期修改无需重启导入进程。"""
    with open(_PROMPT_PATH, "r", encoding="utf-8") as f:
        return f.read()


def recognize(doc: dict) -> dict:
    """对单篇文档做主体识别，返回补充了 city/category/item_name 的文档对象。"""
    prompt_tpl = _load_prompt()
    head = doc["content"][:600]
    try:
        raw = chat_json(prompt_tpl.replace("{file_title}", doc["file_title"]).replace("{content}", head),
                        purpose="import_item_recognition")
        # 剥离可能的 markdown 代码块包裹
        raw = raw.strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
        meta = json.loads(raw)
        city = str(meta.get("city", "")).strip() or doc["city_guess"]
        category = str(meta.get("category", "")).strip()
        item_name = str(meta.get("item_name", "")).strip()
        if category not in VALID_CATEGORIES:
            category = doc["category"]
        if not item_name:
            item_name = f"{city}{category}"
    except Exception as e:  # noqa: BLE001 —— 降级策略
        logger.warning("主体识别 LLM 失败（{}），降级为文件名规则：{}", doc["file_title"], e)
        city = doc["city_guess"]
        category = doc["category"]
        item_name = f"{city}{category}"

    doc.update({"city": city, "category": category, "item_name": item_name})
    logger.debug("主体识别：{} -> city={} category={} item_name={}", doc["file_title"], city, category, item_name)
    return doc
