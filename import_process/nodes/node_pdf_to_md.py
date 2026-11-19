# -*- coding: utf-8 -*-
"""节点2a-PDF转Markdown：MinerU API 结构化解析（与原版掌柜智库 MinerU 节点对齐，走云端 API 免本地部署）。

MinerU v4 API 流程：
1. POST /file-urls/batch       申请批量上传链接（返回 batch_id + 预签名上传 URL）
2. PUT  <file_url>             上传 PDF（免鉴权预签名）
3. GET  /extract-results/batch/<batch_id>  轮询解析状态
4. state == done -> full_zip_url 下载结果压缩包 -> 解压取 .md
"""
import io
import time
import zipfile
import httpx

from app.conf.settings import settings
from app.core.logger import logger

POLL_INTERVAL = 5      # 轮询间隔（秒）
POLL_TIMEOUT = 600     # 最长等待（秒）


def _headers() -> dict:
    """构造 MinerU 控制面请求头；预签名文件上传不使用此鉴权头。"""
    return {"Authorization": f"Bearer {settings.MINERU_API_KEY}", "Content-Type": "application/json"}


def pdf_to_md(pdf_bytes: bytes, file_name: str) -> str:
    """PDF -> Markdown（含 OCR + 版面重建）。失败抛异常，由上层记录后跳过。"""
    base = settings.MINERU_BASE
    # 1. 申请上传链接
    resp = httpx.post(f"{base}/file-urls/batch", headers=_headers(), timeout=60, json={
        "enable_formula": True, "language": "ch",
        "files": [{"name": file_name, "is_ocr": True}],
    })
    resp.raise_for_status()
    body = resp.json()
    if body.get("code") != 0:
        raise RuntimeError(f"MinerU 申请上传链接失败：{body.get('msg')}")
    batch_id = body["data"]["batch_id"]
    upload_url = body["data"]["file_urls"][0]
    logger.info("MinerU 任务创建：batch_id={}", batch_id)

    # 2. 上传 PDF
    put = httpx.put(upload_url, content=pdf_bytes, timeout=300,
                    headers={"Content-Type": "application/pdf"})
    put.raise_for_status()

    # 3. 轮询解析状态
    deadline = time.time() + POLL_TIMEOUT
    zip_url = None
    while time.time() < deadline:
        r = httpx.get(f"{base}/extract-results/batch/{batch_id}", headers=_headers(), timeout=60)
        r.raise_for_status()
        results = r.json().get("data", {}).get("extract_result", [])
        if results:
            state = results[0].get("state")
            if state == "done":
                zip_url = results[0].get("full_zip_url")
                break
            if state in ("failed", "convert-failed"):
                raise RuntimeError(f"MinerU 解析失败：{results[0].get('err_msg')}")
            logger.debug("MinerU 状态：{}", state)
        time.sleep(POLL_INTERVAL)
    if not zip_url:
        raise RuntimeError("MinerU 解析超时")

    # 4. 下载并解压取 md
    zdata = httpx.get(zip_url, timeout=300).content
    with zipfile.ZipFile(io.BytesIO(zdata)) as zf:
        mds = [n for n in zf.namelist() if n.endswith(".md") and not n.startswith("__MACOSX")]
        if not mds:
            raise RuntimeError("MinerU 结果包中没有 .md 文件")
        return zf.read(mds[0]).decode("utf-8")
