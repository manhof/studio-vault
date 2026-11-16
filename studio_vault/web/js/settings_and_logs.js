/**
 * Studio Vault Settings drawer, external bounce root config, SQLite WAL
 * diagnostics + VACUUM, and structured Activity & Error Log viewer.
 */

import { api, el, fmtBytes } from "./api.js";
import { Bus } from "./bus.js";
import { helpTip } from "./help_tips.js";
import { renderMaintenanceActions } from "./library_maintenance.js";
import { S } from "./state.js";
import { toast } from "./toasts.js";

async function copyClipboard(text) {
  if (navigator.clipboard?.writeText) { await navigator.clipboard.writeText(text); return; }
  const ta = el("textarea", { value: text, style: { position: "fixed", opacity: "0" } });
  document.body.appendChild(ta); ta.select(); document.execCommand("copy"); ta.remove();
}

function renderDbCard(host, stats) {
  host.innerHTML = "";
  if (!stats) return;
  const counts = stats.table_counts || {};
  const countPills = Object.entries(counts).map(([tbl, cnt]) =>
    el("span", { className: "chip mono" }, `${tbl}: ${cnt}`)
  );
  host.appendChild(el("div", { className: "card-subtle form-stack" }, [
    el("div", { className: "muted-meta mono" },
      `DB: ${stats.db_path} • Total: ${fmtBytes(stats.total_size_bytes)} (WAL: ${fmtBytes(stats.wal_size_bytes)}) • Free pages: ${stats.freelist_count}`),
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
        el("summary", { className: "mono muted-meta" }, row.exception_type || "Traceback"),
        el("pre", { className: "log-pre mono" }, row.traceback || row.exception_type),
      ]));
    }
    host.appendChild(el("div", { className: "card-subtle form-stack" }, rowChildren));
  }
}

function renderKeychainCard(initialStatus) {
  let credStatus = { spotify_configured: false, odesli_configured: false, ...(initialStatus || {}) };
  const statusChip = el("span", { className: "chip mono" });
  const spIdIn = el("input", { type: "text", className: "text-input mono", placeholder: "YOUR_CLIENT_ID_HERE (or Saved)" });
  const spSecretIn = el("input", { type: "password", className: "text-input mono" });
  const odesliIn = el("input", { type: "password", className: "text-input mono" });
  const syncStatus = () => {
    statusChip.textContent = credStatus.spotify_configured ? "Spotify Keychain: Connected" : "Spotify Keychain: Not Set";
    statusChip.className = `chip mono${credStatus.spotify_configured ? " chip-camelot" : ""}`;
    spSecretIn.placeholder = credStatus.spotify_configured ? "•••••••• (Saved in macOS Keychain)" : "Paste Spotify Client Secret";
    odesliIn.placeholder = credStatus.odesli_configured ? "•••••••• (Saved)" : "Optional key";
  };
  const resetInputs = (next, msg, kind = "ok") => {
    credStatus = { ...credStatus, ...(next || {}) };
    spIdIn.value = ""; spSecretIn.value = ""; odesliIn.value = "";
    syncStatus();
    toast(msg, { kind });
  };
  syncStatus();
  const saveBtn = el("button", {
    type: "button", className: "primary-btn small-btn",
    onClick: async () => {
      const patch = { spotify_client_id: spIdIn.value.trim(), spotify_client_secret: spSecretIn.value.trim(), odesli_api_key: odesliIn.value.trim() };
      if (!patch.spotify_client_id && !patch.spotify_client_secret && !patch.odesli_api_key) {
        toast("Enter at least one credential to save", { kind: "warn" }); return;
      }
      saveBtn.disabled = true;
      try { resetInputs(await api("catalog_credentials_save", patch), "Saved catalog API keys to macOS Keychain"); }
      catch (err) { toast(err.message, { kind: "error" }); }
      finally { saveBtn.disabled = false; }
    },
  }, "Save API Keys to Keychain");
  const clearBtn = el("button", {
    type: "button", className: "ghost-btn small-btn",
    onClick: async () => {
      clearBtn.disabled = true;
      try { resetInputs(await api("catalog_credentials_clear", { provider: "all" }), "Cleared catalog API keys from macOS Keychain", "info"); }
      catch (err) { toast(err.message, { kind: "error" }); }
      finally { clearBtn.disabled = false; }
    },
  }, "Clear Keychain Keys");
  return el("div", { className: "card-subtle form-stack" }, [
    el("div", { className: "section-header" }, [
      el("strong", { className: "field-caption" }, ["Catalog API Credentials (macOS Keychain)", helpTip("catalog_api_keys")]),
      statusChip,
    ]),
    el("label", { className: "field-label" }, ["Spotify Client ID", spIdIn]),
    el("label", { className: "field-label" }, ["Spotify Client Secret", spSecretIn]),
    el("label", { className: "field-label" }, ["Odesli / Songlink API Key (Optional)", odesliIn]),
    el("div", { className: "row-actions", style: { marginLeft: "0" } }, [saveBtn, clearBtn]),
  ]);
}

export async function renderSettingsDrawer(container) {
  if (!container) return;
  container.innerHTML = "";
  container.appendChild(el("p", { className: "muted-meta" }, "Loading preferences & diagnostics..."));

  let logLevel = "all";
  let currentLogs = [];
  let dbStats = null;
  let credStatus = { spotify_configured: false, odesli_configured: false };

  try {
    const [freshSettings, stats, logs, creds] = await Promise.all([
      api("settings_get"),
      api("db_diagnostics"),
      api("logs_list", { limit: 200, level: "all" }),
      api("catalog_credentials_status").catch(() => ({})),
    ]);
    S.settings = freshSettings || S.settings;
    dbStats = stats;
    currentLogs = Array.isArray(logs) ? logs : [];
    credStatus = { ...credStatus, ...(creds || {}) };
  } catch (err) {
    toast(`Diagnostics warning: ${err.message}`, { kind: "warn" });
  }

  container.innerHTML = "";
  const extDirs = [...(S.settings?.external_bounce_dirs || [])];
  const extHost = el("div", { className: "checklist-list" });

  const redrawExtDirs = () => {
    extHost.innerHTML = "";
    if (!extDirs.length) {
      extHost.appendChild(el("p", { className: "empty-hint" }, "No external bounce folders configured."));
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
            toast("Removed external bounce folder", { kind: "info" });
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
      toast(`Added external bounce folder: ${picked}`, { kind: "ok" });
    },
  }, "+ Add External Bounce Folder");

  const primaryArtistIn = el("input", { type: "text", className: "text-input", placeholder: "Auto-detected studio artist name", value: S.settings?.primary_artist || "" });
  const aliasesIn = el("input", { type: "text", className: "text-input", placeholder: "Optional comma-separated aliases", value: (S.settings?.primary_artist_aliases || []).join(", ") });
  const scProfileIn = el("input", { type: "url", className: "text-input", placeholder: "https://soundcloud.com/<artist>/sets/...", value: S.settings?.soundcloud_profile_url || "" });
  const bcProfilesIn = el("input", { type: "text", className: "text-input", placeholder: "https://<artist>.bandcamp.com/music", value: (S.settings?.bandcamp_profile_urls || []).join(", ") });
  const appPathIn = el("input", { type: "text", className: "text-input mono", value: S.settings?.ableton_app_path || "/Applications/Ableton Live 12 Suite.app" });
  const debounceIn = el("input", { type: "number", min: "1", max: "300", step: "1", className: "text-input mono small-input", value: S.settings?.git_note_debounce_sec ?? 15 });
  const defaultViewSel = el("select", { className: "select-input" }, [
    ["board", "Status Board"], ["table", "Table View"], ["feedback", "Open Feedback"],
  ].map(([val, lbl]) => el("option", { value: val, selected: (S.settings?.default_view_mode || "board") === val }, lbl)));
  const pauseHotkeyChk = el("input", { type: "checkbox", checked: Boolean(S.settings?.pause_on_marker_hotkey) });

  const savePrefsForm = el("form", {
    className: "form-stack",
    onSubmit: async (ev) => {
      ev.preventDefault();
      try {
        S.settings = await api("settings_update", {
          patch: {
            primary_artist: primaryArtistIn.value.trim(),
            primary_artist_aliases: aliasesIn.value.split(",").map((s) => s.trim()).filter(Boolean),
            soundcloud_profile_url: scProfileIn.value.trim(),
            bandcamp_profile_urls: bcProfilesIn.value.split(",").map((s) => s.trim()).filter(Boolean),
            ableton_app_path: appPathIn.value.trim(),
            git_note_debounce_sec: Math.max(1, Number(debounceIn.value) || 15),
            default_view_mode: defaultViewSel.value,
            pause_on_marker_hotkey: pauseHotkeyChk.checked,
          },
        });
        Bus.emit("settings:updated", S.settings);
        Bus.emit("projects:reload");
        toast("Studio preferences saved", { kind: "ok" });
      } catch (err) { toast(err.message, { kind: "error" }); }
    },
  }, [
    el("label", { className: "field-label" }, ["Primary Artist Name", primaryArtistIn]),
    el("label", { className: "field-label" }, ["Primary Artist Aliases (comma-separated)", aliasesIn]),
    el("label", { className: "field-label" }, ["SoundCloud Profile / Set URL", scProfileIn]),
    el("label", { className: "field-label" }, ["Bandcamp Artist / Label URLs (comma-separated)", bcProfilesIn]),
    el("label", { className: "field-label" }, ["Default Workspace View", defaultViewSel]),
    el("label", { className: "field-label" }, ["Ableton Live .app Path", appPathIn]),
    el("label", { className: "field-label" }, ["Git Note Auto-Commit Debounce (seconds)", debounceIn]),
    el("label", { className: "checkbox-inline" }, [pauseHotkeyChk, "Pause audio playback when pressing M marker hotkey"]),
    el("button", { type: "submit", className: "primary-btn small-btn" }, "Save Preferences"),
  ]);

  const dbHost = el("div", {});
  renderDbCard(dbHost, dbStats);

  const vacuumBtn = el("button", {
    type: "button", className: "ghost-btn small-btn",
    onClick: async () => {
      vacuumBtn.disabled = true;
      vacuumBtn.textContent = "Running VACUUM...";
      try {
        dbStats = await api("db_vacuum");
        renderDbCard(dbHost, dbStats);
        toast("SQLite WAL checkpoint & VACUUM complete", { kind: "ok" });
      } catch (err) { toast(err.message, { kind: "error" }); }
      finally { vacuumBtn.disabled = false; vacuumBtn.textContent = "Run SQLite VACUUM"; }
    },
  }, "Run SQLite VACUUM");

  const logHost = el("div", { className: "log-list form-stack" });
  renderLogEntries(logHost, currentLogs);

  const reloadLogs = async () => {
    currentLogs = await api("logs_list", { limit: 200, level: logLevel });
    renderLogEntries(logHost, currentLogs);
  };

  const levelSel = el("select", {
    className: "select-input small-input",
    onChange: async () => {
      logLevel = levelSel.value;
      await reloadLogs();
    },
  }, ["all", "INFO", "WARNING", "ERROR"].map((lvl) =>
    el("option", { value: lvl, selected: lvl === logLevel }, lvl === "all" ? "All Levels" : lvl)
  ));

  const presetKey = S.settings?.theme_preset || "high_contrast_dark";
  const presetLabel = Object.keys(S.settings?.custom_colors || {}).length
    ? "Custom Palette"
    : S.staticDefaults?.theme_presets?.[presetKey]?.label || presetKey;

  container.appendChild(el("div", { className: "drawer-stack" }, [
    el("section", { className: "panel-section" }, [
      el("div", { className: "section-header" }, [
        el("h3", {}, "Appearance & Readability"),
        el("button", {
          type: "button", className: "ghost-btn small-btn",
          onClick: () => Bus.emit("drawer:open", { drawer: "appearance" }),
        }, "Open Appearance & Theme Studio"),
      ]),
      el("div", { className: "pill-row" }, [
        el("span", { className: "chip mono" }, `Font Scale: ${S.settings?.base_font_px || 16}px`),
        el("span", { className: "chip" }, `Theme: ${presetLabel}`),
      ]),
    ]),
    el("section", { className: "panel-section" }, [
      el("h3", {}, "External Bounce Folders"),
      extHost,
      addExtBtn,
    ]),
    el("section", { className: "panel-section" }, [
      el("h3", {}, "Studio & Git Preferences"),
      savePrefsForm,
      renderKeychainCard(credStatus),
      renderMaintenanceActions(),
    ]),
    el("section", { className: "panel-section" }, [
      el("div", { className: "section-header" }, [el("h3", {}, "Database Diagnostics"), vacuumBtn]),
      dbHost,
    ]),
    el("section", { className: "panel-section" }, [
      el("div", { className: "section-header" }, [
        el("h3", {}, "Activity & Error Log"),
        el("div", { className: "row-actions" }, [
          levelSel,
          el("button", {
            type: "button", className: "ghost-btn small-btn",
            onClick: async () => {
              const formatted = currentLogs.map((r) =>
                `[${r.created_at}] ${r.level} ${r.module}: ${r.message}${r.traceback ? `\n${r.traceback}` : ""}`
              ).join("\n");
              await copyClipboard(formatted || "(No log entries)");
              toast("Debug log copied to clipboard", { kind: "ok" });
            },
          }, "Copy Debug Log"),
          el("button", {
            type: "button", className: "danger-btn small-btn",
            onClick: async () => {
              await api("logs_clear");
              currentLogs = [];
              renderLogEntries(logHost, currentLogs);
              toast("Application log cleared", { kind: "info" });
            },
          }, "Clear Log"),
        ]),
      ]),
      logHost,
    ]),
  ]));
}
