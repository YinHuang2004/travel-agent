# -*- coding: utf-8 -*-
"""节点1-入口：扫描 data/docs 下分类目录，加载全部 Markdown 文档。

目录结构约定（对应需求的内容类型）：
  data/docs/景点攻略/*.md  -> category=景点介绍
  data/docs/线路推荐/*.md  -> category=线路推荐
  data/docs/美食推荐/*.md  -> category=美食推荐
  data/docs/酒店信息/*.md  -> category=酒店信息
  data/docs/交通指南/*.md  -> category=交通指南
"""
import os
from typing import List

from app.conf.settings import settings
from app.core.logger import logger

CATEGORY_MAP = {
    "景点攻略": "景点介绍",
    "线路推荐": "线路推荐",
    "美食推荐": "美食推荐",
    "酒店信息": "酒店信息",
    "交通指南": "交通指南",
    "文化民俗": "文化民俗",
}

# 文件名中需要剥离的目的地后缀（"三亚景点推荐.md" -> 城市"三亚"）
CITY_SUFFIXES = ["景点推荐", "线路推荐", "美食推荐", "住宿推荐", "交通指南", "旅游攻略"]


def guess_city(file_title: str) -> str:
    stem = os.path.splitext(file_title)[0]
    for suffix in CITY_SUFFIXES:
        if stem.endswith(suffix):
            return stem[: -len(suffix)]
    return stem


def load_documents() -> List[dict]:
    """任务分发（对应原版入口节点）：.md 直读；.pdf 走 MinerU 结构化解析转 Markdown。"""
    docs = []
    for category_dir, category in CATEGORY_MAP.items():
        dir_path = os.path.join(settings.DOCS_DIR, category_dir)
        if not os.path.isdir(dir_path):
            logger.warning("分类目录不存在，跳过：{}", dir_path)
            continue
        for name in sorted(os.listdir(dir_path)):
            path = os.path.join(dir_path, name)
            stem, ext = os.path.splitext(name)
            if ext == ".md":
                try:
                    with open(path, "r", encoding="utf-8") as f:
                        content = f.read()
                except UnicodeDecodeError:  # 鲁棒性：兼容 GBK 编码
                    with open(path, "r", encoding="gbk", errors="ignore") as f:
                        content = f.read()
            elif ext == ".pdf":
                from import_process.nodes.node_pdf_to_md import pdf_to_md
                try:
                    with open(path, "rb") as f:
                        content = pdf_to_md(f.read(), name)
                    logger.info("MinerU 解析完成：{}（{} 字符）", name, len(content))
                except Exception as e:  # noqa: BLE001 —— 单文件失败不阻断导入
                    logger.error("MinerU 解析失败 {}：{}", name, e)
                    continue
            else:
                continue  # 其他格式跳过（可扩展 docx 加载器）
            docs.append({
                "path": path,
                "file_title": name,
                "category": category,
                "city_guess": guess_city(name),
                "content": content,
            })
    logger.info("入口节点：扫描到 {} 篇文档", len(docs))
    return docs
