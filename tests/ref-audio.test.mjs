import assert from "node:assert/strict";
import test from "node:test";
import {
  REF_MAX_SECONDS,
  REF_MIN_SECONDS,
  REF_USED_SECONDS,
  clampSelection,
  computePeaks,
  defaultSelection,
  encodeWavBytes,
  voicedWindow,
} from "../web/ref-audio.js";

test("voicedWindow skips leading silence and respects maxSeconds", () => {
  const sr = 1000;
  const samples = new Float32Array(12000);
  // Silence for first 2s, voice starts at 2.0s
  for (let i = 2000; i < 12000; i++) {
    samples[i] = 0.25;
  }
  const [start, end] = voicedWindow(samples, sr, 5);
  assert.equal(start, 1900); // 0.1s lead before 2000
  assert.equal(end, 6900); // 5s window
});

test("clampSelection enforces min/max bounds within duration", () => {
  const shortDur = 2.0;
  const clampedShort = clampSelection({ start: 1.5, length: 10 }, shortDur);
  assert.equal(clampedShort.length, 2.0);
  assert.equal(clampedShort.start, 0);

  const longDur = 30.0;
  const clampedTooShort = clampSelection({ start: 29.0, length: 0.5 }, longDur);
  assert.equal(clampedTooShort.length, REF_MIN_SECONDS);
  assert.equal(clampedTooShort.start, longDur - REF_MIN_SECONDS);

  const clampedTooLong = clampSelection({ start: 2.0, length: 25 }, longDur);
  assert.equal(clampedTooLong.length, REF_MAX_SECONDS);
  assert.equal(clampedTooLong.start, 2.0);
});

test("defaultSelection selects up to REF_USED_SECONDS", () => {
  const sr = 1000;
  const samples = new Float32Array(20000);
  samples.fill(0.3, 1000);
  const sel = defaultSelection(samples, sr);
  assert.equal(sel.length, REF_USED_SECONDS);
  assert.ok(sel.start >= 0.89 && sel.start <= 0.91);
});

test("computePeaks returns expected bucket maxima", () => {
  const samples = new Float32Array([0.1, -0.8, 0.2, 0.4, -0.3, 0.05]);
  const peaks = computePeaks(samples, 3);
  assert.equal(peaks.length, 3);
  assert.ok(Math.abs(peaks[0] - 0.8) < 1e-5);
  assert.ok(Math.abs(peaks[1] - 0.4) < 1e-5);
  assert.ok(Math.abs(peaks[2] - 0.3) < 1e-5);
});

test("encodeWavBytes writes valid RIFF/WAVE PCM16 header and clamped samples", () => {
  const sr = 48000;
  const samples = new Float32Array([0, 0.5, -1.5, 2.0]);
  const bytes = encodeWavBytes(samples, sr, 0, 4);
  assert.equal(bytes.length, 44 + 8);
  assert.equal(String.fromCharCode(...bytes.slice(0, 4)), "RIFF");
  assert.equal(String.fromCharCode(...bytes.slice(8, 12)), "WAVE");

  const view = new DataView(bytes.buffer);
  assert.equal(view.getUint32(24, true), sr);
  assert.equal(view.getUint16(34, true), 16);
  assert.equal(view.getUint32(40, true), 8);
  assert.equal(view.getInt16(44, true), 0);
  assert.equal(view.getInt16(48, true), -32768);
  assert.equal(view.getInt16(50, true), 32767);
});
