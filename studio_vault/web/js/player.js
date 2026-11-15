/**
 * Studio Vault HTML5 audio player controller with WebKit connection-pool hygiene,
 * VBR MP3 end-of-track stall guard, and instant A/B multi-bounce playhead preservation.
 */

import { api, audioUrl, coverUrl, el, fmtTime } from "./api.js";
import { Bus } from "./bus.js";
import { S } from "./state.js";
import { modal, toast } from "./toasts.js";
import { loadBounceWaveform, renderWaveformPins } from "./wave.js";

const audio = new Audio();
audio.preload = "metadata";

let rafId = 0;
let stallLastTime = -1;
let stallSinceMs = 0;
let pendingSeekSec = null;
let initialized = false;

function effectiveDur() {
  if (Number.isFinite(audio.duration) && audio.duration > 0) return audio.duration;
  return Number.isFinite(S.player.duration) && S.player.duration > 0 ? S.player.duration : 0;
}

function updateTimeDom(cur, dur) {
  const curTxt = fmtTime(cur);
  const durTxt = fmtTime(dur);
  for (const id of ["player-time-cur", "player-current-time"]) {
    const n = document.getElementById(id);
    if (n) n.textContent = curTxt;
  }
  for (const id of ["player-time-dur", "player-duration"]) {
    const n = document.getElementById(id);
    if (n) n.textContent = durTxt;
  }
  const comb = document.getElementById("player-time");
  if (comb) comb.textContent = `${curTxt} / ${durTxt}`;
}

function syncPlaybackTime() {
  const dur = effectiveDur();
  const cur = Math.max(0, Number.isFinite(audio.currentTime) ? audio.currentTime : 0);
  S.player.currentTime = cur;
  if (dur > 0) S.player.duration = dur;
  updateTimeDom(cur, S.player.duration);
  Bus.emit("playback:time", { currentTime: cur, duration: S.player.duration });
}

function checkVbrEndStall() {
  if (audio.paused) { stallSinceMs = 0; return; }
  const dur = effectiveDur();
  const cur = audio.currentTime || 0;
  if (dur > 0 && cur >= dur - 0.3) {
    const now = performance.now();
    if (Math.abs(cur - stallLastTime) < 0.004) {
      if (stallSinceMs > 0 && now - stallSinceMs >= 800) handleTrackEnded();
      else if (stallSinceMs === 0) stallSinceMs = now;
    } else {
      stallLastTime = cur;
      stallSinceMs = now;
    }
  } else {
    stallLastTime = cur;
    stallSinceMs = 0;
  }
}

function stopRaf() {
  if (rafId) { cancelAnimationFrame(rafId); rafId = 0; }
}

function tickRaf() {
  if (audio.paused) { rafId = 0; return; }
  syncPlaybackTime();
  checkVbrEndStall();
  rafId = requestAnimationFrame(tickRaf);
}

function setPlayingState(playing) {
  S.player.playing = Boolean(playing);
  const btn = document.getElementById("btn-play-pause");
  if (btn) {
    btn.classList.toggle("is-playing", S.player.playing);
    btn.setAttribute("aria-label", S.player.playing ? "Pause" : "Play");
    btn.textContent = S.player.playing ? "⏸" : "▶";
  }
  Bus.emit("playback:state", { playing: S.player.playing });
  if (S.player.playing && !rafId) rafId = requestAnimationFrame(tickRaf);
  else if (!S.player.playing) stopRaf();
}

function handleTrackEnded() {
  stopRaf();
  stallSinceMs = 0;
  audio.pause();
  try { audio.currentTime = 0; } catch (_e) { /* metadata not ready */ }
  S.player.currentTime = 0;
  setPlayingState(false);
  updateTimeDom(0, S.player.duration);
  Bus.emit("playback:time", { currentTime: 0, duration: S.player.duration });
}

export function unloadAudioStream() {
  stopRaf();
  stallSinceMs = 0;
  pendingSeekSec = null;
  audio.pause();
  audio.removeAttribute("src");
  audio.load();
}

function renderPlayerHeader(detail) {
  const bar = document.getElementById("player-bar");
  if (bar) { bar.hidden = false; bar.classList.remove("is-hidden"); }
  const titleEl = document.getElementById("player-title");
  if (titleEl) titleEl.textContent = S.player.projectTitle || "Untitled";
  const artistEl = document.getElementById("player-artist");
  if (artistEl) artistEl.textContent = S.player.projectArtist || "Studio Track";

  const coverEl = document.getElementById("player-cover");
  if (!coverEl) return;
  const hasArt = Boolean(detail?.card?.has_artwork || detail?.artwork?.file);
  const url = hasArt ? coverUrl(S.player.projectId, detail?.updated_at || "") : "";
  const initials = (S.player.projectTitle || "SV").slice(0, 2).toUpperCase();
  const monoEl = document.getElementById("player-monogram");
  if (monoEl) monoEl.textContent = initials;
  if (coverEl.tagName === "IMG") {
    if (url) { coverEl.src = url; coverEl.hidden = false; coverEl.onerror = () => { coverEl.hidden = true; }; }
    else { coverEl.removeAttribute("src"); coverEl.hidden = true; }
  } else {
    coverEl.innerHTML = "";
    if (url) {
      const img = el("img", { src: url, alt: S.player.projectTitle });
      img.onerror = () => { coverEl.textContent = initials; };
      coverEl.appendChild(img);
    } else {
      coverEl.textContent = initials;
    }
  }
}

function populateBounceSelect() {
  const sel = document.getElementById("player-bounce-select");
  if (!sel) return;
  sel.innerHTML = "";
  for (const b of S.player.bounces) {
    sel.appendChild(el("option", { value: b.bounce_id, selected: b.bounce_id === S.player.bounceId },
      `[${b.source_kind}] ${b.display_name} (${b.format})`));
  }
}

async function loadBounceIntoAudio(bounce, { autoPlay = true, seekSec = 0, markers = null } = {}) {
  unloadAudioStream();
  S.player.bounceId = bounce.bounce_id;
  S.player.bounceFileKey = bounce.bounce_file_key || bounce.display_name || "bounce";
  S.player.mixVersion = bounce.mix_version || "Original Mix";
  S.player.duration = Number(bounce.duration_sec || 0);
  S.player.currentTime = Math.max(0, Number(seekSec || 0));
  populateBounceSelect();
  updateTimeDom(S.player.currentTime, S.player.duration);

  pendingSeekSec = seekSec > 0 ? Number(seekSec) : null;
  audio.volume = S.player.muted ? 0 : S.player.volume;
  audio.src = audioUrl(bounce.bounce_id);
  audio.load();
  loadBounceWaveform(bounce, markers);

  if (!autoPlay) { setPlayingState(false); return; }
  try {
    await audio.play();
    setPlayingState(true);
  } catch (err) {
    setPlayingState(false);
    toast(`Playback blocked: ${err.message || err}`, { kind: "warn" });
  }
}

export async function playProjectBounce(projectId, bounceId = null, autoPlay = true, startSec = 0) {
  if (!projectId) return null;
  try {
    const detail = await api("get_project_detail", { project_id: projectId });
    const bounces = Array.isArray(detail.bounces) ? detail.bounces : [];
    if (!bounces.length) {
      toast("No audio bounces found for this project.", { kind: "warn" });
      return null;
    }
    const chosen = bounces.find((b) => b.bounce_id === bounceId)
      || bounces.find((b) => b.bounce_id === detail.card?.primary_bounce_id)
      || bounces[0];
    S.player.projectId = projectId;
    S.player.projectTitle = detail.title || "Untitled";
    S.player.projectArtist = detail.artist || "";
    S.player.bounces = bounces;
    S.player.markers = Array.isArray(detail.markers) ? detail.markers : [];
    renderPlayerHeader(detail);
    await loadBounceIntoAudio(chosen, { autoPlay, seekSec: startSec, markers: S.player.markers });
    return chosen;
  } catch (err) {
    toast(`Failed loading audio bounce: ${err.message}`, { kind: "error" });
    return null;
  }
}

export async function togglePlayPause() {
  if (!audio.src) {
    const pid = S.player.projectId || S.activeProjectId;
    if (pid) await playProjectBounce(pid, null, true);
    return;
  }
  if (audio.paused) {
    try { await audio.play(); setPlayingState(true); }
    catch (err) { toast(`Unable to play audio: ${err.message}`, { kind: "warn" }); }
  } else {
    audio.pause();
    setPlayingState(false);
  }
}

export function seekToTime(seconds) {
  const dur = effectiveDur();
  const clamped = dur > 0 ? Math.max(0, Math.min(dur, Number(seconds) || 0)) : Math.max(0, Number(seconds) || 0);
  if (audio.readyState >= 1) { audio.currentTime = clamped; pendingSeekSec = null; }
  else pendingSeekSec = clamped;
  S.player.currentTime = clamped;
  updateTimeDom(clamped, dur);
  Bus.emit("playback:time", { currentTime: clamped, duration: dur });
}

export function seekRelative(deltaSeconds) {
  if (audio.src) seekToTime((S.player.currentTime || 0) + Number(deltaSeconds || 0));
}

export function seekRatio(ratio) {
  const dur = effectiveDur();
  if (audio.src && dur > 0) seekToTime(Math.max(0, Math.min(1, Number(ratio) || 0)) * dur);
}

export async function promptImportBounce(projectId = null) {
  const targetPid = projectId || S.player.projectId || S.activeProjectId;
  if (!targetPid) { toast("Open or play a project first to import a bounce.", { kind: "warn" }); return null; }
  const filePath = await api("choose_audio_file", { allow_multiple: false });
  if (!filePath || typeof filePath !== "string") return null;

  const mixInput = el("input", { type: "text", className: "text-input", value: "Original Mix" });
  const mList = S.staticDefaults?.master_types?.length
    ? S.staticDefaults.master_types : ["pre-master", "self-master", "commercial-master", "unmastered", "demo"];
  const masterSel = el("select", { className: "select-input" },
    mList.map((m) => el("option", { value: m, selected: m === "pre-master" }, m)));
  const ok = await modal({
    title: "Archive Bounce (APFS Zero-Space Clone)",
    body: el("div", { className: "form-stack" }, [
      el("div", { className: "muted-meta mono" }, filePath),
      el("label", { className: "field-label" }, ["Mix Version", mixInput]),
      el("label", { className: "field-label" }, ["Master Type", masterSel]),
    ]),
    buttons: [{ label: "Cancel", value: false }, { label: "Import Bounce", value: true, primary: true }],
  });
  if (!ok) return null;

  const dto = await api("import_bounce", {
    project_id: targetPid, src_path: filePath,
    mix_version: mixInput.value.trim() || "Original Mix", master_type: masterSel.value || "pre-master",
  });
  toast(`Imported ${dto.display_name}`, { kind: "ok" });
  Bus.emit("project:refresh", { projectId: targetPid });
  if (S.player.projectId === targetPid) await playProjectBounce(targetPid, dto.bounce_id, false);
  return dto;
}

export function initPlayer() {
  if (initialized) return;
  initialized = true;

  audio.addEventListener("loadedmetadata", () => {
    if (Number.isFinite(audio.duration) && audio.duration > 0) S.player.duration = audio.duration;
    if (pendingSeekSec !== null) {
      audio.currentTime = Math.min(pendingSeekSec, Math.max(0, effectiveDur() - 0.05));
      pendingSeekSec = null;
    }
    syncPlaybackTime();
    renderWaveformPins();
  });
  audio.addEventListener("timeupdate", () => { syncPlaybackTime(); checkVbrEndStall(); });
  audio.addEventListener("play", () => setPlayingState(true));
  audio.addEventListener("pause", () => { if (!audio.ended) setPlayingState(false); });
  audio.addEventListener("ended", handleTrackEnded);

  document.getElementById("btn-play-pause")?.addEventListener("click", () => togglePlayPause());
  document.getElementById("btn-skip-back")?.addEventListener("click", () => seekRelative(-10));
  document.getElementById("btn-skip-fwd")?.addEventListener("click", () => seekRelative(10));
  document.getElementById("btn-player-open-project")?.addEventListener("click", () => {
    if (S.player.projectId) Bus.emit("project:open", { projectId: S.player.projectId });
  });
  document.getElementById("btn-import-bounce")?.addEventListener("click", () => {
    promptImportBounce().catch((e) => toast(e.message, { kind: "error" }));
  });
  document.getElementById("btn-add-marker")?.addEventListener("click", () => Bus.emit("marker:quick-open", { timeSec: null }));
  document.getElementById("player-bounce-select")?.addEventListener("change", (ev) => {
    const next = S.player.bounces.find((b) => b.bounce_id === ev.target.value);
    if (next && next.bounce_id !== S.player.bounceId) {
      loadBounceIntoAudio(next, { autoPlay: S.player.playing, seekSec: S.player.currentTime || 0, markers: S.player.markers });
    }
  });
  document.getElementById("player-volume")?.addEventListener("input", (ev) => {
    const maxVal = Number(ev.target.max) > 1 ? Number(ev.target.max) : 1;
    const v = Math.max(0, Math.min(1, Number(ev.target.value) / maxVal));
    S.player.volume = v;
    S.player.muted = v === 0;
    audio.volume = v;
  });

  Bus.on("player:play-project", ({ projectId, bounceId = null, autoPlay = true }) => playProjectBounce(projectId, bounceId, autoPlay));
  Bus.on("player:seek-ratio", ({ ratio }) => seekRatio(ratio));
  Bus.on("player:seek-sec", ({ timeSec }) => seekToTime(timeSec));
  Bus.on("player:pause", () => { if (!audio.paused) { audio.pause(); setPlayingState(false); } });
}
