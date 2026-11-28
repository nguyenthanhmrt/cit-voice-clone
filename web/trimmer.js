import {
  REF_MAX_SECONDS,
  REF_MIN_SECONDS,
  REF_USED_SECONDS,
  clampSelection,
  computePeaks,
} from "./ref-audio.js";

const PEAK_BUCKETS = 500;
const CANVAS_HEIGHT = 72;

const fmtSec = (s) => `${Number(s).toFixed(1)}s`;

/**
 * Interactive waveform trimmer allowing click/drag window selection and fine slider tuning.
 */
export function createTrimmer(container, { samples, sampleRate, selection, disabled = false, onChange }) {
  container.innerHTML = "";

  const duration = samples.length / sampleRate;
  const peaks = computePeaks(samples, PEAK_BUCKETS);
  let current = clampSelection(selection, duration);

  const maxLen = Math.min(REF_MAX_SECONDS, duration);
  const minLen = Math.min(REF_MIN_SECONDS, maxLen);

  const root = document.createElement("div");
  root.className = "trimmer";

  const waveWrap = document.createElement("div");
  waveWrap.className = `trimmer-wave ${disabled ? "is-disabled" : ""}`;
  waveWrap.style.height = `${CANVAS_HEIGHT}px`;

  const canvas = document.createElement("canvas");
  canvas.className = "trimmer-canvas";
  waveWrap.appendChild(canvas);

  const selBox = document.createElement("div");
  selBox.className = "trimmer-selection";
  waveWrap.appendChild(selBox);

  const usedBox = document.createElement("div");
  usedBox.className = "trimmer-used";
  waveWrap.appendChild(usedBox);

  const sliders = document.createElement("div");
  sliders.className = "trimmer-sliders";

  // Start slider
  const startLabel = document.createElement("label");
  startLabel.textContent = "Bắt đầu";
  const startInput = document.createElement("input");
  startInput.type = "range";
  startInput.min = "0";
  startInput.step = "0.1";
  const startVal = document.createElement("span");
  startVal.className = "trimmer-val";

  // Length slider
  const lenLabel = document.createElement("label");
  lenLabel.textContent = "Độ dài";
  const lenInput = document.createElement("input");
  lenInput.type = "range";
  lenInput.min = String(minLen);
  lenInput.max = String(maxLen);
  lenInput.step = "0.5";
  const lenVal = document.createElement("span");
  lenVal.className = "trimmer-val";

  sliders.append(startLabel, startInput, startVal, lenLabel, lenInput, lenVal);

  const warnNote = document.createElement("p");
  warnNote.className = "trimmer-warn";
  warnNote.textContent = `Mô hình chỉ lấy tối đa ${REF_USED_SECONDS} giây đầu của đoạn chọn (phần tô đậm).`;

  root.append(waveWrap, sliders, warnNote);
  container.appendChild(root);

  const syncUi = () => {
    const safeDur = Math.max(0.001, duration);
    const leftPct = (current.start / safeDur) * 100;
    const widthPct = (current.length / safeDur) * 100;
    const usedPct = (Math.min(current.length, REF_USED_SECONDS) / safeDur) * 100;

    selBox.style.left = `${leftPct}%`;
    selBox.style.width = `${widthPct}%`;
    usedBox.style.left = `${leftPct}%`;
    usedBox.style.width = `${usedPct}%`;

    const maxStart = Math.max(0, duration - current.length);
    startInput.max = String(maxStart);
    startInput.value = String(current.start);
    startInput.disabled = disabled || duration <= current.length;
    startVal.textContent = fmtSec(current.start);

    lenInput.value = String(current.length);
    lenInput.disabled = disabled || maxLen <= minLen;
    lenVal.textContent = fmtSec(current.length);

    warnNote.style.display = current.length > REF_USED_SECONDS ? "block" : "none";
  };

  const applySelection = (next) => {
    current = clampSelection(next, duration);
    syncUi();
    onChange(current);
  };

  const drawWaveform = () => {
    const dpr = window.devicePixelRatio || 1;
    const width = canvas.clientWidth || 320;
    canvas.width = Math.max(1, Math.round(width * dpr));
    canvas.height = Math.round(CANVAS_HEIGHT * dpr);
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, width, CANVAS_HEIGHT);
    ctx.fillStyle = getComputedStyle(canvas).color || "#64748b";

    let maxPeak = 0;
    for (let i = 0; i < peaks.length; i++) {
      if (peaks[i] > maxPeak) maxPeak = peaks[i];
    }
    const norm = maxPeak || 1;
    const barW = width / peaks.length;
    const mid = CANVAS_HEIGHT / 2;

    for (let i = 0; i < peaks.length; i++) {
      const h = Math.max(2, (peaks[i] / norm) * (CANVAS_HEIGHT - 8));
      ctx.fillRect(i * barW, mid - h / 2, Math.max(1, barW - 0.5), h);
    }
  };

  const moveTo = (clientX) => {
    const rect = waveWrap.getBoundingClientRect();
    if (rect.width <= 0) return;
    const t = ((clientX - rect.left) / rect.width) * duration;
    applySelection({ start: t - current.length / 2, length: current.length });
  };

  waveWrap.addEventListener("pointerdown", (e) => {
    if (disabled) return;
    waveWrap.setPointerCapture(e.pointerId);
    moveTo(e.clientX);
  });

  waveWrap.addEventListener("pointermove", (e) => {
    if (!disabled && waveWrap.hasPointerCapture(e.pointerId)) {
      moveTo(e.clientX);
    }
  });

  startInput.addEventListener("input", () => {
    applySelection({ start: Number(startInput.value), length: current.length });
  });

  lenInput.addEventListener("input", () => {
    applySelection({ start: current.start, length: Number(lenInput.value) });
  });

  syncUi();
  drawWaveform();
  const observer = new ResizeObserver(drawWaveform);
  observer.observe(canvas);

  return {
    destroy() {
      observer.disconnect();
    },
  };
}
