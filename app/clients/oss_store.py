# -*- coding: utf-8 -*-
"""阿里云 OSS 图片存储客户端（对齐原版掌柜智库 minio_utils 的角色，存储层换成 OSS）。

用途：node_md_img 节点把 Markdown 里的本地图片上传到 OSS，替换为公网 URL。
与原版 MinIO 的差异：复用 lingou 项目已有的阿里云 OSS（无需自建对象存储服务）。
未配置 OSS 凭证时静默降级（is_configured() 返回 False，节点跳过）。
"""
import os

from app.conf.settings import settings
from app.core.logger import logger

_oss_bucket = None


def is_configured() -> bool:
    """OSS 四件套是否齐全（决定 node_md_img 是否真正执行上传）。"""
    return all([
        settings.OSS_ENDPOINT,
        settings.OSS_ACCESS_KEY_ID,
        settings.OSS_ACCESS_KEY_SECRET,
        settings.OSS_BUCKET,
    ])


def get_bucket():
    """懒加载 OSS Bucket 对象（单例）。未安装 oss2 或未配置时返回 None。"""
    global _oss_bucket
    if not is_configured():
        return None
    if _oss_bucket is None:
        try:
            import oss2  # noqa: WPS433 —— 可选依赖，运行时导入
        except ImportError:
            logger.warning("未安装 oss2，图片上传能力不可用。可执行：uv add oss2")
            return None
        auth = oss2.Auth(settings.OSS_ACCESS_KEY_ID, settings.OSS_ACCESS_KEY_SECRET)
        _oss_bucket = oss2.Bucket(auth, settings.OSS_ENDPOINT, settings.OSS_BUCKET)
        logger.info("OSS Bucket 就绪：{}/{}", settings.OSS_ENDPOINT, settings.OSS_BUCKET)
    return _oss_bucket


def upload_image(local_path: str, object_name: str) -> str:
    """上传单张图片到 OSS，返回公网 URL（失败返回空串，不阻断导入流程）。"""
    bucket = get_bucket()
    if bucket is None:
        return ""
    try:
        content_type = _guess_content_type(local_path)
        bucket.put_object_from_file(object_name, local_path, headers={"Content-Type": content_type})
        base = settings.OSS_PUBLIC_BASE or f"https://{settings.OSS_BUCKET}.{settings.OSS_ENDPOINT}"
        url = f"{base.rstrip('/')}/{object_name}"
        logger.debug("图片上传成功：{} -> {}", os.path.basename(local_path), url)
        return url
    except Exception as e:  # noqa: BLE001 —— 单张失败不阻断
        logger.warning("图片上传失败 {}：{}", local_path, e)
        return ""


def _guess_content_type(path: str) -> str:
    """根据扩展名推断图片 MIME 类型，未知格式按 JPEG 交给现有上传链路。"""
    ext = os.path.splitext(path)[1].lower()
    return {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".gif": "image/gif",
        ".webp": "image/webp",
        ".bmp": "image/bmp",
    }.get(ext, "image/jpeg")
