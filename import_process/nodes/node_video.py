# -*- coding: utf-8 -*-
"""视频字幕/讲稿解析（5.5-5）：按时间轴切分为可检索片段。

支持两类输入：
- .srt 字幕：标准 SRT 格式（序号 + HH:MM:SS,mmm --> HH:MM:SS,mmm + 文本）；
- .txt 讲稿：行内含 [HH:MM:SS] 或 HH:MM:SS 时间标记（无标记则整篇作为单片段，起止时间为空）。

切分策略：相邻字幕合并到约 CHUNK_SIZE 字符为一个 chunk（保留起止时间），
避免 3 秒一条字幕导致的碎片化。
"""
import re
from typing import Dict, List

from app.conf.settings import settings

# SRT 时间行：00:01:23,456 --> 00:01:30,000
_SRT_TIME_RE = re.compile(
    r"(\d{1,2}):(\d{2}):(\d{2})[,.]\d{1,3}\s*-->\s*(\d{1,2}):(\d{2}):(\d{2})[,.]\d{1,3}")
# txt 讲稿时间标记：[00:01:23] 或 00:01:23
_TXT_TIME_RE = re.compile(r"[\[(]?(\d{1,2}):(\d{2}):(\d{2})[\])]?")


def _sec(h: str, m: str, s: str) -> str:
    """归一化为 HH:MM:SS 字符串（前端可直接显示）。"""
    return f"{int(h):02d}:{int(m):02d}:{int(s):02d}"


def _parse_srt(content: str) -> List[Dict]:
    """解析 SRT -> [{start, end, text}]（秒级字符串 HH:MM:SS）。"""
    segments = []
    lines = content.replace("\r\n", "\n").split("\n")
    cur_text: List[str] = []
    cur_start, cur_end = "", ""
    for line in lines:
        m = _SRT_TIME_RE.search(line)
        if m:
            if cur_text and cur_start:
                segments.append({"start": cur_start, "end": cur_end, "text": " ".join(cur_text).strip()})
            cur_start = _sec(m.group(1), m.group(2), m.group(3))
            cur_end = _sec(m.group(4), m.group(5), m.group(6))
            cur_text = []
        elif line.strip() and not line.strip().isdigit():
            cur_text.append(line.strip())
    if cur_text and cur_start:
        segments.append({"start": cur_start, "end": cur_end, "text": " ".join(cur_text).strip()})
    return segments


def _parse_timed_txt(content: str) -> List[Dict]:
    """解析带 [HH:MM:SS] 标记的讲稿 -> [{start, end, text}]；无标记返回单片段。"""
    segments = []
    cur_start, cur_text = "", []
    for line in content.replace("\r\n", "\n").split("\n"):
        m = _TXT_TIME_RE.search(line)
        if m:
            if cur_text and cur_start:
                segments.append({"start": cur_start, "end": "", "text": " ".join(cur_text).strip()})
            cur_start = _sec(m.group(1), m.group(2), m.group(3))
            cur_text = [line[:m.start()].strip(), line[m.end():].strip()]
            cur_text = [t for t in cur_text if t]
        else:
            cur_text.append(line.strip())
    if cur_text and cur_start:
        segments.append({"start": cur_start, "end": "", "text": " ".join(cur_text).strip()})
    if not segments:  # 无时间标记：整篇单片段
        text = content.strip()
        if text:
            segments = [{"start": "", "end": "", "text": text}]
    return segments


def split_video_doc(doc: dict) -> List[dict]:
    """把视频类 doc 切分为带时间轴的 chunk（相邻片段合并至 CHUNK_SIZE）。"""
    raw = doc.get("content", "")
    is_srt = doc.get("path", "").lower().endswith(".srt")
    segments = _parse_srt(raw) if is_srt else _parse_timed_txt(raw)

    chunks: List[dict] = []
    buf_text, buf_start, buf_end = [], "", ""
    for seg in segments:
        if not seg["text"]:
            continue
        if not buf_start:
            buf_start = seg["start"]
        buf_text.append(seg["text"])
        buf_end = seg["end"] or seg["start"]
        if sum(len(t) for t in buf_text) >= settings.CHUNK_SIZE:
            chunks.append({"parent_title": doc.get("file_title", ""), "part": len(chunks),
                           "content": "\n".join(buf_text), "start_time": buf_start, "end_time": buf_end})
            buf_text, buf_start = [], ""
    if buf_text:
        chunks.append({"parent_title": doc.get("file_title", ""), "part": len(chunks),
                       "content": "\n".join(buf_text), "start_time": buf_start, "end_time": buf_end})
    return chunks
