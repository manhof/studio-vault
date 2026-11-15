/**
 * Dual-offscreen Retina waveform renderer, 4kHz WebAudio fallback peak decoder,
 * and interactive @MM:SS feedback marker pin rail.
 */

import { api, audioUrl, cssToken, el, fmtTime } from "./api.js";
import { Bus } from "./bus.js";
import { S } from "./state.js";

const BINS = 800;
const MAX_DECODE_BYTES = 200 * 1024 * 1024;

let waveWrap = null;
let waveCanvas = null;
let waveHover = null;
let wavePins = null;
let resizeObs = null;

const offBase = document.createElement("canvas");
const offPlayed = document.createElement("canvas");

let activeLoadSeq = 0;
let activeBounceDuration = 0;
let highlightedMarkerId = null;
let bound = false;

function effectiveDuration() {
  if (Number.isFinite(S.player.duration) && S.player.duration > 0) {
    return S.player.duration;
  }
  return activeBounceDuration > 0 ? activeBounceDuration : 0;
}

function buildPlaceholderPeaks() {
  const arr = new Uint8Array(BINS);
  arr.fill(26);
  return arr;
}

function paintBars(targetCanvas, peaks, color) {
  const w = targetCanvas.width;
  const h = targetCanvas.height;
  const ctx = targetCanvas.getContext("2d");
  if (!ctx || w <= 0 || h <= 0) return;

  ctx.clearRect(0, 0, w, h);
  ctx.fillStyle = color;

  const dpr = Math.max(1, window.devicePixelRatio || 1);
  const count = peaks?.length || BINS;
  const step = w / count;
  const barW = Math.max(1, Math.floor(step * 0.72));
  const topPad = Math.round(12 * dpr);
  const usableH = Math.max(8, h - topPad - Math.round(4 * dpr));
  const midY = topPad + usableH / 2;
  const minBarH = Math.max(2, Math.round(2 * dpr));

  for (let i = 0; i < count; i += 1) {
    const norm = (peaks ? peaks[i] : 26) / 255;
    const barH = Math.max(minBarH, Math.round(norm * usableH));
    const x = Math.floor(i * step);
    const y = Math.round(midY - barH / 2);
    ctx.fillRect(x, y, barW, barH);
  }
}

function rebuildOffscreenBitmaps() {
  if (!waveCanvas || !waveWrap) return;
  const rect = waveWrap.getBoundingClientRect();
  const dpr = Math.max(1, window.devicePixelRatio || 1);
  const w = Math.max(1, Math.floor(rect.width * dpr));
  const h = Math.max(1, Math.floor((rect.height || 48) * dpr));

  if (waveCanvas.width !== w || waveCanvas.height !== h) {
    waveCanvas.width = w;
    waveCanvas.height = h;
  }
  offBase.width = w;
  offBase.height = h;
  offPlayed.width = w;
  offPlayed.height = h;

  const peaks = S.player.peaks || buildPlaceholderPeaks();
  paintBars(offBase, peaks, cssToken("--line-strong", "#47566f"));
  paintBars(offPlayed, peaks, cssToken("--accent", "#38bdf8"));
  drawWaveformFrame();
}

function drawWaveformFrame() {
  if (!waveCanvas) return;
  const ctx = waveCanvas.getContext("2d");
  const w = waveCanvas.width;
  const h = waveCanvas.height;
  if (!ctx || w <= 0 || h <= 0) return;

  ctx.clearRect(0, 0, w, h);
  if (offBase.width > 0 && offBase.height > 0) {
    ctx.drawImage(offBase, 0, 0);
  }

  const dur = effectiveDuration();
  const ratio = dur > 0 ? Math.max(0, Math.min(1, (S.player.currentTime || 0) / dur)) : 0;
  const playX = Math.round(ratio * w);

  if (playX > 0 && offPlayed.width > 0 && offPlayed.height > 0) {
    ctx.save();
    ctx.beginPath();
    ctx.rect(0, 0, playX, h);
    ctx.clip();
    ctx.drawImage(offPlayed, 0, 0);
    ctx.restore();
  }

  const dpr = Math.max(1, window.devicePixelRatio || 1);
  const lineW = Math.max(1, Math.round(1.5 * dpr));
  ctx.fillStyle = cssToken("--ink", "#f8fafc");
  ctx.fillRect(Math.max(0, Math.min(w - lineW, playX)), 0, lineW, h);
}

async function decodeCompressedPeaks(bounce, seq) {
  const size = Number(bounce.file_size_bytes || 0);
  if (size > MAX_DECODE_BYTES) return;

  await new Promise((resolve) => window.setTimeout(resolve, 300));
  if (seq !== activeLoadSeq || S.player.bounceId !== bounce.bounce_id) return;

  const OfflineCtx = window.OfflineAudioContext || window.webkitOfflineAudioContext;
  if (!OfflineCtx) return;

  const response = await fetch(audioUrl(bounce.bounce_id));
  if (!response.ok || seq !== activeLoadSeq) return;
  const arrayBuf = await response.arrayBuffer();
  if (seq !== activeLoadSeq) return;

  const offline = new OfflineCtx(1, 1, 4000);
  const audioBuf = await offline.decodeAudioData(arrayBuf);
  if (seq !== activeLoadSeq || S.player.bounceId !== bounce.bounce_id) return;

  const ch0 = audioBuf.getChannelData(0);
  const ch1 = audioBuf.numberOfChannels > 1 ? audioBuf.getChannelData(1) : null;
  const totalSamples = ch0.length;
  if (!totalSamples) return;

  const rawBins = new Float32Array(BINS);
  let maxPeak = 0;
  for (let b = 0; b < BINS; b += 1) {
    const start = Math.floor((b * totalSamples) / BINS);
    const end = Math.max(start + 1, Math.floor(((b + 1) * totalSamples) / BINS));
    const stride = Math.max(1, Math.floor((end - start) / 64));
    let localMax = 0;
    for (let s = start; s < end && s < totalSamples; s += stride) {
      const v0 = Math.abs(ch0[s]);
      const v = ch1 ? Math.max(v0, Math.abs(ch1[s])) : v0;
      if (v > localMax) localMax = v;
    }
    rawBins[b] = localMax;
    if (localMax > maxPeak) maxPeak = localMax;
  }

  const peaks = new Uint8Array(BINS);
  const scale = maxPeak > 1e-6 ? 255 / maxPeak : 0;
  for (let i = 0; i < BINS; i += 1) {
    peaks[i] = Math.max(2, Math.min(255, Math.round(rawBins[i] * scale)));
  }

  S.player.peaks = peaks;
  rebuildOffscreenBitmaps();
  api("peaks_put", { bounce_id: bounce.bounce_id, peaks: Array.from(peaks) }).catch(() => {});
}

export function renderWaveformPins(markers = null) {
  if (Array.isArray(markers)) {
    S.player.markers = markers;
  }
  wavePins = wavePins || document.getElementById("wave-pins");
  if (!wavePins) return;
  wavePins.innerHTML = "";

  const allMarkers = Array.isArray(S.player.markers) ? S.player.markers : [];
  const visible = allMarkers.filter((m) => {
    if (S.player.showAllBounceMarkers || !S.player.bounceFileKey) return true;
    return (
      m.bounce_id === S.player.bounceId ||
      m.bounce_file === S.player.bounceFileKey ||
      !m.bounce_file
    );
  });

  const dur = effectiveDuration();
  if (dur <= 0 || !visible.length) return;

  for (const marker of visible) {
    const pct = Math.max(0, Math.min(100, (Number(marker.timestamp_sec || 0) / dur) * 100));
    const timeLabel = marker.timestamp_fmt || fmtTime(marker.timestamp_sec);
    const stateCls = marker.resolved ? "pin-resolved" : "pin-open";
    const activeCls = highlightedMarkerId === marker.marker_id ? " is-active" : "";
    const catCls = marker.category ? ` pin-cat-${marker.category}` : "";

    const pin = el("button", {
      type: "button",
      className: `wave-pin ${stateCls}${catCls}${activeCls}`,
      title: `@ ${timeLabel} — [${marker.category || "mix"}] ${marker.content}`,
      style: { left: `${pct.toFixed(2)}%` },
      dataset: { markerId: marker.marker_id },
      onClick: (ev) => {
        ev.stopPropagation();
        highlightedMarkerId = marker.marker_id;
        for (const node of wavePins.querySelectorAll(".wave-pin")) {
          node.classList.toggle("is-active", node.dataset.markerId === marker.marker_id);
        }
        Bus.emit("player:seek-sec", { timeSec: Number(marker.timestamp_sec || 0), marker });
      },
    }, timeLabel);
    wavePins.appendChild(pin);
  }
}

export async function loadBounceWaveform(bounce, markers = null) {
  const seq = ++activeLoadSeq;
  highlightedMarkerId = null;
  activeBounceDuration = Number(bounce?.duration_sec || 0);
  if (Array.isArray(markers)) {
    S.player.markers = markers;
  }
  S.player.peaks = buildPlaceholderPeaks();
  rebuildOffscreenBitmaps();
  renderWaveformPins(S.player.markers);

  if (!bounce?.bounce_id) return;

  try {
    const res = await api("peaks_get", { bounce_id: bounce.bounce_id, bins: BINS });
    if (seq !== activeLoadSeq || S.player.bounceId !== bounce.bounce_id) return;

    if (res?.hit && Array.isArray(res.peaks) && res.peaks.length > 0) {
      S.player.peaks = new Uint8Array(res.peaks);
      rebuildOffscreenBitmaps();
      return;
    }
    if (!res?.hit && !res?.pcm) {
      await decodeCompressedPeaks(bounce, seq);
    }
  } catch (err) {
    console.warn("[wave] Waveform peak load skipped:", err);
  }
}

function pointerRatio(ev) {
  if (!waveWrap) return 0;
  const rect = waveWrap.getBoundingClientRect();
  if (!rect.width) return 0;
  return Math.max(0, Math.min(1, (ev.clientX - rect.left) / rect.width));
}

export function initWave() {
  waveWrap = document.getElementById("wave-wrap");
  waveCanvas = document.getElementById("wave-canvas");
  waveHover = document.getElementById("wave-hover");
  wavePins = document.getElementById("wave-pins");

  if (!bound) {
    bound = true;
    Bus.on("playback:time", () => {
      drawWaveformFrame();
      if (wavePins && !wavePins.childElementCount && S.player.markers?.length) {
        renderWaveformPins();
      }
    });
    Bus.on("wave:pins-refresh", ({ markers } = {}) => renderWaveformPins(markers));
    Bus.on("theme:changed", () => rebuildOffscreenBitmaps());
  }

  if (!waveWrap || !waveCanvas) return;

  if (resizeObs) resizeObs.disconnect();
  if (typeof ResizeObserver !== "undefined") {
    resizeObs = new ResizeObserver(() => {
      rebuildOffscreenBitmaps();
      renderWaveformPins();
    });
    resizeObs.observe(waveWrap);
  }

  waveWrap.addEventListener("mousemove", (ev) => {
    if (!waveHover) return;
    const dur = effectiveDuration();
    if (dur <= 0) {
      waveHover.hidden = true;
      return;
    }
    const ratio = pointerRatio(ev);
    waveHover.textContent = fmtTime(ratio * dur);
    waveHover.style.left = `${(ratio * 100).toFixed(2)}%`;
    waveHover.hidden = false;
  });

  waveWrap.addEventListener("mouseleave", () => {
    if (waveHover) waveHover.hidden = true;
  });

  waveWrap.addEventListener("click", (ev) => {
    if (ev.target?.closest?.(".wave-pin")) return;
    Bus.emit("player:seek-ratio", { ratio: pointerRatio(ev) });
  });

  waveWrap.addEventListener("dblclick", (ev) => {
    if (ev.target?.closest?.(".wave-pin")) return;
    const dur = effectiveDuration();
    const clickedTimeSec = dur > 0 ? pointerRatio(ev) * dur : S.player.currentTime || 0;
    Bus.emit("marker:quick-open", { timeSec: clickedTimeSec });
  });

  rebuildOffscreenBitmaps();
}
