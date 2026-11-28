// Pure audio reference helpers + browser Web Audio decoder for CIT Voice Clone.

export const REF_MAX_SECONDS = 15;
export const REF_MIN_SECONDS = 3;
export const REF_USED_SECONDS = 8;
export const REF_EDIT_MAX_SECONDS = 120;

const VOICE_THRESHOLD = 0.01; // ~ -40 dBFS
const LEAD_SECONDS = 0.1;

const PARTIAL_DECODE_BYTES = 4 * 1024 * 1024;
const PARTIAL_DECODE_WAV_BYTES = 24 * 1024 * 1024;
const FULL_DECODE_MAX_BYTES = 8 * 1024 * 1024;

export class ReferenceTooLongError extends Error {
  constructor() {
    super("reference_too_long");
    this.name = "ReferenceTooLongError";
  }
}

/**
 * Find [start, end) sample window starting slightly before first voiced sample.
 */
export function voicedWindow(samples, sampleRate, maxSeconds = REF_MAX_SECONDS) {
  let first = 0;
  while (first < samples.length && Math.abs(samples[first]) <= VOICE_THRESHOLD) {
    first++;
  }
  if (first >= samples.length) {
    first = 0;
  }
  const start = Math.max(0, first - Math.round(LEAD_SECONDS * sampleRate));
  const end = Math.min(samples.length, start + Math.round(maxSeconds * sampleRate));
  return [start, end];
}

/**
 * Clamp selection { start, length } into valid [REF_MIN_SECONDS, REF_MAX_SECONDS] within duration.
 */
export function clampSelection(sel, duration) {
  const safeDuration = Math.max(0, Number(duration) || 0);
  const maxLen = Math.min(REF_MAX_SECONDS, safeDuration);
  const minLen = Math.min(REF_MIN_SECONDS, maxLen);
  const length = Math.min(maxLen, Math.max(minLen, Number(sel?.length) || minLen));
  const start = Math.min(Math.max(0, Number(sel?.start) || 0), Math.max(0, safeDuration - length));
  return { start: Math.max(0, start), length };
}

/**
 * Default selection: up to 8s starting at first detected voice activity.
 */
export function defaultSelection(samples, sampleRate) {
  const duration = samples.length / sampleRate;
  const [start] = voicedWindow(samples, sampleRate, REF_USED_SECONDS);
  return clampSelection({ start: start / sampleRate, length: REF_USED_SECONDS }, duration);
}

/**
 * Peak amplitude per bucket for waveform rendering.
 */
export function computePeaks(samples, buckets) {
  const count = Math.max(0, Math.floor(buckets));
  const peaks = new Float32Array(count);
  if (count <= 0 || samples.length === 0) {
    return peaks;
  }
  const step = samples.length / count;
  for (let b = 0; b < count; b++) {
    const from = Math.floor(b * step);
    const to = Math.min(samples.length, Math.max(from + 1, Math.floor((b + 1) * step)));
    let peak = 0;
    for (let i = from; i < to; i++) {
      const v = Math.abs(samples[i]);
      if (v > peak) {
        peak = v;
      }
    }
    peaks[b] = peak;
  }
  return peaks;
}

/**
 * Encode Float32Array slice [start, end) into 16-bit PCM mono WAV bytes (Uint8Array).
 */
export function encodeWavBytes(samples, sampleRate, start = 0, end = samples.length) {
  const from = Math.max(0, Math.min(samples.length, Math.round(start)));
  const to = Math.max(from, Math.min(samples.length, Math.round(end)));
  const n = to - from;
  const buffer = new ArrayBuffer(44 + n * 2);
  const view = new DataView(buffer);

  const writeStr = (offset, str) => {
    for (let i = 0; i < str.length; i++) {
      view.setUint8(offset + i, str.charCodeAt(i));
    }
  };

  writeStr(0, "RIFF");
  view.setUint32(4, 36 + n * 2, true);
  writeStr(8, "WAVE");
  writeStr(12, "fmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true); // PCM
  view.setUint16(22, 1, true); // mono
  view.setUint32(24, sampleRate, true);
  view.setUint32(28, sampleRate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  writeStr(36, "data");
  view.setUint32(40, n * 2, true);

  for (let i = 0; i < n; i++) {
    const s = Math.max(-1, Math.min(1, samples[from + i]));
    view.setInt16(44 + i * 2, s < 0 ? s * 0x8000 : s * 0x7fff, true);
  }
  return new Uint8Array(buffer);
}

/**
 * Encode Float32Array slice into a WAV Blob.
 */
export function encodeWav(samples, sampleRate, start = 0, end = samples.length) {
  const bytes = encodeWavBytes(samples, sampleRate, start, end);
  return new Blob([bytes], { type: "audio/wav" });
}

function mediaDuration(file) {
  return new Promise((resolve) => {
    const url = URL.createObjectURL(file);
    const audio = new Audio();
    const timer = setTimeout(() => done(null), 3000);
    const done = (value) => {
      clearTimeout(timer);
      audio.removeAttribute("src");
      URL.revokeObjectURL(url);
      resolve(value);
    };
    audio.preload = "metadata";
    audio.onloadedmetadata = () => done(Number.isFinite(audio.duration) ? audio.duration : null);
    audio.onerror = () => done(null);
    audio.src = url;
  });
}

async function isRiffWav(file) {
  const head = new Uint8Array(await file.slice(0, 4).arrayBuffer());
  return String.fromCharCode(...head) === "RIFF";
}

/**
 * Decode an audio Blob/File via Web Audio API into mono Float32Array (up to maxSeconds).
 */
export async function decodeReferenceAudio(audioInput, maxSeconds = REF_EDIT_MAX_SECONDS) {
  const AudioCtxClass = window.AudioContext || window.webkitAudioContext;
  const audioCtx = new AudioCtxClass();

  try {
    let audioBuffer = null;
    let sourceDuration = null;
    const headBytes = (await isRiffWav(audioInput)) ? PARTIAL_DECODE_WAV_BYTES : PARTIAL_DECODE_BYTES;

    if (audioInput.size > headBytes) {
      try {
        audioBuffer = await audioCtx.decodeAudioData(await audioInput.slice(0, headBytes).arrayBuffer());
        sourceDuration = await mediaDuration(audioInput);
      } catch {
        // Fallback to full decode below if small enough
      }
      if (!audioBuffer && audioInput.size > FULL_DECODE_MAX_BYTES) {
        throw new ReferenceTooLongError();
      }
    }

    if (!audioBuffer) {
      audioBuffer = await audioCtx.decodeAudioData(await audioInput.arrayBuffer());
      sourceDuration = audioBuffer.duration;
    }

    const sampleRate = audioBuffer.sampleRate || 48000;
    const length = Math.min(audioBuffer.length, Math.round(maxSeconds * sampleRate));
    const samples = new Float32Array(length);
    const numChannels = audioBuffer.numberOfChannels;

    for (let c = 0; c < numChannels; c++) {
      const ch = audioBuffer.getChannelData(c);
      for (let i = 0; i < length; i++) {
        samples[i] += ch[i] / numChannels;
      }
    }
    return { samples, sampleRate, sourceDuration };
  } finally {
    try {
      await audioCtx.close();
    } catch {
      // ignore
    }
  }
}
