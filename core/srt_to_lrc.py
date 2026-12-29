from __future__ import annotations

import re
from pathlib import Path
from typing import List, Tuple

# 匹配常见 SRT 时间轴：00:01:23,456 --> 00:01:26,789 或 00:01:23.456 --> ...
_TIME_LINE_RE = re.compile(
    r"^\s*(?:(\d{1,2}):)?(\d{1,2}):(\d{1,2})[,.](\d{1,3})\s*-->\s*"
    r"(?:(\d{1,2}):)?(\d{1,2}):(\d{1,2})[,.](\d{1,3})"
)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_ASS_TAG_RE = re.compile(r"\{\\[^}]*\}")


def read_text_auto_encoding(file_path: str | Path) -> str:
    """自动尝试常见中文/UTF 编码读取文本文件。"""
    raw = Path(file_path).read_bytes()
    for enc in ("utf-8-sig", "utf-8", "gb18030", "gbk", "utf-16", "big5", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _to_ms(hours: str | None, minutes: str, seconds: str, frac: str) -> int:
    h = int(hours) if hours else 0
    m = int(minutes)
    s = int(seconds)
    # 将 1~3 位小数部分统一换算为毫秒
    ms = int(frac.ljust(3, "0")[:3])
    return ((h * 3600) + (m * 60) + s) * 1000 + ms


def format_lrc_timestamp(ms: int) -> str:
    """将毫秒转换为标准 LRC 时间标签 [mm:ss.xx]。"""
    if ms < 0:
        ms = 0
    total_centis = round(ms / 10)
    centis = total_centis % 100
    total_secs = total_centis // 100
    secs = total_secs % 60
    mins = total_secs // 60
    return f"[{mins:02d}:{secs:02d}.{centis:02d}]"


def _clean_caption_line(line: str) -> str:
    text = _HTML_TAG_RE.sub("", line)
    text = _ASS_TAG_RE.sub("", text)
    return text.strip()


def parse_srt(srt_text: str, join_multiline: str = " ") -> List[Tuple[int, str]]:
    """解析 SRT 文本，返回按起始时间排序的 (start_ms, text) 列表。"""
    normalized = srt_text.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
    blocks = re.split(r"\n\s*\n+", normalized.strip())
    entries: List[Tuple[int, str]] = []

    for block in blocks:
        lines = [ln.strip() for ln in block.split("\n") if ln.strip()]
        if not lines:
            continue

        time_idx = -1
        match = None
        for idx, line in enumerate(lines[:2]):
            m = _TIME_LINE_RE.match(line)
            if m:
                time_idx = idx
                match = m
                break

        if match is None or time_idx == -1:
            continue

        start_ms = _to_ms(match.group(1), match.group(2), match.group(3), match.group(4))
        text_lines = [_clean_caption_line(ln) for ln in lines[time_idx + 1 :]]
        text_lines = [ln for ln in text_lines if ln]
        if not text_lines:
            continue

        combined = join_multiline.join(text_lines)
        entries.append((start_ms, combined))

    entries.sort(key=lambda item: item[0])
    return entries


def srt_to_lrc(
    srt_text: str,
    *,
    title: str = "",
    artist: str = "",
    album: str = "",
    offset_ms: int = 0,
    include_headers: bool = True,
    join_multiline: str = " ",
) -> str:
    """将 SRT 字符串转换为标准 LRC 歌词文本。"""
    entries = parse_srt(srt_text, join_multiline=join_multiline)
    out_lines: List[str] = []

    if include_headers:
        if title.strip():
            out_lines.append(f"[ti:{title.strip()}]")
        if artist.strip():
            out_lines.append(f"[ar:{artist.strip()}]")
        if album.strip():
            out_lines.append(f"[al:{album.strip()}]")
        if out_lines:
            out_lines.append("")

    for start_ms, text in entries:
        ts = format_lrc_timestamp(start_ms + offset_ms)
        out_lines.append(f"{ts}{text}")

    return "\n".join(out_lines).strip() + ("\n" if out_lines else "")


def convert_srt_file_to_lrc(
    srt_path: str | Path,
    *,
    title: str = "",
    artist: str = "",
    album: str = "",
    offset_ms: int = 0,
    include_headers: bool = True,
    join_multiline: str = " ",
) -> str:
    """读取 SRT 文件并转换为 LRC 文本。"""
    raw_text = read_text_auto_encoding(srt_path)
    return srt_to_lrc(
        raw_text,
        title=title,
        artist=artist,
        album=album,
        offset_ms=offset_ms,
        include_headers=include_headers,
        join_multiline=join_multiline,
    )


def count_lrc_lines(lrc_text: str) -> int:
    """统计有效带时间轴的歌词行数。"""
    pattern = re.compile(r"^\[\d{2,}:\d{2}(?:\.\d{2,3})?\]")
    return sum(1 for line in lrc_text.splitlines() if pattern.match(line.strip()))
