/**
 * Studio Vault Theme Engine, WCAG Luminance Contrast Solver, Font Scale Controller,
 * and Appearance & Theme Studio Drawer.
 */

import { api, clearCssTokenCache, el } from "./api.js";
import { Bus } from "./bus.js";
import { helpTip } from "./help_tips.js";
import { S, effectiveStatuses, statusMeta } from "./state.js";
import { createFinderColorButton } from "./status_editor_ui.js";
import { toast } from "./toasts.js";

const HEX_RE = /^#[0-9a-fA-F]{6}$/;
const TOKEN_KEYS = [
  "--bg", "--panel", "--raised", "--line", "--line-strong",
  "--ink", "--soft", "--muted", "--accent", "--ok", "--warn", "--danger",
];

const mkPreset = (label, color_scheme, vals) => ({
  label, color_scheme, tokens: Object.fromEntries(TOKEN_KEYS.map((k, i) => [k, vals[i]])),
});

const FALLBACK_PRESETS = {
  high_contrast_dark: mkPreset("High-Contrast Dark", "dark", ["#10141b", "#181f2a", "#222b3a", "#313d52", "#47566f", "#f8fafc", "#e2e8f0", "#b4c0d4", "#38bdf8", "#34d399", "#fbbf24", "#fb7185"]),
  daylight_light: mkPreset("Daylight Studio (Light)", "light", ["#eef2f7", "#ffffff", "#e2e8f0", "#cbd5e1", "#94a3b8", "#0f172a", "#1e293b", "#475569", "#0284c7", "#059669", "#d97706", "#e11d48"]),
  warm_console: mkPreset("Warm Console (Amber)", "dark", ["#141210", "#1e1b18", "#2a2520", "#3d352e", "#574d42", "#faf6f0", "#e7dfd3", "#bfb3a2", "#f59e0b", "#4ade80", "#fb923c", "#f87171"]),
  midnight_oled: mkPreset("Midnight Teal", "dark", ["#090b0f", "#12161f", "#1b212e", "#283144", "#3b465e", "#f8fafc", "#dbe3f0", "#a6b3c9", "#2dd4bf", "#34d399", "#fbbf24", "#fb7185"]),
};

const PRESET_ORDER = ["high_contrast_dark", "daylight_light", "warm_console", "midnight_oled"];
const UI_COLOR_FIELDS = [
  ["--bg", "App Background"], ["--panel", "Header & Drawers"],
  ["--raised", "Cards & Columns"], ["--line-strong", "Borders & Grid"],
  ["--ink", "Primary Text"], ["--soft", "Body Text"],
  ["--muted", "Muted Labels"], ["--accent", "Accent & Playhead"],
];

let scaleSaveTimer = null;

function normalizeHex(val, fallback = "#38bdf8") {
  const s = typeof val === "string" ? val.trim() : "";
  return HEX_RE.test(s) ? s.toLowerCase() : fallback;
}

function relLuminance(hex) {
  if (typeof hex !== "string" || !HEX_RE.test(hex.trim())) return 0;
  const h = hex.trim();
  const [r, g, b] = [h.slice(1, 3), h.slice(3, 5), h.slice(5, 7)].map((ch) => {
    const c = parseInt(ch, 16) / 255;
    return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

function resolveTokens(cfg, defs) {
  const presetObj =
    (defs.theme_presets && defs.theme_presets[cfg.theme_preset]) ||
    FALLBACK_PRESETS[cfg.theme_preset] ||
    (defs.theme_presets && defs.theme_presets.high_contrast_dark) ||
    FALLBACK_PRESETS.high_contrast_dark;
  const tokens = { ...presetObj.tokens };
  for (const [k, v] of Object.entries(cfg.custom_colors || {})) {
    if (TOKEN_KEYS.includes(k) && typeof v === "string" && HEX_RE.test(v.trim())) {
      tokens[k] = v.trim().toLowerCase();
    }
  }
  return tokens;
}

function syncOpenScaleControls(px) {
  const slider = document.getElementById("appearance-font-range");
  const label = document.getElementById("appearance-font-val");
  if (slider) slider.value = String(px);
  if (label) label.textContent = `${px}px`;
}

async function persistPatch(patch, okMsg = "") {
  try {
    const saved = await api("settings_update", { patch });
    if (saved) S.settings = saved;
    Bus.emit("settings:updated", S.settings);
    if (okMsg) toast(okMsg, { kind: "ok", ttl: 1500 });
  } catch (err) {
    toast(err.message, { kind: "error" });
  }
}

export function applyThemeAndScale(settings = null, staticDefaults = null) {
  const cfg = settings || S.settings || {};
  const defs = staticDefaults || S.staticDefaults || {};
  const baseFontPx = Math.max(12, Math.min(22, Math.round(Number(cfg.base_font_px) || 16)));
  const rootStyle = document.documentElement.style;

  rootStyle.setProperty("--base-font-px", String(baseFontPx));
  const tokens = resolveTokens(cfg, defs);
  for (const key of TOKEN_KEYS) {
    if (tokens[key]) rootStyle.setProperty(key, tokens[key]);
  }
  rootStyle.setProperty("--on-accent", relLuminance(tokens["--accent"]) > 0.36 ? "#06131f" : "#f8fafc");
  const bgLum = relLuminance(tokens["--bg"]);
  const raisedLum = relLuminance(tokens["--raised"]);
  const isLight = bgLum > 0.45;
  const sameSurface = Math.abs(raisedLum - bgLum) < 0.008;
  const zebraOff = cfg.alternating_rows === false;
  rootStyle.colorScheme = isLight ? "light" : "dark";
  rootStyle.setProperty("--row-odd", isLight ? "var(--panel)" : "var(--bg)");
  rootStyle.setProperty(
    "--row-alt-on",
    sameSurface ? "color-mix(in srgb, var(--ink) 4.5%, var(--bg))"
      : isLight ? "color-mix(in srgb, var(--bg) 72%, var(--panel))" : "color-mix(in srgb, var(--raised) 52%, var(--bg))"
  );
  rootStyle.setProperty(
    "--card-alt-on",
    sameSurface ? "color-mix(in srgb, var(--ink) 4.5%, var(--raised))"
      : isLight ? "color-mix(in srgb, var(--panel) 58%, var(--raised))" : "color-mix(in srgb, var(--panel) 50%, var(--raised))"
  );
  rootStyle.setProperty("--card-border-alt-on", "color-mix(in srgb, var(--line-strong) 38%, var(--line))");
  rootStyle.setProperty(
    "--col-alt-on",
    isLight ? "color-mix(in srgb, var(--bg) 45%, var(--panel))" : "color-mix(in srgb, var(--bg) 38%, var(--panel))"
  );
  for (const k of ["--row-alt", "--card-alt", "--card-border-alt", "--col-alt"]) rootStyle.removeProperty(k);
  if (document.documentElement.dataset) document.documentElement.dataset.zebra = zebraOff ? "off" : "on";

  clearCssTokenCache();
  Bus.emit("theme:changed", { baseFontPx, themePreset: cfg.theme_preset || "high_contrast_dark", tokens });
  return { baseFontPx, tokens };
}

export function adjustFontScale(deltaPx) {
  const next = Math.max(12, Math.min(22, Math.round((Number(S.settings?.base_font_px) || 16) + deltaPx)));
  S.settings = { ...(S.settings || {}), base_font_px: next };
  applyThemeAndScale();
  syncOpenScaleControls(next);
  toast(`Font size: ${next}px`, { kind: "info", ttl: 1200 });

  if (scaleSaveTimer) window.clearTimeout(scaleSaveTimer);
  scaleSaveTimer = window.setTimeout(() => {
    scaleSaveTimer = null;
    persistPatch({ base_font_px: next });
  }, 250);
}

export function resetFontScale() {
  if (scaleSaveTimer) {
    window.clearTimeout(scaleSaveTimer);
    scaleSaveTimer = null;
  }
  S.settings = { ...(S.settings || {}), base_font_px: 16 };
  applyThemeAndScale();
  syncOpenScaleControls(16);
  toast("Font size reset to 16px", { kind: "info", ttl: 1200 });
  persistPatch({ base_font_px: 16 });
}

export function renderAppearanceDrawer(container) {
  if (!container) return;
  container.innerHTML = "";

  const cfg = S.settings || {};
  const defs = S.staticDefaults || {};
  const curPx = Math.max(12, Math.min(22, Math.round(Number(cfg.base_font_px) || 16)));
  const tokens = resolveTokens(cfg, defs);
  const presetMap = { ...FALLBACK_PRESETS, ...(defs.theme_presets || {}) };
  const hasCustom = Object.keys(cfg.custom_colors || {}).length > 0;
  const activePreset = cfg.theme_preset || "high_contrast_dark";

  const valLabel = el("span", { id: "appearance-font-val", className: "font-scale-value" }, `${curPx}px`);
  const rangeIn = el("input", {
    id: "appearance-font-range", type: "range", min: "12", max: "22", step: "1", value: String(curPx),
    "aria-label": "UI Base Font Size",
    onInput: () => {
      const px = Math.max(12, Math.min(22, Number(rangeIn.value) || 16));
      valLabel.textContent = `${px}px`;
      S.settings = { ...(S.settings || {}), base_font_px: px };
      applyThemeAndScale();
    },
    onChange: () => persistPatch({ base_font_px: Math.max(12, Math.min(22, Number(rangeIn.value) || 16)) }),
  });

  const quickSizes = [
    ["Compact (14px)", 14], ["Default (16px)", 16], ["Large (18px)", 18], ["Studio XL (20px)", 20],
  ].map(([label, px]) => el("button", {
    type: "button", className: "ghost-btn small-btn",
    onClick: () => {
      S.settings = { ...(S.settings || {}), base_font_px: px };
      applyThemeAndScale();
      syncOpenScaleControls(px);
      persistPatch({ base_font_px: px });
    },
  }, label));

  const presetCards = PRESET_ORDER.map((key) => {
    const p = presetMap[key] || FALLBACK_PRESETS.high_contrast_dark;
    const isActive = !hasCustom && activePreset === key;
    const dots = ["--bg", "--raised", "--accent"].map((tk) =>
      el("span", { className: "preset-dot", style: { background: p.tokens[tk] } })
    );
    return el("button", {
      type: "button", className: `theme-preset-card${isActive ? " active" : ""}`,
      "aria-pressed": isActive ? "true" : "false",
      onClick: async () => {
        S.settings = { ...(S.settings || {}), theme_preset: key, custom_colors: {} };
        applyThemeAndScale();
        renderAppearanceDrawer(container);
        await persistPatch({ theme_preset: key, custom_colors: {} }, `Theme: ${p.label}`);
      },
    }, [el("span", {}, p.label), el("span", { className: "preset-dots" }, dots)]);
  });

  const uiSwatches = UI_COLOR_FIELDS.map(([token, label]) => {
    const picker = el("input", {
      type: "color", className: "color-picker-input", value: normalizeHex(tokens[token], "#10141b"),
      "aria-label": label,
      onInput: () => {
        const nextCustom = { ...(S.settings?.custom_colors || {}), [token]: picker.value.toLowerCase() };
        S.settings = { ...(S.settings || {}), custom_colors: nextCustom, theme_preset: "custom" };
        for (const card of container.querySelectorAll(".theme-preset-card")) {
          card.classList.remove("active");
          card.setAttribute("aria-pressed", "false");
        }
        applyThemeAndScale();
      },
      onChange: () => persistPatch({ custom_colors: S.settings?.custom_colors || {}, theme_preset: "custom" }),
    });
    return el("label", { className: "color-swatch-item" }, [picker, el("span", {}, label)]);
  });

  const statusSwatches = effectiveStatuses().map((st) => {
    const meta = statusMeta(st.key);
    const picker = createFinderColorButton(meta.color, meta.finder_tag, ({ finder_tag, color }) => {
      const nextStatus = { ...(S.settings?.status_colors || {}), [st.key]: color };
      const patchSettings = { ...(S.settings || {}), status_colors: nextStatus };
      if (Array.isArray(patchSettings.status_lifecycle) && patchSettings.status_lifecycle.length) {
        patchSettings.status_lifecycle = patchSettings.status_lifecycle.map((item) => (
          item.key === st.key ? { ...item, color, finder_tag } : item
        ));
      }
      S.settings = patchSettings;
      Bus.emit("theme:changed", { statusKey: st.key, color });
      const patch = { status_colors: nextStatus };
      if (Array.isArray(patchSettings.status_lifecycle) && patchSettings.status_lifecycle.length) {
        patch.status_lifecycle = patchSettings.status_lifecycle;
      }
      persistPatch(patch);
    }, { label: st.label });
    return el("div", { className: "color-swatch-item" }, [picker, el("span", {}, st.label)]);
  });

  const zebraBox = el("input", {
    type: "checkbox",
    checked: cfg.alternating_rows !== false,
    onChange: () => {
      const alternating_rows = Boolean(zebraBox.checked);
      S.settings = { ...(S.settings || {}), alternating_rows };
      applyThemeAndScale();
      persistPatch({ alternating_rows });
    },
  });

  container.appendChild(el("div", { className: "drawer-stack" }, [
    el("section", { className: "panel-section" }, [
      el("h3", {}, "Font Size & View Density"),
      el("div", { className: "font-scale-row" }, [rangeIn, valLabel]),
      el("div", { className: "pill-row" }, quickSizes),
      el("p", { className: "muted-meta" }, "Shortcuts: ⌘+ / ⌘- / ⌘0"),
      el("label", { className: "checkbox-inline" }, [zebraBox, "Alternating Row & Card Shading"]),
    ]),
    el("section", { className: "panel-section" }, [
      el("h3", {}, "Color Theme Presets"),
      el("div", { className: "theme-preset-grid" }, presetCards),
    ]),
    el("section", { className: "panel-section" }, [
      el("div", { className: "section-header" }, [
        el("h3", {}, "Custom UI Colors"),
        el("button", {
          type: "button", className: "ghost-btn small-btn",
          onClick: async () => {
            const rev = !S.settings?.theme_preset || S.settings.theme_preset === "custom"
              ? "high_contrast_dark" : S.settings.theme_preset;
            S.settings = { ...(S.settings || {}), theme_preset: rev, custom_colors: {} };
            applyThemeAndScale();
            renderAppearanceDrawer(container);
            await persistPatch({ theme_preset: rev, custom_colors: {} }, "UI colors reset");
          },
        }, "Reset UI Colors"),
      ]),
      el("div", { className: "color-swatch-grid" }, uiSwatches),
    ]),
    el("section", { className: "panel-section" }, [
      el("div", { className: "section-header" }, [
        el("h3", { className: "field-caption" }, ["Lifecycle Status Colors", helpTip("status_colors_finder")]),
        el("button", {
          type: "button", className: "ghost-btn small-btn",
          onClick: async () => {
            S.settings = { ...(S.settings || {}), status_colors: {} };
            Bus.emit("theme:changed", { statusColorsReset: true });
            renderAppearanceDrawer(container);
            await persistPatch({ status_colors: {} }, "Status colors reset");
          },
        }, "Reset Status Colors"),
      ]),
      el("div", { className: "color-swatch-grid" }, statusSwatches),
    ]),
  ]));
}
