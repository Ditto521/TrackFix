const state = {
  mode: "bili",
  outputFormat: "m4a",
  biliOutDir: "",
  inputAudio: "",
  inputSrt: "",
  outputPath: "",
  coverPath: "",
  lastOutputDir: "",
  busy: false,
  qrPollTimer: null,
  qrKey: "",
  biliParsedBvid: "",
};

const $ = (id) => document.getElementById(id);

function showToast(msg, type = "info") {
  const box = $("toast-container");
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.textContent = msg;
  box.appendChild(el);
  setTimeout(() => {
    el.style.opacity = "0";
    el.style.transform = "translateY(-6px)";
    setTimeout(() => el.remove(), 200);
  }, 3200);
}

function appendLog(msg) {
  const pre = $("log-content");
  pre.textContent += msg + "\n";
  pre.scrollTop = pre.scrollHeight;
}

function setBusy(busy, text = "正在处理...") {
  state.busy = busy;
  $("busy-text").textContent = text;
  $("busy-status").classList.toggle("hidden", !busy);
  ["btn-run", "btn-bili-parse", "btn-bili-fetch", "btn-bili-oneclick"].forEach((id) => {
    $(id).disabled = busy;
  });
}

function updateLrcCount() {
  const lines = $("lrc-editor").value
    .split(/\r?\n/)
    .filter((ln) => /^\[\d{2,}:\d{2}(?:\.\d{2,3})?\]/.test(ln.trim())).length;
  $("lrc-count").textContent = `${lines} 行`;
}

function setCoverUI(path, dataUri) {
  state.coverPath = path || "";
  if (dataUri) {
    $("cover-img").src = dataUri;
    $("cover-img").classList.remove("hidden");
    $("cover-placeholder").classList.add("hidden");
  } else {
    $("cover-img").src = "";
    $("cover-img").classList.add("hidden");
    $("cover-placeholder").classList.remove("hidden");
  }
}

function setLoginUI(loggedIn, uname, hasCookie) {
  const dot = $("login-dot");
  const lbl = $("login-label");
  if (loggedIn && uname) {
    dot.classList.add("online");
    lbl.textContent = uname;
  } else if (hasCookie) {
    dot.classList.add("online");
    lbl.textContent = "已登录";
  } else {
    dot.classList.remove("online");
    lbl.textContent = "扫码登录";
  }
}

function syncOutputExt() {
  if (!state.outputPath) return;
  const newPath = state.outputPath.replace(/\.(m4a|mp3)$/i, `.${state.outputFormat}`);
  state.outputPath = newPath;
  $("local-out-label").textContent = newPath;
}

function shortDirLabel(p) {
  if (!p) return "output";
  const parts = p.replace(/\\/g, "/").split("/").filter(Boolean);
  return parts.length <= 2 ? p : `.../${parts.slice(-2).join("/")}`;
}

function getFileName(p) {
  if (!p) return "";
  const normalized = p.replace(/\\/g, "/");
  const idx = normalized.lastIndexOf("/");
  return idx >= 0 ? normalized.slice(idx + 1) : normalized;
}

function getParentDir(p) {
  if (!p) return "";
  const sep = p.includes("\\") ? "\\" : "/";
  const idx = Math.max(p.lastIndexOf("\\"), p.lastIndexOf("/"));
  return idx > 0 ? p.slice(0, idx) : "";
}

function joinDirAndFile(dir, fileName) {
  if (!dir) return fileName;
  const cleanDir = dir.replace(/[\\/]+$/, "");
  const sep = cleanDir.includes("\\") ? "\\" : "/";
  return `${cleanDir}${sep}${fileName}`;
}

// Python 后台推送回调
window.__onBackendEvent = function (evt) {
  if (!evt || !evt.type) return;
  if (evt.type === "log") {
    appendLog(evt.message);
    if (state.busy && evt.message) {
      const clean = evt.message.replace(/^\d+\/\d+\s*/, "").trim();
      if (clean && !clean.startsWith("---")) {
        $("busy-text").textContent = clean.slice(0, 36);
      }
    }
  } else if (evt.type === "login_checked") {
    setLoginUI(evt.logged_in, evt.uname, evt.has_cookie);
  } else if (evt.type === "bili_parsed") {
    setBusy(false);
    applyBiliParsed(evt.data);
    showToast(`解析成功：${evt.data.title}`, "success");
  } else if (evt.type === "bili_parsed_silent") {
    applyBiliParsed(evt.data);
  } else if (evt.type === "bili_fetched") {
    applyBiliFetched(evt.data, evt.auto_process);
  } else if (evt.type === "process_done") {
    setBusy(false);
    const r = evt.data;
    state.lastOutputDir = r.output_dir;
    $("btn-open-dir").disabled = false;
    showToast(`完成！已生成 ${r.output_name}（${r.lyrics_lines} 行歌词）`, "success");
  } else if (evt.type === "error") {
    setBusy(false);
    appendLog(`[错误] ${evt.message}`);
    showToast(evt.message, "error");
  }
};

function applyBiliParsed(info) {
  state.biliParsedBvid = info.bvid || "";
  const sel = $("bili-page");
  sel.innerHTML = "";
  info.pages.forEach((p, idx) => {
    const opt = document.createElement("option");
    opt.value = String(idx);
    opt.textContent = `P${p.page}: ${p.part} (${p.duration}s)`;
    sel.appendChild(opt);
  });
  sel.disabled = info.pages.length === 0;
  sel.value = String(info.default_page_index || 0);
}

function applyBiliFetched(data, autoProcess) {
  state.inputAudio = data.audio_path || "";
  state.inputSrt = data.srt_path || "";
  state.outputPath = data.suggested_output || "";
  state.lastOutputDir = data.output_dir || "";
  $("btn-open-dir").disabled = !state.lastOutputDir;

  $("local-audio-label").textContent = state.inputAudio || "未选择";
  $("local-srt-label").textContent = state.inputSrt || "无字幕";
  $("local-out-label").textContent = state.outputPath || "自动生成";
  $("audio-chip").textContent = data.audio_summary || "已加载音频";

  $("meta-title").value = data.title || "";
  if (data.pub_year) $("meta-date").value = data.pub_year;
  setCoverUI(data.cover_path, data.cover_data_uri);

  $("lrc-editor").value = data.lrc_text || "";
  updateLrcCount();

  if (autoProcess) {
    startProcess(data.cleanup_paths || []);
  } else {
    setBusy(false);
    showToast(data.subtitle_note ? `素材已拉取（${data.subtitle_note}）` : "素材已拉取并填入下方", "success");
  }
}

function collectMetadata() {
  return {
    title: $("meta-title").value.trim(),
    artist: $("meta-artist").value.trim(),
    album: $("meta-album").value.trim(),
    album_artist: $("meta-album-artist").value.trim(),
    date: $("meta-date").value.trim(),
    genre: $("meta-genre").value.trim(),
    track_number: $("meta-track-num").value.trim(),
    track_total: $("meta-track-total").value.trim(),
    comment: $("meta-comment").value.trim(),
    cover_path: state.coverPath,
    lyrics: $("lrc-editor").value.trim(),
  };
}

async function startProcess(cleanupPaths = []) {
  if (!state.inputAudio) {
    showToast("请先拉取 B 站视频或选择一个本地音频文件", "error");
    return;
  }
  const offset = parseInt($("lrc-offset").value || "0", 10);
  if (Number.isNaN(offset)) {
    showToast("时间偏移必须是整数（毫秒）", "error");
    return;
  }

  setBusy(true, "正在修复并封装音频...");
  await window.pywebview.api.process_audio({
    input_audio: state.inputAudio,
    output_path: state.outputPath,
    output_format: state.outputFormat,
    srt_path: state.inputSrt,
    lrc_text: $("lrc-editor").value.trim(),
    embed_lyrics: $("chk-embed-lrc").checked,
    export_lrc_file: $("chk-export-lrc").checked,
    include_lrc_headers: $("chk-lrc-headers").checked,
    force_transcode: $("chk-force-transcode").checked,
    aac_bitrate: parseInt($("out-bitrate").value, 10) * 1000,
    lrc_offset_ms: offset,
    metadata: collectMetadata(),
    cleanup_paths: cleanupPaths,
  });
}

// ---------------- 扫码登录 ----------------

function stopQrPolling() {
  if (state.qrPollTimer) {
    clearTimeout(state.qrPollTimer);
    state.qrPollTimer = null;
  }
  state.qrKey = "";
}

async function loadQrCode() {
  stopQrPolling();
  $("qr-img").classList.add("hidden");
  $("qr-loading").classList.remove("hidden");
  $("qr-loading").textContent = "正在生成二维码...";
  $("qr-status").textContent = "正在请求 B 站登录二维码...";

  const res = await window.pywebview.api.start_qr_login();
  if (!res.ok) {
    $("qr-loading").textContent = "生成失败";
    $("qr-status").textContent = res.error || "获取二维码失败";
    return;
  }
  state.qrKey = res.qrcode_key;
  $("qr-img").src = res.qr_data_uri;
  $("qr-img").classList.remove("hidden");
  $("qr-loading").classList.add("hidden");
  $("qr-status").textContent = "请使用哔哩哔哩手机 App 扫描上方二维码...";
  pollQrLoop(res.qrcode_key);
}

async function pollQrLoop(key) {
  if (state.qrKey !== key) return;
  const res = await window.pywebview.api.poll_qr(key);
  if (state.qrKey !== key) return;

  $("qr-status").textContent = res.message || "";
  if (res.status === "success") {
    stopQrPolling();
    setLoginUI(true, res.uname, true);
    $("modal-qr").classList.add("hidden");
    appendLog(`B 站扫码登录成功（账号：${res.uname}）`);
    showToast(`登录成功：${res.uname}`, "success");
    return;
  }
  if (res.status === "expired" || res.status === "error") {
    stopQrPolling();
    return;
  }
  state.qrPollTimer = setTimeout(() => pollQrLoop(key), 1500);
}

// ---------------- 事件绑定 ----------------

function bindEvents() {
  // 模式切换
  $("mode-switch").addEventListener("click", (e) => {
    const btn = e.target.closest(".seg-btn");
    if (!btn) return;
    state.mode = btn.dataset.mode;
    $("mode-switch").querySelectorAll(".seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
    $("panel-bili").classList.toggle("hidden", state.mode !== "bili");
    $("panel-local").classList.toggle("hidden", state.mode !== "local");
  });

  // 输出格式切换
  $("format-switch").addEventListener("click", (e) => {
    const btn = e.target.closest(".seg-btn");
    if (!btn) return;
    state.outputFormat = btn.dataset.fmt;
    $("format-switch").querySelectorAll(".seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
    syncOutputExt();
  });

  // 主题切换
  $("btn-theme").addEventListener("click", () => {
    const html = document.documentElement;
    const isDark = html.dataset.theme === "dark";
    html.dataset.theme = isDark ? "light" : "dark";
    $("ico-theme-moon").classList.toggle("hidden", !isDark);
    $("ico-theme-sun").classList.toggle("hidden", isDark);
  });

  // B站操作
  $("btn-bili-parse").addEventListener("click", async () => {
    const url = $("bili-url").value.trim();
    if (!url) return showToast("请先粘贴 B 站视频链接或 BV 号", "error");
    setBusy(true, "正在解析视频信息...");
    await window.pywebview.api.parse_bili(url);
  });

  const triggerBiliFetch = async (autoProcess) => {
    const url = $("bili-url").value.trim();
    if (!url) return showToast("请先粘贴 B 站视频链接或 BV 号", "error");
    setBusy(true, "正在拉取 B 站音频与素材...");
    await window.pywebview.api.fetch_bili({
      url,
      page_index: parseInt($("bili-page").value || "0", 10),
      quality: $("bili-quality").value,
      out_dir: state.biliOutDir,
      output_format: state.outputFormat,
      keep_raw: $("chk-keep-raw").checked,
      auto_process: autoProcess,
      include_lrc_headers: $("chk-lrc-headers").checked,
      lrc_offset_ms: parseInt($("lrc-offset").value || "0", 10) || 0,
    });
  };

  $("btn-bili-fetch").addEventListener("click", () => triggerBiliFetch(false));
  $("btn-bili-oneclick").addEventListener("click", () => triggerBiliFetch(true));

  $("btn-bili-dir").addEventListener("click", async () => {
    const dir = await window.pywebview.api.pick_output_dir(state.biliOutDir);
    if (dir) {
      state.biliOutDir = dir;
      state.lastOutputDir = dir;
      $("bili-dir-text").textContent = shortDirLabel(dir);
      $("btn-bili-dir").title = dir;
      $("btn-open-dir").disabled = false;

      // 同步更新当前已生成的输出文件路径，避免仍输出到旧目录
      if (state.outputPath) {
        const fname = getFileName(state.outputPath);
        if (fname) {
          state.outputPath = joinDirAndFile(dir, fname);
          $("local-out-label").textContent = state.outputPath;
        }
      }
      showToast(`保存目录已更新为：${shortDirLabel(dir)}`, "success");
    }
  });

  // 本地文件选择
  $("btn-pick-audio").addEventListener("click", async () => {
    const res = await window.pywebview.api.pick_audio(state.outputFormat);
    if (!res || !res.ok) return;
    state.inputAudio = res.path;
    state.outputPath = res.suggested_output;
    $("local-audio-label").textContent = res.name;
    $("local-out-label").textContent = res.suggested_output;
    $("audio-chip").textContent = res.summary;

    const m = res.metadata || {};
    $("meta-title").value = m.title || "";
    if (m.artist) $("meta-artist").value = m.artist;
    if (m.album) $("meta-album").value = m.album;
    if (m.album_artist) $("meta-album-artist").value = m.album_artist;
    if (m.date) $("meta-date").value = m.date;
    if (m.genre) $("meta-genre").value = m.genre;
    if (m.track_number) $("meta-track-num").value = m.track_number;
    if (m.track_total) $("meta-track-total").value = m.track_total;
    if (m.comment) $("meta-comment").value = m.comment;

    if (res.auto_srt_path) {
      state.inputSrt = res.auto_srt_path;
      $("local-srt-label").textContent = res.auto_srt_name;
      $("lrc-editor").value = res.auto_lrc_text || "";
      updateLrcCount();
    }
    showToast(`已载入：${res.name}`, "success");
  });

  $("btn-pick-srt").addEventListener("click", async () => {
    const res = await window.pywebview.api.pick_srt(
      $("meta-title").value,
      $("meta-artist").value,
      $("meta-album").value,
      parseInt($("lrc-offset").value || "0", 10) || 0,
      $("chk-lrc-headers").checked
    );
    if (!res || !res.ok) return;
    state.inputSrt = res.path;
    $("local-srt-label").textContent = res.name;
    $("lrc-editor").value = res.lrc_text || "";
    updateLrcCount();
    showToast(`已转换字幕：${res.name}`, "success");
  });

  $("btn-clear-srt").addEventListener("click", () => {
    state.inputSrt = "";
    $("local-srt-label").textContent = "未选择字幕文件";
    $("lrc-editor").value = "";
    updateLrcCount();
  });

  $("btn-pick-out").addEventListener("click", async () => {
    const p = await window.pywebview.api.pick_output_file(state.outputFormat, state.outputPath);
    if (p) {
      state.outputPath = p;
      $("local-out-label").textContent = p;
      const parent = getParentDir(p);
      if (parent) {
        state.biliOutDir = parent;
        state.lastOutputDir = parent;
        $("bili-dir-text").textContent = shortDirLabel(parent);
        $("btn-bili-dir").title = parent;
      }
      showToast(`输出路径已更新`, "success");
    }
  });

  // 封面选择
  const pickCover = async () => {
    const res = await window.pywebview.api.pick_cover();
    if (res && res.ok) {
      setCoverUI(res.path, res.data_uri);
      showToast("已更新专辑封面", "success");
    }
  };
  $("btn-pick-cover").addEventListener("click", (e) => {
    e.stopPropagation();
    pickCover();
  });
  $("cover-box").addEventListener("click", pickCover);
  $("btn-clear-cover").addEventListener("click", (e) => {
    e.stopPropagation();
    setCoverUI("", "");
  });

  // 歌词重转与计数
  $("lrc-editor").addEventListener("input", updateLrcCount);
  $("btn-reload-srt").addEventListener("click", async () => {
    if (!state.inputSrt) return showToast("当前未关联 SRT 字幕文件", "info");
    const res = await window.pywebview.api.convert_srt(
      state.inputSrt,
      $("meta-title").value,
      $("meta-artist").value,
      $("meta-album").value,
      parseInt($("lrc-offset").value || "0", 10) || 0,
      $("chk-lrc-headers").checked
    );
    if (res && res.ok) {
      $("lrc-editor").value = res.lrc_text;
      updateLrcCount();
      showToast("已重新转换 SRT 歌词", "success");
    } else if (res && res.error) {
      showToast(res.error, "error");
    }
  });

  // 底部执行与打开目录
  $("btn-run").addEventListener("click", () => startProcess([]));
  $("btn-open-dir").addEventListener("click", () => {
    if (state.lastOutputDir) window.pywebview.api.open_folder(state.lastOutputDir);
  });

  // 日志抽屉
  $("btn-toggle-log").addEventListener("click", () => $("log-drawer").classList.toggle("hidden"));
  $("btn-close-log").addEventListener("click", () => $("log-drawer").classList.add("hidden"));
  $("btn-clear-log").addEventListener("click", () => { $("log-content").textContent = ""; });

  // 扫码登录弹窗
  $("btn-qr-login").addEventListener("click", () => {
    $("modal-qr").classList.remove("hidden");
    loadQrCode();
  });
  $("btn-qr-close").addEventListener("click", () => {
    stopQrPolling();
    $("modal-qr").classList.add("hidden");
  });
  $("btn-qr-refresh").addEventListener("click", loadQrCode);
  $("btn-qr-logout").addEventListener("click", async () => {
    await window.pywebview.api.logout();
    setLoginUI(false, "", false);
    showToast("已退出 B 站登录", "info");
  });

  // Cookie 弹窗
  $("btn-cookie").addEventListener("click", async () => {
    const cur = await window.pywebview.api.get_cookie();
    $("cookie-input").value = cur || "";
    $("modal-cookie").classList.remove("hidden");
  });
  const closeCookie = () => $("modal-cookie").classList.add("hidden");
  $("btn-cookie-close").addEventListener("click", closeCookie);
  $("btn-cookie-cancel").addEventListener("click", closeCookie);
  $("btn-cookie-clear").addEventListener("click", () => { $("cookie-input").value = ""; });
  $("btn-cookie-save").addEventListener("click", async () => {
    const val = $("cookie-input").value.trim();
    await window.pywebview.api.save_cookie(val);
    setLoginUI(false, "", Boolean(val));
    closeCookie();
    showToast(val ? "Cookie 已保存" : "已清除 Cookie", "success");
  });
}

async function initApp() {
  bindEvents();
  const init = await window.pywebview.api.get_initial_state();
  if (init.logo_data_uri) {
    $("app-logo").src = init.logo_data_uri;
  }
  state.biliOutDir = init.default_out_dir || "";
  $("bili-dir-text").textContent = shortDirLabel(state.biliOutDir);
  $("btn-bili-dir").title = state.biliOutDir;
  setLoginUI(false, "", init.has_cookie);
  if (init.has_cookie) {
    window.pywebview.api.verify_saved_login();
  }
}

window.addEventListener("pywebviewready", initApp);
