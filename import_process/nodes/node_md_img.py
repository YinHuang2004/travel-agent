# -*- coding: utf-8 -*-
"""节点2-图片语义化处理（node_md_img）：对齐原版掌柜智库导入流水线第 3 节点。

核心目标：把 Markdown 中引用的本地图片，转化为「可云端访问 + 可文本检索 + 可模型理解」
的标准化多模态知识单元：
  1. 扫描 md 内容里的本地图片引用（![alt](相对/绝对路径)）；
  2. 用 qwen-vl-plus 结合图片上下文生成中文语义描述；
  3. 上传图片到阿里云 OSS，把本地路径替换为公网 URL + 语义描述作为 alt；
  4. 无图 / 未配置 OSS / VL 失败时静默跳过（不阻断导入）。

与原版的差异：原版用 MinIO + qwen3-vl-flash，本项目用阿里云 OSS（复用 lingou 已有配置）
+ qwen-vl-plus（百炼通用视觉模型）。机制完全一致。
"""
import os
import re
from typing import Dict, List, Tuple

from app.clients import oss_store, vl_client
from app.clients.oss_store import upload_image
from app.conf.settings import BASE_DIR, settings
from app.core.logger import logger
from import_process.state import ImportState

# 支持的图片格式（小写后缀）
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp"}

# md 图片引用正则：![任意alt](任意路径，含图片名)
_IMG_REF = re.compile(r"!\[[^\]]*\]\(([^)]+)\)")

_PROMPT_TPL = "这是“{file_title}”文档中的一张图片，图片上文为“{pre}”，下文为“{post}”。" \
              "请用中文简要总结这张图片的内容，用于图片标题（alt），控制在 50 字以内。"


def _is_supported_image(name: str) -> bool:
    """按不区分大小写的扩展名判断图片是否可由当前链路处理。"""
    return os.path.splitext(name)[1].lower() in IMAGE_EXTENSIONS


def _resolve_image_path(md_path: str, ref_path: str) -> str:
    """把 md 里的图片引用路径解析为本地绝对路径（相对 md 所在目录 / 相对 images 目录）。"""
    if os.path.isabs(ref_path):
        return ref_path
    md_dir = os.path.dirname(md_path)
    # 候选：直接拼接 / images 子目录拼接
    candidates = [
        os.path.join(md_dir, ref_path),
        os.path.join(md_dir, "images", os.path.basename(ref_path)),
    ]
    for c in candidates:
        if os.path.exists(c):
            return c
    return candidates[0]


def _scan_images(md_path: str, content: str) -> List[Tuple[str, str, Tuple[str, str]]]:
    """扫描 md 里的图片引用，返回 [(图片名, 本地绝对路径, (上文, 下文))]。"""
    targets = []
    for m in _IMG_REF.finditer(content):
        ref = m.group(1).strip()
        # 跳过已是 http(s) 的在线图片（无需处理）
        if ref.startswith("http://") or ref.startswith("https://") or ref.startswith("data:"):
            continue
        img_name = os.path.basename(ref)
        if not _is_supported_image(img_name):
            continue
        local = _resolve_image_path(md_path, ref)
        if not os.path.exists(local):
            continue
        start, end = m.span()
        pre = content[max(start - 100, 0):start]
        post = content[end:min(end + 100, len(content))]
        targets.append((img_name, local, (pre, post)))
    return targets


def process_md_images(doc: dict) -> Dict[str, str]:
    """对单篇文档的图片做语义化处理，就地替换 content。

    :return: 图片名 -> 语义描述 的映射（无图返回空 dict）
    """
    content = doc.get("content", "")
    md_path = doc.get("path", "")
    file_title = doc.get("file_title", "")

    # 无图 / 未配置 OSS / 关闭开关 -> 直接跳过
    if not content or "![" not in content:
        return {}
    if not settings.IMG_PROCESS_ENABLED or not oss_store.is_configured():
        logger.debug("跳过图片语义化：开关关闭或未配置 OSS（文档={}）", file_title)
        return {}

    targets = _scan_images(md_path, content)
    if not targets:
        return {}

    summaries: Dict[str, str] = {}
    replaced = content
    for img_name, local, (pre, post) in targets:
        # 1. VLM 语义描述（结合上下文）
        prompt = _PROMPT_TPL.format(file_title=file_title, pre=pre[:80], post=post[:80])
        summary = vl_client.describe_image(local, prompt)
        if not summary:
            summary = img_name  # 失败兜底：用文件名做 alt
        summaries[img_name] = summary
        # 2. 上传 OSS 拿公网 URL
        object_name = f"{settings.OSS_IMG_DIR}/{file_title}/{img_name}"
        url = upload_image(local, object_name)
        if not url:
            continue
        # 3. 替换 md 里的本地路径 -> 公网 URL + 语义 alt
        pattern = re.compile(r"!\[[^\]]*\]\([^)]*" + re.escape(img_name) + r"[^)]*\)")
        replaced = pattern.sub(lambda _: f"![{summary}]({url})", replaced)

    doc["content"] = replaced
    logger.info("图片语义化：文档={} 处理 {} 张图片", file_title, len(summaries))
    return summaries


def node_md_img(state: ImportState) -> dict:
    """LangGraph 节点入口：遍历全部文档做图片语义化（就地修改 doc 的 content）。"""
    total_imgs = 0
    for doc in state.get("docs", []):
        try:
            total_imgs += len(process_md_images(doc))
        except Exception as e:  # noqa: BLE001 —— 单文档图片处理失败不阻断
            logger.warning("图片处理失败 {}：{}", doc.get("file_title"), e)
    if total_imgs:
        logger.info("node_md_img：共语义化 {} 张图片", total_imgs)
    return {}
