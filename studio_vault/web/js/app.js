/**
 * Studio Vault bootstrap, Hub/Workspace router, Drawer coordinator, Drop bridge & Notice poller.
 */

import { openAboutModal } from "./about_modal.js";
import { api, el } from "./api.js";
import { openBatchReleaseLookupModal } from "./batch_lookup_modal.js";
import { changeProjectStatus, initBoard, renderWorkspaceView } from "./board.js";
import { Bus } from "./bus.js";
import { openCombineDuplicatesModal, refreshDuplicateBadge } from "./duplicate_merge_ui.js";
import { initFeedbackPanel, openQuickMarkerPopover, renderFeedbackTab } from "./feedback_panel.js";
import { applyFilters, initFilters, renderFilterBar } from "./filters.js";
import { renderGitTab } from "./git_and_doctor.js";
import { renderHelpGuideDrawer } from "./help_guide_ui.js";
import { helpTip } from "./help_tips.js";
import { initKeyboard } from "./keyboard.js";
import { renderMetadataTab } from "./metadata_editor.js";
import { openPlanMixModal } from "./mix_meta_ui.js";
import { closeMixLauncherPopover, openAlsOrMixPicker, renderDrawerPinnedMixes, renderMixesTab } from "./mix_launcher.js";
import { initPlayer, playProjectBounce, seekRelative, togglePlayPause } from "./player.js";
import { renderPromoTab } from "./promo_panel.js";
import { renderSettingsDrawer } from "./settings_and_logs.js";
import { promptDrawerFolderRename } from "./songstats_and_art_ui.js";
import { S, effectiveStatuses } from "./state.js";
import { applyThemeAndScale, renderAppearanceDrawer } from "./theme.js";
import { modal, toast } from "./toasts.js";
import { renderDemosDrawer, renderWatcherDrawer } from "./watcher_and_demos.js";
import { initWave } from "./wave.js";

const $ = (id) => document.getElementById(id);
const KIND_LABELS = { als_save: "Ableton .als", checkpoint: "Git Checkpoint", feedback: "Mix Feedback", note: "Track Note", status: "Status Change", bounce: "Audio Bounce" };
let pollBusy = false, dragDepth = 0;

function fmtRelativeTime(isoStr) {
  if (!isoStr) return "";
  const d = new Date(isoStr);
  if (Number.isNaN(d.getTime())) return String(isoStr).slice(0, 10);
  const s = Math.max(0, Math.floor((Date.now() - d.getTime()) / 1000));
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
  const days = Math.floor(s / 86400);
  return days < 14 ? `${days}d ago` : d.toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

function upsertProjectCard(card) {
  if (!card?.project_id) return;
  const idx = S.projects.findIndex((p) => p.project_id === card.project_id);
  if (idx >= 0) S.projects[idx] = card; else S.projects.unshift(card);
}

function updateFooter() {
  if ($("footer-hints")) {
    $("footer-hints").innerHTML = S.screen === "hub"
      ? "<span>Drop any Ableton folder to track</span><span><kbd>1</kbd> Board</span><span><kbd>2</kbd> Table</span><span><kbd>⌘+</kbd>/<kbd>⌘-</kbd> Zoom</span><span><kbd>H</kbd> Shortcuts</span>"
      : "<span><kbd>Space</kbd> Play/Pause</span><span><kbd>M</kbd> +Feedback</span><span><kbd>Z</kbd> Undo Move</span><span><kbd>/</kbd> Search</span><span><kbd>⌘+</kbd>/<kbd>⌘-</kbd> Zoom</span><span><kbd>Esc</kbd> Close</span>";
  }
  if ($("footer-status")) {
    const dirty = S.projects.filter((p) => p.dirty_git).length;
    $("footer-status").textContent = dirty > 0 ? `${S.projects.length} projects · ${dirty} pending Git sync` : `${S.projects.length} projects synced`;
  }
}

function updateTopbarAndHub() {
  if ($("app-version")) $("app-version").textContent = `v${S.version || "1.2.0"}`;
  const running = Boolean(S.watcher?.running);
  $("watcher-dot")?.classList.toggle("connected", running);
  if ($("watcher-label")) $("watcher-label").textContent = running ? "Folders Live" : "Folders Paused";

  const pendingCount = Array.isArray(S.discoveryItems) ? S.discoveryItems.length : 0;
  if ($("discovery-badge")) { $("discovery-badge").textContent = String(pendingCount); $("discovery-badge").hidden = pendingCount <= 0; }
  const dupN = Number(S.duplicateGroupsCount || 0);
  if ($("dup-badge")) { $("dup-badge").textContent = String(dupN); $("dup-badge").hidden = dupN <= 0; }

  const total = S.projects.length;
  const stageCount = effectiveStatuses().length || 10;
  const unsignedSet = new Set(effectiveStatuses().filter((s) => s.role === "unsigned").map((s) => s.key.toLowerCase()));
  const activeWip = S.projects.filter((p) => unsignedSet.has(String(p.status || "").toLowerCase())).length;
  const openMarkers = S.projects.reduce((acc, p) => acc + Number(p.open_feedback_count || 0), 0);

  const statsHost = $("hub-stats");
  if (statsHost) {
    statsHost.innerHTML = "";
    for (const [val, lbl] of [[total, "Songs in Vault"], [activeWip, "In Progress / Unsigned"], [openMarkers, "Open Mix Notes"], [pendingCount, "New Songs Found"]]) {
      statsHost.appendChild(el("div", { className: "stat-tile" }, [el("div", { className: "stat-value mono" }, String(val)), el("div", { className: "stat-label" }, lbl)]));
    }
  }
  if ($("hub-pipeline-summary")) {
    $("hub-pipeline-summary").textContent = total
      ? `${total} song(s) organized across ${stageCount} workflow stages with ${openMarkers} open mix note(s).`
      : "No music folders added yet. Add a folder or drop an Ableton project anywhere to begin.";
  }
  if ($("hub-watcher-summary")) {
    const roots = S.watcher?.watched_roots || [];
    $("hub-watcher-summary").textContent = roots.length
      ? `${running ? "Watching" : "Configured for"} ${roots.length} studio folder(s): ${roots.join(", ")}`
      : "No music folders added yet. Add your Ableton folder to save backups automatically.";
  }
  updateFooter();
}

function syncBoardUI() {
  applyFilters();
  if (S.screen === "workspace") { renderFilterBar(); renderWorkspaceView(); }
  updateTopbarAndHub();
}

export function switchScreen(screen, viewMode = null) {
  if (viewMode) S.viewMode = viewMode;
  S.screen = screen;
  const isHub = screen === "hub";
  $("screen-hub")?.toggleAttribute("hidden", !isHub);
  $("screen-workspace")?.toggleAttribute("hidden", isHub);
  $("view-switcher")?.toggleAttribute("hidden", isHub);
  for (const [id, mode] of [["btn-view-board", "board"], ["btn-view-table", "table"], ["btn-view-feedback", "feedback"]]) {
    $(id)?.classList.toggle("active", S.viewMode === mode);
  }
  syncBoardUI();
}

export function closeAllDrawers() {
  closeMixLauncherPopover();
  S.activeDrawer = null;
  for (const id of ["project-drawer", "aux-drawer", "drawer-backdrop"]) $(id)?.setAttribute("hidden", "");
}

function switchProjectTab(tab) {
  S.activeProjectTab = tab || "feedback";
  document.querySelectorAll("#proj-drawer-tabs button[data-tab]").forEach((b) => b.classList.toggle("active", b.dataset.tab === S.activeProjectTab));
  for (const key of ["feedback", "metadata", "git", "mixes", "promo"]) { if ($(`tab-${key}`)) $(`tab-${key}`).hidden = key !== S.activeProjectTab; }
}

function renderLatestChangeBanner(detail) {
  const banner = $("proj-latest-change");
  if (!banner) return;
  const lc = detail?.latest_change;
  if (!lc || (!lc.headline && !lc.summary)) { banner.hidden = true; return; }
  banner.hidden = false;
  banner.innerHTML = "";
  const canDiff = Boolean((detail.commits && detail.commits.length > 0) || lc.last_als_commit || detail.dirty_git);
  const diffBtn = canDiff ? el("button", { type: "button", className: "ghost-btn small-btn", onClick: () => { switchProjectTab("git"); Bus.emit("git:inspect-commit", { projectId: detail.project_id, commitHash: lc.last_als_commit || detail.commits?.[0]?.commit_hash || null, dirtyGit: Boolean(detail.dirty_git) }); } }, "View Diff →") : null;
  const relTs = fmtRelativeTime(lc.timestamp), alsTs = fmtRelativeTime(lc.last_als_timestamp);
  banner.append(
    el("div", { className: "latest-change-head" }, [el("div", { className: "latest-change-meta" }, [el("span", { className: "chip chip-accent" }, KIND_LABELS[lc.kind] || "Latest Change"), relTs ? el("span", { className: "mono" }, relTs) : null]), diffBtn]),
    el("p", { className: "latest-change-headline" }, lc.headline || lc.summary)
  );
  if (Array.isArray(lc.bullets) && lc.bullets.length) banner.appendChild(el("ul", { className: "latest-change-bullets" }, lc.bullets.slice(0, 3).map((b) => el("li", {}, b))));
  if (lc.kind !== "als_save" && lc.last_als_summary) {
    banner.appendChild(el("div", { className: "latest-als-sub" }, [el("span", {}, `Last Ableton .als change: ${lc.last_als_summary}`), alsTs ? el("span", { className: "mono" }, alsTs) : null]));
  }
}

function renderProjectDrawerContents(detail, { skipFocusedMetadata = false } = {}) {
  if ($("proj-drawer-title")) $("proj-drawer-title").textContent = detail.title || "Untitled";
  if ($("btn-open-ableton")) $("btn-open-ableton").textContent = detail.pinned_mixes?.length >= 2 ? `Open in Ableton (${detail.pinned_mixes.length}) ▾` : "Open in Ableton";
  const statusSel = $("proj-drawer-status-select");
  if (statusSel) {
    statusSel.innerHTML = "";
    for (const st of effectiveStatuses()) statusSel.appendChild(el("option", { value: st.key, selected: detail.status === st.key }, st.label));
  }
  if ($("btn-rename-folder")) $("btn-rename-folder").hidden = !(detail.folder_rename_available && detail.folder_mismatch);
  if ($("btn-commit-dirty")) $("btn-commit-dirty").hidden = !detail.dirty_git;
  renderDrawerPinnedMixes($("proj-pinned-mixes"), detail);
  renderLatestChangeBanner(detail);
  renderFeedbackTab($("tab-feedback"), detail);
  const metaHost = $("tab-metadata");
  if (!(skipFocusedMetadata && metaHost?.contains(document.activeElement))) renderMetadataTab(metaHost, detail);
  renderGitTab($("tab-git"), detail); renderMixesTab($("tab-mixes"), detail); renderPromoTab($("tab-promo"), detail);
}

export async function openProjectDrawer(projectId, tab = null) {
  if (!projectId) return;
  try {
    const detail = await api("get_project_detail", { project_id: projectId });
    Object.assign(S, { activeProjectId: projectId, activeDetail: detail, activeDrawer: "project" });
    upsertProjectCard(detail.card);
    syncBoardUI();
    $("aux-drawer")?.setAttribute("hidden", "");
    $("drawer-backdrop")?.removeAttribute("hidden");
    $("project-drawer")?.removeAttribute("hidden");
    renderProjectDrawerContents(detail);
    switchProjectTab(tab || S.activeProjectTab || "feedback");
  } catch (err) { toast(`Could not load project: ${err.message}`, { kind: "error" }); }
}

export function openAuxDrawer(kind, opts = {}) {
  const aux = $("aux-drawer"), body = $("aux-drawer-body");
  if (!aux || !body) return;
  S.activeDrawer = kind;
  $("project-drawer")?.setAttribute("hidden", "");
  $("drawer-backdrop")?.removeAttribute("hidden");
  aux.hidden = false;
  body.innerHTML = "";
  const demoTitle = opts?.mode === "signed_unreleased" ? "Share Signed Promos" : "Share Demos & Promos";
  const titles = { watcher: "Studio Folders & Inbox", demos: demoTitle, appearance: "Colors & Text Size", settings: "Settings", help: "Help & User Guide" };
  if ($("aux-drawer-title")) $("aux-drawer-title").textContent = titles[kind] || "Studio Vault";
  const renderers = { watcher: renderWatcherDrawer, demos: renderDemosDrawer, appearance: renderAppearanceDrawer, settings: renderSettingsDrawer, help: renderHelpGuideDrawer };
  renderers[kind]?.(body, opts);
}

async function refreshProjectAndBoard(payload = {}) {
  const pid = payload?.projectId || payload?.project_id || S.activeProjectId;
  try {
    if (Array.isArray(payload?.projects)) S.projects = payload.projects;
    if (pid) {
      const detail = payload?.detail || (await api("get_project_detail", { project_id: pid }));
      upsertProjectCard(detail?.card);
      if (S.activeProjectId === pid && S.activeDrawer === "project") {
        S.activeDetail = detail;
        renderProjectDrawerContents(detail, { skipFocusedMetadata: true });
      }
      if (S.player.projectId === pid && Array.isArray(detail?.markers)) {
        S.player.markers = detail.markers;
        Bus.emit("wave:pins-refresh", { markers: detail.markers });
      }
    } else if (!payload?.projects) S.projects = await api("list_projects");
    syncBoardUI();
  } catch (err) { console.warn("[app] Refresh warning:", err); }
}

async function handleAddStudioFolder() {
  let folder = await api("choose_folder").catch(() => null);
  if (!folder) {
    const inp = el("input", { type: "text", className: "set-input mono", placeholder: "~/Music/Ableton" });
    const ok = await modal({ title: "Add Watched Studio Folder", body: el("div", { className: "form-stack" }, [el("span", { className: "field-label" }, "Folder Path (~ supported)"), inp]), buttons: [{ label: "Cancel", value: false }, { label: "Add & Scan", value: true, primary: true }] });
    if (!ok || !inp.value.trim()) return;
    folder = inp.value.trim();
  }
  try {
    const res = await api("watcher_add_root", { folder });
    if (res.watcher) S.watcher = res.watcher;
    if (res.settings) S.settings = res.settings;
    if (Array.isArray(res.projects)) S.projects = res.projects;
    toast(`Indexed ${res.scan?.scanned ?? 0} project(s) from ${folder}`, { kind: "ok" });
    syncBoardUI();
  } catch (err) { toast(`Add folder failed: ${err.message}`, { kind: "error" }); }
}

async function handleDroppedPaths(paths) {
  $("drop-overlay")?.setAttribute("hidden", "");
  dragDepth = 0;
  if (!Array.isArray(paths) || !paths.length) return;
  try {
    const res = await api("handle_dropped_paths", { paths, active_project_id: S.activeProjectId || S.player.projectId || null });
    if (Array.isArray(res.projects)) S.projects = res.projects;
    if (res.tracked_projects?.length) {
      toast(`Tracked ${res.tracked_projects.length} Ableton project(s)`, { kind: "ok" });
      await openProjectDrawer(res.tracked_projects[0], "metadata");
    }
    if (res.imported_bounces?.length || res.updated_artwork?.length) {
      toast(res.imported_bounces?.length ? `Imported ${res.imported_bounces.length} bounce(s)` : "Updated cover artwork", { kind: "ok" });
      await refreshProjectAndBoard({ projectId: S.activeProjectId || S.player.projectId });
    }
    for (const sk of res.skipped || []) toast(`${sk.path}: ${sk.reason}`, { kind: "warn" });
    syncBoardUI();
  } catch (err) { toast(`Drop failed: ${err.message}`, { kind: "error" }); }
}

async function pollNoticesTick() {
  if (pollBusy) return;
  pollBusy = true;
  try {
    const notices = await api("poll_notices");
    if (Array.isArray(notices) && notices.length) {
      let needWatcher = false;
      for (const n of notices) {
        toast(n.title ? `${n.title}: ${n.message}` : n.message, { kind: ["ok", "warn", "error"].includes(n.kind) ? n.kind : "info" });
        if (n.kind === "watcher" || n.kind === "discovery") needWatcher = true;
        if (n.project_id && n.project_id === S.activeProjectId && S.activeDrawer === "project") await refreshProjectAndBoard({ projectId: n.project_id });
      }
      if (needWatcher) {
        S.watcher = await api("watcher_status").catch(() => S.watcher);
        S.discoveryItems = await api("discovery_list", { state: "pending" }).catch(() => S.discoveryItems);
      }
      S.projects = await api("list_projects").catch(() => S.projects);
      syncBoardUI();
    }
  } catch (_err) { /* retry next tick */ } finally { pollBusy = false; }
}

function bindShellEvents() {
  const goHome = async () => { closeAllDrawers(); await api("close_session").catch(() => {}); switchScreen("hub"); };
  $("btn-home")?.addEventListener("click", goHome);
  $("brand-lockup")?.addEventListener("click", goHome);
  $("app-version")?.addEventListener("click", (e) => { e.stopPropagation(); openAboutModal(); });
  $("brand-lockup")?.addEventListener("keydown", (e) => { if (e.key === "Enter") goHome(); });
  for (const [id, mode] of [["btn-enter-board", "board"], ["btn-enter-table", "table"], ["btn-view-board", "board"], ["btn-view-table", "table"], ["btn-view-feedback", "feedback"]]) $(id)?.addEventListener("click", () => switchScreen("workspace", mode));
  for (const [id, drawer] of [["btn-watcher-pill", "watcher"], ["btn-hub-watcher", "watcher"], ["btn-demos-open", "demos"], ["btn-hub-demos", "demos"], ["btn-appearance", "appearance"], ["btn-settings", "settings"], ["btn-shortcuts", "help"]]) $(id)?.addEventListener("click", () => openAuxDrawer(drawer));
  for (const [id, fn] of [["btn-batch-pull", openBatchReleaseLookupModal], ["btn-hub-batch-pull", openBatchReleaseLookupModal], ["btn-combine-dups", () => openCombineDuplicatesModal()], ["btn-hub-promos", () => openAuxDrawer("demos", { mode: "signed_unreleased" })], ["btn-plan-mix", () => openPlanMixModal((d) => { upsertProjectCard(d.card); syncBoardUI(); openProjectDrawer(d.project_id, "metadata"); })]]) $(id)?.addEventListener("click", fn);
  $("btn-hub-add-folder")?.addEventListener("click", handleAddStudioFolder);
  $("btn-scan-now")?.addEventListener("click", async () => {
    toast("Scanning studio library...", { kind: "info", ttl: 1800 });
    try {
      const res = await api("scan_library", { force: false });
      S.projects = res.projects || S.projects;
      if (typeof res.duplicate_count === "number") S.duplicateGroupsCount = res.duplicate_count;
      S.discoveryItems = await api("discovery_list", { state: "pending" }).catch(() => S.discoveryItems);
      syncBoardUI();
    } catch (err) { toast(`Rescan failed: ${err.message}`, { kind: "error" }); }
  });
  for (const id of ["drawer-backdrop", "btn-close-project-drawer", "btn-close-aux-drawer"]) $(id)?.addEventListener("click", closeAllDrawers);
  $("proj-drawer-status-select")?.addEventListener("change", (ev) => { if (S.activeProjectId) changeProjectStatus(S.activeProjectId, ev.target.value); });
  $("btn-open-ableton")?.addEventListener("click", (ev) => { if (S.activeProjectId) openAlsOrMixPicker(ev, { projectId: S.activeProjectId, pinnedMixes: S.activeDetail?.pinned_mixes || S.activeDetail?.card?.pinned_mixes || [], activeAls: S.activeDetail?.als_file || "" }); });
  $("btn-reveal-finder")?.addEventListener("click", () => { const t = S.activeDetail?.song_folder_tilde || S.activeDetail?.project_dir_tilde; if (t) api("reveal_in_finder", { target_path: t }).catch((e) => toast(e.message, { kind: "error" })); });
  $("btn-rename-folder")?.addEventListener("click", () => S.activeDetail && promptDrawerFolderRename(S.activeDetail));
  $("btn-commit-dirty")?.addEventListener("click", async () => {
    if (!S.activeProjectId) return;
    try { const res = await api("git_commit_now", { project_id: S.activeProjectId, message: "Studio checkpoint" }); toast(res.subject || "Committed changes", { kind: "ok" }); await refreshProjectAndBoard({ projectId: S.activeProjectId }); }
    catch (err) { toast(err.message, { kind: "error" }); }
  });
  $("proj-drawer-tabs")?.addEventListener("click", (ev) => { const btn = ev.target?.closest?.("button[data-tab]"); if (btn) switchProjectTab(btn.dataset.tab); });
  window.__vaultHandleDrop = handleDroppedPaths;
  window.addEventListener("dragenter", (ev) => { if (Array.from(ev.dataTransfer?.types || []).includes("Files")) { dragDepth += 1; $("drop-overlay")?.removeAttribute("hidden"); } });
  window.addEventListener("dragleave", (ev) => { if (Array.from(ev.dataTransfer?.types || []).includes("Files") && --dragDepth <= 0) { dragDepth = 0; $("drop-overlay")?.setAttribute("hidden", ""); } });
  window.addEventListener("drop", () => { dragDepth = 0; $("drop-overlay")?.setAttribute("hidden", ""); });
}

async function bootstrap() {
  document.querySelectorAll("[data-help-tip]").forEach((slot) => { slot.replaceWith(helpTip(slot.dataset.helpTip)); });
  applyThemeAndScale(S.settings, S.staticDefaults);
  bindShellEvents(); initBoard(); initKeyboard(); initWave(); initPlayer(); initFeedbackPanel();
  for (const ev of ["project:open", "project:selected"]) Bus.on(ev, ({ projectId, project_id, tab } = {}) => openProjectDrawer(projectId || project_id, tab));
  Bus.on("project:refresh", refreshProjectAndBoard);
  Bus.on("projects:refresh", refreshProjectAndBoard);
  Bus.on("projects:reload", () => { refreshProjectAndBoard({}); refreshDuplicateBadge(); });
  Bus.on("watcher:update", (st) => { if (st) { S.watcher = st; updateTopbarAndHub(); } });
  Bus.on("discovery:update", (items) => { if (Array.isArray(items)) { S.discoveryItems = items; updateTopbarAndHub(); } });
  Bus.on("settings:updated", (cfg) => { if (cfg) { S.settings = cfg; applyThemeAndScale(S.settings, S.staticDefaults); updateTopbarAndHub(); } });
  Bus.on("view:switch", ({ view }) => switchScreen("workspace", view));
  Bus.on("screen:workspace", () => { if (S.screen !== "workspace") switchScreen("workspace", S.viewMode); });
  Bus.on("drawer:close", closeAllDrawers);
  Bus.on("drawer:open", ({ drawer }) => openAuxDrawer(drawer));
  Bus.on("filters:changed", () => { renderFilterBar(); if (S.screen === "workspace") renderWorkspaceView(); updateFooter(); });
  Bus.on("stats:refresh", updateTopbarAndHub);
  Bus.on("playback:state", () => { if ($("player-monogram")) $("player-monogram").textContent = (S.player.projectTitle || "SV").slice(0, 2).toUpperCase(); });
  try {
    const boot = await api("bootstrap_state");
    Object.assign(S, {
      version: boot.version || S.version, appName: boot.app_name || S.appName, settings: boot.settings || {}, viewMode: boot.settings?.default_view_mode || S.viewMode,
      staticDefaults: boot.static_defaults || S.staticDefaults, projects: Array.isArray(boot.projects) ? boot.projects : [],
      watcher: boot.watcher || S.watcher, discoveryItems: Array.isArray(boot.discovery_items) ? boot.discovery_items : [],
      scanning: Boolean(boot.scanning), duplicateGroupsCount: Number(boot.duplicate_count || 0),
    });
    applyThemeAndScale(S.settings, S.staticDefaults);
  } catch (err) { toast(`Bootstrap error: ${err.message}`, { kind: "error" }); }
  initFilters(); switchScreen("hub"); window.setInterval(pollNoticesTick, 2000);
}

bootstrap();
export { playProjectBounce, togglePlayPause, seekRelative, openQuickMarkerPopover };
