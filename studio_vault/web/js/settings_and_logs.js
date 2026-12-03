/**
 * Studio Vault Settings drawer with General & Advanced tabs, workflow status editor,
 * music service connections, storage diagnostics, and activity/error log viewer.
 */

import { openAboutModal } from "./about_modal.js";
import { api, el, fmtBytes } from "./api.js";
import { renderKeychainQuickCard } from "./batch_lookup_modal.js";
import { Bus } from "./bus.js";
import { helpTip } from "./help_tips.js";
import { renderMaintenanceActions } from "./library_maintenance.js";
import { renderLocalApiSection } from "./local_api_ui.js";
import { renderSongstatsConnectBar } from "./songstats_and_art_ui.js";
import { S } from "./state.js";
import { renderStatusEditorSection } from "./status_editor_ui.js";
import { toast } from "./toasts.js";

let activeSettingsTab = "general";

async function copyClipboard(text) {
  if (navigator.clipboard?.writeText) { await navigator.clipboard.writeText(text); return; }
  const ta = el("textarea", { value: text, style: { position: "fixed", opacity: "0" } });
  document.body.appendChild(ta); ta.select(); document.execCommand("copy"); ta.remove();
}

function renderDbCard(host, stats) {
  host.innerHTML = "";
  if (!stats) return;
  const counts = stats.table_counts || {};
  const countPills = Object.entries(counts).map(([tbl, cnt]) => el("span", { className: "chip mono" }, `${tbl}: ${cnt}`));
  host.appendChild(el("div", { className: "card-subtle form-stack" }, [
    el("div", { className: "muted-meta mono" },
      `File: ${stats.db_path} • Size: ${fmtBytes(stats.total_size_bytes)} • Reclaimable pages: ${stats.freelist_count}`),
    el("div", { className: "pill-row" }, countPills),
  ]));
}

function renderLogEntries(host, logs) {
  host.innerHTML = "";
  if (!logs.length) {
    host.appendChild(el("p", { className: "empty-hint" }, "No log entries recorded at this filter level."));
    return;
  }
  for (const row of logs) {
    const lvl = (row.level || "INFO").toUpperCase();
    const rowChildren = [
      el("div", { className: "pill-row" }, [
        el("span", { className: `chip log-${lvl.toLowerCase()}` }, lvl),
        el("span", { className: "mono muted-meta" }, String(row.created_at || "").slice(0, 19).replace("T", " ")),
        el("span", { className: "mono muted-meta" }, row.module || ""),
      ]),
      el("div", { className: "log-msg" }, row.message || ""),
    ];
    if (row.traceback || row.exception_type) {
      rowChildren.push(el("details", { className: "log-details" }, [
        el("summary", { className: "mono muted-meta" }, row.exception_type || "Details"),
        el("pre", { className: "log-pre mono" }, row.traceback || row.exception_type),
      ]));
    }
    host.appendChild(el("div", { className: "card-subtle form-stack" }, rowChildren));
  }
}

export async function renderSettingsDrawer(container) {
  if (!container) return;
  container.innerHTML = "";
  container.appendChild(el("p", { className: "muted-meta" }, "Loading settings..."));

  let logLevel = "all", currentLogs = [], dbStats = null, localApiStatus = null;
  let credStatus = { songstats_configured: false, spotify_configured: false, odesli_configured: false };

  try {
    const [freshSettings, stats, logs, creds, apiSt] = await Promise.all([
      api("settings_get"),
      api("db_diagnostics"),
      api("logs_list", { limit: 200, level: "all" }),
      api("catalog_credentials_status").catch(() => ({})),
      api("local_api_status").catch(() => null),
    ]);
    S.settings = freshSettings || S.settings;
    dbStats = stats;
    currentLogs = Array.isArray(logs) ? logs : [];
    credStatus = { ...credStatus, ...(creds || {}) };
    localApiStatus = apiSt;
  } catch (err) {
    toast(`Settings load warning: ${err.message}`, { kind: "warn" });
  }

  container.innerHTML = "";
  const extDirs = [...(S.settings?.external_bounce_dirs || [])];
  const extHost = el("div", { className: "checklist-list" });
  const redrawExtDirs = () => {
    extHost.innerHTML = "";
    if (!extDirs.length) {
      extHost.appendChild(el("p", { className: "empty-hint" }, "No extra bounce folders added yet."));
      return;
    }
    extDirs.forEach((folder, idx) => {
      extHost.appendChild(el("div", { className: "checklist-row" }, [
        el("span", { className: "mono checklist-text" }, folder),
        el("button", {
          type: "button", className: "ghost-btn small-btn",
          onClick: async () => {
            extDirs.splice(idx, 1);
            S.settings = await api("settings_update", { patch: { external_bounce_dirs: extDirs } });
            redrawExtDirs();
            toast("Removed extra bounce folder", { kind: "info" });
          },
        }, "Remove"),
      ]));
    });
  };
  redrawExtDirs();

  const addExtBtn = el("button", {
    type: "button", className: "ghost-btn small-btn",
    onClick: async () => {
      const picked = await api("choose_folder");
      if (!picked || extDirs.includes(picked)) return;
      extDirs.push(picked);
      S.settings = await api("settings_update", { patch: { external_bounce_dirs: extDirs } });
      redrawExtDirs();
      toast(`Added bounce folder: ${picked}`, { kind: "ok" });
    },
  }, "+ Add Bounce Folder");

  const primaryArtistIn = el("input", { type: "text", className: "text-input", placeholder: "Your main artist or DJ name", value: S.settings?.primary_artist || "" });
  const aliasesIn = el("input", { type: "text", className: "text-input", placeholder: "Optional side projects (comma-separated)", value: (S.settings?.primary_artist_aliases || []).join(", ") });
  const scProfileIn = el("input", { type: "url", className: "text-input", placeholder: "https://soundcloud.com/your-name", value: S.settings?.soundcloud_profile_url || "" });
  const bcProfilesIn = el("input", { type: "text", className: "text-input", placeholder: "https://your-name.bandcamp.com/music", value: (S.settings?.bandcamp_profile_urls || []).join(", ") });
  const appPathIn = el("input", { type: "text", className: "text-input mono", value: S.settings?.ableton_app_path || "/Applications/Ableton Live 12 Suite.app" });
  const debounceIn = el("input", { type: "number", min: "1", max: "300", step: "1", className: "text-input mono small-input", value: S.settings?.git_note_debounce_sec ?? 15 });
  const defaultViewSel = el("select", { className: "select-input" }, [
    ["board", "Visual Board"], ["table", "Simple List"], ["feedback", "Mix Notes Queue"],
  ].map(([val, lbl]) => el("option", { value: val, selected: (S.settings?.default_view_mode || "board") === val }, lbl)));
  const pauseHotkeyChk = el("input", { type: "checkbox", checked: Boolean(S.settings?.pause_on_marker_hotkey) });
  const checkUpdatesChk = el("input", { type: "checkbox", checked: Boolean(S.settings?.check_for_updates) });

  const savePrefs = async (extraPatch = {}, msg = "Preferences saved") => {
    try {
      S.settings = await api("settings_update", {
        patch: {
          primary_artist: primaryArtistIn.value.trim(),
          primary_artist_aliases: aliasesIn.value.split(",").map((s) => s.trim()).filter(Boolean),
          soundcloud_profile_url: scProfileIn.value.trim(),
          bandcamp_profile_urls: bcProfilesIn.value.split(",").map((s) => s.trim()).filter(Boolean),
          ableton_app_path: appPathIn.value.trim(),
          default_view_mode: defaultViewSel.value,
          pause_on_marker_hotkey: pauseHotkeyChk.checked,
          check_for_updates: checkUpdatesChk.checked,
          ...extraPatch,
        },
      });
      Bus.emit("settings:updated", S.settings);
      Bus.emit("projects:reload");
      toast(msg, { kind: "ok" });
    } catch (err) { toast(err.message, { kind: "error" }); }
  };

  const savePrefsForm = el("form", {
    className: "form-stack",
    onSubmit: (ev) => { ev.preventDefault(); savePrefs(); },
  }, [
    el("label", { className: "field-label" }, ["Your Artist Name", primaryArtistIn]),
    el("label", { className: "field-label" }, ["Other Artist Names / Aliases (comma-separated)", aliasesIn]),
    el("label", { className: "field-label" }, ["SoundCloud Profile URL", scProfileIn]),
    el("label", { className: "field-label" }, ["Bandcamp Artist or Label URLs (comma-separated)", bcProfilesIn]),
    el("label", { className: "field-label" }, ["Default Songs View", defaultViewSel]),
    el("label", { className: "field-label" }, ["Ableton Live App Location", appPathIn]),
    el("label", { className: "checkbox-inline" }, [pauseHotkeyChk, "Pause music automatically when pressing M to add a note"]),
    el("label", { className: "checkbox-inline" }, [checkUpdatesChk, "Check GitHub Releases for updates automatically at startup (opt-in)"]),
    el("button", { type: "submit", className: "primary-btn small-btn" }, "Save Preferences"),
  ]);

  const timingForm = el("form", {
    className: "inline-form",
    onSubmit: (ev) => {
      ev.preventDefault();
      savePrefs({ git_note_debounce_sec: Math.max(1, Number(debounceIn.value) || 15) }, "Auto-save timing updated");
    },
  }, [
    el("label", { className: "field-label" }, ["Auto-save delay after editing notes or info (seconds)", debounceIn]),
    el("button", { type: "submit", className: "ghost-btn small-btn" }, "Save Timing"),
  ]);

  const dbHost = el("div", {});
  renderDbCard(dbHost, dbStats);
  const vacuumBtn = el("button", {
    type: "button", className: "ghost-btn small-btn",
    onClick: async () => {
      vacuumBtn.disabled = true; vacuumBtn.textContent = "Optimizing...";
      try {
        dbStats = await api("db_vacuum");
        renderDbCard(dbHost, dbStats);
        toast("Database optimized", { kind: "ok" });
      } catch (err) { toast(err.message, { kind: "error" }); }
      finally { vacuumBtn.disabled = false; vacuumBtn.textContent = "Optimize Database"; }
    },
  }, "Optimize Database");

  const logHost = el("div", { className: "log-list form-stack" });
  renderLogEntries(logHost, currentLogs);
  const levelSel = el("select", {
    className: "select-input small-input",
    onChange: async () => {
      logLevel = levelSel.value;
      currentLogs = await api("logs_list", { limit: 200, level: logLevel });
      renderLogEntries(logHost, currentLogs);
    },
  }, ["all", "INFO", "WARNING", "ERROR"].map((lvl) =>
    el("option", { value: lvl, selected: lvl === logLevel }, lvl === "all" ? "All Levels" : lvl)
  ));

  const presetKey = S.settings?.theme_preset || "high_contrast_dark";
  const presetLabel = Object.keys(S.settings?.custom_colors || {}).length
    ? "Custom Colors"
    : S.staticDefaults?.theme_presets?.[presetKey]?.label || presetKey;

  const generalPane = el("div", { className: "drawer-stack", hidden: activeSettingsTab !== "general" }, [
    el("section", { className: "panel-section" }, [
      el("div", { className: "section-header" }, [
        el("h3", {}, "Colors & Text Size"),
        el("button", { type: "button", className: "ghost-btn small-btn", onClick: () => Bus.emit("drawer:open", { drawer: "appearance" }) }, "Customize Appearance"),
      ]),
      el("div", { className: "pill-row" }, [
        el("span", { className: "chip mono" }, `Text Size: ${S.settings?.base_font_px || 16}px`),
        el("span", { className: "chip" }, `Theme: ${presetLabel}`),
      ]),
    ]),
    renderStatusEditorSection(),
    el("section", { className: "panel-section" }, [
      el("h3", {}, "Artist Profile & Preferences"),
      savePrefsForm,
    ]),
    el("section", { className: "panel-section" }, [
      el("div", { className: "section-header" }, [el("h3", { className: "field-caption" }, ["Extra Bounce Folders", helpTip("external_bounces")])]),
      extHost, addExtBtn,
    ]),
    el("section", { className: "panel-section" }, [
      el("h3", {}, "Music Store Accounts & Keys"),
      renderSongstatsConnectBar(credStatus),
      renderKeychainQuickCard(credStatus),
    ]),
    el("section", { className: "panel-section" }, [
      el("div", { className: "section-header" }, [el("h3", { className: "field-caption" }, ["Library Cleanup Tools", helpTip("cleanup_tools")])]),
      renderMaintenanceActions(),
    ]),
    el("section", { className: "panel-section" }, [
      el("div", { className: "section-header" }, [
        el("h3", {}, "About & Updates"),
        el("button", { type: "button", className: "ghost-btn small-btn", onClick: () => openAboutModal() }, "About Studio Vault"),
      ]),
      el("p", { className: "muted-meta" }, `Studio Vault v${S.version || "1.1.3"} · MIT License · Local-First & Zero Telemetry`),
    ]),
  ]);

  const advancedPane = el("div", { className: "drawer-stack", hidden: activeSettingsTab !== "advanced" }, [
    el("section", { className: "panel-section" }, [
      el("h3", {}, "Version Auto-Save Timing"),
      timingForm,
    ]),
    renderLocalApiSection(localApiStatus, copyClipboard),
    el("section", { className: "panel-section" }, [
      el("div", { className: "section-header" }, [
        el("h3", { className: "field-caption" }, ["Database Diagnostics", helpTip("db_diagnostics")]),
        vacuumBtn,
      ]),
      dbHost,
    ]),
    el("section", { className: "panel-section" }, [
      el("div", { className: "section-header" }, [
        el("h3", { className: "field-caption" }, ["Activity & Error Log", helpTip("error_logs")]),
        el("div", { className: "row-actions" }, [
          levelSel,
          el("button", {
            type: "button", className: "ghost-btn small-btn",
            onClick: async () => {
              const formatted = currentLogs.map((r) => `[${r.created_at}] ${r.level} ${r.module}: ${r.message}${r.traceback ? `\n${r.traceback}` : ""}`).join("\n");
              await copyClipboard(formatted || "(No log entries)");
              toast("Log copied to clipboard", { kind: "ok" });
            },
          }, "Copy Log"),
          el("button", {
            type: "button", className: "danger-btn small-btn",
            onClick: async () => {
              await api("logs_clear"); currentLogs = []; renderLogEntries(logHost, currentLogs); toast("Application log cleared", { kind: "info" });
            },
          }, "Clear Log"),
        ]),
      ]),
      logHost,
    ]),
  ]);

  const tabBar = el("div", { className: "mode-switch settings-tabs", role: "tablist" });
  const syncTabs = (tab) => {
    activeSettingsTab = tab;
    generalPane.hidden = tab !== "general";
    advancedPane.hidden = tab !== "advanced";
    tabBar.querySelectorAll("button[data-tab]").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
  };
  tabBar.append(
    el("button", { type: "button", className: `mode-btn${activeSettingsTab === "general" ? " active" : ""}`, dataset: { tab: "general" }, role: "tab", onClick: () => syncTabs("general") }, "General"),
    el("button", { type: "button", className: `mode-btn${activeSettingsTab === "advanced" ? " active" : ""}`, dataset: { tab: "advanced" }, role: "tab", onClick: () => syncTabs("advanced") }, "Advanced"),
  );

  container.appendChild(el("div", { className: "drawer-stack" }, [tabBar, generalPane, advancedPane]));
}
