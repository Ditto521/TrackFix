from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional


@dataclass
class AudioMetadata:
    title: str = ""
    artist: str = ""
    album: str = ""
    album_artist: str = ""
    date: str = ""
    genre: str = ""
    track_number: str = ""
    track_total: str = ""
    comment: str = ""
    cover_path: str = ""
    lyrics: str = ""


@dataclass
class AudioInfo:
    path: str
    codec_name: str
    duration_sec: float
    sample_rate: int
    channels: int
    bit_rate: int
    is_lossless_m4a_compatible: bool
    metadata: AudioMetadata = field(default_factory=AudioMetadata)


@dataclass
class ProcessOptions:
    input_audio: str
    output_m4a: str
    output_format: str = "m4a"
    srt_path: str = ""
    lrc_text: str = ""
    embed_lyrics: bool = True
    export_lrc_file: bool = True
    force_transcode: bool = False
    aac_bitrate: int = 256000
    lrc_offset_ms: int = 0
    include_lrc_headers: bool = True
    metadata: AudioMetadata = field(default_factory=AudioMetadata)


@dataclass
class ProcessResult:
    output_m4a: str
    output_lrc: Optional[str]
    mode: str
    duration_sec: float
    codec: str
    lyrics_lines: int


@dataclass
class BiliPageInfo:
    page: int
    cid: int
    part: str
    duration: int


@dataclass
class BiliSubtitleInfo:
    lan: str
    lan_doc: str
    subtitle_url: str


@dataclass
class BiliVideoInfo:
    bvid: str
    aid: int
    title: str
    cover_url: str
    pub_year: str
    pages: List[BiliPageInfo] = field(default_factory=list)
    default_page_index: int = 0


@dataclass
class BiliDownloadResult:
    audio_path: str
    cover_path: str
    srt_path: str
    title: str
    pub_year: str
    subtitle_note: str = ""
    audio_quality_label: str = ""
