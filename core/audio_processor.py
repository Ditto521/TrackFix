from __future__ import annotations

import io
import os
import shutil
import tempfile
from pathlib import Path
from typing import Callable, Optional

import av
from mutagen import File as MutagenFile
from mutagen.id3 import APIC, COMM, ID3, TALB, TCON, TIT2, TPE1, TPE2, TRCK, TYER, USLT
from mutagen.mp3 import MP3
from mutagen.mp4 import MP4, MP4Cover
from PIL import Image

from .models import AudioInfo, AudioMetadata, ProcessOptions, ProcessResult
from .srt_to_lrc import convert_srt_file_to_lrc, count_lrc_lines

LogCallback = Optional[Callable[[str], None]]

LOSSLESS_M4A_CODECS = {"aac", "alac"}


def _first_str(val) -> str:
    if val is None:
        return ""
    if isinstance(val, (list, tuple)):
        return str(val[0]).strip() if val else ""
    return str(val).strip()


def _extract_existing_metadata(audio_path: str, container_meta: dict[str, str]) -> AudioMetadata:
    """尽量从容器元数据和 Mutagen 读取已有标签，读不到也不报错。"""
    meta = AudioMetadata()

    # 1. 先从 PyAV 容器元数据提取（对损坏/DASH M4A 也通常有效）
    lower_meta = {k.lower(): v for k, v in container_meta.items() if isinstance(v, str)}
    meta.title = lower_meta.get("title", "").strip()
    meta.artist = lower_meta.get("artist", "").strip()
    meta.album = lower_meta.get("album", "").strip()
    meta.album_artist = lower_meta.get("album_artist", "").strip()
    meta.date = lower_meta.get("date", "").strip()
    meta.genre = lower_meta.get("genre", "").strip()
    meta.comment = lower_meta.get("comment", "").strip()
    meta.lyrics = lower_meta.get("lyrics", "").strip()

    track_raw = lower_meta.get("track", "").strip()
    if "/" in track_raw:
        parts = track_raw.split("/", 1)
        meta.track_number = parts[0].strip()
        meta.track_total = parts[1].strip()
    elif track_raw:
        meta.track_number = track_raw

    # 2. 再尝试用 Mutagen 读取更精确的标签
    try:
        mf = MutagenFile(audio_path, easy=True)
        if mf is not None and mf.tags:
            meta.title = _first_str(mf.tags.get("title")) or meta.title
            meta.artist = _first_str(mf.tags.get("artist")) or meta.artist
            meta.album = _first_str(mf.tags.get("album")) or meta.album
            meta.album_artist = _first_str(mf.tags.get("albumartist")) or meta.album_artist
            meta.date = _first_str(mf.tags.get("date")) or meta.date
            meta.genre = _first_str(mf.tags.get("genre")) or meta.genre
            trk = _first_str(mf.tags.get("tracknumber"))
            if trk:
                if "/" in trk:
                    p = trk.split("/", 1)
                    meta.track_number = p[0].strip()
                    meta.track_total = p[1].strip()
                else:
                    meta.track_number = trk
    except Exception:
        pass

    # 若标题为空，默认用文件名（不含扩展名）
    if not meta.title:
        meta.title = Path(audio_path).stem

    return meta


def probe_audio(audio_path: str) -> AudioInfo:
    """使用内置 PyAV 探测音频编码、时长与已有元数据（无需外部 ffprobe）。"""
    path = Path(audio_path)
    if not path.is_file():
        raise FileNotFoundError(f"找不到音频文件: {audio_path}")

    with av.open(str(path)) as container:
        audio_streams = [s for s in container.streams if s.type == "audio"]
        if not audio_streams:
            raise ValueError("该文件中不包含可识别的音频流。")

        stream = audio_streams[0]
        codec_name = (stream.codec_context.name or "unknown").lower()
        sample_rate = int(stream.codec_context.sample_rate or 0)
        channels = int(stream.codec_context.channels or 0)
        bit_rate = int(stream.codec_context.bit_rate or container.bit_rate or 0)

        duration_sec = 0.0
        if container.duration is not None and container.duration > 0:
            duration_sec = float(container.duration) / av.time_base
        elif stream.duration is not None and stream.time_base is not None:
            duration_sec = float(stream.duration * stream.time_base)

        meta = _extract_existing_metadata(str(path), dict(container.metadata or {}))

    return AudioInfo(
        path=str(path),
        codec_name=codec_name,
        duration_sec=duration_sec,
        sample_rate=sample_rate,
        channels=channels,
        bit_rate=bit_rate,
        is_lossless_m4a_compatible=codec_name in LOSSLESS_M4A_CODECS,
        metadata=meta,
    )


def _remux_lossless(input_path: str, output_path: str) -> tuple[float, str]:
    """使用 PyAV 进行无损音频流复制，重写标准 M4A 容器（+faststart）。"""
    with av.open(input_path) as in_container:
        in_audio = next((s for s in in_container.streams if s.type == "audio"), None)
        if in_audio is None:
            raise ValueError("输入文件中没有音频流。")

        codec_name = (in_audio.codec_context.name or "aac").lower()
        with av.open(
            output_path,
            mode="w",
            format="ipod",
            options={"movflags": "+faststart"},
        ) as out_container:
            out_stream = out_container.add_stream_from_template(in_audio)
            # 清空输入流可能携带的异常 codec_tag，让 ipod/m4a 封装器写入标准标签
            out_stream.codec_context.codec_tag = "\x00\x00\x00\x00"

            last_dts: Optional[int] = None
            first_pts: Optional[int] = None

            for packet in in_container.demux(in_audio):
                if packet.dts is None:
                    continue

                # 归一化起始时间戳（部分 DASH 片段起始时间不为 0）
                if first_pts is None:
                    first_pts = packet.dts

                pts = (packet.pts - first_pts) if packet.pts is not None else (packet.dts - first_pts)
                dts = packet.dts - first_pts

                if last_dts is not None and dts <= last_dts:
                    dts = last_dts + 1
                    if pts < dts:
                        pts = dts

                packet.pts = pts
                packet.dts = dts
                last_dts = dts
                packet.stream = out_stream
                out_container.mux(packet)

    with av.open(output_path) as verify_container:
        duration_sec = (
            float(verify_container.duration) / av.time_base
            if verify_container.duration
            else 0.0
        )
    return duration_sec, codec_name


def _transcode_to_aac(input_path: str, output_path: str, bit_rate: int = 256000) -> tuple[float, str]:
    """将任意格式音频使用内置 PyAV 转码为标准 AAC M4A（+faststart）。"""
    with av.open(input_path) as in_container:
        in_audio = next((s for s in in_container.streams if s.type == "audio"), None)
        if in_audio is None:
            raise ValueError("输入文件中没有音频流。")

        in_rate = int(in_audio.codec_context.sample_rate or 44100)
        # AAC 标准支持的常见采样率
        valid_rates = (8000, 11025, 12000, 16000, 22050, 24000, 32000, 44100, 48000, 64000, 88200, 96000)
        target_rate = in_rate if in_rate in valid_rates else 48000
        in_channels = int(in_audio.codec_context.channels or 2)
        target_layout = "mono" if in_channels == 1 else "stereo"

        with av.open(
            output_path,
            mode="w",
            format="ipod",
            options={"movflags": "+faststart"},
        ) as out_container:
            out_stream = out_container.add_stream("aac", rate=target_rate)
            out_stream.codec_context.layout = target_layout
            out_stream.codec_context.bit_rate = bit_rate

            resampler = av.AudioResampler(
                format="fltp",
                layout=target_layout,
                rate=target_rate,
            )

            for frame in in_container.decode(in_audio):
                frame.pts = None
                for resampled in resampler.resample(frame):
                    for packet in out_stream.encode(resampled):
                        out_container.mux(packet)

            # Flush resampler & encoder
            for resampled in resampler.resample(None):
                for packet in out_stream.encode(resampled):
                    out_container.mux(packet)
            for packet in out_stream.encode(None):
                out_container.mux(packet)

    with av.open(output_path) as verify_container:
        duration_sec = (
            float(verify_container.duration) / av.time_base
            if verify_container.duration
            else 0.0
        )
    return duration_sec, "aac"


def _transcode_to_mp3(input_path: str, output_path: str, bit_rate: int = 320000) -> tuple[float, str]:
    """将音频使用内置 PyAV (libmp3lame) 转码为高兼容性 MP3。"""
    with av.open(input_path) as in_container:
        in_audio = next((s for s in in_container.streams if s.type == "audio"), None)
        if in_audio is None:
            raise ValueError("输入文件中没有音频流。")

        in_rate = int(in_audio.codec_context.sample_rate or 44100)
        valid_rates = (32000, 44100, 48000)
        target_rate = in_rate if in_rate in valid_rates else 44100
        in_channels = int(in_audio.codec_context.channels or 2)
        target_layout = "mono" if in_channels == 1 else "stereo"

        with av.open(output_path, mode="w", format="mp3") as out_container:
            out_stream = out_container.add_stream("libmp3lame", rate=target_rate)
            out_stream.codec_context.layout = target_layout
            out_stream.codec_context.bit_rate = bit_rate

            resampler = av.AudioResampler(
                format="fltp",
                layout=target_layout,
                rate=target_rate,
            )

            for frame in in_container.decode(in_audio):
                frame.pts = None
                for resampled in resampler.resample(frame):
                    for packet in out_stream.encode(resampled):
                        out_container.mux(packet)

            for resampled in resampler.resample(None):
                for packet in out_stream.encode(resampled):
                    out_container.mux(packet)
            for packet in out_stream.encode(None):
                out_container.mux(packet)

    mp3 = MP3(output_path)
    duration_sec = float(mp3.info.length) if mp3.info else 0.0
    return duration_sec, "mp3"


def _normalize_cover_jpeg(cover_path: str, size: int = 600) -> bytes:
    """将封面居中裁剪为 1:1 正方形并转为标准 Baseline 4:2:0 JPEG（无 EXIF/非渐进式），最大化兼容安卓网易云等播放器。"""
    with Image.open(cover_path) as img:
        rgb = img.convert("RGB")
        w, h = rgb.size
        side = min(w, h)
        left = (w - side) // 2
        top = (h - side) // 2
        rgb = rgb.crop((left, top, left + side, top + side))
        if side > size:
            rgb = rgb.resize((size, size), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        rgb.save(buf, format="JPEG", quality=90, progressive=False, subsampling=2)
        return buf.getvalue()


def _load_cover_atom(cover_path: str) -> MP4Cover:
    """读取图片并转为标准 Baseline JPEG MP4Cover。"""
    return MP4Cover(_normalize_cover_jpeg(cover_path), imageformat=MP4Cover.FORMAT_JPEG)


def write_mp3_tags(mp3_path: str, meta: AudioMetadata, embed_lyrics: bool = True) -> None:
    """向 MP3 写入高兼容 ID3v2.3 标签、Baseline JPEG 封面与 USLT 内嵌歌词（安卓网易云全兼容）。"""
    try:
        tags = ID3(mp3_path)
    except Exception:
        tags = ID3()

    tags.clear()
    if meta.title.strip():
        tags.add(TIT2(encoding=3, text=meta.title.strip()))
    if meta.artist.strip():
        tags.add(TPE1(encoding=3, text=meta.artist.strip()))
    if meta.album.strip():
        tags.add(TALB(encoding=3, text=meta.album.strip()))
    if meta.album_artist.strip():
        tags.add(TPE2(encoding=3, text=meta.album_artist.strip()))
    if meta.date.strip():
        tags.add(TYER(encoding=3, text=meta.date.strip()[:4]))
    if meta.genre.strip():
        tags.add(TCON(encoding=3, text=meta.genre.strip()))

    trk_num = meta.track_number.strip()
    trk_tot = meta.track_total.strip()
    if trk_num.isdigit():
        trck_val = f"{trk_num}/{trk_tot}" if trk_tot.isdigit() else trk_num
        tags.add(TRCK(encoding=3, text=trck_val))

    if meta.comment.strip():
        tags.add(COMM(encoding=3, lang="chi", desc="", text=meta.comment.strip()))

    if embed_lyrics and meta.lyrics.strip():
        tags.add(USLT(encoding=3, lang="chi", desc="", text=meta.lyrics))

    if meta.cover_path.strip() and Path(meta.cover_path).is_file():
        jpeg_bytes = _normalize_cover_jpeg(meta.cover_path)
        tags.add(
            APIC(
                encoding=0,  # ISO-8859-1 + 空 desc，确保所有安卓/网易云/车载解析器准确找到 JPEG 起始头
                mime="image/jpeg",
                type=3,  # Front Cover
                desc="",
                data=jpeg_bytes,
            )
        )

    # 使用 ID3v2.3，确保安卓网易云音乐、QQ音乐、系统播放器均可正常解析封面与歌词
    tags.save(mp3_path, v2_version=3)


def write_m4a_tags(m4a_path: str, meta: AudioMetadata, embed_lyrics: bool = True) -> None:
    """向标准 M4A 文件写入 iTunes/MP4 兼容标签、内嵌歌词与封面。"""
    audio = MP4(m4a_path)
    if audio.tags is None:
        audio.add_tags()
    tags = audio.tags

    def set_or_del(key: str, value: str) -> None:
        v = value.strip()
        if v:
            tags[key] = [v]
        elif key in tags:
            del tags[key]

    set_or_del("\xa9nam", meta.title)
    set_or_del("\xa9ART", meta.artist)
    set_or_del("\xa9alb", meta.album)
    set_or_del("aART", meta.album_artist)
    set_or_del("\xa9day", meta.date)
    set_or_del("\xa9gen", meta.genre)
    set_or_del("\xa9cmt", meta.comment)

    # 音轨号 (track_num, track_total)
    trk_num_str = meta.track_number.strip()
    trk_tot_str = meta.track_total.strip()
    if trk_num_str.isdigit():
        trk_num = int(trk_num_str)
        trk_tot = int(trk_tot_str) if trk_tot_str.isdigit() else 0
        tags["trkn"] = [(trk_num, trk_tot)]
    elif "trkn" in tags:
        del tags["trkn"]

    # 内嵌歌词
    if embed_lyrics and meta.lyrics.strip():
        tags["\xa9lyr"] = [meta.lyrics]
    elif "\xa9lyr" in tags:
        del tags["\xa9lyr"]

    # 封面图
    if meta.cover_path.strip() and Path(meta.cover_path).is_file():
        tags["covr"] = [_load_cover_atom(meta.cover_path)]

    audio.save()


def process_audio_task(options: ProcessOptions, log_cb: LogCallback = None) -> ProcessResult:
    """执行完整的：探测 -> 修复/封装 M4A 或 MP3 -> SRT 转 LRC -> 写入标签、封面与歌词 -> 校验。"""
    def log(msg: str) -> None:
        if log_cb:
            log_cb(msg)

    fmt = (options.output_format or "m4a").lower()
    if fmt not in ("m4a", "mp3"):
        fmt = "m4a"
    target_ext = f".{fmt}"

    input_path = Path(options.input_audio)
    output_path = Path(options.output_m4a)
    if output_path.suffix.lower() != target_ext:
        output_path = output_path.with_suffix(target_ext)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    log(f"1/4 正在分析音频文件：{input_path.name}")
    info = probe_audio(str(input_path))
    log(
        f"    编码：{info.codec_name.upper()} | 采样率：{info.sample_rate} Hz | "
        f"声道：{info.channels} | 时长：{info.duration_sec:.2f}s"
    )

    # 准备 LRC 歌词文本
    lrc_text = options.lrc_text.strip()
    if not lrc_text and options.srt_path.strip():
        log(f"2/4 正在将 SRT 转换为 LRC：{Path(options.srt_path).name}")
        lrc_text = convert_srt_file_to_lrc(
            options.srt_path,
            title=options.metadata.title,
            artist=options.metadata.artist,
            album=options.metadata.album,
            offset_ms=options.lrc_offset_ms,
            include_headers=options.include_lrc_headers,
        )
    elif lrc_text:
        log("2/4 使用已生成的 LRC 歌词内容")
    else:
        log("2/4 未提供 SRT/LRC，跳过歌词转换")

    # 写入临时文件，避免覆盖原文件时中途失败导致损坏
    fd, tmp_out = tempfile.mkstemp(prefix=".trackfix_", suffix=target_ext, dir=str(output_path.parent))
    os.close(fd)

    meta_to_write = AudioMetadata(
        title=options.metadata.title,
        artist=options.metadata.artist,
        album=options.metadata.album,
        album_artist=options.metadata.album_artist,
        date=options.metadata.date,
        genre=options.metadata.genre,
        track_number=options.metadata.track_number,
        track_total=options.metadata.track_total,
        comment=options.metadata.comment,
        cover_path=options.metadata.cover_path,
        lyrics=lrc_text,
    )

    mode = "无损重封装"
    try:
        if fmt == "mp3":
            mp3_br = max(options.aac_bitrate, 128000)
            mode = f"转码为 MP3 ({mp3_br // 1000} kbps, ID3v2.3)"
            log(f"3/4 正在{mode}（适配安卓网易云等音乐软件）...")
            duration_sec, out_codec = _transcode_to_mp3(str(input_path), tmp_out, bit_rate=mp3_br)

            log("4/4 正在写入 ID3v2.3 元数据、Baseline JPEG 封面与内嵌歌词...")
            write_mp3_tags(tmp_out, meta_to_write, embed_lyrics=options.embed_lyrics)

            verified_mp3 = MP3(tmp_out)
            if not verified_mp3.info or verified_mp3.info.length <= 0:
                raise RuntimeError("生成的 MP3 未通过完整性校验（时长异常）。")
            duration_sec = float(verified_mp3.info.length)
        else:
            can_copy = info.is_lossless_m4a_compatible and not options.force_transcode
            if can_copy:
                log("3/4 正在无损重封装为标准 M4A（修复 DASH/分片结构，保留原音质）...")
                try:
                    duration_sec, out_codec = _remux_lossless(str(input_path), tmp_out)
                    if duration_sec <= 0:
                        raise ValueError("无损重封装后未能确定有效时长，自动切换转码修复。")
                except Exception as exc:
                    log(f"    无损重封装遇到兼容性问题（{exc}），自动切换为 AAC 高品质转码...")
                    mode = "自动转码为 AAC"
                    duration_sec, out_codec = _transcode_to_aac(
                        str(input_path), tmp_out, bit_rate=options.aac_bitrate
                    )
            else:
                mode = f"转码为 AAC ({options.aac_bitrate // 1000} kbps)"
                log(f"3/4 源格式为 {info.codec_name.upper()}，正在{mode}...")
                duration_sec, out_codec = _transcode_to_aac(
                    str(input_path), tmp_out, bit_rate=options.aac_bitrate
                )

            log("4/4 正在写入 M4A 元数据、标准 JPEG 封面与内嵌歌词...")
            write_m4a_tags(tmp_out, meta_to_write, embed_lyrics=options.embed_lyrics)

            verified = MP4(tmp_out)
            if not verified.info or verified.info.length <= 0:
                raise RuntimeError("生成的 M4A 未通过完整性校验（时长异常）。")
            duration_sec = float(verified.info.length)

        # 原子替换目标文件
        shutil.move(tmp_out, str(output_path))
    except Exception:
        if os.path.exists(tmp_out):
            try:
                os.remove(tmp_out)
            except OSError:
                pass
        raise

    # 可选导出同名 .lrc 歌词文件
    output_lrc: Optional[str] = None
    if options.export_lrc_file and lrc_text.strip():
        lrc_path = output_path.with_suffix(".lrc")
        lrc_path.write_text(lrc_text, encoding="utf-8")
        output_lrc = str(lrc_path)
        log(f"    已导出同名歌词文件：{lrc_path.name}")

    lines_count = count_lrc_lines(lrc_text) if lrc_text else 0
    log(f"完成！已输出：{output_path}（时长 {duration_sec:.2f}s，歌词 {lines_count} 行）")

    return ProcessResult(
        output_m4a=str(output_path),
        output_lrc=output_lrc,
        mode=mode,
        duration_sec=duration_sec,
        codec=out_codec,
        lyrics_lines=lines_count,
    )
