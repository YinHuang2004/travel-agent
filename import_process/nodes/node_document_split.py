# -*- coding: utf-8 -*-
"""节点2-文档切片：按 Markdown 标题树的语义边界切分（对应原版"语义自治切片"）。

策略：
- 以标题层级（#/##/###）为切分边界，保证每个 chunk 是一个完整语义单元；
- 超长小节按段落二次切分，并携带 CHUNK_OVERLAP 重叠区域；
- 每个 chunk 继承父级标题（parent_title），保留上下文链路。
"""
import re
from typing import List

from app.conf.settings import settings
from app.core.logger import logger

HEADING_RE = re.compile(r"^(#{1,4})\s+(.*)$", re.M)


def split_markdown(content: str, file_title: str) -> List[dict]:
    """返回 [{parent_title, part, content}]（无 id / 元数据，由后续节点补全）。"""
    chunk_size = settings.CHUNK_SIZE
    overlap = settings.CHUNK_OVERLAP

    # 1. 解析标题树，得到 [ (level, title, 正文) ] 段落序列
    sections: List[tuple] = []  # (level, title, body)
    matches = list(HEADING_RE.finditer(content))
    if not matches:
        sections.append((0, file_title, content.strip()))
    else:
        # 文档开头可能在第一个标题前有引言
        if matches[0].start() > 0 and content[: matches[0].start()].strip():
            sections.append((0, file_title, content[: matches[0].start()].strip()))
        for i, m in enumerate(matches):
            level = len(m.group(1))
            title = m.group(2).strip()
            body_start = m.end()
            body_end = matches[i + 1].start() if i + 1 < len(matches) else len(content)
            body = content[body_start:body_end].strip()
            sections.append((level, title, body))

    # 2. 将各小节组装成 chunk：短节合并、长节二次切分
    chunks: List[dict] = []
    buffer_title, buffer_lines, buffer_len = "", [], 0

    def flush():
        """把当前缓冲区提交为满足最小长度的切片，并清空正文缓冲。"""
        nonlocal buffer_title, buffer_lines, buffer_len
        text = "\n".join(buffer_lines).strip()
        if len(text) >= settings.MIN_CHUNK_LEN:
            chunks.append({"parent_title": buffer_title, "part": len(chunks), "content": text})
        buffer_title, buffer_lines, buffer_len = buffer_title, [], 0

    for level, title, body in sections:
        if not body:
            continue
        qualified = title if level <= 1 else title  # 旅游文档层级浅，直接用小节标题
        # 长小节：按段落切成多片（带 overlap）
        if len(body) > chunk_size:
            flush()
            paras = re.split(r"\n\s*\n", body)
            cur, cur_len = [], 0
            for p in paras:
                if cur_len + len(p) > chunk_size and cur:
                    head = "\n".join(cur)
                    tail = cur[-1][-overlap:] if overlap else ""
                    chunks.append({"parent_title": qualified, "part": len(chunks),
                                   "content": (tail + "\n" + head).strip() if tail else head})
                    cur, cur_len = [cur[-1]], len(cur[-1])  # 保留上一段作为重叠
                cur.append(p)
                cur_len += len(p)
            if cur:
                text = "\n".join(cur).strip()
                if len(text) >= settings.MIN_CHUNK_LEN:
                    chunks.append({"parent_title": qualified, "part": len(chunks), "content": text})
            buffer_title, buffer_lines, buffer_len = "", [], 0
            continue
        # 短小节：同文档内合并，避免信息稀释
        if buffer_len + len(body) > chunk_size and buffer_lines:
            flush()
        if not buffer_title:
            buffer_title = qualified
        buffer_lines.append(f"## {title}\n{body}" if level >= 2 else body)
        buffer_len += len(body)
    flush()

    logger.debug("切片完成：{} -> {} 片", file_title, len(chunks))
    return chunks
