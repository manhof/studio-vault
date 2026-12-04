/**
 * Settings drawer card for Studio Vault's local read-only HTTP REST API (/v1).
 */

import { api, el } from "./api.js";
import { helpTip } from "./help_tips.js";
import { S } from "./state.js";
import { toast } from "./toasts.js";

function statusTone(st) {
  if (st?.running) return { cls: "chip chip-camelot", label: `● Running · ${st.base_url}` };
  if (st?.last_error) return { cls: "chip log-error", label: `Error · ${st.last_error}` };
  return { cls: "chip muted-meta", label: st?.enabled ? "Stopped" : "Disabled" };
}

export function renderLocalApiSection(initialStatus, copyClipboardFn) {
  let st = initialStatus || {
    enabled: Boolean(S.settings?.local_api_enabled ?? true),
    running: false,
    port: Number(S.settings?.local_api_port || 48770),
    base_url: `http://127.0.0.1:${S.settings?.local_api_port || 48770}/v1`,
    openapi_url: `http://127.0.0.1:${S.settings?.local_api_port || 48770}/v1/openapi.json`,
    require_token: Boolean(S.settings?.local_api_require_token),
    token_configured: false,
    discovery_file_tilde: "~/Library/Application Support/Studio Vault/local_api.json",
  };
  let oneTimeToken = "";

  const host = el("section", { className: "panel-section" });
  const copyText = async (txt, msg) => {
    try { await copyClipboardFn(txt); toast(msg, { kind: "ok" }); }
    catch (err) { toast(err.message, { kind: "error" }); }
  };

  const redraw = () => {
    host.innerHTML = "";
    const tone = statusTone(st);
    const enabledChk = el("input", { type: "checkbox", checked: Boolean(st.enabled) });
    const portIn = el("input", {
      type: "number", min: "1024", max: "65535", step: "1",
      className: "text-input mono small-input", value: st.port || 48770,
    });
    const reqTokenChk = el("input", { type: "checkbox", checked: Boolean(st.require_token) });
    const tokenBtnLabel = st.token_configured ? "Rotate Token" : "Generate Token";

    const saveBtn = el("button", {
      type: "submit", className: "primary-btn small-btn",
      onClick: async (ev) => {
        ev.preventDefault();
        const portVal = Math.max(1024, Math.min(65535, Math.round(Number(portIn.value) || 48770)));
        saveBtn.disabled = true;
        try {
          const updated = await api("settings_update", {
            patch: {
              local_api_enabled: enabledChk.checked,
              local_api_port: portVal,
              local_api_require_token: reqTokenChk.checked,
            },
          });
          const { local_api_one_time_token: freshTok, ...cleanSettings } = updated || {};
          S.settings = { ...(S.settings || {}), ...cleanSettings };
          if (freshTok) oneTimeToken = String(freshTok);
          st = await api("local_api_status");
          redraw();
          toast(st.last_error || "Local Read-Only API settings saved", { kind: st.last_error ? "warn" : "ok" });
        } catch (err) {
          toast(err.message, { kind: "error" });
          saveBtn.disabled = false;
        }
      },
    }, "Save API Settings");

    const form = el("form", { className: "form-stack" }, [
      el("label", { className: "checkbox-inline" }, [enabledChk, "Allow local read-only access on this Mac (127.0.0.1)"]),
      el("div", { className: "row-actions" }, [
        el("label", { className: "field-label" }, ["Port (default 48770)", portIn]),
        el("label", { className: "checkbox-inline" }, [reqTokenChk, "Require access password (Bearer Token)"]),
      ]),
      el("div", { className: "pill-row" }, [
        saveBtn,
        el("button", {
          type: "button", className: "ghost-btn small-btn",
          onClick: () => copyText(st.base_url || "http://127.0.0.1:48770/v1", "Base URL copied"),
        }, "Copy Base URL"),
        el("button", {
          type: "button", className: "ghost-btn small-btn",
          onClick: () => {
            const cmd = st.require_token
              ? `curl -s -H "Authorization: Bearer <LOCAL_API_TOKEN>" ${st.base_url}/projects | head -c 500`
              : `curl -s ${st.base_url}/projects | head -c 500`;
            copyText(cmd, "curl example copied");
          },
        }, "Copy curl Example"),
        el("button", {
          type: "button", className: "ghost-btn small-btn",
          onClick: async () => {
            try {
              const res = await api("local_api_token_rotate");
              oneTimeToken = String(res?.token || "");
              st = { ...st, ...res, token_configured: true };
              redraw();
              toast("New Keychain API token generated — copy it below", { kind: "ok" });
            } catch (err) { toast(err.message, { kind: "error" }); }
          },
        }, tokenBtnLabel),
        el("button", {
          type: "button", className: "danger-btn small-btn", disabled: !st.token_configured,
          onClick: async () => {
            try {
              st = await api("local_api_token_clear");
              S.settings = { ...(S.settings || {}), local_api_require_token: Boolean(st.require_token) };
              oneTimeToken = "";
              redraw();
              toast("Cleared Local API Keychain token", { kind: "info" });
            } catch (err) { toast(err.message, { kind: "error" }); }
          },
        }, "Clear Token"),
      ]),
    ]);

    const body = [
      el("div", { className: "section-header" }, [
        el("div", { className: "row-actions" }, [el("h3", {}, "Local-First & Read-Only Access (/v1)"), helpTip("local_api")]),
        el("span", { className: tone.cls }, tone.label),
      ]),
      el("p", { className: "muted-meta" }, "Your music, notes, and backups always stay on this Mac (never in the cloud). Turning this on opens a safe one-way window on this Mac only so other apps or scripts on your computer can read your track list, BPMs, and keys without ever editing your files."),
      el("div", { className: "pill-row" }, [
        el("span", { className: "chip mono" }, "GET/HEAD Only · SQLite Read-Only"),
        el("span", { className: "chip mono" }, st.require_token ? "Auth: Bearer Token" : "Auth: Open Loopback"),
        el("span", { className: "chip mono" }, `Schema: ${st.openapi_url}`),
      ]),
      el("div", { className: "muted-meta mono" }, `Discovery: ${st.discovery_file_tilde} · CLI: --api-only`),
      form,
    ];

    if (oneTimeToken) {
      body.push(el("div", { className: "card-subtle row-actions" }, [
        el("span", { className: "muted-meta" }, "Token (shown once):"),
        el("code", { className: "mono" }, oneTimeToken),
        el("button", {
          type: "button", className: "ghost-btn small-btn",
          onClick: () => copyText(oneTimeToken, "Bearer token copied"),
        }, "Copy Token"),
      ]));
    }
    host.append(...body);
  };

  redraw();
  return host;
}
