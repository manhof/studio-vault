/**
 * Manual Track, Collaborator, Musical Key/BPM, Release, Mastering, Artwork,
 * and Online Catalog Lookup editor writing directly to project.json + SQLite.
 */

import { api, coverUrl, el } from "./api.js";
import { Bus } from "./bus.js";
import { S } from "./state.js";
import { toast } from "./toasts.js";

const CAMELOT_FALLBACK = {
  "ab minor": "1A", "g# minor": "1A", "b major": "1B", "cb major": "1B",
  "eb minor": "2A", "d# minor": "2A", "f# major": "2B", "gb major": "2B",
  "bb minor": "3A", "a# minor": "3A", "db major": "3B", "c# major": "3B",
  "f minor": "4A", "ab major": "4B", "g# major": "4B",
  "c minor": "5A", "eb major": "5B", "d# major": "5B",
  "g minor": "6A", "bb major": "6B", "a# major": "6B",
  "d minor": "7A", "f major": "7B",
  "a minor": "8A", "c major": "8B",
  "e minor": "9A", "g major": "9B",
  "b minor": "10A", "d major": "10B",
  "f# minor": "11A", "gb minor": "11A", "a major": "11B",
  "db minor": "12A", "c# minor": "12A", "e major": "12B",
};

const DEFAULT_PROJECT_TYPES = ["original", "remix", "bootleg", "edit", "radio_show", "dj_mix"];
const DEFAULT_MASTER_TYPES = [
  "unmastered", "pre-master", "self-master", "commercial-master",
  "instrumental-master", "acapella-master", "dub-master", "demo",
];
const DEFAULT_LINKS = [
  "spotify", "apple_music", "soundcloud", "beatport", "traxsource", "bandcamp", "hypeddit",
];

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
  return el("label", { className: "field-label" }, [
    el("span", { className: "field-caption" }, [label, extra]),
    control,
  ]);
}

export function renderMetadataTab(container, detail) {
  if (!container || !detail) return;
  container.innerHTML = "";

  const projectId = detail.project_id;
  const rel = detail.release || {};
  const linksObj = rel.links || {};
  const mast = detail.mastering || {};

  const titleIn = el("input", { type: "text", className: "text-input", value: detail.title || "" });
  const artistIn = el("input", { type: "text", className: "text-input", value: detail.artist || "" });
  const remixerIn = el("input", { type: "text", className: "text-input", value: detail.remixer || "" });

  const projTypes = S.staticDefaults?.project_types?.length ? S.staticDefaults.project_types : DEFAULT_PROJECT_TYPES;
  const typeSel = el("select", { className: "select-input" },
    projTypes.map((t) => el("option", { value: t, selected: t === (detail.project_type || "original") }, t)));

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

  const signedList = S.staticDefaults?.signed_statuses?.length ? S.staticDefaults.signed_statuses : ["signed/unreleased", "signed/released"];
  const isSigned = new Set(signedList.map((s) => String(s).toLowerCase())).has(String(detail.status || "").toLowerCase());

  const genreIn = el("input", { type: "text", className: "text-input", value: detail.genre || rel.genre || "" });
  const { inp: bounceDateIn, row: bounceDateRow } = makeDateRow("bounce_date", detail.bounce_date, true, "Bounce date cleared");

  const labelIn = el("input", { type: "text", className: "text-input", value: rel.label || "", placeholder: "Auto-normalized on save" });
  const albumIn = el("input", { type: "text", className: "text-input", value: rel.album || "" });
  const { inp: relDateIn, row: relDateRow } = makeDateRow("release_date", rel.release_date, isSigned, "Release date cleared");
  const relDateBadge = !isSigned ? el("span", { className: "chip mono" }, "Signed tracks only") : null;
  const catNumIn = el("input", { type: "text", className: "text-input mono", value: rel.catalog_number || "" });
  const isrcIn = el("input", { type: "text", className: "text-input mono", value: rel.isrc || "" });
  const upcIn = el("input", { type: "text", className: "text-input mono", value: rel.upc || "" });

  const linkKeys = S.staticDefaults?.supported_links?.length ? S.staticDefaults.supported_links : DEFAULT_LINKS;
  const linkInputs = {};
  const linkNodes = linkKeys.map((k) => {
    const inp = el("input", { type: "url", className: "text-input", value: linksObj[k] || "", placeholder: `https://${k.replace("_", "")}...` });
    linkInputs[k] = inp;
    return fieldWrap(k.replace("_", " "), inp);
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
  } else {
    coverBox.textContent = (detail.title || "SV").slice(0, 2).toUpperCase();
  }

  const lookupPreview = el("div", { className: "lookup-preview", hidden: true });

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

  const lookupBtn = el("button", {
    type: "button", className: "ghost-btn small-btn",
    onClick: async () => {
      lookupBtn.disabled = true;
      lookupBtn.textContent = "Searching Catalogs...";
      try {
        const res = await api("online_lookup", {
          project_id: projectId,
          title: titleIn.value.trim() || detail.title,
          artist: artistIn.value.trim() || detail.artist,
          apply_result: false,
        });
        lookupPreview.innerHTML = "";
        lookupPreview.hidden = false;
        if (!res?.found) {
          lookupPreview.appendChild(el("p", { className: "empty-hint" }, "No public release match found across iTunes, Deezer, MusicBrainz, or Discogs."));
          return;
        }
        const foundLinks = Object.entries(res.links || {}).filter(([, v]) => Boolean(v)).map(([k]) => k);
        const skippedNote = res.release_date_skipped_reason
          ? el("div", { className: "text-warn mono" }, `Date skipped (${res.release_date_skipped_reason}${res.catalog_release_date ? `: ${res.catalog_release_date}` : ""})`)
          : null;
        lookupPreview.appendChild(el("div", { className: "card-subtle form-stack" }, [
          el("div", { className: "muted-meta" }, `Matched via ${(res.sources || []).join(", ") || "Catalog"}`),
          el("div", {}, `Label: ${res.label || "—"} | Album: ${res.album || "—"} | Date: ${res.release_date || "—"}`),
          skippedNote,
          el("div", { className: "mono muted-meta" }, `ISRC: ${res.isrc || "—"} | UPC: ${res.upc || "—"} | Links: ${foundLinks.join(", ") || "none"}`),
          el("button", {
            type: "button", className: "primary-btn small-btn",
            onClick: async () => {
              await api("online_lookup", {
                project_id: projectId,
                title: titleIn.value.trim() || detail.title,
                artist: artistIn.value.trim() || detail.artist,
                apply_result: true,
                download_cover: Boolean(res.artwork_url),
              });
              toast("Applied online catalog metadata", { kind: "ok" });
              Bus.emit("project:refresh", { projectId });
            },
          }, "Apply Lookup Metadata"),
        ]));
      } catch (err) {
        toast(err.message, { kind: "error" });
      } finally {
        lookupBtn.disabled = false;
        lookupBtn.textContent = "Online Catalog Lookup (iTunes / Deezer / MusicBrainz / Discogs)";
      }
    },
  }, "Online Catalog Lookup (iTunes / Deezer / MusicBrainz / Discogs)");

  const onSave = async (ev) => {
    ev.preventDefault();
    const linksPayload = {};
    for (const [k, inp] of Object.entries(linkInputs)) {
      linksPayload[k] = inp.value.trim() || null;
    }
    const fields = {
      title: titleIn.value.trim() || "Untitled",
      artist: artistIn.value.trim() || null,
      remixer: remixerIn.value.trim() || null,
      project_type: typeSel.value,
      featured_artists: featEditor.getValues(),
      additional_collaborators: collabEditor.getValues(),
      bpm: bpmIn.value.trim() || null,
      scale: scaleIn.value.trim(),
      genre: genreIn.value.trim() || null,
      bounce_date: bounceDateIn.value.trim() || null,
      release: {
        label: labelIn.value.trim() || null,
        album: albumIn.value.trim() || null,
        release_date: isSigned ? (relDateIn.value.trim() || null) : null,
        catalog_number: catNumIn.value.trim() || null,
        isrc: isrcIn.value.trim() || null,
        upc: upcIn.value.trim() || null,
        genre: genreIn.value.trim() || null,
        links: linksPayload,
      },
      mastering: {
        type: mTypeSel.value || null,
        engineer: mEngIn.value.trim() || null,
        target_lufs: mLufsIn.value.trim() || null,
        notes: mNotesIn.value.trim() || null,
      },
    };
    try {
      await api("update_project_metadata", { project_id: projectId, fields });
      toast("Metadata saved to project.json", { kind: "ok" });
      Bus.emit("project:refresh", { projectId });
    } catch (err) { toast(`Metadata save failed: ${err.message}`, { kind: "error" }); }
  };

  container.appendChild(el("form", { className: "drawer-stack", onSubmit: onSave }, [
    el("section", { className: "panel-section" }, [
      el("div", { className: "section-header" }, [el("h3", {}, "Cover Artwork & Catalog Lookup")]),
      el("div", { className: "artwork-row" }, [coverBox, el("div", { className: "form-stack" }, [chooseArtBtn, lookupBtn])]),
      lookupPreview,
    ]),
    el("section", { className: "panel-section" }, [
      el("h3", {}, "Core Identity & Collaborators"),
      el("div", { className: "grid-2" }, [
        fieldWrap("Title", titleIn), fieldWrap("Primary Artist", artistIn),
        fieldWrap("Remixer", remixerIn), fieldWrap("Project Type", typeSel),
      ]),
      fieldWrap("Featured Artists", featEditor.node),
      fieldWrap("Additional Collaborators", collabEditor.node),
    ]),
    el("section", { className: "panel-section" }, [
      el("h3", {}, "Musical Specs"),
      el("div", { className: "grid-2" }, [
        fieldWrap("BPM", bpmIn), fieldWrap("Musical Key / Scale", scaleIn, camelotBadge),
        fieldWrap("Genre", genreIn), fieldWrap("Bounce Date", bounceDateRow),
      ]),
    ]),
    el("section", { className: "panel-section" }, [
      el("h3", {}, "Release, Label & Store Links"),
      el("div", { className: "grid-2" }, [
        fieldWrap("Record Label", labelIn), fieldWrap("Album / EP", albumIn),
        fieldWrap("Release Date", relDateRow, relDateBadge), fieldWrap("Catalog Number", catNumIn),
        fieldWrap("ISRC", isrcIn), fieldWrap("UPC", upcIn),
      ]),
      el("div", { className: "grid-2" }, linkNodes),
    ]),
    el("section", { className: "panel-section" }, [
      el("h3", {}, "Mastering Specs"),
      el("div", { className: "grid-2" }, [
        fieldWrap("Mastering Type", mTypeSel), fieldWrap("Mastering Engineer", mEngIn),
        fieldWrap("Target LUFS", mLufsIn),
      ]),
      fieldWrap("Mastering Spec Notes", mNotesIn),
    ]),
    el("div", { className: "sticky-save-bar" }, [
      el("button", { type: "submit", className: "primary-btn" }, "Save Metadata to project.json"),
    ]),
  ]));
}
