import {
  REF_EDIT_MAX_SECONDS,
  REF_MIN_SECONDS,
  ReferenceTooLongError,
  decodeReferenceAudio,
  defaultSelection,
  encodeWav,
} from "./ref-audio.js";
import { createTrimmer } from "./trimmer.js";

const STABLE_SEED = 20251021;

const state = {
  voices: [],
  selectedVoiceId: "",
  activeTab: "tts",
  inputSource: "mic",
  reference: null,
  selection: null,
  trimmedBlob: null,
  previewUrl: null,
  trimmerCtrl: null,
  lastClonedVoice: null,
  mediaRecorder: null,
  recChunks: [],
  recSeconds: 0,
  recTimer: null,
  voicePreviewAudio: null,
  voicePreviewId: null,
  ttsAbort: null,
  ttsTimer: null,
  currentHistoryEntry: null,
};

const $ = (id) => document.getElementById(id);

function showError(el, msg) {
  el.textContent = msg;
  el.classList.remove("hidden");
}

function hideEl(el) {
  el.classList.add("hidden");
}

function formatDuration(sec) {
  const s = Math.max(0, Math.round(Number(sec) || 0));
  const m = Math.floor(s / 60);
  const r = s % 60;
  return m > 0 ? `${m}p ${String(r).padStart(2, "0")}s` : `${r}s`;
}

function formatBytes(bytes) {
  const b = Number(bytes) || 0;
  if (b < 1024) return `${b} B`;
  if (b < 1024 * 1024) return `${(b / 1024).toFixed(1)} KB`;
  if (b < 1024 * 1024 * 1024) return `${(b / (1024 * 1024)).toFixed(1)} MB`;
  return `${(b / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

async function apiJson(url, options = {}) {
  const res = await fetch(url, options);
  let data = null;
  try {
    data = await res.json();
  } catch {
    data = null;
  }
  if (!res.ok) {
    throw new Error(data?.detail || `Lỗi máy chủ (HTTP ${res.status})`);
  }
  return data;
}

// Theme
function initTheme() {
  const saved = localStorage.getItem("cit_clone_theme");
  const isDark = saved === "dark" || (!saved && window.matchMedia("(prefers-color-scheme: dark)").matches);
  document.documentElement.classList.toggle("dark", isDark);
  $("theme-toggle").textContent = isDark ? "Giao diện sáng" : "Giao diện tối";

  $("theme-toggle").addEventListener("click", () => {
    const next = !document.documentElement.classList.contains("dark");
    document.documentElement.classList.toggle("dark", next);
    localStorage.setItem("cit_clone_theme", next ? "dark" : "light");
    $("theme-toggle").textContent = next ? "Giao diện sáng" : "Giao diện tối";
  });
}

// Tabs
function switchTab(tab) {
  state.activeTab = tab;
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.classList.toggle("is-active", btn.dataset.tab === tab);
  });
  ["clone", "tts", "history"].forEach((t) => {
    $(`tab-${t}`).classList.toggle("hidden", t !== tab);
  });
  if (tab === "history") {
    loadHistory();
  }
}

// Health polling on startup
async function pollHealth() {
  const overlay = $("loading-overlay");
  const msg = $("loading-message");
  const spinner = $("loading-spinner");
  const retry = $("loading-retry");

  hideEl(retry);
  spinner.classList.remove("hidden");

  const tick = async () => {
    try {
      const h = await apiJson("/health");
      if (h.status === "ok") {
        $("engine-label").textContent = h.engine || "VieNeu-TTS v3 Turbo";
        overlay.classList.add("hidden");
        await Promise.all([loadVoices(), loadHistory()]);
        if (state.voices.length > 0 && state.activeTab === "clone" && !state.reference) {
          // Keep user on clone tab or let them navigate freely
        }
        return;
      }
      if (h.status === "error") {
        spinner.classList.add("hidden");
        msg.textContent = h.message || "Không nạp được mô hình.";
        retry.classList.remove("hidden");
        return;
      }
      msg.textContent = h.message || "Đang nạp mô hình VieNeu-TTS v3 Turbo...";
    } catch {
      msg.textContent = "Đang chờ máy chủ khởi động...";
    }
    setTimeout(tick, 1000);
  };

  tick();
}

// Voices management
async function loadVoices() {
  const data = await apiJson("/api/voices");
  state.voices = data.voices || [];
  $("voice-count-pill").textContent = `${state.voices.length} giọng sẵn sàng`;

  if (!state.voices.some((v) => v.id === state.selectedVoiceId)) {
    state.selectedVoiceId = state.voices[0]?.id || "";
  }
  renderVoiceList();
}

function stopVoicePreview() {
  if (state.voicePreviewAudio) {
    state.voicePreviewAudio.pause();
    state.voicePreviewAudio = null;
  }
  state.voicePreviewId = null;
  renderVoiceList();
}

function toggleVoicePreview(voiceId) {
  if (state.voicePreviewId === voiceId) {
    stopVoicePreview();
    return;
  }
  stopVoicePreview();
  const audio = new Audio(`/api/voices/${encodeURIComponent(voiceId)}/preview`);
  state.voicePreviewAudio = audio;
  state.voicePreviewId = voiceId;
  renderVoiceList();
  audio.onended = () => stopVoicePreview();
  audio.onerror = () => stopVoicePreview();
  audio.play().catch(() => stopVoicePreview());
}

async function deleteVoice(voiceId) {
  if (!confirm(`Xoá giọng nhân bản "${voiceId}"?`)) return;
  if (state.voicePreviewId === voiceId) stopVoicePreview();
  await apiJson(`/api/voices/${encodeURIComponent(voiceId)}`, { method: "DELETE" });
  if (state.lastClonedVoice === voiceId) {
    state.lastClonedVoice = null;
    hideEl($("clone-success-box"));
  }
  await loadVoices();
}

function renderVoiceList() {
  const list = $("voice-list");
  const empty = $("voice-empty");
  list.innerHTML = "";

  if (state.voices.length === 0) {
    empty.classList.remove("hidden");
    return;
  }
  empty.classList.add("hidden");

  for (const v of state.voices) {
    const card = document.createElement("div");
    card.className = `voice-card ${v.id === state.selectedVoiceId ? "is-selected" : ""}`;
    card.addEventListener("click", () => {
      state.selectedVoiceId = v.id;
      renderVoiceList();
    });

    const info = document.createElement("div");
    info.className = "voice-info";

    const avatar = document.createElement("div");
    avatar.className = "voice-avatar";
    avatar.textContent = (v.name || "V").trim().charAt(0).toUpperCase();

    const meta = document.createElement("div");
    meta.style.minWidth = "0";
    const nameEl = document.createElement("div");
    nameEl.className = "voice-name";
    nameEl.textContent = v.name;
    const subEl = document.createElement("div");
    subEl.className = "voice-sub";
    subEl.textContent = v.locked ? "Cố định vĩnh viễn · 48 kHz" : "Giọng nhân bản · 48 kHz";
    meta.append(nameEl, subEl);
    info.append(avatar, meta);

    const actions = document.createElement("div");
    actions.className = "voice-actions";

    const playBtn = document.createElement("button");
    playBtn.type = "button";
    playBtn.className = "btn btn-sm btn-icon";
    playBtn.textContent = state.voicePreviewId === v.id ? "Dừng" : "Nghe";
    playBtn.title = "Nghe thử giọng này";
    playBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      toggleVoicePreview(v.id);
    });

    const exportBtn = document.createElement("a");
    exportBtn.className = "btn btn-sm btn-icon";
    exportBtn.href = `/api/voices/${encodeURIComponent(v.id)}/export`;
    exportBtn.download = `${v.name}.json`;
    exportBtn.textContent = "Lưu .json";
    exportBtn.title = "Tải file sao lưu đặc trưng giọng (.json)";
    exportBtn.addEventListener("click", (e) => e.stopPropagation());

    actions.append(playBtn, exportBtn);

    if (!v.locked) {
      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "btn btn-danger btn-sm btn-icon";
      delBtn.textContent = "Xoá";
      delBtn.title = "Xoá giọng nhân bản";
      delBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        deleteVoice(v.id);
      });
      actions.append(delBtn);
    }
    card.append(info, actions);
    list.appendChild(card);
  }
}

// Voice Cloning workflow
function clearReference() {
  if (state.trimmerCtrl) {
    state.trimmerCtrl.destroy();
    state.trimmerCtrl = null;
  }
  if (state.previewUrl) {
    URL.revokeObjectURL(state.previewUrl);
    state.previewUrl = null;
  }
  state.reference = null;
  state.selection = null;
  state.trimmedBlob = null;
  $("ref-preview-audio").removeAttribute("src");
  hideEl($("ref-editor"));
}

function rebuildTrimmedPreview() {
  if (!state.reference || !state.selection) return;
  const sr = state.reference.sampleRate;
  const startIdx = Math.round(state.selection.start * sr);
  const endIdx = Math.round((state.selection.start + state.selection.length) * sr);
  const wavBlob = encodeWav(state.reference.samples, sr, startIdx, endIdx);

  if (state.previewUrl) URL.revokeObjectURL(state.previewUrl);
  state.trimmedBlob = wavBlob;
  state.previewUrl = URL.createObjectURL(wavBlob);
  $("ref-preview-audio").src = state.previewUrl;
  $("ref-dur-label").textContent = `${state.selection.length.toFixed(1)}s`;
}

async function loadReferenceBlob(blob) {
  hideEl($("clone-error"));
  hideEl($("clone-success-box"));
  try {
    const decoded = await decodeReferenceAudio(blob, REF_EDIT_MAX_SECONDS);
    if (decoded.samples.length < REF_MIN_SECONDS * decoded.sampleRate) {
      clearReference();
      showError($("clone-error"), `Đoạn âm thanh quá ngắn. Cần ít nhất ${REF_MIN_SECONDS} giây giọng nói rõ.`);
      return;
    }
    state.reference = decoded;
    state.selection = defaultSelection(decoded.samples, decoded.sampleRate);
    $("ref-editor").classList.remove("hidden");

    let timer = null;
    if (state.trimmerCtrl) state.trimmerCtrl.destroy();
    state.trimmerCtrl = createTrimmer($("trimmer-mount"), {
      samples: decoded.samples,
      sampleRate: decoded.sampleRate,
      selection: state.selection,
      onChange: (nextSel) => {
        state.selection = nextSel;
        clearTimeout(timer);
        timer = setTimeout(rebuildTrimmedPreview, 120);
      },
    });
    rebuildTrimmedPreview();
  } catch (err) {
    clearReference();
    if (err instanceof ReferenceTooLongError) {
      showError($("clone-error"), "File quá dài để giải mã trực tiếp. Hãy cắt ngắn dưới 10 phút rồi thử lại.");
    } else {
      showError($("clone-error"), "Không đọc được file âm thanh này. Hãy thử MP3, WAV hoặc M4A hợp lệ.");
    }
  }
}

function initCloningTab() {
  const micBtn = $("src-mic-btn");
  const fileBtn = $("src-file-btn");
  const micPanel = $("mic-panel");
  const filePanel = $("file-panel");
  const fileInput = $("file-input");

  const setSource = (src) => {
    state.inputSource = src;
    micBtn.classList.toggle("is-active", src === "mic");
    fileBtn.classList.toggle("is-active", src === "file");
    micPanel.classList.toggle("hidden", src !== "mic");
    filePanel.classList.toggle("hidden", src !== "file");
    clearReference();
    hideEl($("clone-error"));
    hideEl($("clone-success-box"));
  };

  micBtn.addEventListener("click", () => setSource("mic"));
  fileBtn.addEventListener("click", () => setSource("file"));

  // File picker & drag-drop
  filePanel.addEventListener("click", () => fileInput.click());
  fileInput.addEventListener("change", () => {
    const file = fileInput.files?.[0];
    if (file) {
      $("file-name-label").textContent = `Đã chọn: ${file.name}`;
      loadReferenceBlob(file);
    }
  });
  filePanel.addEventListener("dragover", (e) => {
    e.preventDefault();
    filePanel.classList.add("is-dragover");
  });
  filePanel.addEventListener("dragleave", () => filePanel.classList.remove("is-dragover"));
  filePanel.addEventListener("drop", (e) => {
    e.preventDefault();
    filePanel.classList.remove("is-dragover");
    const file = e.dataTransfer?.files?.[0];
    if (file) {
      $("file-name-label").textContent = `Đã chọn: ${file.name}`;
      loadReferenceBlob(file);
    }
  });

  // Microphone recorder
  const stopRec = () => {
    if (state.mediaRecorder?.state === "recording") {
      state.mediaRecorder.stop();
    }
    clearInterval(state.recTimer);
    state.recTimer = null;
    $("rec-toggle-btn").textContent = "Bắt đầu thu âm";
    $("rec-toggle-btn").classList.remove("btn-danger");
    $("rec-toggle-btn").classList.add("btn-primary");
  };

  $("rec-toggle-btn").addEventListener("click", async () => {
    if (state.mediaRecorder?.state === "recording") {
      stopRec();
      return;
    }
    hideEl($("clone-error"));
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      state.recChunks = [];
      const mr = new MediaRecorder(stream);
      state.mediaRecorder = mr;

      mr.ondataavailable = (ev) => {
        if (ev.data.size > 0) state.recChunks.push(ev.data);
      };
      mr.onstop = () => {
        stream.getTracks().forEach((t) => t.stop());
        const blob = new Blob(state.recChunks, { type: mr.mimeType || "audio/webm" });
        loadReferenceBlob(blob);
      };

      mr.start();
      state.recSeconds = 0;
      $("rec-timer").textContent = "00:00";
      $("rec-toggle-btn").textContent = "Dừng thu âm";
      $("rec-toggle-btn").classList.remove("btn-primary");
      $("rec-toggle-btn").classList.add("btn-danger");

      state.recTimer = setInterval(() => {
        state.recSeconds += 1;
        const m = String(Math.floor(state.recSeconds / 60)).padStart(2, "0");
        const s = String(state.recSeconds % 60).padStart(2, "0");
        $("rec-timer").textContent = `${m}:${s}`;
        if (state.recSeconds >= 15) stopRec();
      }, 1000);
    } catch {
      showError($("clone-error"), "Không truy cập được Micro. Hãy cấp quyền Micro trong trình duyệt hoặc chọn tải file.");
    }
  });

  $("clear-ref-btn").addEventListener("click", () => {
    clearReference();
    hideEl($("clone-error"));
  });

  // Save cloned voice
  $("clone-save-btn").addEventListener("click", async () => {
    if (!state.trimmedBlob) return;
    hideEl($("clone-error"));
    const name = $("clone-voice-name").value.trim();
    if (!name) {
      showError($("clone-error"), "Hãy nhập tên cho giọng nhân bản.");
      return;
    }
    const btn = $("clone-save-btn");
    btn.disabled = true;
    btn.textContent = "Đang trích xuất đặc trưng giọng...";

    try {
      const fd = new FormData();
      fd.append("name", name);
      fd.append("denoise", $("clone-denoise").checked ? "true" : "false");
      fd.append("ref_audio", state.trimmedBlob, "reference.wav");

      const res = await apiJson("/api/voices/clone", { method: "POST", body: fd });
      const createdId = res.voice.id;
      state.lastClonedVoice = createdId;
      state.selectedVoiceId = createdId;
      await loadVoices();

      $("clone-success-title").textContent = `Đã lưu giọng "${createdId}" thành công!`;
      hideEl($("quick-test-player"));
      $("clone-success-box").classList.remove("hidden");
    } catch (err) {
      showError($("clone-error"), err.message || "Không lưu được giọng nhân bản.");
    } finally {
      btn.disabled = false;
      btn.textContent = "Tạo & Lưu giọng nhân bản";
    }
  });

  // Quick test newly cloned voice
  $("quick-test-btn").addEventListener("click", async () => {
    if (!state.lastClonedVoice) return;
    const text = $("quick-test-text").value.trim();
    if (!text) return;
    const btn = $("quick-test-btn");
    btn.disabled = true;
    btn.textContent = "Đang đọc thử...";
    hideEl($("clone-error"));

    try {
      const res = await apiJson("/api/tts/generate-to-history", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          text,
          voice_id: state.lastClonedVoice,
          speed: 1.0,
          temperature: 0.8,
        }),
      });
      $("quick-test-audio").src = res.entry.audio_url;
      $("quick-test-player").classList.remove("hidden");
      $("quick-test-audio").play().catch(() => {});
    } catch (err) {
      showError($("clone-error"), err.message);
    } finally {
      btn.disabled = false;
      btn.textContent = "Đọc thử câu này";
    }
  });

  $("use-cloned-btn").addEventListener("click", () => {
    if (state.lastClonedVoice) {
      state.selectedVoiceId = state.lastClonedVoice;
      renderVoiceList();
    }
    switchTab("tts");
  });

  $("discard-cloned-btn").addEventListener("click", async () => {
    if (!state.lastClonedVoice) return;
    await deleteVoice(state.lastClonedVoice);
  });
}

// TTS Tab
function initTtsTab() {
  const textarea = $("tts-text");
  const updateCount = () => {
    $("char-count").textContent = `${textarea.value.length.toLocaleString("vi-VN")} ký tự`;
  };
  textarea.addEventListener("input", updateCount);
  updateCount();

  // Tag chips
  document.querySelectorAll(".chip[data-tag]").forEach((chip) => {
    chip.addEventListener("click", () => {
      const tag = chip.dataset.tag;
      const start = textarea.selectionStart ?? textarea.value.length;
      const end = textarea.selectionEnd ?? textarea.value.length;
      const before = textarea.value.slice(0, start);
      const after = textarea.value.slice(end);
      const padLeft = before && !before.endsWith(" ") && !before.endsWith("\n") ? " " : "";
      const padRight = after && !after.startsWith(" ") && !after.startsWith("\n") ? " " : "";
      textarea.value = `${before}${padLeft}${tag}${padRight}${after}`;
      const caret = (before + padLeft + tag + padRight).length;
      textarea.focus();
      textarea.setSelectionRange(caret, caret);
      updateCount();
    });
  });

  $("speed-range").addEventListener("input", (e) => {
    $("speed-val").textContent = `${Number(e.target.value).toFixed(2)}x`;
  });
  $("temp-range").addEventListener("input", (e) => {
    $("temp-val").textContent = Number(e.target.value).toFixed(2);
  });

  $("goto-clone-btn").addEventListener("click", () => switchTab("clone"));
  $("empty-goto-clone-btn").addEventListener("click", () => switchTab("clone"));

  const setGenerating = (busy) => {
    $("tts-generate-btn").disabled = busy;
    $("tts-stop-btn").classList.toggle("hidden", !busy);
    if (!busy && state.ttsTimer) {
      clearInterval(state.ttsTimer);
      state.ttsTimer = null;
    }
  };

  $("tts-stop-btn").addEventListener("click", () => {
    state.ttsAbort?.abort();
    state.ttsAbort = null;
    $("tts-status").textContent = "Đã dừng.";
    setGenerating(false);
  });

  $("tts-generate-btn").addEventListener("click", async () => {
    hideEl($("tts-error"));
    const text = textarea.value.trim();
    if (!text) {
      showError($("tts-error"), "Hãy nhập văn bản cần đọc.");
      return;
    }
    if (!state.selectedVoiceId) {
      showError($("tts-error"), "Chưa có giọng nhân bản. Hãy tạo giọng ở tab Nhân bản giọng trước.");
      return;
    }

    const controller = new AbortController();
    state.ttsAbort = controller;
    const t0 = Date.now();
    setGenerating(true);
    $("tts-status").textContent = "Đang tạo giọng nói... 0s";
    state.ttsTimer = setInterval(() => {
      $("tts-status").textContent = `Đang tạo giọng nói... ${Math.round((Date.now() - t0) / 1000)}s`;
    }, 500);

    try {
      const data = await apiJson("/api/tts/generate-to-history", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        signal: controller.signal,
        body: JSON.stringify({
          text,
          voice_id: state.selectedVoiceId,
          speed: Number($("speed-range").value),
          temperature: Number($("temp-range").value),
          seed: $("stable-seed").checked ? STABLE_SEED : null,
        }),
      });

      const entry = data.entry;
      state.currentHistoryEntry = entry;
      $("tts-result-voice").textContent = `Giọng: ${entry.voice_name}`;
      $("tts-result-meta").textContent = `Thời lượng ${formatDuration(data.duration_seconds)} · Tạo trong ${data.elapsed_seconds}s (RTF ${data.rtf})`;
      $("tts-result-audio").src = entry.audio_url;
      $("tts-dl-wav").href = `${entry.audio_url}?download=true`;
      $("tts-dl-mp3").href = entry.mp3_url;
      $("tts-player-bar").classList.remove("hidden");
      $("tts-result-audio").play().catch(() => {});
      $("tts-status").textContent = "Hoàn tất!";
      loadHistory();
    } catch (err) {
      if (err.name !== "AbortError") {
        showError($("tts-error"), err.message || "Không tạo được giọng nói.");
        $("tts-status").textContent = "";
      }
    } finally {
      state.ttsAbort = null;
      setGenerating(false);
    }
  });
}

// History Tab
async function loadHistory() {
  const [listData, infoData] = await Promise.all([
    apiJson("/api/history"),
    apiJson("/api/history/info"),
  ]);

  const entries = listData.entries || [];
  $("history-summary").textContent = `${infoData.count} bản đã tạo · Chiếm ${formatBytes(infoData.bytes)}`;

  const list = $("history-list");
  const empty = $("history-empty");
  list.innerHTML = "";

  if (entries.length === 0) {
    empty.classList.remove("hidden");
    return;
  }
  empty.classList.add("hidden");

  for (const e of entries) {
    const item = document.createElement("div");
    item.className = "history-item";

    const top = document.createElement("div");
    top.className = "history-top";

    const badges = document.createElement("div");
    badges.className = "row-actions";
    const voicePill = document.createElement("span");
    voicePill.className = "pill";
    voicePill.textContent = e.voice_name || "Giọng clone";

    const meta = document.createElement("span");
    meta.style.fontSize = "12.5px";
    meta.style.color = "var(--muted)";
    const dt = new Date(e.timestamp).toLocaleString("vi-VN");
    meta.textContent = `${dt} · ${formatDuration(e.duration_seconds)} · ${formatBytes(e.size)}`;

    badges.append(voicePill, meta);
    top.appendChild(badges);

    const textEl = document.createElement("p");
    textEl.className = "history-text";
    textEl.textContent = e.text;

    const audio = document.createElement("audio");
    audio.controls = true;
    audio.preload = "none";
    audio.src = e.audio_url;
    audio.style.width = "100%";
    audio.style.height = "36px";

    const actions = document.createElement("div");
    actions.className = "row-actions";

    const dlWav = document.createElement("a");
    dlWav.className = "btn btn-sm";
    dlWav.href = `${e.audio_url}?download=true`;
    dlWav.download = "";
    dlWav.textContent = "Tải WAV";

    const dlMp3 = document.createElement("a");
    dlMp3.className = "btn btn-sm";
    dlMp3.href = e.mp3_url;
    dlMp3.download = "";
    dlMp3.textContent = "Tải MP3";

    const revealBtn = document.createElement("button");
    revealBtn.type = "button";
    revealBtn.className = "btn btn-sm";
    revealBtn.textContent = "Mở file";
    revealBtn.addEventListener("click", () => {
      apiJson(`/api/history/${e.id}/reveal`, { method: "POST" }).catch(() => {});
    });

    const delBtn = document.createElement("button");
    delBtn.type = "button";
    delBtn.className = "btn btn-danger btn-sm";
    delBtn.textContent = "Xoá";
    delBtn.addEventListener("click", async () => {
      await apiJson(`/api/history/${e.id}`, { method: "DELETE" });
      loadHistory();
    });

    actions.append(dlWav, dlMp3, revealBtn, delBtn);
    item.append(top, textEl, audio, actions);
    list.appendChild(item);
  }
}

function initHistoryTab() {
  $("history-open-folder").addEventListener("click", () => {
    apiJson("/api/history/open-folder", { method: "POST" }).catch(() => {});
  });
  $("history-clear-all").addEventListener("click", async () => {
    if (!confirm("Xoá toàn bộ lịch sử âm thanh đã tạo?")) return;
    await apiJson("/api/history", { method: "DELETE" });
    loadHistory();
  });
}

// Bootstrap
function bootstrap() {
  initTheme();
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });
  $("loading-retry").addEventListener("click", pollHealth);

  initCloningTab();
  initTtsTab();
  initHistoryTab();
  pollHealth();
}

bootstrap();
