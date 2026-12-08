/**
 * Interactive store link rows and per-track live release lookup bar.
 */

import { api, el } from "./api.js";
import { openBatchReleaseLookupModal } from "./batch_lookup_modal.js";
import { Bus } from "./bus.js";
import { S } from "./state.js";
import { toast } from "./toasts.js";

const LINK_LABEL_FALLBACKS = {
  spotify: "Spotify", apple_music: "Apple Music", soundcloud: "SoundCloud", youtube: "YouTube",
  beatport: "Beatport", traxsource: "Traxsource", bandcamp: "Bandcamp",
  smart_link: "Smart Link / Pre-Save", hypeddit: "Smart Link / Pre-Save",
};

export function formatLinkLabel(key) {
  return S.staticDefaults?.link_labels?.[key] || LINK_LABEL_FALLBACKS[key] || String(key || "").replace(/_/g, " ");
}

async function copyUrlToClipboard(url, label) {
  try {
    if (navigator.clipboard?.writeText) await navigator.clipboard.writeText(url);
    else {
      const ta = el("textarea", { value: url, style: { position: "fixed", opacity: "0" } });
      document.body.appendChild(ta); ta.select(); document.execCommand("copy"); ta.remove();
    }
    toast(`Copied ${label} link`, { kind: "ok", ttl: 1800 });
  } catch (err) { toast(`Copy failed: ${err.message}`, { kind: "error" }); }
}

const openExternalUrl = (url) => url && api("open_external_url", { url }).catch((err) => toast(err.message, { kind: "error" }));
const btn = (label, cls, onClick, attrs = {}) => el("button", { type: "button", className: cls, onClick, ...attrs }, label);
const valOr = (fn, fallback) => (typeof fn === "function" ? fn() : fallback);

export function createStoreLinkRow({ key, value = "", getSearchQuery, onExtractLinks = null }) {
  const placeholder = key === "smart_link" ? "https://hypeddit.com/... or https://song.link/..." : `https://${String(key || "").replace(/_/g, "")}...`;
  const input = el("input", { type: "url", className: "text-input", value: value || "", placeholder });
  const actionsHost = el("div", { className: "store-link-actions" });

  const refreshActions = () => {
    actionsHost.innerHTML = "";
    const val = input.value.trim();
    if (val.toLowerCase().startsWith("http")) {
      if (key === "smart_link" && typeof onExtractLinks === "function") {
        const exBtn = btn("Extract Links", "ghost-btn small-btn", () =>
          Promise.resolve(onExtractLinks(input.value.trim(), exBtn)).catch((err) => toast(err.message, { kind: "error" }))
        );
        actionsHost.appendChild(exBtn);
      }
      actionsHost.append(
        btn("Copy", "ghost-btn small-btn", () => copyUrlToClipboard(input.value.trim(), formatLinkLabel(key))),
        btn("↗", "ghost-btn small-btn", () => openExternalUrl(input.value.trim()), { title: `Open ${formatLinkLabel(key)}`, "aria-label": `Open ${formatLinkLabel(key)}` })
      );
      return;
    }
    const tpl = !val ? S.staticDefaults?.store_search_templates?.[key] : null;
    if (tpl) {
      actionsHost.appendChild(btn("Find ↗", "ghost-btn small-btn", () =>
        openExternalUrl(tpl.replace("{query}", encodeURIComponent(String(valOr(getSearchQuery, "") || ""))))
      , { title: `Search ${formatLinkLabel(key)}` }));
    }
  };

  input.addEventListener("input", refreshActions);
  input.addEventListener("change", refreshActions);
  refreshActions();
  return { key, input, node: el("div", { className: "store-link-row" }, [input, actionsHost]), refreshActions };
}

const FIELD_LABEL_FALLBACKS = {
  album: "Album", label: "Label", release_date: "Release Date",
  catalog_number: "Catalog #", isrc: "ISRC", upc: "UPC",
};
const formatFieldLabel = (key) => FIELD_LABEL_FALLBACKS[key] || formatLinkLabel(key);
const extractKeys = (col) => (Array.isArray(col) ? col.map((k) => String(k || "").trim()).filter(Boolean)
  : (col && typeof col === "object" ? Object.entries(col).filter(([, v]) => Boolean(v)).map(([k]) => k) : []));

function renderLookupPreview(previewNode, res, { detail, getTitle, getArtist, onSmartLinkPick, onPreviewApplied }) {
  previewNode.innerHTML = "";
  previewNode.hidden = false;
  const repLinks = Array.isArray(res?.repaired_links) ? res.repaired_links : [];
  const clrLinks = Array.isArray(res?.cleared_links) ? res.cleared_links : [];
  const repFields = extractKeys(res?.repaired_fields);
  const clrFields = extractKeys(res?.cleared_fields);
  const repArt = Boolean(res?.repaired_artwork);
  const clrArt = Boolean(res?.cleared_artwork);
  const newScCount = Array.isArray(res?.new_soundcloud_links) ? res.new_soundcloud_links.filter(Boolean).length : 0;
  if (!res?.found && !repLinks.length && !clrLinks.length && !repFields.length && !clrFields.length && !repArt && !clrArt && !newScCount) {
    previewNode.appendChild(el("div", { className: "card-subtle" }, [
      el("p", { className: "empty-hint" }, "No public release match found across Songstats, Apple Music, Deezer, Bandcamp, SoundCloud, Discogs, MusicBrainz, or Spotify."),
    ]));
    return;
  }

  const foundLinks = Object.entries(res.links || {}).filter(([, v]) => Boolean(v)).map(([k]) => formatLinkLabel(k));
  const skippedNote = res.release_date_skipped_reason
    ? el("div", { className: "text-warn mono" }, `Date skipped (${res.release_date_skipped_reason}${res.catalog_release_date ? `: ${res.catalog_release_date}` : ""})`)
    : null;
  const repairParts = [
    ...repLinks.map((k) => `Fix ${formatLinkLabel(k)}`),
    ...clrLinks.map((k) => `Clear Polluted ${formatLinkLabel(k)}`),
    ...repFields.map((k) => `Fix ${formatFieldLabel(k)}`),
    ...clrFields.map((k) => `Clear ${formatFieldLabel(k)}`),
    ...(repArt ? ["Fix Cover Art"] : []),
    ...(clrArt ? ["Clear Pop Cover"] : []),
  ];
  const repairNote = repairParts.length ? el("div", { className: "text-warn mono" }, `Cleanup: ${repairParts.join(", ")}`) : null;
  const scSummary = newScCount > 0 ? ` · SoundCloud Uploads (+${newScCount})` : "";
  const smartUrl = res.suggested_smart_link || res.song_link_url;

  const applyBtn = btn("Apply Missing Fields", "primary-btn small-btn", async () => {
    applyBtn.disabled = true;
    try {
      const applied = await api("online_lookup", {
        project_id: detail.project_id, title: valOr(getTitle, detail.title), artist: valOr(getArtist, detail.artist),
        apply_result: true, download_cover: Boolean(res.artwork_url), repair_polluted: true,
      });
      toast("Applied missing release fields", { kind: "ok" });
      if (typeof onPreviewApplied === "function") await onPreviewApplied(applied);
      Bus.emit("project:refresh", { projectId: detail.project_id });
    } catch (err) { toast(err.message, { kind: "error" }); }
    finally { applyBtn.disabled = false; }
  });

  const smartBtn = smartUrl ? btn(`Use ${res.suggested_smart_link ? "Promo Link" : "song.link"}`, "ghost-btn small-btn", () => {
    onSmartLinkPick?.(smartUrl);
    toast("Populated Smart Link / Pre-Save field — click Save when ready", { kind: "ok" });
  }) : null;

  previewNode.appendChild(el("div", { className: "card-subtle form-stack" }, [
    el("div", { className: "muted-meta" }, `Matched via ${(res.sources || []).join(", ") || "Catalog"}`),
    el("div", {}, `Label: ${res.label || "—"} | Album: ${res.album || "—"} | Date: ${res.release_date || "—"}`),
    skippedNote,
    repairNote,
    el("div", { className: "mono muted-meta" }, `Catalog #: ${res.catalog_number || "—"} | ISRC: ${res.isrc || "—"} | UPC: ${res.upc || "—"}`),
    el("div", { className: "mono muted-meta" }, `Store Links: ${foundLinks.join(", ") || "none"}${scSummary} · Artwork: ${res.artwork_url ? "Available" : "none"}`),
    el("div", { className: "row-actions", style: { marginLeft: "0" } }, [applyBtn, smartBtn]),
  ]));
}

export function createTrackReleaseLookupBar({ detail, getTitle, getArtist, onSmartLinkPick, onPreviewApplied = null }) {
  const previewNode = el("div", { className: "lookup-preview", hidden: true });
  const pullBtn = btn("Auto-Fill Release Info", "ghost-btn small-btn", async () => {
    pullBtn.disabled = true;
    pullBtn.textContent = "Searching music stores...";
    const t0 = Date.now();
    const statusPrefix = "Searching Songstats, SoundCloud, Bandcamp & Music Stores...";
    const statusText = el("span", { className: "muted-meta mono" }, `${statusPrefix} 0.0s`);
    const fillEl = el("div", { className: "lookup-progress-fill", style: { width: "18%" } });
    previewNode.innerHTML = "";
    previewNode.hidden = false;
    previewNode.appendChild(el("div", { className: "lookup-progress-panel" }, [
      el("div", { className: "lookup-progress-head" }, [el("strong", { className: "batch-track-title" }, "Finding Release Info"), statusText]),
      el("div", { className: "lookup-progress-track" }, [fillEl]),
    ]));
    let tick = 0;
    const timerId = setInterval(() => {
      tick += 1;
      const elapsed = ((Date.now() - t0) / 1000).toFixed(1);
      statusText.textContent = `${statusPrefix} ${elapsed}s`;
      fillEl.style.width = `${18 + ((tick * 7) % 74)}%`;
    }, 100);
    try {
      const res = await api("online_lookup", {
        project_id: detail.project_id, title: valOr(getTitle, detail.title), artist: valOr(getArtist, detail.artist),
        apply_result: false, repair_polluted: true,
      });
      clearInterval(timerId);
      renderLookupPreview(previewNode, res, { detail, getTitle, getArtist, onSmartLinkPick, onPreviewApplied });
    } catch (err) {
      clearInterval(timerId);
      previewNode.innerHTML = "";
      previewNode.appendChild(el("div", { className: "card-subtle" }, [el("p", { className: "text-danger" }, `Search failed: ${err.message}`)]));
      toast(err.message, { kind: "error" });
    } finally {
      clearInterval(timerId);
      pullBtn.disabled = false;
      pullBtn.textContent = "Auto-Fill Release Info";
    }
  });
  const batchBtn = btn("Search All Songs...", "ghost-btn small-btn", () => openBatchReleaseLookupModal());
  return { buttonsNode: el("div", { className: "row-actions" }, [pullBtn, batchBtn]), previewNode };
}

export { openBatchReleaseLookupModal };
