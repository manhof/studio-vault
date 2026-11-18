/**
 * Multi-root kqueue Studio Watcher control center, CLI LaunchAgent adoption,
 * Watched-scoped Spotlight .als discovery inbox, and APFS zero-space Demo Exporter.
 */

import { api, el, fmtBytes } from "./api.js";
import { Bus } from "./bus.js";
import { helpTip } from "./help_tips.js";
import { S, statusMeta } from "./state.js";
import { toast } from "./toasts.js";

function syncProjectsAndWatcher(res) {
  if (res?.watcher) { S.watcher = res.watcher; Bus.emit("watcher:update", S.watcher); }
  if (res?.settings) { S.settings = res.settings; Bus.emit("settings:updated", S.settings); }
  if (Array.isArray(res?.discovery_items)) { S.discoveryItems = res.discovery_items; Bus.emit("discovery:update", S.discoveryItems); }
  if (Array.isArray(res?.projects)) {
    S.projects = res.projects;
    Bus.emit("project:refresh", { projects: S.projects, projectId: res.project_id || null });
  }
}

export async function renderWatcherDrawer(container) {
  if (!container) return;
  container.innerHTML = "";
  container.appendChild(el("p", { className: "muted-meta" }, "Loading Studio Watcher & Spotlight status..."));

  try {
    const [wStatus, pending] = await Promise.all([api("watcher_status"), api("discovery_list", { state: "pending" })]);
    S.watcher = wStatus || S.watcher;
    S.discoveryItems = Array.isArray(pending) ? pending : [];
    Bus.emit("watcher:update", S.watcher);
  } catch (err) { toast(`Watcher status warning: ${err.message}`, { kind: "warn" }); }

  container.innerHTML = "";
  const w = S.watcher || {};
  const roots = Array.isArray(w.watched_roots) ? w.watched_roots : (S.settings?.watched_library_dirs || []);
  const fdCount = Number(w.watched_fd_count ?? w.fd_count ?? 0);
  const launchd = w.launchd || {};
  const launchdRunning = Boolean(launchd.running || launchd.loaded || launchd.active);

  const enabledChk = el("input", {
    type: "checkbox", checked: Boolean(w.enabled ?? S.settings?.watcher_enabled ?? true),
    onChange: async () => {
      try {
        S.watcher = await api("watcher_toggle", { enabled: enabledChk.checked });
        Bus.emit("watcher:update", S.watcher);
        renderWatcherDrawer(container);
      } catch (err) { toast(err.message, { kind: "error" }); }
    },
  });

  const rootRows = roots.length
    ? roots.map((folder) => el("div", { className: "checklist-row" }, [
      el("span", { className: "mono checklist-text" }, folder),
      el("div", { className: "row-actions" }, [
        el("button", { type: "button", className: "ghost-btn small-btn", onClick: () => api("reveal_in_finder", { target_path: folder }) }, "Show"),
        el("button", {
          type: "button", className: "ghost-btn small-btn",
          onClick: async () => {
            try {
              const res = await api("watcher_remove_root", { folder });
              syncProjectsAndWatcher(res);
              toast(`Removed folder ${folder}`, { kind: "info" });
              renderWatcherDrawer(container);
            } catch (err) { toast(err.message, { kind: "error" }); }
          },
        }, "Remove"),
      ]),
    ]))
    : [el("p", { className: "empty-hint" }, "No music folders added yet. Add your main Ableton Projects folder below.")];

  const addRootBtn = el("button", {
    type: "button", className: "primary-btn small-btn",
    onClick: async () => {
      try {
        const picked = await api("choose_folder");
        if (!picked) return;
        const res = await api("watcher_add_root", { folder: picked });
        syncProjectsAndWatcher(res);
        toast(`Watching ${picked} (${res.scan?.scanned || 0} songs found)`, { kind: "ok" });
        renderWatcherDrawer(container);
      } catch (err) { toast(err.message, { kind: "error" }); }
    },
  }, "+ Add Studio Folder");

  const showLaunchd = Boolean(launchd.installed || launchdRunning);
  const launchdSection = showLaunchd ? el("section", { className: "panel-section" }, [
    el("div", { className: "section-header" }, [
      el("h3", {}, "Background Watcher Switch"),
      el("span", { className: `chip ${launchdRunning ? "chip-warn" : "chip-accent"}` },
        launchdRunning ? "External Watcher Active" : "Managed by Studio Vault"),
    ]),
    el("p", { className: "muted-meta" },
      launchdRunning ? "An older background helper is running separately. Click below to let Studio Vault handle folder watching directly." : "External helper installed (paused). Studio Vault handles watching directly."),
    launchdRunning ? el("button", {
      type: "button", className: "primary-btn small-btn",
      onClick: async () => {
        try {
          const res = await api("launchd_adopt");
          syncProjectsAndWatcher(res);
          toast("Switched folder watching to Studio Vault", { kind: "ok" });
          renderWatcherDrawer(container);
        } catch (err) { toast(err.message, { kind: "error" }); }
      },
    }, "Switch to Built-In Watcher") : null,
  ]) : null;

  const spot = w.spotlight || {};
  const hasWatched = roots.length > 0;
  const scopeLabel = spot.scope_mode === "watched" || hasWatched ? "Inside Your Studio Folders" : "Checking Common Music Folders";
  const scopeChip = el("span", { className: "chip chip-accent" }, scopeLabel);

  const spotEnabledChk = el("input", {
    type: "checkbox", checked: Boolean(S.settings?.spotlight_discovery_enabled ?? true),
    onChange: async () => {
      S.settings = await api("settings_update", { patch: { spotlight_discovery_enabled: spotEnabledChk.checked } });
      toast(`Spotlight discovery ${spotEnabledChk.checked ? "enabled" : "paused"}`, { kind: "info" });
    },
  });

  const policySel = el("select", {
    className: "select-input small-input",
    onChange: async () => {
      S.settings = await api("settings_update", { patch: { spotlight_default_policy: policySel.value } });
      toast(`Default discovery policy: ${policySel.value}`, { kind: "ok" });
    },
  }, [
    el("option", { value: "prompt", selected: (S.settings?.spotlight_default_policy || "prompt") === "prompt" }, "Prompt in Inbox"),
    el("option", { value: "auto_track", selected: S.settings?.spotlight_default_policy === "auto_track" }, "Auto-Track & Git Init"),
  ]);

  const dismissAllBtn = S.discoveryItems.length > 0 ? el("button", {
    type: "button", className: "ghost-btn small-btn",
    onClick: async () => {
      try {
        const res = await api("discovery_dismiss_all");
        syncProjectsAndWatcher(res);
        toast(`Dismissed ${res.dismissed_count || 0} pending item(s)`, { kind: "info" });
        renderWatcherDrawer(container);
      } catch (err) { toast(err.message, { kind: "error" }); }
    },
  }, `Dismiss All (${S.discoveryItems.length})`) : null;

  const scanMacBtn = el("button", {
    type: "button", className: "ghost-btn small-btn",
    onClick: async () => {
      scanMacBtn.disabled = true;
      scanMacBtn.textContent = "Scanning Spotlight...";
      try {
        S.discoveryItems = await api("discovery_scan_now");
        toast(`Spotlight scan complete (${S.discoveryItems.length} pending)`, { kind: "ok" });
        renderWatcherDrawer(container);
      } catch (err) { toast(err.message, { kind: "error" }); }
      finally { scanMacBtn.disabled = false; scanMacBtn.textContent = "Scan Mac Now"; }
    },
  }, "Scan Mac Now");

  const resolveDiscovery = async (item, action) => {
    try {
      const targetRoot = action === "move_and_track" ? (roots[0] || (await api("choose_folder"))) : null;
      if (action === "move_and_track" && !targetRoot) return;
      const res = await api("discovery_resolve", {
        als_path: item.als_path_raw || item.als_path_tilde, action, target_library_root: targetRoot,
      });
      syncProjectsAndWatcher(res);
      toast(`Resolved ${item.title_guess} (${action})`, { kind: "ok" });
      renderWatcherDrawer(container);
    } catch (err) { toast(err.message, { kind: "error" }); }
  };

  const ignoreFolder = async (item) => {
    try {
      const res = await api("discovery_ignore_folder", { folder: item.parent_dir_tilde });
      syncProjectsAndWatcher(res);
      toast(`Ignored folder ${res.ignored_folder || item.parent_dir_tilde}`, { kind: "info" });
      renderWatcherDrawer(container);
    } catch (err) { toast(err.message, { kind: "error" }); }
  };

  const MAX_INBOX_ROWS = 100;
  const visibleItems = S.discoveryItems.slice(0, MAX_INBOX_ROWS);
  const overflowBanner = S.discoveryItems.length > MAX_INBOX_ROWS
    ? el("p", { className: "muted-meta mono" }, `Showing first 100 of ${S.discoveryItems.length} pending items`)
    : null;

  const inboxRows = visibleItems.length
    ? visibleItems.map((item) => el("div", { className: "checklist-row" }, [
      el("div", { className: "form-stack", style: { flex: "1", minWidth: "0" } }, [
        el("strong", {}, item.title_guess || "Untitled .als"),
        el("span", { className: "muted-meta mono" }, item.als_path_tilde),
      ]),
      el("div", { className: "row-actions" }, [
        el("button", { type: "button", className: "primary-btn small-btn", onClick: () => resolveDiscovery(item, "track_in_place") }, "Keep Here & Track"),
        el("button", { type: "button", className: "ghost-btn small-btn", onClick: () => resolveDiscovery(item, "move_and_track") }, "Copy to Studio Folder"),
        el("button", { type: "button", className: "ghost-btn small-btn", onClick: () => resolveDiscovery(item, "ignore") }, "Skip"),
        el("button", {
          type: "button", className: "ghost-btn small-btn", title: `Always ignore ${item.parent_dir_tilde}`,
          onClick: () => ignoreFolder(item),
        }, "Ignore Folder"),
      ]),
    ]))
    : [el("p", { className: "empty-hint" }, "All caught up — no new untracked Ableton songs found.")];

  container.appendChild(el("div", { className: "drawer-stack" }, [
    el("section", { className: "panel-section" }, [
      el("div", { className: "section-header" }, [
        el("h3", { className: "field-caption" }, ["Automatic Backup & Folder Watching", helpTip("watcher_auto")]),
        el("span", { className: `chip ${w.running ? "chip-accent" : ""}` }, `${w.running ? "Active" : "Paused"} · ${roots.length} folder(s)`),
      ]),
      el("label", { className: "checkbox-inline" }, [enabledChk, "Automatically back up sessions when you hit Save & sync Finder tag colors"]),
      el("div", { className: "checklist-list" }, rootRows),
      addRootBtn,
    ]),
    launchdSection,
    el("section", { className: "panel-section" }, [
      el("div", { className: "section-header" }, [
        el("div", { className: "pill-row" }, [el("h3", { className: "field-caption" }, ["New Songs Inbox", helpTip("inbox_section")]), scopeChip]),
        el("div", { className: "row-actions" }, [dismissAllBtn, scanMacBtn]),
      ]),
      el("div", { className: "inline-form" }, [
        el("label", { className: "checkbox-inline" }, [
          spotEnabledChk,
          hasWatched ? "Look for new Ableton songs in your studio folders" : "Look for Ableton songs across your Music, Desktop & Downloads",
        ]),
        policySel,
      ]),
      el("h4", { className: "muted-meta" }, `Waiting to Be Added (${S.discoveryItems.length})`),
      overflowBanner,
      el("div", { className: "checklist-list" }, inboxRows),
    ]),
  ]));
}

export async function renderDemosDrawer(container) {
  if (!container) return;
  container.innerHTML = "";
  container.appendChild(el("p", { className: "muted-meta" }, "Scanning top unsigned bounces..."));

  let candidates = [];
  try { candidates = await api("export_demos_preview"); }
  catch (err) {
    container.innerHTML = "";
    container.appendChild(el("p", { className: "empty-hint" }, `Failed loading demo candidates: ${err.message}`));
    return;
  }

  const selectedIds = new Set(candidates.map((c) => c.project_id));
  const destIn = el("input", {
    type: "text", className: "text-input mono",
    value: S.settings?.demo_export_dir || "~/Downloads/Studio Vault Demos",
  });

  const renderBody = () => {
    container.innerHTML = "";
    const totalBytes = candidates.filter((c) => selectedIds.has(c.project_id)).reduce((acc, c) => acc + (c.file_size_bytes || 0), 0);

    const exportBtn = el("button", {
      type: "button", className: "primary-btn", disabled: selectedIds.size === 0,
      onClick: async () => {
        exportBtn.disabled = true;
        exportBtn.textContent = "Copying tracks...";
        try {
          const destDir = destIn.value.trim();
          if (destDir && destDir !== S.settings?.demo_export_dir) {
            S.settings = await api("settings_update", { patch: { demo_export_dir: destDir } });
          }
          const res = await api("export_demos_run", { project_ids: Array.from(selectedIds), dest_dir: destDir });
          toast(`Copied ${res.exported_count} demo(s) to ${res.dest_dir_tilde}`, {
            kind: "ok", actionLabel: "Open Folder",
            onAction: () => api("reveal_in_finder", { target_path: res.dest_dir_tilde }),
          });
        } catch (err) { toast(err.message, { kind: "error" }); }
        finally { exportBtn.disabled = false; exportBtn.textContent = `Copy Selected Demos (${selectedIds.size})`; }
      },
    }, `Copy Selected Demos (${selectedIds.size})`);

    const rows = candidates.length
      ? candidates.map((c) => {
        const meta = statusMeta(c.status);
        return el("label", { className: "checklist-row" }, [
          el("input", {
            type: "checkbox", checked: selectedIds.has(c.project_id),
            onChange: (ev) => {
              if (ev.target.checked) selectedIds.add(c.project_id); else selectedIds.delete(c.project_id);
              renderBody();
            },
          }),
          el("div", { className: "form-stack", style: { flex: "1", minWidth: "0" } }, [
            el("div", { className: "pill-row" }, [
              el("strong", {}, c.artist ? `${c.artist} - ${c.title}` : c.title),
              el("span", { className: "chip", style: { borderColor: meta.color } }, meta.label),
              el("span", { className: "chip mono" }, `${c.format} • ${fmtBytes(c.file_size_bytes)}`),
            ]),
            el("span", { className: "muted-meta mono" }, `${c.bounce_name} -> ${c.dest_filename}`),
          ]),
        ]);
      })
      : [el("p", { className: "empty-hint" }, "No eligible unsigned projects with indexed audio bounces found.")];

    container.appendChild(el("div", { className: "drawer-stack" }, [
      el("section", { className: "panel-section" }, [
        el("div", { className: "section-header" }, [el("h3", { className: "field-caption" }, ["Clean Sharing Folder", helpTip("demos_drawer")])]),
        el("p", { className: "muted-meta" }, "Copy your latest unsigned tracks to a clean folder to make it easier to share."),
        el("div", { className: "inline-form" }, [
          destIn,
          el("button", {
            type: "button", className: "ghost-btn small-btn",
            onClick: async () => {
              const picked = await api("choose_folder", { directory: destIn.value });
              if (picked) { destIn.value = picked; S.settings = await api("settings_update", { patch: { demo_export_dir: picked } }); }
            },
          }, "Choose Folder"),
        ]),
      ]),
      el("section", { className: "panel-section" }, [
        el("div", { className: "section-header" }, [
          el("h3", {}, `Unsigned Tracks (${selectedIds.size}/${candidates.length} · ${fmtBytes(totalBytes)})`),
          el("button", {
            type: "button", className: "ghost-btn small-btn",
            onClick: () => {
              if (selectedIds.size === candidates.length) selectedIds.clear();
              else candidates.forEach((c) => selectedIds.add(c.project_id));
              renderBody();
            },
          }, selectedIds.size === candidates.length ? "Deselect All" : "Select All"),
        ]),
        el("div", { className: "checklist-list" }, rows),
        exportBtn,
      ]),
    ]));
  };
  renderBody();
}
