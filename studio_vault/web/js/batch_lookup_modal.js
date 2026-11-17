/**
 * Keychain quick-setup card and 3-phase live Batch Release Lookup modal
 * (live progress scan -> 3-bucket review -> live background apply).
 */

import { api, el } from "./api.js";
import { Bus } from "./bus.js";
import { helpTip } from "./help_tips.js";
import { renderSongstatsConnectBar } from "./songstats_and_art_ui.js";
import { S } from "./state.js";
import { closeActiveModal, modal, toast } from "./toasts.js";

const SPOTIFY_DASHBOARD_URL = "https://developer.spotify.com/dashboard";
const SPOTIFY_REDIRECT_URI = "http://127.0.0.1:8000/callback";
const LINK_LABEL_FALLBACKS = { spotify: "Spotify", apple_music: "Apple Music", soundcloud: "SoundCloud", beatport: "Beatport", traxsource: "Traxsource", bandcamp: "Bandcamp", smart_link: "Smart Link / Pre-Save", hypeddit: "Smart Link / Pre-Save" };
const PILL_KEY_MAP = { album: "+Album", label: "+Label", release_date: "+Date", catalog_number: "+Catalog #", isrc: "+ISRC", upc: "+UPC", apple_music: "+Apple Music", bandcamp: "+Bandcamp", soundcloud: "+SoundCloud", soundcloud_links: "+SoundCloud", spotify: "+Spotify", beatport: "+Beatport", traxsource: "+Traxsource", artwork: "+Artwork", artwork_url: "+Artwork", cover: "+Artwork", smart_link: "+Smart Link", suggested_smart_link: "+Smart Link", song_link_url: "+Smart Link" };
const BUCKET_DEFS = [
  { key: "original", title: "Originals", defaultChecked: true, note: "" },
  { key: "remix", title: "Official Remixes", defaultChecked: true, note: "" },
  { key: "bootleg", title: "Bootlegs & Edits", defaultChecked: true, note: "Bootlegs pull strictly from SoundCloud & Bandcamp (no commercial DSPs)." },
];

const formatLinkLabel = (k) => S.staticDefaults?.link_labels?.[k] || LINK_LABEL_FALLBACKS[k] || String(k || "").replace(/_/g, " ");
const openExternalUrl = (url) => url && api("open_external_url", { url }).catch((e) => toast(e.message, { kind: "error" }));
const btn = (label, cls, onClick, attrs = {}) => el("button", { type: "button", className: cls, onClick, ...attrs }, label);
const isUnknownRpc = (err) => /unknown rpc|unimplemented|not implemented|method not found/i.test(String(err?.message || ""));
const sleepMs = (ms, sig) => new Promise((r) => { const t = setTimeout(r, ms); if (sig) sig.wake = () => { clearTimeout(t); r(); }; });

const copyText = async (text, label) => {
  try {
    if (navigator.clipboard?.writeText) await navigator.clipboard.writeText(text);
    else { const ta = el("textarea", { value: text, style: { position: "fixed", opacity: "0" } }); document.body.appendChild(ta); ta.select(); document.execCommand("copy"); ta.remove(); }
    toast(`Copied ${label}`, { kind: "ok", ttl: 1800 });
  } catch (err) { toast(`Copy failed: ${err.message}`, { kind: "error" }); }
};

function normalizeBuckets(preview) {
  const out = { original: [], remix: [], bootleg: [] };
  const list = !preview?.buckets && (preview?.items || preview?.results || preview?.tracks);
  if (Array.isArray(list)) {
    list.forEach((it) => { const k = String(it.bucket || it.project_type || "original").toLowerCase(); out[k === "remix" ? "remix" : (k === "bootleg" || k === "edit" ? "bootleg" : "original")].push(it); });
    return out;
  }
  const b = preview?.buckets || preview || {};
  return { original: [...(b.original || b.originals || [])], remix: [...(b.remix || b.remixes || [])], bootleg: [...(b.bootleg || b.bootlegs || b.bootlegs_edits || [])] };
}

const normalizePillToken = (rawKey) => {
  const raw = String(rawKey || "").trim();
  if (!raw) return "";
  const key = raw.replace(/^\+/, "").toLowerCase().replace(/\s+/g, "_");
  return PILL_KEY_MAP[key] || (raw.startsWith("+") ? raw : `+${formatLinkLabel(key)}`);
};
const formatFieldLabel = (k) => {
  const key = String(k || "").trim().toLowerCase().replace(/\s+/g, "_");
  return (PILL_KEY_MAP[key] || "").replace(/^\+/, "") || S.staticDefaults?.link_labels?.[key] || LINK_LABEL_FALLBACKS[key] || key.replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
};
const extractKeys = (col) => (Array.isArray(col) ? col.map((k) => String(k || "").trim()).filter(Boolean) : (col && typeof col === "object" ? Object.entries(col).filter(([, v]) => Boolean(v)).map(([k]) => k) : []));

function computeRowPills(item, { downloadArtwork = true, fillSmartLink = false, repairPolluted = true } = {}) {
  if (!item) return [];
  const rep = repairPolluted ? extractKeys(item.repaired_links) : [];
  const clr = repairPolluted ? extractKeys(item.cleared_links) : [];
  const repFields = repairPolluted ? extractKeys(item.repaired_fields) : [];
  const clrFields = repairPolluted ? extractKeys(item.cleared_fields) : [];
  const repArt = Boolean(repairPolluted && item.repaired_artwork);
  const clrArt = Boolean(repairPolluted && item.cleared_artwork);
  const scLinks = Array.isArray(item.new_soundcloud_links) ? item.new_soundcloud_links.filter(Boolean) : [];
  if (item.found === false && !rep.length && !clr.length && !repFields.length && !clrFields.length && !repArt && !clrArt && !scLinks.length) return [];
  const pills = [], push = (lbl) => { if (lbl && !pills.includes(lbl)) pills.push(lbl); };
  rep.forEach((k) => push(`Fix ${formatLinkLabel(k)}`));
  clr.forEach((k) => push(`Clear Polluted ${formatLinkLabel(k)}`));
  repFields.forEach((k) => push(`Fix ${formatFieldLabel(k)}`));
  clrFields.forEach((k) => push(`Clear ${formatFieldLabel(k)}`));
  if (repArt) push("Fix Cover Art");
  if (clrArt) push("Clear Pop Cover");
  const pushSc = () => {
    if (scLinks.length > 1) push(`+SoundCloud (${scLinks.length})`);
    else if (scLinks.length === 1 && !rep.includes("soundcloud")) push("+SoundCloud");
  };
  if (item.new_fields && typeof item.new_fields === "object") {
    Object.entries(item.new_fields).forEach(([k, v]) => v && !repFields.includes(k) && !(k === "soundcloud_links" && scLinks.length > 0) && push(normalizePillToken(k)));
    Object.entries(item.new_links || {}).forEach(([lk, lv]) => lv && !rep.includes(lk) && !(lk === "soundcloud" && scLinks.length > 0) && push(normalizePillToken(lk)));
    pushSc();
    if (downloadArtwork && item.new_artwork_available === true && !repArt) push("+Artwork");
    if (item.new_links?.smart_link || (fillSmartLink && item.missing_smart_link)) push("+Smart Link");
    return pills;
  }
  const rawDiff = item.diff_labels || item.diff || item.changes || item.updates || item.missing_fields;
  if (Array.isArray(rawDiff)) rawDiff.forEach((d) => { const tok = normalizePillToken(d); if (!(tok === "+SoundCloud" && scLinks.length > 0)) push(tok); });
  else if (rawDiff && typeof rawDiff === "object") {
    Object.entries(rawDiff).forEach(([k, v]) => (k === "links" && v && typeof v === "object")
      ? Object.entries(v).forEach(([lk, lv]) => lv && !(lk === "soundcloud" && scLinks.length > 0) && push(normalizePillToken(lk)))
      : (v && !(k === "soundcloud_links" && scLinks.length > 0) && push(normalizePillToken(k))));
  } else {
    ["album", "label", "release_date", "catalog_number", "isrc", "upc"].forEach((f) => item[f] && !repFields.includes(f) && push(PILL_KEY_MAP[f]));
    Object.entries(item.links || {}).forEach(([lk, lv]) => lv && !rep.includes(lk) && !(lk === "soundcloud" && scLinks.length > 0) && push(normalizePillToken(lk)));
  }
  pushSc();
  if (downloadArtwork && !repArt && (item.new_artwork_available || item.missing_artwork || item.will_download_artwork || item.needs_artwork)) push("+Artwork");
  if (fillSmartLink && (item.missing_smart_link || item.will_fill_smart_link)) push("+Smart Link");
  return pills;
}

export function renderKeychainQuickCard(initialStatus, { compact = false, onSaved = null, onChanged = null } = {}) {
  let credStatus = { spotify_configured: false, odesli_configured: false, ...(initialStatus || {}) };
  let expanded = !(compact && credStatus.spotify_configured), testFeedback = null;
  const host = el("div", { className: "keychain-quick-card" });
  const spIdIn = el("input", { type: "text", className: "text-input mono", placeholder: "YOUR_CLIENT_ID_HERE (or Saved)" });
  const spSecIn = el("input", { type: "password", className: "text-input mono" });
  const odIn = el("input", { type: "password", className: "text-input mono" });

  const applyCredUpdate = (next) => {
    credStatus = { ...credStatus, ...(next || {}) };
    spIdIn.value = ""; spSecIn.value = ""; odIn.value = "";
    onChanged?.(credStatus); Bus.emit("credentials:changed", credStatus);
  };
  const runTest = async () => {
    const res = await api("catalog_credentials_test"), ok = Boolean(res?.spotify_valid ?? res?.spotify_ok ?? res?.connected ?? res?.ok ?? true);
    const msg = res?.message || res?.detail || res?.error || (ok ? "Spotify API connection verified" : "Spotify credential test failed");
    testFeedback = { ok, text: msg }; toast(msg, { kind: ok ? "ok" : "error" }); return ok;
  };
  const handleTest = async (b) => { b.disabled = true; b.textContent = "Testing..."; try { await runTest(); } catch (e) { testFeedback = { ok: false, text: e.message }; toast(e.message, { kind: "error" }); } finally { draw(); } };

  const draw = () => {
    host.innerHTML = "";
    const conn = Boolean(credStatus.spotify_configured);
    host.classList.toggle("is-compact", compact && !expanded);
    const statusChip = el("span", { className: `chip mono${conn ? " chip-camelot" : ""}` }, conn ? "Spotify Keychain: Connected" : "Spotify Keychain: Not Set");
    const fbChip = testFeedback ? el("span", { className: `chip mono ${testFeedback.ok ? "chip-camelot" : "chip-warn"}` }, testFeedback.text) : null;
    spSecIn.placeholder = conn ? "•••••••• (Saved in macOS Keychain)" : "Paste Spotify Client Secret";
    odIn.placeholder = credStatus.odesli_configured ? "•••••••• (Saved)" : "Optional key";
    if (compact && conn && !expanded) {
      const tBtn = btn("Test", "ghost-btn small-btn", () => handleTest(tBtn));
      host.appendChild(el("div", { className: "keychain-compact-bar" }, [
        el("div", { className: "pill-row" }, [statusChip, fbChip, helpTip("catalog_api_keys")]),
        el("div", { className: "row-actions" }, [tBtn, btn("Edit Keys", "ghost-btn small-btn", () => { expanded = true; draw(); })]),
      ]));
      return;
    }
    const testBtn = btn("Test Connection", "ghost-btn small-btn", () => handleTest(testBtn));
    const saveBtn = btn("Save & Test Connection", "primary-btn small-btn", async () => {
      const patch = {};
      if (spIdIn.value.trim()) patch.spotify_client_id = spIdIn.value.trim();
      if (spSecIn.value.trim()) patch.spotify_client_secret = spSecIn.value.trim();
      if (odIn.value.trim()) patch.odesli_api_key = odIn.value.trim();
      if (!Object.keys(patch).length) return toast("Enter at least one credential to save", { kind: "warn" });
      saveBtn.disabled = true; saveBtn.textContent = "Saving & Testing...";
      try {
        applyCredUpdate(await api("catalog_credentials_save", patch));
        if (await runTest()) { expanded = !compact; await onSaved?.(credStatus); }
      } catch (err) { testFeedback = { ok: false, text: err.message }; toast(err.message, { kind: "error" }); }
      finally { saveBtn.disabled = false; saveBtn.textContent = "Save & Test Connection"; draw(); }
    });
    const clearBtn = btn("Clear Keychain Keys", "ghost-btn small-btn", async () => {
      clearBtn.disabled = true;
      try {
        applyCredUpdate(await api("catalog_credentials_clear", { provider: "all" }));
        testFeedback = null; expanded = true; toast("Cleared catalog API keys from macOS Keychain", { kind: "info" }); draw();
      } catch (err) { toast(err.message, { kind: "error" }); clearBtn.disabled = false; }
    });
    host.append(
      el("div", { className: "section-header" }, [
        el("strong", { className: "field-caption" }, ["Catalog API Credentials (macOS Keychain)", helpTip("catalog_api_keys")]),
        el("div", { className: "pill-row" }, [statusChip, fbChip, compact && conn ? btn("Hide", "ghost-btn small-btn", () => { expanded = false; draw(); }) : null]),
      ]),
      el("div", { className: "keychain-setup-steps" }, [
        el("div", { className: "pill-row" }, [btn("Open Spotify Dashboard ↗", "ghost-btn small-btn", () => openExternalUrl(SPOTIFY_DASHBOARD_URL)), btn(`Copy Redirect URI: ${SPOTIFY_REDIRECT_URI}`, "ghost-btn small-btn mono", () => copyText(SPOTIFY_REDIRECT_URI, "Spotify Redirect URI"))]),
        el("span", { className: "muted-meta" }, "Use 127.0.0.1 — Spotify disallows localhost"),
      ]),
      el("div", { className: "keychain-inputs-grid" }, [el("label", { className: "field-label" }, ["Spotify Client ID", spIdIn]), el("label", { className: "field-label" }, ["Spotify Client Secret", spSecIn]), el("label", { className: "field-label span-2" }, ["Odesli / Songlink API Key (Optional)", odIn])]),
      el("div", { className: "row-actions", style: { marginLeft: "0" } }, [saveBtn, (conn || credStatus.odesli_configured) ? testBtn : null, clearBtn])
    );
  };
  draw();
  return host;
}

function renderBucketCard(bDef, items, { getOpts, checkedMap, onRowToggle, onBucketToggle }) {
  const itemPills = items.map((it) => [it, computeRowPills(it, getOpts())]);
  const actionable = itemPills.filter(([, pills]) => pills.length > 0).map(([it]) => it);
  const pillCls = (p) => (p.startsWith("Fix ") || p.startsWith("Clear ") ? " diff-pill-warn" : (p === "+Smart Link" || p === "+Spotify" ? " diff-pill-accent" : ""));
  const rows = itemPills.map(([it, pills]) => {
    const hasPills = pills.length > 0;
    const chk = el("input", { type: "checkbox", checked: hasPills && Boolean(checkedMap.get(it.project_id)), disabled: !hasPills });
    chk.addEventListener("change", () => { checkedMap.set(it.project_id, chk.checked); onRowToggle(it.project_id); });
    const lbl = ("existing_label" in it ? it.existing_label : (it.current_label ?? it.label)) || "—";
    const dt = ("existing_release_date" in it ? it.existing_release_date : (it.current_release_date ?? it.release_date)) || "—";
    return el("label", { className: "batch-track-row" }, [chk, el("div", { className: "batch-track-main" }, [
      el("div", { className: "batch-track-title" }, it.title || it.project_id),
      el("div", { className: "muted-meta mono" }, `${lbl} · ${dt}`),
      el("div", { className: "batch-diff-row" }, hasPills ? pills.map((p) => el("span", { className: `diff-pill${pillCls(p)}` }, p))
        : [el("span", { className: "diff-pill diff-pill-muted" }, it.found === false ? "No match" : "Up to date")]),
    ])]);
  });
  return el("div", { className: "bucket-group-card" }, [
    el("div", { className: "bucket-group-head" }, [
      el("div", { className: "pill-row" }, [el("strong", {}, `${bDef.title} (${items.length})`), el("span", { className: "chip mono" }, `${actionable.length} matched`), bDef.note ? el("span", { className: "muted-meta" }, bDef.note) : null]),
      el("div", { className: "row-actions" }, [btn("All", "ghost-btn small-btn", () => onBucketToggle(actionable, true)), btn("None", "ghost-btn small-btn", () => onBucketToggle(actionable, false))]),
    ]),
    el("div", { className: "batch-track-list" }, rows),
  ]);
}

function createProgressView({ titleText = "Scanning catalogs...", cancelLabel = "", onCancel = null } = {}) {
  const stepEl = el("span", { className: "batch-track-title" }, titleText), statsEl = el("span", { className: "chip mono" }, "0 / 0 · 0.0s");
  const fillEl = el("div", { className: "lookup-progress-fill" }), feedEl = el("div", { className: "lookup-live-feed", hidden: true });
  const stopBtn = cancelLabel && onCancel ? btn(cancelLabel, "ghost-btn small-btn", () => onCancel(stopBtn)) : null;
  const panel = el("div", { className: "lookup-progress-panel" }, [
    el("div", { className: "lookup-progress-head" }, [stepEl, statsEl]), el("div", { className: "lookup-progress-track" }, [fillEl]), feedEl,
    stopBtn ? el("div", { className: "row-actions", style: { marginLeft: "0" } }, [stopBtn]) : null,
  ]);
  const update = (st, t0, opts = {}) => {
    const done = Number(st?.completed ?? st?.done ?? st?.processed ?? 0), total = Number(st?.total ?? st?.total_count ?? 0);
    const pct = Math.max(0, Math.min(100, Number(st?.percent ?? st?.pct ?? (total > 0 ? Math.round((done / total) * 100) : 0))));
    const matched = Number(st?.matched_count ?? st?.matched ?? 0), elapsed = Number(st?.elapsed_sec ?? st?.elapsed_seconds ?? ((Date.now() - t0) / 1000));
    stepEl.textContent = st?.phase_label || st?.step || st?.message || st?.current_step || (st?.current_track ? `Checking "${st.current_track}"...` : titleText);
    statsEl.textContent = `${pct}% · ${done} / ${total} · ${matched} matched · ${elapsed.toFixed(1)}s`;
    fillEl.style.width = `${pct}%`;
    const feed = (st?.recent_items || st?.feed || st?.activity || st?.events || st?.completed_items || st?.results || []).slice(-8);
    feedEl.hidden = feed.length === 0; feedEl.innerHTML = "";
    feed.forEach((item) => {
      if (typeof item === "string") return feedEl.appendChild(el("div", { className: "lookup-live-row mono" }, item));
      const pills = Array.isArray(item.pills) ? item.pills : computeRowPills(item, opts);
      const badge = pills.length ? pills.slice(0, 4).join(" ") : (item.status_text || item.message || (item.found === false ? "No match" : "Up to date"));
      feedEl.appendChild(el("div", { className: "lookup-live-row" }, [el("span", {}, item.title || item.track || item.project_id || "Track"), el("span", { className: `mono ${pills.length ? "text-ok" : "muted-meta"}` }, badge)]));
    });
  };
  return { panel, update };
}

async function runJobOrFallback(params, pollMs, isAborted, onTick, stopSignal) {
  try {
    const startRes = await api("batch_lookup_start", params), jobId = startRes?.job_id || startRes?.id;
    if (!jobId || (startRes?.state && startRes.state !== "running")) return startRes?.result || startRes;
    const t0 = Date.now(); onTick?.(startRes, t0, jobId);
    while (!isAborted()) {
      await sleepMs(pollMs, stopSignal);
      if (isAborted()) break;
      if (stopSignal?.requested) {
        const c = await api("batch_lookup_cancel", { job_id: jobId }).catch(() => null);
        const im = c?.result || (c?.buckets || c?.results ? c : null);
        if (im) return im;
        stopSignal.requested = false;
      }
      const st = await api("batch_lookup_status", { job_id: jobId });
      onTick?.(st, t0, jobId);
      if (!["running", "queued", "pending"].includes(st?.state)) {
        if ((st?.state === "error" || st?.state === "failed") && !st?.buckets && !st?.results && !st?.result) throw new Error(st?.error || "Batch lookup job failed");
        return st?.result || st;
      }
    }
    return null;
  } catch (err) {
    if (!isUnknownRpc(err)) throw err;
    return api("batch_release_lookup", params);
  }
}

export async function openBatchReleaseLookupModal() {
  let includeUnrel = false, downloadArtwork = true, fillSmartLink = false, repairPolluted = true;
  let closed = false, preview = null, credsDirty = false, activeScanId = 0, runningJobId = null;
  const checkedMap = new Map(), userTouched = new Set(), bodyWrap = el("div", { className: "batch-lookup-modal" });
  const modalPromise = modal({ title: "Batch Pull Release Info", body: bodyWrap, buttons: [{ label: "Cancel", value: false }, { label: "Apply to Selected Tracks", value: true, primary: true }] });
  const getOpts = () => ({ downloadArtwork, fillSmartLink, repairPolluted });
  const getSelectedIds = () => BUCKET_DEFS.flatMap((b) => normalizeBuckets(preview)[b.key]).filter((it) => checkedMap.get(it.project_id) && computeRowPills(it, getOpts()).length > 0).map((it) => it.project_id);
  const syncApplyBtn = (scanning = false) => {
    const applyEl = bodyWrap.closest(".modal-card")?.querySelector(".modal-actions .primary-btn");
    if (applyEl) { applyEl.textContent = scanning ? "Scanning..." : "Apply to Selected Tracks"; applyEl.disabled = scanning || getSelectedIds().length === 0; }
  };
  const renderBody = () => {
    if (closed || !preview) return;
    bodyWrap.innerHTML = "";
    const rescanBtn = btn("Re-scan Now", credsDirty ? "primary-btn small-btn" : "ghost-btn small-btn", () => { credsDirty = false; loadDryRun(); });
    const markCredsDirty = () => { credsDirty = true; rescanBtn.className = "primary-btn small-btn"; };
    bodyWrap.append(
      renderSongstatsConnectBar(preview.credentials, { compact: true, onConnected: () => { credsDirty = false; loadDryRun(); }, onChanged: markCredsDirty }),
      renderKeychainQuickCard(preview.credentials, { compact: true, onSaved: () => { credsDirty = false; loadDryRun(); }, onChanged: markCredsDirty })
    );
    const mkChk = (lbl, chk, fn, ex = null) => { const i = el("input", { type: "checkbox", checked: chk }); i.addEventListener("change", () => fn(i.checked)); return el("label", { className: "checkbox-inline" }, [i, lbl, ex]); };
    bodyWrap.appendChild(el("div", { className: "batch-options-bar" }, [
      mkChk("Download missing 1400×1400 cover art", downloadArtwork, (v) => { downloadArtwork = v; renderBody(); }),
      mkChk("Repair polluted links, metadata & pop covers", repairPolluted, async (v) => { repairPolluted = v; await loadDryRun(); }),
      mkChk("Fill empty Smart Link / Pre-Save", fillSmartLink, (v) => { fillSmartLink = v; renderBody(); }, helpTip("smart_link")),
      mkChk("Include Signed / Unreleased", includeUnrel, async (v) => { includeUnrel = v; await loadDryRun(); }),
      rescanBtn,
    ]));
    const buckets = normalizeBuckets(preview);
    const cards = BUCKET_DEFS.filter((b) => buckets[b.key].length).map((bDef) => renderBucketCard(bDef, buckets[bDef.key], {
      getOpts, checkedMap, onRowToggle: (pid) => { userTouched.add(pid); syncApplyBtn(false); },
      onBucketToggle: (act, val) => { act.forEach((it) => { userTouched.add(it.project_id); checkedMap.set(it.project_id, val); }); renderBody(); },
    }));
    bodyWrap.append(...(cards.length ? cards : [el("div", { className: "empty-state" }, "No signed released tracks queued for lookup. Enable 'Include Signed / Unreleased' to scan unreleased tracks too.")]));
    syncApplyBtn(false);
  };
  const loadDryRun = async () => {
    if (runningJobId) {
      const prevJob = runningJobId;
      runningJobId = null;
      api("batch_lookup_cancel", { job_id: prevJob }).catch(() => {});
    }
    const scanId = ++activeScanId, stopSig = { requested: false };
    syncApplyBtn(true);
    const prog = createProgressView({ titleText: "Scanning catalogs across released tracks...", cancelLabel: "Stop & Review Found So Far", onCancel: (b) => { b.disabled = true; b.textContent = "Stopping..."; stopSig.requested = true; stopSig.wake?.(); } });
    bodyWrap.innerHTML = ""; bodyWrap.appendChild(prog.panel);
    try {
      const next = await runJobOrFallback({ dry_run: true, include_unreleased: includeUnrel, repair_polluted: repairPolluted }, 350, () => closed || scanId !== activeScanId, (st, t0, jid) => { runningJobId = jid; prog.update(st, t0, getOpts()); }, stopSig);
      if (closed || scanId !== activeScanId || !next) return;
      runningJobId = null; preview = next;
      BUCKET_DEFS.forEach((bDef) => normalizeBuckets(preview)[bDef.key].forEach((it) => { if (!userTouched.has(it.project_id)) checkedMap.set(it.project_id, bDef.defaultChecked && computeRowPills(it, getOpts()).length > 0); }));
      renderBody();
    } catch (err) {
      if (closed || scanId !== activeScanId) return;
      runningJobId = null; bodyWrap.innerHTML = "";
      bodyWrap.appendChild(el("p", { className: "text-danger" }, `Catalog scan failed: ${err.message}`));
      toast(err.message, { kind: "error" }); syncApplyBtn(false);
    }
  };
  loadDryRun();
  const confirmed = await modalPromise;
  closed = true;
  if (!confirmed && runningJobId) api("batch_lookup_cancel", { job_id: runningJobId }).catch(() => {});
  const selectedIds = confirmed && preview ? getSelectedIds() : [];
  if (!confirmed || !selectedIds.length) return;
  let applyDismissed = false;
  const applyProg = createProgressView({ titleText: `Applying release info to ${selectedIds.length} track(s)...` });
  modal({ title: "Applying Release Info...", body: applyProg.panel, buttons: [{ label: "Run in Background", value: false }] }).then(() => { applyDismissed = true; });
  try {
    const res = await runJobOrFallback({ dry_run: false, project_ids: selectedIds, include_unreleased: includeUnrel, download_artwork: downloadArtwork, fill_smart_link: fillSmartLink, repair_polluted: repairPolluted }, 300, () => false, (st, t0) => { if (!applyDismissed) applyProg.update(st, t0, getOpts()); });
    toast(`Batch release lookup applied to ${res?.updated_count ?? res?.applied_count ?? selectedIds.length} track(s)`, { kind: "ok" });
    if (!applyDismissed) closeActiveModal(true);
    Bus.emit("projects:reload");
  } catch (err) { if (!applyDismissed) closeActiveModal(false); toast(err.message, { kind: "error" }); }
}
