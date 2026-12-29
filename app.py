from __future__ import annotations

import base64
import io
import json
import os
import subprocess
import sys
import threading
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, List, Optional

import webview
from PIL import Image

from core.audio_processor import probe_audio, process_audio_task
from core.bilibili_fetcher import (
    check_login_status,
    download_bili_assets,
    fetch_video_info,
    generate_qr_login,
    load_saved_sessdata,
    make_qr_pil_image,
    poll_qr_login,
    sanitize_filename,
    save_sessdata,
)
from core.models import AudioMetadata, BiliVideoInfo, ProcessOptions
from core.srt_to_lrc import convert_srt_file_to_lrc, read_text_auto_encoding

APP_NAME = "TrackFix"
APP_VERSION = "2.0.0"
APP_DIR = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
RESOURCE_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
CONFIG_PATH = APP_DIR / "config.json"
DEFAULT_OUTPUT_DIR = APP_DIR / "output"


def _file_to_data_uri(path: str | Path, max_side: int = 320) -> str:
    p = Path(path)
    if not p.is_file():
        return ""
    try:
        with Image.open(p) as img:
            copy = img.copy()
            if max_side > 0:
                copy.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            fmt = "PNG" if copy.mode in ("RGBA", "LA") else "JPEG"
            if fmt == "JPEG":
                copy = copy.convert("RGB")
                copy.save(buf, format="JPEG", quality=90)
                mime = "image/jpeg"
            else:
                copy.save(buf, format="PNG")
                mime = "image/png"
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return f"data:{mime};base64,{b64}"
    except Exception:
        return ""


def _pil_to_png_data_uri(img: Image.Image) -> str:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/png;base64,{b64}"


def _dialog_type(name: str):
    fd = getattr(webview, "FileDialog", None)
    if fd is not None and hasattr(fd, name):
        return getattr(fd, name)
    legacy = {"OPEN": "OPEN_DIALOG", "SAVE": "SAVE_DIALOG", "FOLDER": "FOLDER_DIALOG"}
    return getattr(webview, legacy[name])


def _first_dialog_path(res: Any) -> str:
    if not res:
        return ""
    if isinstance(res, (list, tuple)):
        return str(res[0]) if len(res) > 0 and res[0] else ""
    return str(res)


def _load_saved_out_dir() -> str:
    if not CONFIG_PATH.is_file():
        return ""
    try:
        data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        saved = str(data.get("output_dir", "")).strip()
        if saved and os.path.isdir(saved):
            return saved
    except Exception:
        pass
    return ""


def _save_out_dir(folder: str) -> None:
    if not folder:
        return
    data: Dict[str, Any] = {}
    if CONFIG_PATH.is_file():
        try:
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    data["output_dir"] = folder
    try:
        CONFIG_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


class TrackFixApi:
    def __init__(self) -> None:
        self._window: Optional[webview.Window] = None
        self._sessdata: str = load_saved_sessdata(CONFIG_PATH)
        self._bili_info: Optional[BiliVideoInfo] = None

    def bind_window(self, window: webview.Window) -> None:
        self._window = window

    def _emit(self, payload: Dict[str, Any]) -> None:
        if self._window is None:
            return
        try:
            js = f"window.__onBackendEvent && window.__onBackendEvent({json.dumps(payload, ensure_ascii=False)})"
            self._window.evaluate_js(js)
        except Exception:
            pass

    def _log(self, msg: str) -> None:
        self._emit({"type": "log", "message": msg})

    # ---------------- 初始化与登录 ----------------

    def get_initial_state(self) -> Dict[str, Any]:
        logo_path = RESOURCE_DIR / "assets" / "trackfix.png"
        saved_dir = _load_saved_out_dir()
        return {
            "app_name": APP_NAME,
            "version": APP_VERSION,
            "default_out_dir": saved_dir or str(DEFAULT_OUTPUT_DIR),
            "has_cookie": bool(self._sessdata),
            "logo_data_uri": _file_to_data_uri(logo_path, max_side=64),
        }

    def verify_saved_login(self) -> None:
        def worker() -> None:
            ok, uname = check_login_status(self._sessdata)
            self._emit(
                {
                    "type": "login_checked",
                    "logged_in": ok,
                    "uname": uname,
                    "has_cookie": bool(self._sessdata),
                }
            )

        threading.Thread(target=worker, daemon=True).start()

    def start_qr_login(self) -> Dict[str, Any]:
        try:
            qr_url, qr_key = generate_qr_login()
            pil_img = make_qr_pil_image(qr_url, size=220)
            return {
                "ok": True,
                "qrcode_key": qr_key,
                "qr_data_uri": _pil_to_png_data_uri(pil_img),
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def poll_qr(self, qrcode_key: str) -> Dict[str, Any]:
        try:
            status, msg, cookie_str = poll_qr_login(qrcode_key)
            uname = ""
            if status == "success" and cookie_str:
                self._sessdata = cookie_str
                save_sessdata(CONFIG_PATH, cookie_str)
                ok, u = check_login_status(cookie_str)
                uname = u if ok else "已登录"
            return {"status": status, "message": msg, "uname": uname}
        except Exception as exc:
            return {"status": "error", "message": str(exc), "uname": ""}

    def get_cookie(self) -> str:
        return self._sessdata

    def save_cookie(self, value: str) -> Dict[str, Any]:
        self._sessdata = (value or "").strip()
        save_sessdata(CONFIG_PATH, self._sessdata)
        if self._sessdata:
            self.verify_saved_login()
        return {"ok": True}

    def logout(self) -> Dict[str, Any]:
        self._sessdata = ""
        save_sessdata(CONFIG_PATH, "")
        self._log("已退出 B 站登录并清除本地 Cookie。")
        return {"ok": True}

    # ---------------- B站解析与拉取 ----------------

    def parse_bili(self, url: str) -> Dict[str, Any]:
        def worker() -> None:
            try:
                self._log("-" * 50)
                self._log(f"正在解析 B 站链接：{url}")
                info = fetch_video_info(url, sessdata=self._sessdata)
                self._bili_info = info
                self._log(f"解析成功：{info.title}（{info.bvid}，共 {len(info.pages)} P，年份：{info.pub_year}）")
                self._emit({"type": "bili_parsed", "data": asdict(info)})
            except Exception as exc:
                self._emit({"type": "error", "message": f"解析 B 站视频失败：{exc}"})

        threading.Thread(target=worker, daemon=True).start()
        return {"ok": True}

    def fetch_bili(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        url = str(payload.get("url") or "").strip()
        page_index = int(payload.get("page_index") or 0)
        quality = str(payload.get("quality") or "auto")
        out_dir = Path(str(payload.get("out_dir") or DEFAULT_OUTPUT_DIR))
        output_format = str(payload.get("output_format") or "m4a").lower()
        keep_raw = bool(payload.get("keep_raw", False))
        auto_process = bool(payload.get("auto_process", False))
        include_headers = bool(payload.get("include_lrc_headers", True))
        offset_ms = int(payload.get("lrc_offset_ms") or 0)

        def worker() -> None:
            try:
                self._log("-" * 50)
                info = self._bili_info
                if info is None or (info.bvid not in url):
                    self._log(f"正在解析 B 站链接：{url}")
                    info = fetch_video_info(url, sessdata=self._sessdata)
                    self._bili_info = info
                    self._emit({"type": "bili_parsed_silent", "data": asdict(info)})
                    target_page = info.default_page_index
                else:
                    target_page = page_index

                dl = download_bili_assets(
                    info,
                    page_index=target_page,
                    dest_dir=out_dir,
                    sessdata=self._sessdata,
                    quality_pref=quality,
                    log_cb=self._log,
                )

                audio_summary = "已拉取音频"
                try:
                    ainfo = probe_audio(dl.audio_path)
                    audio_summary = f"{ainfo.codec_name.upper()} · {ainfo.sample_rate // 1000}kHz · {ainfo.duration_sec:.0f}s"
                except Exception:
                    pass

                lrc_text = ""
                if dl.srt_path:
                    try:
                        lrc_text = convert_srt_file_to_lrc(
                            dl.srt_path,
                            title=dl.title,
                            offset_ms=offset_ms,
                            include_headers=include_headers,
                        )
                    except Exception as exc:
                        self._log(f"字幕转换跳过：{exc}")

                ext = "mp3" if output_format == "mp3" else "m4a"
                suggested_out = str(out_dir / f"{sanitize_filename(dl.title)}.{ext}")
                cleanup_paths = (
                    []
                    if keep_raw
                    else [p for p in (dl.audio_path, dl.cover_path, dl.srt_path) if p]
                )

                self._emit(
                    {
                        "type": "bili_fetched",
                        "auto_process": auto_process,
                        "data": {
                            "audio_path": dl.audio_path,
                            "cover_path": dl.cover_path,
                            "cover_data_uri": _file_to_data_uri(dl.cover_path) if dl.cover_path else "",
                            "srt_path": dl.srt_path,
                            "lrc_text": lrc_text,
                            "title": dl.title,
                            "pub_year": dl.pub_year,
                            "subtitle_note": dl.subtitle_note,
                            "audio_summary": audio_summary,
                            "suggested_output": suggested_out,
                            "output_dir": str(out_dir),
                            "cleanup_paths": cleanup_paths,
                        },
                    }
                )
            except Exception as exc:
                self._emit({"type": "error", "message": f"B 站拉取失败：{exc}"})

        threading.Thread(target=worker, daemon=True).start()
        return {"ok": True}

    # ---------------- 原生文件对话框 ----------------

    def pick_output_dir(self, current_dir: str = "") -> str:
        if self._window is None:
            return ""
        init_dir = current_dir if (current_dir and os.path.isdir(current_dir)) else str(DEFAULT_OUTPUT_DIR)
        res = self._window.create_file_dialog(_dialog_type("FOLDER"), directory=init_dir)
        chosen = _first_dialog_path(res)
        if chosen:
            _save_out_dir(chosen)
            self._log(f"保存目录已切换为：{chosen}")
        return chosen

    def pick_audio(self, output_format: str = "m4a") -> Dict[str, Any]:
        if self._window is None:
            return {"ok": False}
        res = self._window.create_file_dialog(
            _dialog_type("OPEN"),
            file_types=("音频文件 (*.m4a;*.mp4;*.mp3;*.flac;*.wav;*.ogg;*.opus;*.aac;*.wma;*.webm;*.mkv)", "所有文件 (*.*)"),
        )
        path = _first_dialog_path(res)
        if not path:
            return {"ok": False}
        p = Path(path)
        ext = "mp3" if (output_format or "").lower() == "mp3" else "m4a"
        suggested_out = str(p.with_name(f"{p.stem}_fixed.{ext}"))

        try:
            info = probe_audio(path)
            summary = f"{info.codec_name.upper()} · {info.sample_rate // 1000}kHz · {info.duration_sec:.0f}s"
            self._log(f"已载入音频：{p.name}（{summary}）")

            auto_srt_path = ""
            auto_srt_name = ""
            auto_lrc_text = ""
            sibling_srt = p.with_suffix(".srt")
            if sibling_srt.is_file():
                auto_srt_path = str(sibling_srt)
                auto_srt_name = sibling_srt.name
                auto_lrc_text = convert_srt_file_to_lrc(sibling_srt, title=info.metadata.title)
                self._log(f"自动匹配同目录同名 SRT：{sibling_srt.name}")

            return {
                "ok": True,
                "path": path,
                "name": p.name,
                "suggested_output": suggested_out,
                "summary": summary,
                "metadata": asdict(info.metadata),
                "auto_srt_path": auto_srt_path,
                "auto_srt_name": auto_srt_name,
                "auto_lrc_text": auto_lrc_text,
            }
        except Exception as exc:
            self._emit({"type": "error", "message": f"读取音频失败：{exc}"})
            return {"ok": False}

    def pick_srt(
        self, title: str = "", artist: str = "", album: str = "", offset_ms: int = 0, include_headers: bool = True
    ) -> Dict[str, Any]:
        if self._window is None:
            return {"ok": False}
        res = self._window.create_file_dialog(
            _dialog_type("OPEN"),
            file_types=("字幕 / 歌词文件 (*.srt;*.lrc)", "所有文件 (*.*)"),
        )
        path = _first_dialog_path(res)
        if not path:
            return {"ok": False}
        conv = self.convert_srt(path, title, artist, album, offset_ms, include_headers)
        if not conv.get("ok"):
            return conv
        conv["path"] = path
        conv["name"] = Path(path).name
        return conv

    def convert_srt(
        self, srt_path: str, title: str = "", artist: str = "", album: str = "", offset_ms: int = 0, include_headers: bool = True
    ) -> Dict[str, Any]:
        try:
            p = Path(srt_path)
            if not p.is_file():
                return {"ok": False, "error": "找不到字幕文件"}
            if p.suffix.lower() == ".lrc":
                lrc = read_text_auto_encoding(p)
            else:
                lrc = convert_srt_file_to_lrc(
                    p,
                    title=title,
                    artist=artist,
                    album=album,
                    offset_ms=int(offset_ms),
                    include_headers=bool(include_headers),
                )
            self._log(f"已加载并转换字幕：{p.name}")
            return {"ok": True, "lrc_text": lrc}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def pick_output_file(self, output_format: str = "m4a", current_path: str = "") -> str:
        if self._window is None:
            return ""
        ext = "mp3" if (output_format or "").lower() == "mp3" else "m4a"
        init_dir = str(Path(current_path).parent) if current_path else str(DEFAULT_OUTPUT_DIR)
        init_name = Path(current_path).name if current_path else f"output.{ext}"
        res = self._window.create_file_dialog(
            _dialog_type("SAVE"),
            directory=init_dir,
            save_filename=init_name,
            file_types=("M4A 音频 (*.m4a)", "MP3 音频 (*.mp3)"),
        )
        chosen = _first_dialog_path(res)
        if chosen:
            _save_out_dir(str(Path(chosen).parent))
        return chosen

    def pick_cover(self) -> Dict[str, Any]:
        if self._window is None:
            return {"ok": False}
        res = self._window.create_file_dialog(
            _dialog_type("OPEN"),
            file_types=("图片文件 (*.jpg;*.jpeg;*.png;*.webp;*.bmp)", "所有文件 (*.*)"),
        )
        path = _first_dialog_path(res)
        if not path:
            return {"ok": False}
        uri = _file_to_data_uri(path)
        if not uri:
            return {"ok": False}
        self._log(f"已选择封面：{Path(path).name}")
        return {"ok": True, "path": path, "data_uri": uri}

    # ---------------- 核心处理与打开目录 ----------------

    def process_audio(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        meta_dict = payload.get("metadata") or {}
        meta = AudioMetadata(
            title=str(meta_dict.get("title") or "").strip(),
            artist=str(meta_dict.get("artist") or "").strip(),
            album=str(meta_dict.get("album") or "").strip(),
            album_artist=str(meta_dict.get("album_artist") or "").strip(),
            date=str(meta_dict.get("date") or "").strip(),
            genre=str(meta_dict.get("genre") or "").strip(),
            track_number=str(meta_dict.get("track_number") or "").strip(),
            track_total=str(meta_dict.get("track_total") or "").strip(),
            comment=str(meta_dict.get("comment") or "").strip(),
            cover_path=str(meta_dict.get("cover_path") or "").strip(),
            lyrics=str(meta_dict.get("lyrics") or "").strip(),
        )

        input_audio = str(payload.get("input_audio") or "").strip()
        output_format = str(payload.get("output_format") or "m4a").lower()
        output_path = str(payload.get("output_path") or "").strip()
        if not output_path and input_audio:
            p = Path(input_audio)
            output_path = str(p.with_name(f"{p.stem}_fixed.{output_format}"))

        options = ProcessOptions(
            input_audio=input_audio,
            output_m4a=output_path,
            output_format=output_format,
            srt_path=str(payload.get("srt_path") or "").strip(),
            lrc_text=str(payload.get("lrc_text") or "").strip(),
            embed_lyrics=bool(payload.get("embed_lyrics", True)),
            export_lrc_file=bool(payload.get("export_lrc_file", True)),
            force_transcode=bool(payload.get("force_transcode", False)),
            aac_bitrate=int(payload.get("aac_bitrate") or 320000),
            lrc_offset_ms=int(payload.get("lrc_offset_ms") or 0),
            include_lrc_headers=bool(payload.get("include_lrc_headers", True)),
            metadata=meta,
        )
        cleanup_paths: List[str] = list(payload.get("cleanup_paths") or [])

        def worker() -> None:
            try:
                if not cleanup_paths:
                    self._log("-" * 50)
                result = process_audio_task(options, log_cb=self._log)
                if cleanup_paths:
                    for cp in cleanup_paths:
                        try:
                            if cp and os.path.isfile(cp) and os.path.abspath(cp) != os.path.abspath(result.output_m4a):
                                os.remove(cp)
                        except OSError:
                            pass
                    self._log("已自动清理下载产生的临时文件。")

                out_p = Path(result.output_m4a)
                self._emit(
                    {
                        "type": "process_done",
                        "data": {
                            "output_path": result.output_m4a,
                            "output_name": out_p.name,
                            "output_dir": str(out_p.parent),
                            "output_lrc": result.output_lrc or "",
                            "mode": result.mode,
                            "duration_sec": result.duration_sec,
                            "lyrics_lines": result.lyrics_lines,
                        },
                    }
                )
            except Exception as exc:
                self._emit({"type": "error", "message": f"处理失败：{exc}"})

        threading.Thread(target=worker, daemon=True).start()
        return {"ok": True}

    def open_folder(self, folder_path: str) -> None:
        if folder_path and os.path.isdir(folder_path):
            if sys.platform == "win32":
                os.startfile(folder_path)
            else:
                subprocess.Popen(["xdg-open", folder_path])


def main() -> None:
    ui_index = RESOURCE_DIR / "ui" / "index.html"
    api = TrackFixApi()
    window = webview.create_window(
        title=APP_NAME,
        url=ui_index.as_uri(),
        js_api=api,
        width=1060,
        height=760,
        min_size=(920, 680),
        background_color="#F5F7FB",
    )
    api.bind_window(window)
    webview.start(debug=False)


if __name__ == "__main__":
    main()
