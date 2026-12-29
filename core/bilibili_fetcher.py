from __future__ import annotations

import datetime
import hashlib
import json
import re
import time
import urllib.parse
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import requests
import qrcode
from PIL import Image

from .models import BiliDownloadResult, BiliPageInfo, BiliSubtitleInfo, BiliVideoInfo

LogCallback = Optional[Callable[[str], None]]

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Referer": "https://www.bilibili.com/",
    "Origin": "https://www.bilibili.com",
}

_MIXIN_KEY_ENC_TAB = [
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35,
    27, 43, 5, 49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13,
    37, 48, 7, 16, 24, 55, 40, 61, 26, 17, 0, 1, 60, 51, 30, 4,
    22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11, 36, 20, 34, 44, 52,
]

_BV_RE = re.compile(r"(BV[0-9A-Za-z]{10})")
_AV_RE = re.compile(r"(?:^|/|av)(\d+)", re.IGNORECASE)
_PAGE_RE = re.compile(r"[?&]p=(\d+)")
_INVALID_FILENAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


def sanitize_filename(name: str, fallback: str = "bilibili_audio") -> str:
    cleaned = _INVALID_FILENAME_RE.sub("_", name).strip(" .")
    return cleaned[:120] if cleaned else fallback


def _build_session(sessdata: str = "") -> requests.Session:
    session = requests.Session()
    session.headers.update(DEFAULT_HEADERS)
    token = sessdata.strip()
    if token:
        # 允许用户直接粘贴整段 Cookie 或仅粘贴 SESSDATA 值
        if "SESSDATA=" in token:
            session.headers["Cookie"] = token
        else:
            session.cookies.set("SESSDATA", token, domain=".bilibili.com")
    return session


def load_saved_sessdata(config_path: str | Path) -> str:
    path = Path(config_path)
    if not path.is_file():
        return ""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return str(data.get("sessdata", "")).strip()
    except Exception:
        return ""


def save_sessdata(config_path: str | Path, sessdata: str) -> None:
    path = Path(config_path)
    data = {}
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    data["sessdata"] = sessdata.strip()
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def parse_bili_identifier(text: str, session: Optional[requests.Session] = None) -> Tuple[Optional[str], Optional[int], int]:
    """
    解析 B 站链接、b23.tv 短链或 BV/AV 号。
    返回 (bvid, aid, page_num_1based)。
    """
    raw = text.strip()
    if not raw:
        raise ValueError("请输入 B 站视频链接或 BV 号。")

    # 若包含 b23.tv 短链，先跟随重定向获取真实 URL
    if "b23.tv" in raw or "bili2233.cn" in raw:
        url_match = re.search(r"https?://\S+", raw)
        short_url = url_match.group(0) if url_match else raw
        sess = session or _build_session()
        resp = sess.get(short_url, allow_redirects=True, timeout=15)
        raw = resp.url

    page_match = _PAGE_RE.search(raw)
    page_num = int(page_match.group(1)) if page_match else 1

    bv_match = _BV_RE.search(raw)
    if bv_match:
        return bv_match.group(1), None, page_num

    # 匹配 av 号（例如 av170001 或 bilibili.com/video/av170001）
    av_match = re.search(r"(?:/video/|^)av(\d+)", raw, re.IGNORECASE)
    if av_match:
        return None, int(av_match.group(1)), page_num

    raise ValueError("未能从输入中识别出有效的 B 站 BV 号或视频链接。")


def _get_mixin_key(orig: str) -> str:
    return "".join(orig[i] for i in _MIXIN_KEY_ENC_TAB if i < len(orig))[:32]


def _get_wbi_keys(session: requests.Session) -> Tuple[str, str]:
    resp = session.get("https://api.bilibili.com/x/web-interface/nav", timeout=15)
    resp.raise_for_status()
    payload = resp.json()
    wbi_img = payload.get("data", {}).get("wbi_img", {})
    img_url = wbi_img.get("img_url", "")
    sub_url = wbi_img.get("sub_url", "")
    img_key = img_url.rsplit("/", 1)[-1].split(".")[0]
    sub_key = sub_url.rsplit("/", 1)[-1].split(".")[0]
    if not img_key or not sub_key:
        raise RuntimeError("获取 B 站 WBI 签名密钥失败。")
    return img_key, sub_key


def sign_wbi_params(params: Dict[str, object], img_key: str, sub_key: str) -> Dict[str, str]:
    """为 B 站 WBI 接口参数生成 wts 与 w_rid 签名。"""
    mixin_key = _get_mixin_key(img_key + sub_key)
    signed: Dict[str, str] = {}
    for k, v in params.items():
        # 过滤掉 !'()* 字符
        cleaned_v = "".join(ch for ch in str(v) if ch not in "!'()*")
        signed[str(k)] = cleaned_v
    signed["wts"] = str(int(time.time()))
    sorted_items = sorted(signed.items())
    query = urllib.parse.urlencode(sorted_items)
    w_rid = hashlib.md5((query + mixin_key).encode("utf-8")).hexdigest()
    signed["w_rid"] = w_rid
    return signed


def fetch_video_info(url_or_bvid: str, sessdata: str = "") -> BiliVideoInfo:
    """获取 B 站视频基础信息（仅提取标题、发布年份、封面与分P，不使用 UP 主名称）。"""
    session = _build_session(sessdata)
    bvid, aid, page_num = parse_bili_identifier(url_or_bvid, session=session)

    params = {"bvid": bvid} if bvid else {"aid": aid}
    resp = session.get("https://api.bilibili.com/x/web-interface/view", params=params, timeout=15)
    resp.raise_for_status()
    payload = resp.json()
    if payload.get("code") != 0:
        raise RuntimeError(f"解析视频失败：{payload.get('message', '未知错误')} (code={payload.get('code')})")

    data = payload["data"]
    pub_ts = int(data.get("pubdate") or 0)
    pub_year = str(datetime.datetime.fromtimestamp(pub_ts).year) if pub_ts > 0 else ""

    cover_url = str(data.get("pic") or "").strip()
    if cover_url.startswith("//"):
        cover_url = "https:" + cover_url
    elif cover_url.startswith("http://"):
        cover_url = "https://" + cover_url[len("http://") :]

    pages: List[BiliPageInfo] = []
    for p in data.get("pages") or []:
        pages.append(
            BiliPageInfo(
                page=int(p.get("page", len(pages) + 1)),
                cid=int(p["cid"]),
                part=str(p.get("part") or data.get("title") or ""),
                duration=int(p.get("duration") or 0),
            )
        )

    default_idx = max(0, min(page_num - 1, len(pages) - 1)) if pages else 0

    return BiliVideoInfo(
        bvid=str(data["bvid"]),
        aid=int(data["aid"]),
        title=str(data.get("title") or "").strip(),
        cover_url=cover_url,
        pub_year=pub_year,
        pages=pages,
        default_page_index=default_idx,
    )


def _format_srt_time(seconds: float) -> str:
    ms_total = max(0, int(round(seconds * 1000)))
    ms = ms_total % 1000
    sec_total = ms_total // 1000
    sec = sec_total % 60
    min_total = sec_total // 60
    minute = min_total % 60
    hour = min_total // 60
    return f"{hour:02d}:{minute:02d}:{sec:02d},{ms:03d}"


def bili_json_to_srt(subtitle_json: dict) -> str:
    """将 B 站字幕 JSON（body 列表）转换为标准 SRT 文本。"""
    body = subtitle_json.get("body") or []
    blocks: List[str] = []
    idx = 1
    for item in body:
        content = str(item.get("content") or "").strip()
        if not content:
            continue
        start_s = float(item.get("from", 0.0))
        end_s = float(item.get("to", start_s + 1.0))
        if end_s < start_s:
            end_s = start_s + 0.5
        blocks.append(f"{idx}\n{_format_srt_time(start_s)} --> {_format_srt_time(end_s)}\n{content}")
        idx += 1
    return "\n\n".join(blocks) + ("\n" if blocks else "")


def fetch_subtitles_list(
    bvid: str, cid: int, session: requests.Session, img_key: str, sub_key: str
) -> List[BiliSubtitleInfo]:
    params = sign_wbi_params({"bvid": bvid, "cid": cid}, img_key, sub_key)
    resp = session.get("https://api.bilibili.com/x/player/wbi/v2", params=params, timeout=15)
    resp.raise_for_status()
    payload = resp.json()
    if payload.get("code") != 0:
        return []

    sub_list = payload.get("data", {}).get("subtitle", {}).get("subtitles") or []
    results: List[BiliSubtitleInfo] = []
    for s in sub_list:
        url = str(s.get("subtitle_url") or "").strip()
        if not url:
            continue
        if url.startswith("//"):
            url = "https:" + url
        elif url.startswith("http://"):
            url = "https://" + url[len("http://") :]
        results.append(
            BiliSubtitleInfo(
                lan=str(s.get("lan") or ""),
                lan_doc=str(s.get("lan_doc") or s.get("lan") or "字幕"),
                subtitle_url=url,
            )
        )
    return results


def _choose_best_subtitle(subtitles: List[BiliSubtitleInfo]) -> Optional[BiliSubtitleInfo]:
    if not subtitles:
        return None
    # 优先人工中文字幕，其次 AI 中文字幕，最后任意可用字幕
    priority = ("zh-CN", "zh-Hans", "zh-Hant", "zh-HK", "zh-TW", "ai-zh")
    for pref in priority:
        for s in subtitles:
            if s.lan.lower() == pref.lower():
                return s
    return subtitles[0]


def _download_with_fallback(session: requests.Session, urls: List[str], dest: Path) -> None:
    last_err: Optional[Exception] = None
    for url in urls:
        if not url:
            continue
        try:
            with session.get(url, stream=True, timeout=30) as resp:
                resp.raise_for_status()
                with dest.open("wb") as f:
                    for chunk in resp.iter_content(chunk_size=64 * 1024):
                        if chunk:
                            f.write(chunk)
            if dest.stat().st_size > 0:
                return
        except Exception as exc:
            last_err = exc
            continue
    raise RuntimeError(f"文件下载失败：{last_err}")


AUDIO_QUALITY_LABELS = {
    30251: "Hi-Res 无损 (FLAC)",
    30250: "杜比全景声",
    30280: "192K 高品质",
    30232: "132K 标准",
    30216: "64K 流畅",
}


def _collect_audio_candidates(dash: dict) -> List[dict]:
    """收集 DASH 中的所有可用音频轨道（含 Hi-Res FLAC、杜比与标准 AAC 档位）。"""
    candidates: List[dict] = []

    flac_info = dash.get("flac")
    if isinstance(flac_info, dict) and isinstance(flac_info.get("audio"), dict):
        item = dict(flac_info["audio"])
        item["_id"] = int(item.get("id") or 30251)
        item["_ext"] = ".flac"
        item["_rank"] = 500
        item["_label"] = AUDIO_QUALITY_LABELS.get(item["_id"], "Hi-Res 无损")
        candidates.append(item)

    dolby_info = dash.get("dolby")
    if isinstance(dolby_info, dict) and isinstance(dolby_info.get("audio"), list):
        for d in dolby_info["audio"]:
            if isinstance(d, dict):
                item = dict(d)
                item["_id"] = int(item.get("id") or 30250)
                item["_ext"] = ".m4a"
                item["_rank"] = 400
                item["_label"] = AUDIO_QUALITY_LABELS.get(item["_id"], "杜比全景声")
                candidates.append(item)

    for a in dash.get("audio") or []:
        if not isinstance(a, dict):
            continue
        item = dict(a)
        aid = int(item.get("id") or 0)
        bw = int(item.get("bandwidth") or 0)
        item["_id"] = aid
        item["_ext"] = ".m4a"
        rank_map = {30280: 300, 30232: 200, 30216: 100}
        item["_rank"] = rank_map.get(aid, 50) + (bw / 1_000_000_000)
        item["_label"] = AUDIO_QUALITY_LABELS.get(aid, f"{bw // 1000}K AAC")
        candidates.append(item)

    candidates.sort(key=lambda x: x["_rank"], reverse=True)
    return candidates


def _select_audio_stream(candidates: List[dict], quality_pref: str) -> dict:
    """根据用户选择的音质档位挑选最匹配的音频流。"""
    pref = (quality_pref or "auto").lower()
    if pref == "auto":
        return candidates[0]

    target_id_map = {
        "hires": 30251,
        "192k": 30280,
        "132k": 30232,
        "64k": 30216,
    }
    target_id = target_id_map.get(pref)
    if target_id is not None:
        for c in candidates:
            if c["_id"] == target_id:
                return c

    # 若指定档位不可用（如视频无 Hi-Res 或无大会员），回退到最接近的最高档位
    if pref == "64k":
        return candidates[-1]
    return candidates[0]


def download_bili_assets(
    video_info: BiliVideoInfo,
    *,
    page_index: int = 0,
    dest_dir: str | Path,
    sessdata: str = "",
    quality_pref: str = "auto",
    log_cb: LogCallback = None,
) -> BiliDownloadResult:
    """下载指定分P的音频流（支持音质选择）、高清封面与 SRT 字幕。"""
    def log(msg: str) -> None:
        if log_cb:
            log_cb(msg)

    if not video_info.pages:
        raise RuntimeError("该视频未包含可下载的分P信息。")

    idx = max(0, min(page_index, len(video_info.pages) - 1))
    page = video_info.pages[idx]
    effective_title = page.part.strip() if (len(video_info.pages) > 1 and page.part.strip()) else video_info.title
    safe_stem = sanitize_filename(effective_title or video_info.bvid)

    out_dir = Path(dest_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    session = _build_session(sessdata)
    img_key, sub_key = _get_wbi_keys(session)

    # 1. 请求播放流（fnval=4048 开启 DASH + Hi-Res 无损 + 杜比音频）
    log(f"正在获取 B 站音频流：{effective_title} (P{page.page})")
    play_params = sign_wbi_params(
        {
            "bvid": video_info.bvid,
            "cid": page.cid,
            "fnval": 4048,
            "fnver": 0,
            "fourk": 1,
        },
        img_key,
        sub_key,
    )
    play_resp = session.get("https://api.bilibili.com/x/player/wbi/playurl", params=play_params, timeout=15)
    play_resp.raise_for_status()
    play_payload = play_resp.json()
    if play_payload.get("code") != 0:
        raise RuntimeError(f"获取音频流失败：{play_payload.get('message', '未知错误')}")

    dash = play_payload.get("data", {}).get("dash") or {}
    candidates = _collect_audio_candidates(dash)
    if not candidates:
        raise RuntimeError("未找到可用的 DASH 音频流（可能需要登录态或视频受限）。")

    avail_desc = " / ".join(c["_label"] for c in candidates)
    log(f"检测到可用音质：{avail_desc}")

    best_audio = _select_audio_stream(candidates, quality_pref)
    chosen_label = best_audio["_label"]
    audio_urls = [best_audio.get("baseUrl") or best_audio.get("base_url") or ""]
    audio_urls.extend(best_audio.get("backupUrl") or best_audio.get("backup_url") or [])

    audio_ext = best_audio.get("_ext", ".m4a")
    audio_path = out_dir / f"{safe_stem}_raw{audio_ext}"
    bw_kbps = int(best_audio.get("bandwidth") or 0) // 1000
    log(f"已选音质：{chosen_label}（约 {bw_kbps} kbps），正在下载...")
    _download_with_fallback(session, audio_urls, audio_path)
    log(f"音频已下载：{audio_path.name}")

    # 2. 下载封面图
    cover_path_str = ""
    if video_info.cover_url:
        ext = Path(urllib.parse.urlparse(video_info.cover_url).path).suffix.lower()
        if ext not in (".jpg", ".jpeg", ".png", ".webp"):
            ext = ".jpg"
        cover_path = out_dir / f"{safe_stem}_cover{ext}"
        try:
            log("正在提取视频封面...")
            _download_with_fallback(session, [video_info.cover_url], cover_path)
            cover_path_str = str(cover_path)
            log(f"封面已保存：{cover_path.name}")
        except Exception as exc:
            log(f"封面下载跳过（{exc}）")

    # 3. 提取字幕并转换为 SRT
    srt_path_str = ""
    subtitle_note = ""
    try:
        subtitles = fetch_subtitles_list(video_info.bvid, page.cid, session, img_key, sub_key)
        chosen = _choose_best_subtitle(subtitles)
        if chosen is not None:
            log(f"发现字幕：{chosen.lan_doc} ({chosen.lan})，正在下载并转为 SRT...")
            sub_resp = session.get(chosen.subtitle_url, timeout=15)
            sub_resp.raise_for_status()
            srt_content = bili_json_to_srt(sub_resp.json())
            if srt_content.strip():
                srt_path = out_dir / f"{safe_stem}.srt"
                srt_path.write_text(srt_content, encoding="utf-8")
                srt_path_str = str(srt_path)
                subtitle_note = f"已提取字幕：{chosen.lan_doc}"
                log(f"SRT 字幕已生成：{srt_path.name}")
            else:
                subtitle_note = "字幕内容为空"
        else:
            if not sessdata.strip():
                subtitle_note = "未提取到字幕（B站拉取 CC/AI 字幕请先点击右上角「扫码登录 B站」）"
            else:
                subtitle_note = "该视频无可用的 CC / AI 字幕"
            log(subtitle_note)
    except Exception as exc:
        subtitle_note = f"字幕提取跳过：{exc}"
        log(subtitle_note)

    return BiliDownloadResult(
        audio_path=str(audio_path),
        cover_path=cover_path_str,
        srt_path=srt_path_str,
        title=effective_title,
        pub_year=video_info.pub_year,
        subtitle_note=subtitle_note,
        audio_quality_label=chosen_label,
    )


# ---------------- B站网页端扫码登录 ----------------


def generate_qr_login() -> Tuple[str, str]:
    """向 B 站申请扫码登录二维码，返回 (qrcode_url, qrcode_key)。"""
    session = _build_session()
    resp = session.get(
        "https://passport.bilibili.com/x/passport-login/web/qrcode/generate",
        timeout=15,
    )
    resp.raise_for_status()
    payload = resp.json()
    if payload.get("code") != 0:
        raise RuntimeError(f"获取登录二维码失败：{payload.get('message', '未知错误')}")
    data = payload["data"]
    return str(data["url"]), str(data["qrcode_key"])


def make_qr_pil_image(qr_url: str, size: int = 220) -> Image.Image:
    """将登录链接渲染为 PIL 二维码图片。"""
    qr = qrcode.QRCode(
        version=1,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=8,
        border=2,
    )
    qr.add_data(qr_url)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white").convert("RGB")
    return img.resize((size, size), Image.Resampling.NEAREST)


def poll_qr_login(qrcode_key: str) -> Tuple[str, str, str]:
    """
    轮询二维码扫码状态。
    返回 (status, message, cookie_str):
      status in {"waiting", "scanned", "expired", "success", "error"}
    """
    session = _build_session()
    resp = session.get(
        "https://passport.bilibili.com/x/passport-login/web/qrcode/poll",
        params={"qrcode_key": qrcode_key},
        timeout=15,
    )
    resp.raise_for_status()
    payload = resp.json()
    if payload.get("code") != 0:
        return "error", f"轮询失败：{payload.get('message', '未知错误')}", ""

    data = payload.get("data") or {}
    code = int(data.get("code", -1))
    if code == 86101:
        return "waiting", "请使用哔哩哔哩手机 App 扫描上方二维码...", ""
    if code == 86090:
        return "scanned", "已扫码，请在手机端点击「确认登录」...", ""
    if code == 86038:
        return "expired", "二维码已失效，请点击「刷新二维码」重试。", ""
    if code == 0:
        # 优先从响应 Set-Cookie 中提取完整登录 Cookie
        cookie_pairs = [f"{c.name}={c.value}" for c in session.cookies if c.name and c.value]
        if not any(p.startswith("SESSDATA=") for p in cookie_pairs):
            # 兜底从 data.url 查询参数提取
            login_url = str(data.get("url") or "")
            parsed = urllib.parse.parse_qs(urllib.parse.urlparse(login_url).query)
            for key in ("SESSDATA", "bili_jct", "DedeUserID", "DedeUserID__ckMd5"):
                if key in parsed and parsed[key]:
                    cookie_pairs.append(f"{key}={parsed[key][0]}")
        cookie_str = "; ".join(cookie_pairs)
        if not cookie_str:
            return "error", "登录成功但未能提取到 Cookie，请重试。", ""
        return "success", "登录成功！", cookie_str

    return "error", str(data.get("message") or f"未知状态码: {code}"), ""


def check_login_status(sessdata: str) -> Tuple[bool, str]:
    """检查当前保存的 Cookie 是否处于有效登录态，返回 (is_logged_in, uname)。"""
    if not sessdata.strip():
        return False, ""
    try:
        session = _build_session(sessdata)
        resp = session.get("https://api.bilibili.com/x/web-interface/nav", timeout=10)
        resp.raise_for_status()
        data = resp.json().get("data") or {}
        if data.get("isLogin"):
            return True, str(data.get("uname") or "已登录")
    except Exception:
        pass
    return False, ""
