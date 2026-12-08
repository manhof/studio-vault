/**
 * Manual Track, Collaborator, Musical Key/BPM, Release, Mastering, Artwork,
 * and Online Catalog Lookup editor writing directly to project.json + SQLite.
 */

import { api, coverUrl, el } from "./api.js";
import { Bus } from "./bus.js";
import { helpTip } from "./help_tips.js";
import { createLyricsSection } from "./lyrics_panel.js";
import { createRadioMixSection, isRadioOrMix } from "./mix_meta_ui.js";
import { createStoreLinkRow, createTrackReleaseLookupBar, formatLinkLabel } from "./release_lookup_ui.js";
import { createArtworkUrlRow, createFolderRenameRow, createMultiSoundCloudEditor } from "./songstats_and_art_ui.js";
import { S, isSignedStatus } from "./state.js";
import { toast } from "./toasts.js";

const CAMELOT_FALLBACK = {
  "ab minor": "1A", "g# minor": "1A", "b major": "1B", "cb major": "1B", "eb minor": "2A", "d# minor": "2A", "f# major": "2B", "gb major": "2B",
  "bb minor": "3A", "a# minor": "3A", "db major": "3B", "c# major": "3B", "f minor": "4A", "ab major": "4B", "g# major": "4B",
  "c minor": "5A", "eb major": "5B", "d# major": "5B", "g minor": "6A", "bb major": "6B", "a# major": "6B",
  "d minor": "7A", "f major": "7B", "a minor": "8A", "c major": "8B", "e minor": "9A", "g major": "9B",
  "b minor": "10A", "d major": "10B", "f# minor": "11A", "gb minor": "11A", "a major": "11B", "db minor": "12A", "c# minor": "12A", "e major": "12B",
};

const DEFAULT_PROJECT_TYPES = ["original", "remix", "bootleg", "edit", "radio_show", "dj_mix"];
const DEFAULT_MASTER_TYPES = [
  "unmastered", "pre-master", "self-master", "commercial-master",
  "instrumental-master", "acapella-master", "dub-master", "demo",
];
const DEFAULT_LINKS = ["spotify", "apple_music", "soundcloud", "youtube", "beatport", "traxsource", "bandcamp", "smart_link"];

function computeCamelot(scaleStr) {
  let norm = String(scaleStr || "").trim().toLowerCase().replace(/\s+/g, " ");
  if (!norm) return "";
  if (norm.endsWith(" min")) norm = `${norm.slice(0, -4)} minor`;
  if (norm.endsWith(" maj")) norm = `${norm.slice(0, -4)} major`;
  const map = S.staticDefaults?.camelot_map || CAMELOT_FALLBACK;
  return map[norm] || CAMELOT_FALLBACK[norm] || "";
}

function createChipEditor(initialItems, placeholder) {
  const items = [...(Array.isArray(initialItems) ? initialItems : [])].filter(Boolean);
  const chipsWrap = el("div", { className: "chip-row" });
  const input = el("input", { type: "text", className: "text-input", placeholder });

  const redraw = () => {
    chipsWrap.innerHTML = "";
    items.forEach((name, idx) => {
      chipsWrap.appendChild(el("span", { className: "chip" }, [
        name,
        el("button", {
          type: "button", className: "chip-remove", title: "Remove",
          onClick: () => { items.splice(idx, 1); redraw(); },
        }, "×"),
      ]));
    });
  };

  const commitPending = () => {
    const parts = input.value.split(",").map((s) => s.trim()).filter(Boolean);
    for (const p of parts) {
      if (!items.includes(p)) items.push(p);
    }
    input.value = "";
    redraw();
  };

  input.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter" || ev.key === ",") {
      ev.preventDefault();
      commitPending();
    } else if (ev.key === "Backspace" && !input.value && items.length) {
      items.pop();
      redraw();
    }
  });
  input.addEventListener("blur", commitPending);
  redraw();

  return {
    node: el("div", { className: "chip-editor" }, [chipsWrap, input]),
    getValues: () => { commitPending(); return [...items]; },
  };
}

function fieldWrap(label, control, extra = null) {
  const extras = Array.isArray(extra) ? extra : [extra];
  return el("label", { className: "field-label" }, [
    el("span", { className: "field-caption" }, [label, ...extras]),
    control,
  ]);
}

export function renderMetadataTab(container, detail) {
  if (!container || !detail) return;
  container.innerHTML = "";

  const projectId = detail.project_id;
  const rel = detail.release || {};
  const linksObj = { ...(rel.links || {}) };
  if (!linksObj.smart_link && linksObj.hypeddit) linksObj.smart_link = linksObj.hypeddit;
  const mast = detail.mastering || {};

  const titleIn = el("input", { type: "text", className: "text-input", value: detail.title || "" });
  const artistIn = el("input", { type: "text", className: "text-input", value: detail.artist || "" });
  const remixerIn = el("input", { type: "text", className: "text-input", value: detail.remixer || "" });

  const projTypes = S.staticDefaults?.project_types?.length ? S.staticDefaults.project_types : DEFAULT_PROJECT_TYPES;
  const typeSel = el("select", { className: "select-input" },
    projTypes.map((t) => el("option", { value: t, selected: t === (detail.project_type || "original") }, t)));
  const bootlegChk = el("input", { type: "checkbox", checked: Boolean(detail.is_bootleg || (detail.project_type || "").toLowerCase() === "bootleg") });
  typeSel.addEventListener("change", () => { if (typeSel.value === "bootleg") bootlegChk.checked = true; });

  const featEditor = createChipEditor(detail.featured_artists, "Add featured artist + Enter...");
  const collabEditor = createChipEditor(detail.collaborators || detail.additional_collaborators, "Add collaborator + Enter...");

  const bpmIn = el("input", { type: "number", step: "0.1", className: "text-input mono", value: detail.bpm ?? "" });
  const scaleIn = el("input", { type: "text", className: "text-input", value: detail.scale || "", placeholder: "e.g. A Minor" });
  const camelotBadge = el("span", { className: "chip chip-camelot mono" },
    computeCamelot(detail.scale) || detail.camelot || "—");
  scaleIn.addEventListener("input", () => {
    camelotBadge.textContent = computeCamelot(scaleIn.value) || "—";
  });

  const makeDateRow = (field, initialVal, enabled, clearMsg) => {
    const inp = el("input", { type: "date", className: "text-input mono", value: enabled ? (initialVal || "") : "", disabled: !enabled });
    if (!enabled) inp.value = "";
    const clr = el("button", {
      type: "button", className: "ghost-btn small-btn", disabled: !enabled || !inp.value,
      onClick: async () => {
        try {
          await api("clear_release_date", { project_id: projectId, field });
          inp.value = ""; clr.disabled = true;
          toast(clearMsg, { kind: "ok" });
          Bus.emit("project:refresh", { projectId });
        } catch (err) { toast(err.message, { kind: "error" }); }
      },
    }, "Clear");
    if (enabled) {
      const sync = () => { clr.disabled = !inp.value; };
      inp.addEventListener("input", sync);
      inp.addEventListener("change", sync);
    }
    return { inp, row: el("div", { className: "date-input-row" }, [inp, clr]) };
  };

  const isSigned = isSignedStatus(detail.status);

  const genreIn = el("input", { type: "text", className: "text-input", value: detail.genre || rel.genre || "" });
  const { inp: bounceDateIn, row: bounceDateRow } = makeDateRow("bounce_date", detail.bounce_date, true, "Bounce date cleared");

  const labelIn = el("input", { type: "text", className: "text-input", value: rel.label || "", placeholder: "Cleaned automatically on save" });
  const albumIn = el("input", { type: "text", className: "text-input", value: rel.album || "" });
  const { inp: relDateIn, row: relDateRow } = makeDateRow("release_date", rel.release_date, isSigned, "Release date cleared");
  const relDateBadge = !isSigned ? el("span", { className: "chip mono" }, "Signed tracks only") : null;
  const catNumIn = el("input", { type: "text", className: "text-input mono", value: rel.catalog_number || "" });
  const isrcIn = el("input", { type: "text", className: "text-input mono", value: rel.isrc || "" });
  const upcIn = el("input", { type: "text", className: "text-input mono", value: rel.upc || "" });

  const rawLinkKeys = S.staticDefaults?.supported_links?.length ? S.staticDefaults.supported_links : DEFAULT_LINKS;
  const linkKeys = [...new Set(rawLinkKeys.map((k) => (k === "hypeddit" ? "smart_link" : k)).filter(Boolean))];
  if (!linkKeys.includes("smart_link")) linkKeys.push("smart_link");

  const getSearchQuery = () => [artistIn.value.trim() || detail.artist, titleIn.value.trim() || detail.title].filter(Boolean).join(" ");
  const linkRows = {};
  let scEditor = null;
  let scFieldWrap = null;
  const expandSmartLink = async (smartUrl, btn) => {
    btn.disabled = true; btn.textContent = "Extracting...";
    try {
      const res = await api("expand_smart_link", { project_id: projectId, smart_url: smartUrl, apply: false });
      const extracted = res?.extracted_links || {};
      let filled = 0;
      for (const [plat, url] of Object.entries(extracted)) {
        if (plat === "soundcloud" && url && scEditor) {
          if (!scEditor.getAll().length) { scEditor.setLinks(url, [url]); filled += 1; }
        } else if (url && linkRows[plat] && !linkRows[plat].input.value.trim()) {
          linkRows[plat].input.value = url; linkRows[plat].refreshActions(); filled += 1;
        }
      }
      const foundCount = Object.values(extracted).filter(Boolean).length;
      toast(filled ? `Extracted ${filled} store link(s) — click Save to persist`
        : (foundCount ? "Extracted store links are already filled" : "No direct store links found on smart-link page"), { kind: filled ? "ok" : "info" });
    } finally { btn.disabled = false; btn.textContent = "Extract Links"; }
  };
  const linkNodes = linkKeys.map((k) => {
    if (k === "soundcloud") {
      scEditor = createMultiSoundCloudEditor({
        primaryUrl: linksObj.soundcloud || "",
        allUrls: rel.soundcloud_links || [],
        getSearchQuery,
      });
      scFieldWrap = fieldWrap(formatLinkLabel(k), scEditor.node, helpTip("soundcloud_links"));
      return scFieldWrap;
    }
    const row = createStoreLinkRow({
      key: k, value: linksObj[k] || "", getSearchQuery,
      onExtractLinks: k === "smart_link" ? expandSmartLink : null,
    });
    linkRows[k] = row;
    return fieldWrap(formatLinkLabel(k), row.node, k === "smart_link" ? helpTip("smart_link") : null);
  });

  const mTypes = S.staticDefaults?.master_types?.length ? S.staticDefaults.master_types : DEFAULT_MASTER_TYPES;
  const mTypeSel = el("select", { className: "select-input" }, [
    el("option", { value: "" }, "— Select —"),
    ...mTypes.map((m) => el("option", { value: m, selected: m === (mast.type || "") }, m)),
  ]);
  const mEngIn = el("input", { type: "text", className: "text-input", value: mast.engineer || "" });
  const mLufsIn = el("input", { type: "text", className: "text-input mono", value: mast.target_lufs ?? "", placeholder: "-8.5" });
  const mNotesIn = el("textarea", { className: "text-input", rows: 2 }, mast.notes || "");

  const hasArt = Boolean(detail.card?.has_artwork || detail.artwork?.file);
  const coverBox = el("div", { className: "cover-preview" });
  if (hasArt) {
    const img = el("img", { src: coverUrl(projectId, detail.updated_at || String(Date.now())), alt: detail.title });
    img.onerror = () => { coverBox.textContent = (detail.title || "SV").slice(0, 2).toUpperCase(); };
    coverBox.appendChild(img);
  } else coverBox.textContent = (detail.title || "SV").slice(0, 2).toUpperCase();

  const chooseArtBtn = el("button", {
    type: "button", className: "ghost-btn small-btn",
    onClick: async () => {
      try {
        const picked = await api("choose_image_file");
        if (!picked) return;
        await api("set_project_artwork", { project_id: projectId, source: picked });
        toast("Cover artwork bundled into Artwork/", { kind: "ok" });
        Bus.emit("project:refresh", { projectId });
      } catch (err) { toast(err.message, { kind: "error" }); }
    },
  }, "Choose Artwork Image");

  const lookupBar = createTrackReleaseLookupBar({
    detail, getTitle: () => titleIn.value.trim() || detail.title, getArtist: () => artistIn.value.trim() || detail.artist,
    onSmartLinkPick: (url) => { if (linkRows.smart_link) { linkRows.smart_link.input.value = url; linkRows.smart_link.refreshActions(); } },
  });

  const onSave = async (ev) => {
    ev.preventDefault();
    const linksPayload = {};
    for (const [k, row] of Object.entries(linkRows)) {
      if (k && k !== "hypeddit") linksPayload[k] = row.input.value.trim() || null;
    }
    if (scEditor) linksPayload.soundcloud = scEditor.getPrimary() || null;
    const fields = {
      title: titleIn.value.trim() || "Untitled", artist: artistIn.value.trim() || null,
      remixer: remixerIn.value.trim() || null, project_type: typeSel.value, is_bootleg: bootlegChk.checked || typeSel.value === "bootleg",
      featured_artists: featEditor.getValues(), additional_collaborators: collabEditor.getValues(),
      bpm: bpmIn.value.trim() || null, scale: scaleIn.value.trim(),
      genre: genreIn.value.trim() || null, bounce_date: bounceDateIn.value.trim() || null,
      release: {
        label: labelIn.value.trim() || null, album: albumIn.value.trim() || null,
        release_date: isSigned ? (relDateIn.value.trim() || null) : null,
        catalog_number: catNumIn.value.trim() || null, isrc: isrcIn.value.trim() || null,
        upc: upcIn.value.trim() || null, genre: genreIn.value.trim() || null,
        links: linksPayload, soundcloud_links: scEditor ? scEditor.getAll() : [],
      },
      mastering: {
        type: mTypeSel.value || null, engineer: mEngIn.value.trim() || null,
        target_lufs: mLufsIn.value.trim() || null, notes: mNotesIn.value.trim() || null,
      },
      mix_meta: mixSection.getMixMeta(),
    };
    try {
      await api("update_project_metadata", { project_id: projectId, fields });
      toast("Metadata saved to project.json", { kind: "ok" });
      Bus.emit("project:refresh", { projectId });
    } catch (err) { toast(`Metadata save failed: ${err.message}`, { kind: "error" }); }
  };

  const linksGrid = el("div", { className: "grid-2" }, linkNodes);
  const releaseSection = el("section", { className: "panel-section" }, [
    el("div", { className: "section-header" }, [
      el("h3", { className: "field-caption" }, ["Release, Label & Store Links", helpTip("release_section")]),
      lookupBar.buttonsNode,
    ]),
    lookupBar.previewNode,
    el("div", { className: "grid-2" }, [
      fieldWrap("Record Label", labelIn), fieldWrap("Album / EP", albumIn),
      fieldWrap("Release Date", relDateRow, relDateBadge), fieldWrap("Catalog Number", catNumIn, helpTip("catalog_number")),
      fieldWrap("ISRC", isrcIn, helpTip("isrc")), fieldWrap("UPC", upcIn, helpTip("upc")),
    ]),
    linksGrid,
  ]);
  const masteringSection = el("section", { className: "panel-section" }, [
    el("h3", { className: "field-caption" }, ["Mastering Specs", helpTip("mastering_section")]),
    el("div", { className: "grid-2" }, [
      fieldWrap("Mastering Type", mTypeSel), fieldWrap("Mastering Engineer", mEngIn),
      fieldWrap("Target LUFS", mLufsIn, helpTip("target_lufs")),
    ]),
    fieldWrap("Mastering Spec Notes", mNotesIn),
  ]);
  const mixSection = createRadioMixSection(detail);
  const syncMixVisibility = () => {
    const mixMode = isRadioOrMix(typeSel.value, detail.status);
    releaseSection.hidden = mixMode;
    masteringSection.hidden = mixMode;
    mixSection.node.hidden = !mixMode;
    if (scEditor) {
      if (mixMode) mixSection.streamSlot.appendChild(scEditor.node);
      else if (scFieldWrap) scFieldWrap.appendChild(scEditor.node);
    }
  };
  typeSel.addEventListener("change", syncMixVisibility);
  syncMixVisibility();

  container.appendChild(el("form", { className: "drawer-stack", onSubmit: onSave }, [
    el("section", { className: "panel-section" }, [
      el("div", { className: "section-header" }, [el("h3", {}, "Cover Artwork")]),
      el("div", { className: "artwork-row" }, [coverBox, el("div", { className: "form-stack" }, [chooseArtBtn, createArtworkUrlRow(projectId)])]),
    ]),
    el("section", { className: "panel-section" }, [
      el("h3", {}, "Core Identity & Collaborators"),
      el("div", { className: "grid-2" }, [
        fieldWrap("Title", titleIn), fieldWrap("Primary Artist", artistIn),
        fieldWrap("Remixer", remixerIn), fieldWrap("Project Type", typeSel),
      ]),
      el("label", { className: "checkbox-inline" }, [bootlegChk, "Bootleg (exclude from demos & promos)"]),
      createFolderRenameRow(detail, () => titleIn.value.trim() || detail.title),
      fieldWrap("Featured Artists", featEditor.node),
      fieldWrap("Additional Collaborators", collabEditor.node),
    ]),
    el("section", { className: "panel-section" }, [
      el("h3", {}, "Musical Specs"),
      el("div", { className: "grid-2" }, [
        fieldWrap("BPM", bpmIn), fieldWrap("Musical Key / Scale", scaleIn, [camelotBadge, helpTip("musical_scale")]),
        fieldWrap("Genre", genreIn), fieldWrap("Bounce Date", bounceDateRow, helpTip("bounce_date")),
      ]),
    ]),
    releaseSection,
    mixSection.node,
    createLyricsSection(detail),
    masteringSection,
    el("div", { className: "sticky-save-bar" }, [
      el("button", { type: "submit", className: "primary-btn" }, "Save Track Info"),
    ]),
  ]));
}
