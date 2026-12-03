/**
 * About & Local Access modal: MIT license, third-party notices, privacy & network
 * transparency, Read/Copy/Edit/Create access matrix, trademarks, and opt-in updater.
 */

import { api, el } from "./api.js";
import { S } from "./state.js";
import { modal, toast } from "./toasts.js";

const DEFAULT_ISSUES_URL = "https://github.com/manhof/studio-vault/issues";
const DEFAULT_RELEASES_URL = "https://github.com/manhof/studio-vault/releases";

function openExternal(url) {
  if (!url) return;
  api("open_external_url", { url }).catch((err) => toast(err.message, { kind: "error" }));
}

function buildAccessMatrix() {
  const rows = [
    [
      "Watched Project Folders",
      "Read .als projects, bounces & artwork; Create/Edit project.json, local .git history, Finder color tags, Masters/, Artwork/, Promo Feedback/, Promo Materials/; Rename folders only on explicit user action.",
    ],
    [
      "App Data (~/Library/Application Support/Studio Vault/)",
      "Create/Edit local SQLite index (studio_vault.db) and optional staged update downloads.",
    ],
    [
      "Exports (~/Downloads/Studio Vault Demos & Promos)",
      "Copy exported bounces without overwriting existing files (never modifies originals).",
    ],
    [
      "Ableton / Plugin Folders",
      "Read-only inspection of Live Database and AU/VST/VST3 plug-in lists.",
    ],
  ];
  return el(
    "div",
    { className: "about-matrix" },
    rows.map(([scope, desc]) =>
      el("div", { className: "about-matrix-row" }, [
        el("strong", { className: "about-scope" }, scope),
        el("span", { className: "muted-meta" }, desc),
      ])
    )
  );
}

function buildLicenseDetails(title, text) {
  return el("details", { className: "about-details" }, [
    el("summary", { className: "mono muted-meta" }, title),
    el("pre", { className: "about-pre mono" }, text || "(Not bundled in this build)"),
  ]);
}

function buildUpdateSection(info) {
  const statusEl = el("div", { className: "muted-meta about-update-status" });
  const actionHost = el("div", { className: "row-actions" });
  let pollTimer = null;

  const stopPoll = () => {
    if (pollTimer) {
      window.clearInterval(pollTimer);
      pollTimer = null;
    }
  };

  const renderStatus = (st) => {
    actionHost.innerHTML = "";
    const state = st?.state || "idle";
    const latest = st?.latest_version || null;
    const newer = Boolean(st?.newer);
    const relUrl = st?.release_url || info.releases_url || DEFAULT_RELEASES_URL;

    if (state === "downloading" || state === "verifying" || state === "unpacking") {
      statusEl.textContent = `${state[0].toUpperCase()}${state.slice(1)} update (${st?.progress ?? 0}%)...`;
      return;
    }
    if (state === "ready_to_restart" && st?.ready_to_restart) {
      statusEl.textContent = `Studio Vault v${st.staged_version || latest || ""} is verified and ready to install.`;
      actionHost.appendChild(
        el("button", {
          type: "button",
          className: "primary-btn small-btn",
          onClick: async () => {
            try {
              await api("restart_for_update");
              toast("Restarting Studio Vault to apply update...", { kind: "ok" });
            } catch (err) {
              toast(err.message, { kind: "error" });
            }
          },
        }, "Restart to Apply Update")
      );
      return;
    }
    if (state === "error" && st?.error) {
      statusEl.textContent = `Update failed: ${st.error}`;
    } else if (newer && latest) {
      statusEl.textContent = `Update available: v${latest} (installed: v${info.version || S.version}).`;
      if (st?.can_self_update) {
        actionHost.appendChild(
          el("button", {
            type: "button",
            className: "primary-btn small-btn",
            onClick: async () => {
              try {
                const res = await api("install_update");
                renderStatus(res);
                if (res?.ok !== false) {
                  stopPoll();
                  pollTimer = window.setInterval(async () => {
                    if (!statusEl.isConnected) { stopPoll(); return; }
                    try {
                      const cur = await api("update_status");
                      renderStatus(cur);
                      if (!["downloading", "verifying", "unpacking"].includes(cur?.state)) stopPoll();
                    } catch (_e) { stopPoll(); }
                  }, 600);
                }
              } catch (err) { toast(err.message, { kind: "error" }); }
            },
          }, `Install v${latest}`)
        );
      }
      actionHost.appendChild(
        el("button", { type: "button", className: "ghost-btn small-btn", onClick: () => openExternal(relUrl) }, "View Release")
      );
    } else if (st?.error) {
      statusEl.textContent = st.error;
    } else if (latest) {
      statusEl.textContent = `You're up to date (v${info.version || S.version}).`;
    } else {
      statusEl.textContent = info.check_for_updates
        ? "Automatic startup update checks are enabled in Settings."
        : "Automatic update checks are off (opt-in under Settings → General).";
    }
  };

  const checkBtn = el("button", {
    type: "button",
    className: "ghost-btn small-btn",
    onClick: async () => {
      checkBtn.disabled = true;
      checkBtn.textContent = "Checking...";
      statusEl.textContent = "Querying GitHub Releases...";
      try {
        const res = await api("check_update", { force: true });
        renderStatus({ ...(res.update_status || {}), error: res.error || res.update_status?.error });
      } catch (err) {
        statusEl.textContent = `Check failed: ${err.message}`;
      } finally {
        checkBtn.disabled = false;
        checkBtn.textContent = "Check for Updates";
      }
    },
  }, "Check for Updates");

  renderStatus(info.update_status || {});

  return el("section", { className: "about-section" }, [
    el("div", { className: "section-header" }, [
      el("h3", {}, "Opt-In Updates"),
      el("div", { className: "row-actions" }, [checkBtn, actionHost]),
    ]),
    statusEl,
    el("p", { className: "muted-meta about-note" }, "Checking for updates contacts GitHub Releases (manhof/studio-vault) only when you click above or enable startup checks in Settings → General."),
  ]);
}

export async function openAboutModal() {
  let info = {
    app_name: "Studio Vault",
    version: S.version || "1.1.3",
    license_name: "MIT",
    copyright: "Copyright © 2026 Studio Vault Contributors. Licensed under the MIT License.",
    warranty_summary: "Provided AS IS, without warranty of any kind, express or implied.",
    issues_url: DEFAULT_ISSUES_URL,
    releases_url: DEFAULT_RELEASES_URL,
    license_text: "",
    third_party_licenses_text: "",
    check_for_updates: Boolean(S.settings?.check_for_updates),
    update_status: {},
  };
  try {
    const fetched = await api("about_info");
    if (fetched && typeof fetched === "object") info = { ...info, ...fetched };
  } catch (err) {
    toast(`About info notice: ${err.message}`, { kind: "warn" });
  }

  const body = el("div", { className: "about-modal-body form-stack" }, [
    el("section", { className: "about-section" }, [
      el("div", { className: "pill-row" }, [
        el("span", { className: "chip chip-accent mono" }, `v${info.version}`),
        el("span", { className: "chip" }, `${info.license_name} License`),
        el("span", { className: "chip" }, "Local-First"),
      ]),
      el("p", { className: "about-copy" }, `${info.copyright} ${info.warranty_summary}`),
      buildLicenseDetails("View MIT LICENSE", info.license_text),
      buildLicenseDetails("View Third-Party Licenses & Notices", info.third_party_licenses_text),
    ]),
    el("section", { className: "about-section" }, [
      el("h3", {}, "Local-First & Zero Telemetry"),
      el("p", { className: "about-copy" }, "Zero telemetry, zero analytics, zero accounts required. Your projects and database stay 100% local on your Mac."),
      el("p", { className: "muted-meta about-note" }, "Optional outbound HTTPS is strictly user-triggered for Catalog/Store metadata lookup, cover art fetch, Songstats (if connected), and opt-in GitHub Releases update checks. The optional Local Read-Only API listens on 127.0.0.1 only."),
    ]),
    el("section", { className: "about-section" }, [
      el("h3", {}, "What Studio Vault Accesses & Does"),
      buildAccessMatrix(),
    ]),
    buildUpdateSection(info),
    el("section", { className: "about-section" }, [
      el("h3", {}, "Trademarks & Non-Affiliation"),
      el("p", { className: "muted-meta about-note" }, "Studio Vault is an independent open-source project and is not affiliated with or endorsed by Ableton AG, Apple Inc., Spotify, SoundCloud, Bandcamp, Beatport, Traxsource, Songstats, or any linked music platform."),
    ]),
    el("div", { className: "row-actions" }, [
      el("button", {
        type: "button",
        className: "ghost-btn small-btn",
        onClick: () => openExternal(info.issues_url || DEFAULT_ISSUES_URL),
      }, "Report an Issue"),
    ]),
  ]);

  await modal({
    title: "About Studio Vault & Local Access",
    body,
    buttons: [{ label: "Close", value: true, primary: true }],
  });
}
