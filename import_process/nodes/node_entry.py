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
from app.utils.tenant_utils import validate_tenant_id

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
    """从规范文档名剥离业务后缀；无法匹配时保留文件主名。"""
    stem = os.path.splitext(file_title)[0]
    for suffix in CITY_SUFFIXES:
        if stem.endswith(suffix):
            return stem[: -len(suffix)]
    return stem


def guess_city_loose(stem: str) -> str:
    """视频/图片样本的城市推断：文件名含目的地即命中（如"三亚亚龙湾讲解"→三亚）。

    与 guess_city 的后缀剥离规则不同——样本文件名往往没有"推荐/指南"后缀，
    剥离规则会返回全名导致 city 过滤失效（冒烟 A6 的真实教训）。
    """
    for city in settings.DESTINATIONS:
        if city in stem:
            return city
    return stem


def load_documents(tenant_id: str = "default", only_paths: list = None) -> List[dict]:
    """任务分发（对应原版入口节点）：.md 直读；.pdf 走 MinerU 结构化解析转 Markdown。

    - tenant_id：多租户目录隔离（default = data/docs 根目录；
      其他租户 = data/docs/{tenant_id}/ 下的同名分类结构）；
    - only_paths：增量导入时只加载指定文件（新增/变更），实现跳过未变更文档；
    - raw_bytes / file_hash：为增量比对提供内容指纹；
    - .srt/.txt 视频字幕与讲稿（VIDEO_RETRIEVAL_ENABLED）、图片样本（MULTIMODAL_ENABLED）。
    """
    tenant_id = validate_tenant_id(tenant_id)
    base_dir = settings.DOCS_DIR if tenant_id == settings.DEFAULT_TENANT \
        else os.path.join(settings.DOCS_DIR, tenant_id)
    docs = []
    for category_dir, category in CATEGORY_MAP.items():
        dir_path = os.path.join(base_dir, category_dir)
        if not os.path.isdir(dir_path):
            logger.warning("分类目录不存在，跳过：{}", dir_path)
            continue
        for name in sorted(os.listdir(dir_path)):
            path = os.path.join(dir_path, name)
            stem, ext = os.path.splitext(name)
            if ext == ".md":
                with open(path, "rb") as f:
                    raw = f.read()
                try:
                    content = raw.decode("utf-8")
                except UnicodeDecodeError:  # 鲁棒性：兼容 GBK 编码
                    content = raw.decode("gbk", errors="ignore")
                kind, raw_bytes = "md", raw
            elif ext == ".pdf":
                from import_process.nodes.node_pdf_to_md import pdf_to_md
                try:
                    with open(path, "rb") as f:
                        raw_bytes = f.read()
                    content = pdf_to_md(raw_bytes, name)
                    kind = "pdf"
                    logger.info("MinerU 解析完成：{}（{} 字符）", name, len(content))
                except Exception as e:  # noqa: BLE001 —— 单文件失败不阻断导入
                    logger.error("MinerU 解析失败 {}：{}", name, e)
                    continue
            else:
                continue  # 常规分类目录只收 md/pdf；视频/图片样本在下方独立目录处理
            if only_paths is not None and path not in only_paths:
                continue  # 增量导入：只处理新增/变更文件
            docs.append({
                "path": path, "file_title": name, "category": category, "kind": kind,
                "city_guess": guess_city(name), "content": content, "raw_bytes": raw_bytes,
                "tenant_id": tenant_id,
            })

    # 视频样本单独扫描，避免把字幕误当作普通分类文档。
    if settings.VIDEO_RETRIEVAL_ENABLED:
        video_dir = os.path.join(base_dir, "video_samples")
        if os.path.isdir(video_dir):
            for name in sorted(os.listdir(video_dir)):
                path = os.path.join(video_dir, name)
                stem, ext = os.path.splitext(name)
                if ext not in (".srt", ".txt"):
                    continue
                with open(path, "rb") as f:
                    raw = f.read()
                try:
                    content = raw.decode("utf-8")
                except UnicodeDecodeError:
                    content = raw.decode("gbk", errors="ignore")
                if only_paths is not None and path not in only_paths:
                    continue
                docs.append({
                    "path": path, "file_title": name, "category": "视频", "kind": "video",
                    "city_guess": guess_city_loose(stem), "content": content, "raw_bytes": raw,
                    "tenant_id": tenant_id,
                })
                logger.info("发现视频字幕/讲稿：{}", name)

    # 图片样本在后续节点生成语义描述，原始字节用于增量变更检测。
    if settings.MULTIMODAL_ENABLED:
        img_dir = os.path.join(base_dir, "image_samples")
        if os.path.isdir(img_dir):
            for name in sorted(os.listdir(img_dir)):
                path = os.path.join(img_dir, name)
                stem, ext = os.path.splitext(name)
                if ext.lower() not in (".jpg", ".jpeg", ".png", ".webp"):
                    continue
                if only_paths is not None and path not in only_paths:
                    continue
                with open(path, "rb") as f:
                    raw = f.read()
                docs.append({
                    "path": path, "file_title": name, "category": "图片", "kind": "image",
                    "city_guess": guess_city_loose(stem), "content": "", "raw_bytes": raw,
                    "tenant_id": tenant_id,
                })
                logger.info("发现图片样本：{}", name)

    logger.info("入口节点：扫描到 {} 篇文档（tenant={}）", len(docs), tenant_id)
    return docs
