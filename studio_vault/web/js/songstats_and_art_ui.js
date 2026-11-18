/**
 * Songstats MCP OAuth bar, multi-SoundCloud upload editor, and cover artwork URL row.
 */

import { api, el } from "./api.js";
import { Bus } from "./bus.js";
import { helpTip } from "./help_tips.js";
import { S } from "./state.js";
import { modal, toast } from "./toasts.js";

const PENDING_STATES = new Set(["pending", "waiting", "running", "in_progress", "authorizing"]);
const RESERVED_SC_PATHS = new Set(["search", "discover", "stream", "you", "charts", "stations", "pages"]);

const btn = (label, cls, onClick, attrs = {}) => el("button", { type: "button", className: cls, onClick, ...attrs }, label);
const openExternalUrl = (url) => url && api("open_external_url", { url }).catch((err) => toast(err.message, { kind: "error" }));
const isHttpUrl = (val) => { try { const u = new URL(String(val || "").trim()); return u.protocol === "http:" || u.protocol === "https:"; } catch { return false; } };

async function copyUrlToClipboard(url, label = "URL") {
  try {
    if (navigator.clipboard?.writeText) await navigator.clipboard.writeText(url);
    else {
      const ta = el("textarea", { value: url, style: { position: "fixed", opacity: "0" } });
      document.body.appendChild(ta); ta.select(); document.execCommand("copy"); ta.remove();
    }
    toast(`Copied ${label} link`, { kind: "ok", ttl: 1800 });
  } catch (err) { toast(`Copy failed: ${err.message}`, { kind: "error" }); }
}

export function renderSongstatsConnectBar(initialStatus, { compact = false, onConnected = null, onChanged = null } = {}) {
  let status = { songstats_configured: false, mode: "", ...(initialStatus || {}) };
  let waiting = false, showApiKey = false, testMsg = null, pollTimer = null, pollBusy = false, pollCount = 0;
  const host = el("div", { className: "songstats-connect-bar" });
  const keyIn = el("input", { type: "password", className: "text-input mono", placeholder: "Paste Songstats API Key (from Songstats Developer Dashboard)" });

  const stopPolling = () => { if (pollTimer !== null) { clearInterval(pollTimer); pollTimer = null; } pollBusy = false; };
  const emitChange = (next) => { Bus.emit("credentials:changed", next); onChanged?.(next); };
  const failMsg = (msg) => { testMsg = { ok: false, text: msg }; toast(msg, { kind: "error" }); };
  const syncMode = () => api("songstats_connection_info").then((info) => {
    if (info && host.isConnected) { status = { ...status, ...info }; draw(); }
  }).catch(() => {});

  const handleTest = async (b) => {
    b.disabled = true; b.textContent = "Testing...";
    try {
      const res = await api("catalog_credentials_test");
      const ok = Boolean(res?.songstats_valid ?? res?.songstats_ok ?? res?.connected ?? res?.ok ?? true);
      const text = res?.songstats_message || res?.message || res?.detail || res?.error || (ok ? "Songstats connection verified" : "Songstats test failed");
      testMsg = { ok, text }; toast(text, { kind: ok ? "ok" : "error" });
    } catch (err) { failMsg(err.message); } finally { draw(); }
  };
  const handleDisconnect = async (b) => {
    b.disabled = true; stopPolling(); waiting = false;
    try {
      const res = await api("songstats_disconnect");
      status = { ...status, ...(res && typeof res === "object" ? res : {}), songstats_configured: false, oauth_configured: false, api_key_configured: false, mode: "none" };
      testMsg = null; toast("Disconnected Songstats from Mac Keychain", { kind: "info" }); emitChange(status);
    } catch (err) { toast(err.message, { kind: "error" }); } finally { draw(); }
  };
  const handleSaveKey = async (b) => {
    const songstats_api_key = keyIn.value.trim();
    if (!songstats_api_key) return toast("Enter a Songstats API key first", { kind: "warn" });
    b.disabled = true; b.textContent = "Saving...";
    try {
      const res = await api("catalog_credentials_save", { songstats_api_key });
      keyIn.value = "";
      const hasCfg = typeof res?.songstats_configured === "boolean";
      status = { ...status, ...(res && typeof res === "object" ? res : {}), ...(hasCfg ? {} : { songstats_configured: true }), mode: status.oauth_configured ? "both" : "api_key", api_key_configured: true };
      showApiKey = false; testMsg = { ok: true, text: "API key saved" };
      toast("Saved Songstats API key to Mac Keychain", { kind: "ok" }); emitChange(status);
      if (status.songstats_configured) Promise.resolve(onConnected?.(status)).catch((e) => toast(e.message, { kind: "error" }));
    } catch (err) { failMsg(err.message); } finally { draw(); }
  };
  const pollTick = async () => {
    if (!host.isConnected) { stopPolling(); waiting = false; return; }
    if (pollBusy) return;
    if (++pollCount > 120) { stopPolling(); waiting = false; testMsg = { ok: false, text: "OAuth timed out" }; toast("Songstats OAuth timed out", { kind: "warn" }); draw(); return; }
    pollBusy = true;
    try {
      const st = await api("songstats_auth_status");
      if (!host.isConnected) { stopPolling(); waiting = false; return; }
      const stState = String(st?.state || "").toLowerCase();
      if ((st?.songstats_configured && !PENDING_STATES.has(stState)) || stState === "connected") {
        stopPolling(); waiting = false; status = { ...status, ...(st || {}), songstats_configured: true };
        testMsg = null; toast("Songstats MCP connected via macOS Keychain", { kind: "ok" }); emitChange(status); draw();
        syncMode();
        Promise.resolve(onConnected?.(status)).catch((e) => toast(e.message, { kind: "error" }));
      } else if (stState === "error" || stState === "failed") {
        stopPolling(); waiting = false; failMsg(st?.error || st?.message || "Songstats OAuth failed"); draw();
      } else if (stState === "cancelled" || stState === "canceled") {
        stopPolling(); waiting = false; testMsg = { ok: false, text: "Cancelled" }; toast("Songstats OAuth cancelled", { kind: "info" }); draw();
      }
    } catch (err) {
      if (!host.isConnected) { stopPolling(); waiting = false; }
      else if (pollCount >= 120) { stopPolling(); waiting = false; testMsg = { ok: false, text: err.message }; draw(); }
    } finally { pollBusy = false; }
  };
  const startOAuth = async () => {
    stopPolling(); waiting = true; testMsg = null; draw();
    try {
      const startRes = await api("songstats_connect_start");
      if (startRes?.ok === false) throw new Error(startRes.error || "Failed to start Songstats OAuth");
    } catch (err) { waiting = false; failMsg(err.message); draw(); return; }
    pollCount = 0; pollTimer = setInterval(pollTick, 1000);
  };
  const draw = () => {
    host.innerHTML = "";
    const conn = Boolean(status.songstats_configured);
    host.classList.toggle("is-compact", Boolean(compact));
    host.classList.toggle("is-connected", conn && !waiting);
    host.classList.toggle("is-waiting", waiting);
    const modeLabel = status.mode === "both" ? "Account + API Key" : (status.mode === "oauth" ? "Account Login" : (status.mode === "api_key" ? "API Key" : ""));
    const connText = modeLabel ? `Songstats: Connected (${modeLabel})` : "Songstats: Connected";
    const statusChip = el("span", { className: waiting ? "chip mono chip-warn" : `chip mono${conn ? " chip-camelot" : ""}` },
      waiting ? "Waiting for browser login..." : (conn ? connText : "Songstats: Not Connected"));
    const tipNode = helpTip("songstats_mcp");
    const testBadge = testMsg ? el("span", { className: `chip mono ${testMsg.ok ? "chip-camelot" : "chip-warn"}` }, testMsg.text) : null;
    const connectBtn = btn(waiting ? "Waiting for browser login..." : (status.oauth_configured ? "Reconnect Account ↗" : "Sign In with Songstats ↗"),
      conn ? "ghost-btn small-btn" : "primary-btn small-btn", startOAuth, { disabled: waiting });
    const testBtn = conn ? btn("Test Connection", "ghost-btn small-btn", () => handleTest(testBtn), { disabled: waiting }) : null;
    const disconnectBtn = conn ? btn("Disconnect", "ghost-btn small-btn", () => handleDisconnect(disconnectBtn), { disabled: waiting }) : null;
    const keyToggle = btn(showApiKey ? "Hide API Key" : "API Key...", "ghost-btn small-btn", () => { showApiKey = !showApiKey; draw(); });
    const btnList = [connectBtn, testBtn, disconnectBtn, keyToggle];
    if (compact) {
      host.appendChild(el("div", { className: "keychain-compact-bar" }, [el("div", { className: "pill-row" }, [statusChip, tipNode, testBadge]), el("div", { className: "row-actions" }, btnList)]));
    } else {
      host.append(
        el("div", { className: "section-header" }, [el("strong", { className: "field-caption" }, ["Songstats Account or API Key (Mac Keychain)", tipNode]), el("div", { className: "pill-row" }, [statusChip, testBadge])]),
        el("div", { className: "row-actions", style: { marginLeft: "0" } }, btnList)
      );
    }
    if (showApiKey) {
      const saveBtn = btn("Save Key", "primary-btn small-btn", () => handleSaveKey(saveBtn));
      host.appendChild(el("div", { className: "songstats-apikey-row" }, [keyIn, saveBtn]));
    }
  };

  draw();
  if (typeof fetch !== "undefined") syncMode();
  return host;
}

function parseHandle(rawUrl) {
  const raw = String(rawUrl || "").trim();
  if (!raw) return "";
  try {
    const u = new URL(/^https?:\/\//i.test(raw) ? raw : `https://${raw}`);
    if (u.hostname.toLowerCase().replace(/^(www|m)\./, "") !== "soundcloud.com") return "";
    const parts = u.pathname.split("/").filter(Boolean);
    if (parts.length < 2) return "";
    const handle = decodeURIComponent(parts[0]).replace(/^@+/, "").trim();
    return handle && !RESERVED_SC_PATHS.has(handle.toLowerCase()) ? `@${handle}` : "";
  } catch { return ""; }
}

function dedupeLinks(primary, extra = []) {
  const out = [], seen = new Set();
  for (const raw of [primary, ...(Array.isArray(extra) ? extra : [])]) {
    const s = String(raw || "").trim();
    if (s && !seen.has(s)) { seen.add(s); out.push(s); }
  }
  return out;
}

const cleanList = (primary, extra) => { const out = dedupeLinks(primary, extra); return out.length ? out : [""]; };

export function createMultiSoundCloudEditor({ primaryUrl = "", allUrls = [], getSearchQuery = null } = {}) {
  let urls = cleanList(primaryUrl, allUrls), rowInputs = [];
  const host = el("div", { className: "multi-sc-editor" });
  const syncInputs = () => rowInputs.map((inp) => inp.value);
  const getAll = () => dedupeLinks("", syncInputs());
  const getPrimary = () => getAll()[0] || "";

  const draw = ({ focusIdx = -1 } = {}) => {
    host.innerHTML = ""; rowInputs = [];
    const stacked = urls.length >= 2;
    const rows = urls.map((val, idx) => {
      const inp = el("input", { type: "url", className: "text-input", value: val || "", placeholder: "https://soundcloud.com/..." });
      rowInputs.push(inp);
      const actions = el("div", { className: "store-link-actions" });
      const refreshActions = () => {
        actions.innerHTML = "";
        const cur = inp.value.trim(), handle = parseHandle(cur);
        if (stacked && idx === 0) actions.appendChild(el("span", { className: "chip chip-accent mono" }, "Primary"));
        if (handle) actions.appendChild(el("span", { className: "chip mono sc-handle-chip" }, handle));
        if (cur) {
          actions.append(
            btn("Copy", "ghost-btn small-btn", () => copyUrlToClipboard(cur, "SoundCloud")),
            btn("↗", "ghost-btn small-btn", () => openExternalUrl(isHttpUrl(cur) ? cur : `https://${cur}`), { title: "Open SoundCloud", "aria-label": "Open SoundCloud" })
          );
        } else {
          const tpl = S.staticDefaults?.store_search_templates?.soundcloud || "https://soundcloud.com/search/sounds?q={query}";
          const q = typeof getSearchQuery === "function" ? getSearchQuery() : "";
          actions.appendChild(btn("Find ↗", "ghost-btn small-btn", () => openExternalUrl(tpl.replace("{query}", encodeURIComponent(String(q || "")))), { title: "Search SoundCloud" }));
        }
        if (idx === 0) actions.appendChild(btn("+ Add", "ghost-btn small-btn", () => { urls = [...syncInputs(), ""]; draw({ focusIdx: urls.length - 1 }); }));
        if (stacked && idx > 0) actions.appendChild(btn("↑ Primary", "ghost-btn small-btn", () => { urls = syncInputs(); const [picked] = urls.splice(idx, 1); urls.unshift(picked); draw({ focusIdx: 0 }); }, { title: "Move to Primary" }));
        if (stacked) actions.appendChild(btn("×", "ghost-btn small-btn", () => { urls = syncInputs(); urls.splice(idx, 1); if (!urls.length) urls = [""]; draw(); }, { title: "Remove link", "aria-label": "Remove link" }));
      };
      inp.addEventListener("input", refreshActions);
      inp.addEventListener("change", refreshActions);
      refreshActions();
      return el("div", { className: "multi-sc-row" }, [inp, actions]);
    });
    host.appendChild(stacked ? el("div", { className: "multi-sc-stack" }, rows) : rows[0]);
    if (focusIdx >= 0 && rowInputs[focusIdx]) rowInputs[focusIdx].focus();
  };

  draw();
  return {
    node: host, getPrimary, getAll,
    setLinks: (nextPrimary = "", nextAll = []) => { urls = Array.isArray(nextPrimary) ? cleanList("", nextPrimary) : cleanList(nextPrimary, nextAll); draw(); },
  };
}

export function createArtworkUrlRow(projectId) {
  const inp = el("input", { type: "url", className: "text-input", placeholder: "Or paste cover URL (https://...)" });
  const setBtn = btn("Set Cover URL", "ghost-btn small-btn", async () => {
    const val = inp.value.trim();
    if (!isHttpUrl(val)) return toast("Enter a valid http(s):// cover URL", { kind: "warn" });
    setBtn.disabled = true; setBtn.textContent = "Downloading...";
    try {
      await api("set_project_artwork", { project_id: projectId, source: val });
      inp.value = ""; toast("Cover artwork updated from URL", { kind: "ok" });
      Bus.emit("project:refresh", { projectId });
    } catch (err) { toast(err.message, { kind: "error" }); }
    finally { setBtn.disabled = false; setBtn.textContent = "Set Cover URL"; }
  });
  inp.addEventListener("keydown", (ev) => { if (ev.key === "Enter") { ev.preventDefault(); setBtn.click(); } });
  return el("div", { className: "artwork-url-row" }, [inp, setBtn]);
}

async function _executeFolderRename(projectId, newTitle) {
  try {
    const res = await api("rename_project_folder", { project_id: projectId, new_title: newTitle });
    const nextId = res?.project_id || projectId;
    if (Array.isArray(res?.projects)) S.projects = res.projects;
    if (S.player.projectId === projectId) {
      S.player.projectId = nextId;
      if (res?.detail?.title) S.player.projectTitle = res.detail.title;
      if (Array.isArray(res?.detail?.bounces)) S.player.bounces = res.detail.bounces;
      Bus.emit("playback:state", { ...S.player });
    }
    toast("Renamed project folder on disk", { kind: "ok" });
    Bus.emit("project:open", { projectId: nextId, tab: S.activeProjectTab || "metadata" });
    Bus.emit("filters:changed");
    return true;
  } catch (err) {
    toast(err.message || "Folder rename failed", { kind: "error" });
    return false;
  }
}

export async function promptDrawerFolderRename(detail) {
  if (!detail?.project_id) return;
  const curFolder = detail.song_folder_tilde || detail.project_dir_tilde || "—";
  const targetTitle = String(detail.title || "Untitled").trim() || "Untitled";
  const ok = await modal({
    title: "Rename Project Folder on Disk?",
    body: el("div", { className: "form-stack" }, [
      el("p", { className: "modal-copy" }, "Move the dedicated song and .als project folders on disk to match the current title while preserving Git history, bounces, and notes."),
      el("div", { className: "muted-meta" }, "Current folder:"),
      el("div", { className: "mono" }, curFolder),
      el("div", { className: "muted-meta" }, "Target title:"),
      el("div", { className: "mono" }, targetTitle),
    ]),
    buttons: [{ label: "Cancel", value: false }, { label: `Rename to "${targetTitle}"`, value: true, primary: true }],
  });
  if (ok) await _executeFolderRename(detail.project_id, detail.title);
}

export function createFolderRenameRow(detail, getTitleFn = null) {
  const folderPath = detail?.song_folder_tilde || detail?.project_dir_tilde || "";
  const prevTitles = Array.isArray(detail?.previous_titles) ? detail.previous_titles.map((t) => String(t || "").trim()).filter(Boolean) : [];
  const pathNodes = [
    el("span", { className: "mono" }, folderPath || "—"),
    detail?.folder_mismatch ? el("span", { className: "chip chip-warn" }, "Folder differs from Title") : null,
    ...prevTitles.map((t) => el("span", { className: "chip" }, `Formerly: ${t}`)),
  ];
  const bar = el("div", { className: "folder-sync-bar" }, [el("div", { className: "folder-sync-path" }, pathNodes)]);
  if (!detail?.folder_rename_available) return bar;

  const actions = el("div", { className: "folder-sync-actions" });
  let confirming = false, busy = false;
  const readTitle = () => {
    const raw = typeof getTitleFn === "function" ? getTitleFn() : detail.title;
    return String(raw ?? detail.title ?? "").trim() || String(detail.title || "Untitled").trim();
  };
  const drawActions = () => {
    actions.innerHTML = "";
    if (!confirming) {
      actions.appendChild(btn("Rename Folder on Disk", "ghost-btn small-btn", () => { confirming = true; drawActions(); }));
      return;
    }
    const confirmBtn = btn(busy ? "Renaming..." : `Confirm Rename to "${readTitle()}"`, "primary-btn small-btn", async () => {
      if (busy) return;
      busy = true; drawActions();
      const nextTitle = typeof getTitleFn === "function" ? getTitleFn() : detail.title;
      if (!(await _executeFolderRename(detail.project_id, nextTitle))) {
        busy = false;
        drawActions();
      }
    }, { disabled: busy });
    const cancelBtn = btn("Cancel", "ghost-btn small-btn", () => { confirming = false; drawActions(); }, { disabled: busy });
    actions.append(confirmBtn, cancelBtn);
  };
  drawActions();
  bar.appendChild(actions);
  return bar;
}
