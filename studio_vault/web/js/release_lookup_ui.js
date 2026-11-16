/**
 * Interactive store link rows, per-track release lookup bar, and 3-bucket batch review modal.
 */

import { api, el } from "./api.js";
import { Bus } from "./bus.js";
import { helpTip } from "./help_tips.js";
import { S } from "./state.js";
import { modal, toast } from "./toasts.js";

const LINK_LABEL_FALLBACKS = {
  spotify: "Spotify", apple_music: "Apple Music", soundcloud: "SoundCloud",
  beatport: "Beatport", traxsource: "Traxsource", bandcamp: "Bandcamp",
  smart_link: "Smart Link / Pre-Save", hypeddit: "Smart Link / Pre-Save",
};

const PILL_KEY_MAP = {
  album: "+Album", label: "+Label", release_date: "+Date", catalog_number: "+Catalog #",
  isrc: "+ISRC", upc: "+UPC", apple_music: "+Apple Music", bandcamp: "+Bandcamp",
  soundcloud: "+SoundCloud", spotify: "+Spotify", beatport: "+Beatport", traxsource: "+Traxsource",
  artwork: "+Artwork", artwork_url: "+Artwork", cover: "+Artwork",
  smart_link: "+Smart Link", suggested_smart_link: "+Smart Link", song_link_url: "+Smart Link",
};

const BUCKET_DEFS = [
  { key: "original", title: "Originals", defaultChecked: true, note: "" },
  { key: "remix", title: "Official Remixes", defaultChecked: true, note: "" },
  { key: "bootleg", title: "Bootlegs & Edits", defaultChecked: false, note: "Select the bootleg matches you want to update." },
];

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

function renderLookupPreview(previewNode, res, { detail, getTitle, getArtist, onSmartLinkPick, onPreviewApplied }) {
  previewNode.innerHTML = "";
  previewNode.hidden = false;
  if (!res?.found) {
    previewNode.appendChild(el("div", { className: "card-subtle" }, [
      el("p", { className: "empty-hint" }, "No public release match found across Apple Music, Deezer, Bandcamp, SoundCloud, Discogs, MusicBrainz, or Spotify."),
    ]));
    return;
  }

  const foundLinks = Object.entries(res.links || {}).filter(([, v]) => Boolean(v)).map(([k]) => formatLinkLabel(k));
  const skippedNote = res.release_date_skipped_reason
    ? el("div", { className: "text-warn mono" }, `Date skipped (${res.release_date_skipped_reason}${res.catalog_release_date ? `: ${res.catalog_release_date}` : ""})`)
    : null;
  const smartUrl = res.suggested_smart_link || res.song_link_url;

  const applyBtn = btn("Apply Missing Fields", "primary-btn small-btn", async () => {
    applyBtn.disabled = true;
    try {
      const applied = await api("online_lookup", {
        project_id: detail.project_id, title: valOr(getTitle, detail.title), artist: valOr(getArtist, detail.artist),
        apply_result: true, download_cover: Boolean(res.artwork_url),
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
    el("div", { className: "mono muted-meta" }, `Catalog #: ${res.catalog_number || "—"} | ISRC: ${res.isrc || "—"} | UPC: ${res.upc || "—"}`),
    el("div", { className: "mono muted-meta" }, `Store Links: ${foundLinks.join(", ") || "none"} · Artwork: ${res.artwork_url ? "Available" : "none"}`),
    el("div", { className: "row-actions", style: { marginLeft: "0" } }, [applyBtn, smartBtn]),
  ]));
}

export function createTrackReleaseLookupBar({ detail, getTitle, getArtist, onSmartLinkPick, onPreviewApplied = null }) {
  const previewNode = el("div", { className: "lookup-preview", hidden: true });
  const pullBtn = btn("Pull Release Info", "ghost-btn small-btn", async () => {
    pullBtn.disabled = true;
    pullBtn.textContent = "Pulling Release Info...";
    try {
      const res = await api("online_lookup", {
        project_id: detail.project_id, title: valOr(getTitle, detail.title), artist: valOr(getArtist, detail.artist), apply_result: false,
      });
      renderLookupPreview(previewNode, res, { detail, getTitle, getArtist, onSmartLinkPick, onPreviewApplied });
    } catch (err) { toast(err.message, { kind: "error" }); }
    finally { pullBtn.disabled = false; pullBtn.textContent = "Pull Release Info"; }
  });
  const batchBtn = btn("Batch Pull All...", "ghost-btn small-btn", () => openBatchReleaseLookupModal());
  return { buttonsNode: el("div", { className: "row-actions" }, [pullBtn, batchBtn]), previewNode };
}

function normalizeBuckets(preview) {
  const out = { original: [], remix: [], bootleg: [] };
  const list = !preview?.buckets && (preview?.items || preview?.results || preview?.tracks);
  if (Array.isArray(list)) {
    list.forEach((it) => {
      const k = String(it.bucket || it.project_type || "original").toLowerCase();
      out[k === "remix" ? "remix" : (k === "bootleg" || k === "edit" ? "bootleg" : "original")].push(it);
    });
    return out;
  }
  const b = preview?.buckets || preview || {};
  out.original = [...(b.original || b.originals || [])];
  out.remix = [...(b.remix || b.remixes || [])];
  out.bootleg = [...(b.bootleg || b.bootlegs || b.bootlegs_edits || [])];
  return out;
}

function normalizePillToken(rawKey) {
  const raw = String(rawKey || "").trim();
  if (!raw) return "";
  const key = raw.replace(/^\+/, "").toLowerCase().replace(/\s+/g, "_");
  return PILL_KEY_MAP[key] || (raw.startsWith("+") ? raw : `+${formatLinkLabel(key)}`);
}

function computeRowPills(item, { downloadArtwork, fillSmartLink }) {
  if (!item || item.found === false) return [];
  const pills = [];
  const push = (lbl) => { if (lbl && !pills.includes(lbl)) pills.push(lbl); };
  if (item.new_fields && typeof item.new_fields === "object") {
    Object.entries(item.new_fields).forEach(([k, v]) => v && push(normalizePillToken(k)));
    Object.entries(item.new_links || {}).forEach(([lk, lv]) => lv && push(normalizePillToken(lk)));
    if (downloadArtwork && item.new_artwork_available === true) push("+Artwork");
    const wantSmart = Boolean(item.new_links?.smart_link || (fillSmartLink && item.missing_smart_link));
    if (wantSmart) push("+Smart Link");
    return pills;
  }
  const rawDiff = item.diff_labels || item.diff || item.changes || item.updates || item.missing_fields;
  if (Array.isArray(rawDiff)) rawDiff.forEach((d) => push(normalizePillToken(d)));
  else if (rawDiff && typeof rawDiff === "object") {
    for (const [k, v] of Object.entries(rawDiff)) {
      if (k === "links" && v && typeof v === "object") Object.entries(v).forEach(([lk, lv]) => lv && push(normalizePillToken(lk)));
      else if (v) push(normalizePillToken(k));
    }
  } else {
    ["album", "label", "release_date", "catalog_number", "isrc", "upc"].forEach((f) => item[f] && push(PILL_KEY_MAP[f]));
    Object.entries(item.links || {}).forEach(([lk, lv]) => lv && push(normalizePillToken(lk)));
  }
  if (downloadArtwork && (item.new_artwork_available === true || item.missing_artwork === true || item.will_download_artwork === true || item.needs_artwork === true)) push("+Artwork");
  if (fillSmartLink && (item.missing_smart_link === true || item.will_fill_smart_link === true)) push("+Smart Link");
  return pills;
}

function renderBucketCard(bDef, items, { getOpts, checkedMap, onRowToggle, onBucketToggle }) {
  const itemPills = items.map((it) => [it, computeRowPills(it, getOpts())]);
  const actionable = itemPills.filter(([, pills]) => pills.length > 0).map(([it]) => it);
  const rows = itemPills.map(([it, pills]) => {
    const hasPills = pills.length > 0;
    const chk = el("input", { type: "checkbox", checked: hasPills && Boolean(checkedMap.get(it.project_id)), disabled: !hasPills });
    chk.addEventListener("change", () => { checkedMap.set(it.project_id, chk.checked); onRowToggle(); });
    return el("label", { className: "batch-track-row" }, [
      chk,
      el("div", { className: "batch-track-main" }, [
        el("div", { className: "batch-track-title" }, it.title || it.project_id),
        el("div", { className: "muted-meta mono" }, `${("existing_label" in it ? it.existing_label : (it.current_label ?? it.label)) || "—"} · ${("existing_release_date" in it ? it.existing_release_date : (it.current_release_date ?? it.release_date)) || "—"}`),
        el("div", { className: "batch-diff-row" }, hasPills
          ? pills.map((p) => el("span", { className: `diff-pill${p === "+Smart Link" || p === "+Spotify" ? " diff-pill-accent" : ""}` }, p))
          : [el("span", { className: "diff-pill diff-pill-muted" }, it.found === false ? "No match" : "Up to date")]),
      ]),
    ]);
  });

  return el("div", { className: "bucket-group-card" }, [
    el("div", { className: "bucket-group-head" }, [
      el("div", { className: "pill-row" }, [
        el("strong", {}, `${bDef.title} (${items.length})`),
        el("span", { className: "chip mono" }, `${actionable.length} matched`),
        bDef.note ? el("span", { className: "muted-meta" }, bDef.note) : null,
      ]),
      el("div", { className: "row-actions" }, [btn("All", "ghost-btn small-btn", () => onBucketToggle(actionable, true)), btn("None", "ghost-btn small-btn", () => onBucketToggle(actionable, false))]),
    ]),
    el("div", { className: "batch-track-list" }, rows),
  ]);
}

export async function openBatchReleaseLookupModal() {
  let includeUnrel = false, downloadArtwork = true, fillSmartLink = false, closed = false, preview = null;
  const checkedMap = new Map();
  const bodyWrap = el("div", { className: "batch-lookup-modal" }, [el("p", { className: "modal-copy" }, "Scanning catalogs across released tracks...")]);
  const modalPromise = modal({
    title: "Batch Pull Release Info",
    body: bodyWrap,
    buttons: [{ label: "Cancel", value: false }, { label: "Apply to Selected Tracks", value: true, primary: true }],
  });

  const getOpts = () => ({ downloadArtwork, fillSmartLink });
  const getSelectedIds = () => BUCKET_DEFS.flatMap((b) => normalizeBuckets(preview)[b.key])
    .filter((it) => checkedMap.get(it.project_id) && computeRowPills(it, getOpts()).length > 0).map((it) => it.project_id);

  const syncApplyBtn = (scanning = false) => {
    const applyEl = bodyWrap.closest(".modal-card")?.querySelector(".modal-actions .primary-btn");
    if (!applyEl) return;
    applyEl.textContent = scanning ? "Scanning..." : "Apply to Selected Tracks";
    applyEl.disabled = scanning || getSelectedIds().length === 0;
  };
  Promise.resolve().then(() => syncApplyBtn(true));

  const renderBody = () => {
    if (closed || !preview) return;
    bodyWrap.innerHTML = "";
    const buckets = normalizeBuckets(preview);
    if (!preview.credentials?.spotify_configured) {
      bodyWrap.appendChild(el("div", { className: "batch-tip-row" }, [
        el("span", { className: "chip chip-warn batch-tip-chip" }, "Tip: Add Spotify Keychain keys in Settings to also pull all Spotify URLs"),
        helpTip("catalog_api_keys"),
      ]));
    }
    const mkChk = (label, checked, onChange, extra = null) => {
      const inp = el("input", { type: "checkbox", checked });
      inp.addEventListener("change", () => onChange(inp.checked));
      return el("label", { className: "checkbox-inline" }, [inp, label, extra]);
    };
    bodyWrap.appendChild(el("div", { className: "batch-options-bar" }, [
      mkChk("Download missing 1400×1400 cover art", downloadArtwork, (v) => { downloadArtwork = v; renderBody(); }),
      mkChk("Fill empty Smart Link / Pre-Save", fillSmartLink, (v) => { fillSmartLink = v; renderBody(); }, helpTip("smart_link")),
      mkChk("Include Signed / Unreleased", includeUnrel, async (v) => { includeUnrel = v; await loadDryRun(); }),
    ]));

    let total = 0;
    for (const bDef of BUCKET_DEFS) {
      const items = buckets[bDef.key];
      if (!items.length) continue;
      total += items.length;
      bodyWrap.appendChild(renderBucketCard(bDef, items, {
        getOpts, checkedMap, onRowToggle: () => syncApplyBtn(false),
        onBucketToggle: (actionable, val) => { actionable.forEach((it) => checkedMap.set(it.project_id, val)); renderBody(); },
      }));
    }
    if (!total) bodyWrap.appendChild(el("div", { className: "empty-state" }, "No signed released tracks queued for lookup. Enable 'Include Signed / Unreleased' to scan unreleased tracks too."));
    syncApplyBtn(false);
  };

  const loadDryRun = async () => {
    syncApplyBtn(true);
    try {
      const next = await api("batch_release_lookup", { dry_run: true, include_unreleased: includeUnrel });
      if (closed) return;
      preview = next;
      BUCKET_DEFS.forEach((bDef) => normalizeBuckets(preview)[bDef.key].forEach((it) => {
        if (!checkedMap.has(it.project_id)) checkedMap.set(it.project_id, bDef.defaultChecked && computeRowPills(it, getOpts()).length > 0);
      }));
      renderBody();
    } catch (err) {
      if (closed) return;
      bodyWrap.innerHTML = "";
      bodyWrap.appendChild(el("p", { className: "text-danger" }, `Catalog scan failed: ${err.message}`));
      toast(err.message, { kind: "error" });
      syncApplyBtn(false);
    }
  };

  loadDryRun();
  const confirmed = await modalPromise;
  closed = true;
  const selectedIds = confirmed && preview ? getSelectedIds() : [];
  if (!confirmed || !selectedIds.length) return;
  try {
    toast(`Applying release metadata to ${selectedIds.length} track(s)...`, { kind: "info", ttl: 2400 });
    const res = await api("batch_release_lookup", {
      dry_run: false, project_ids: selectedIds, include_unreleased: includeUnrel,
      download_artwork: downloadArtwork, fill_smart_link: fillSmartLink,
    });
    toast(`Batch release lookup applied to ${res?.updated_count ?? res?.applied_count ?? selectedIds.length} track(s)`, { kind: "ok" });
    Bus.emit("projects:reload");
  } catch (err) { toast(err.message, { kind: "error" }); }
}
