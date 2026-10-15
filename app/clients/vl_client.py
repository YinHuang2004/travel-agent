# -*- coding: utf-8 -*-
"""多模态视觉理解客户端（qwen-vl-plus）：把图片 + 上下文转成语义描述。

对齐原版掌柜智库 node_md_img 的 VLM 语义增强能力（原版用 qwen3-vl-flash，
本项目用 qwen-vl-plus——百炼兼容模式通用视觉模型，复用现有 DASHSCOPE_API_KEY）。
"""
import base64
import os
from typing import Optional

from app.conf.settings import settings
from app.core.logger import logger


def describe_image(image_path: str, prompt: str, max_retries: int = 2) -> Optional[str]:
    """调用 VL 模型生成图片语义描述。

    :param image_path: 图片本地路径
    :param prompt: 文本提示词（含上下文）
    :return: 中文语义描述；失败返回 None（不阻断导入）
    """
    if not image_path or not os.path.exists(image_path):
        return None
    try:
        import time as _time
        from openai import OpenAI

        client = OpenAI(api_key=settings.DASHSCOPE_API_KEY, base_url=settings.DASHSCOPE_BASE)
        with open(image_path, "rb") as f:
            b64 = base64.b64encode(f.read()).decode("utf-8")
        ext = os.path.splitext(image_path)[1].lower().lstrip(".") or "jpeg"
        mime = "jpeg" if ext in ("jpg", "jpeg") else ext
        image_url = f"data:image/{mime};base64,{b64}"

        last_err = None
        for i in range(max_retries + 1):
            try:
                resp = client.chat.completions.create(
                    model=settings.VL_MODEL,
                    temperature=0.1,
                    messages=[{
                        "role": "user",
                        "content": [
                            {"type": "image_url", "image_url": {"url": image_url}},
                            {"type": "text", "text": prompt},
                        ],
                    }],
                )
                text = resp.choices[0].message.content or ""
                return text.strip()[:200]
            except Exception as e:  # noqa: BLE001
                last_err = e
                _time.sleep(1 + i)
        logger.warning("VL 描述失败 {}：{}", os.path.basename(image_path), last_err)
        return None
    except Exception as e:  # noqa: BLE001
        logger.warning("VL 客户端不可用：{}", e)
        return None
