/**
 * Radio Show & DJ Mix conditional metadata panel and "+ Plan Mix" modal creator.
 */

import { api, el } from "./api.js";
import { Bus } from "./bus.js";
import { modal, toast } from "./toasts.js";

const MIX_TYPES = new Set(["radio_show", "dj_mix"]);
const MIX_STATUSES = new Set(["dj_mix_planned", "dj_mix_hoe", "dj_mix_other"]);

export function isRadioOrMix(projectType, status) {
  return (
    MIX_TYPES.has(String(projectType || "").toLowerCase()) ||
    MIX_STATUSES.has(String(status || "").toLowerCase())
  );
}

function fieldWrap(label, control) {
  return el("label", { className: "field-label" }, [
    el("span", { className: "field-caption" }, label),
    control,
  ]);
}

function buildMaterialsList(projectId, songFolder, materials) {
  if (!materials.length) {
    return el("p", { className: "muted-text" }, "No promo material files attached yet.");
  }
  const list = el("div", { className: "stack-list" });
  for (const mat of [...materials].reverse()) {
    const fullPath =
      songFolder && mat.rel_path ? `${songFolder.replace(/\/$/, "")}/${mat.rel_path}` : mat.rel_path || "";
    list.appendChild(
      el("div", { className: "panel-card" }, [
        el("div", { className: "panel-card-head" }, [
          el("strong", {}, mat.filename || "Promo File"),
          el("span", { className: "mono muted-text" }, String(mat.uploaded_at || "").slice(0, 10)),
          fullPath
            ? el("button", {
                type: "button",
                className: "ghost-btn small-btn",
                onClick: () => api("reveal_in_finder", { target_path: fullPath }).catch((e) => toast(e.message, { kind: "error" })),
              }, "Finder")
            : null,
          el("button", {
            type: "button",
            className: "ghost-btn small-btn",
            onClick: async () => {
              try {
                await api("delete_promo_material", { project_id: projectId, material_id: mat.id, delete_file: false });
                toast("Removed promo material", { kind: "info" });
                Bus.emit("project:refresh", { projectId });
              } catch (err) { toast(err.message, { kind: "error" }); }
            },
          }, "Remove"),
        ]),
        mat.notes ? el("p", { className: "muted-text", style: "margin: 6px 0 0;" }, mat.notes) : null,
      ])
    );
  }
  return list;
}

export function createRadioMixSection(detail) {
  const projectId = detail.project_id;
  const mix = detail.mix_meta || {};
  const materials = Array.isArray(mix.promo_materials) ? mix.promo_materials : [];

  const streamSlot = el("div", { className: "form-stack" });
  const guestIn = el("input", { type: "text", className: "text-input", value: mix.guest_mix || "", placeholder: "Guest DJ / Artist (leave blank if none)" });
  const dueIn = el("input", { type: "date", className: "text-input mono", value: mix.due_date || "" });
  const airedIn = el("input", { type: "date", className: "text-input mono", value: mix.aired_date || "" });
  const promoUrlIn = el("input", { type: "url", className: "text-input", value: mix.promo_materials_url || "", placeholder: "https://dropbox.com/... or Google Drive folder" });
  const matNotesIn = el("input", { type: "text", className: "text-input", placeholder: "Optional note (e.g. flyer, reel clip)" });
  const tracklistIn = el("textarea", { className: "text-input mono", rows: 6, placeholder: "01. Artist - Track Title\n02. ..." }, mix.tracklist || "");

  const attachBtn = el("button", {
    type: "button",
    className: "ghost-btn small-btn",
    onClick: async () => {
      try {
        const picked = await api("choose_report_file", { directory: detail.song_folder_tilde || "" });
        if (!picked) return;
        await api("attach_promo_material", { project_id: projectId, source_path: picked, notes: matNotesIn.value.trim() });
        toast("Attached promo material into Promo Materials/", { kind: "ok" });
        Bus.emit("project:refresh", { projectId });
      } catch (err) { toast(err.message, { kind: "error" }); }
    },
  }, "Attach Promo File…");

  const node = el("section", { className: "panel-section", hidden: true }, [
    el("h3", {}, "Radio Show / DJ Mix Details"),
    fieldWrap("Stream Link (SoundCloud)", streamSlot),
    el("div", { className: "grid-2" }, [
      fieldWrap("Guest Mix", guestIn),
      fieldWrap("Promo Materials Link", promoUrlIn),
      fieldWrap("Due Date", dueIn),
      fieldWrap("Aired Date", airedIn),
    ]),
    fieldWrap("Tracklist", tracklistIn),
    el("div", { className: "form-stack", style: "margin-top: 8px;" }, [
      el("span", { className: "field-caption" }, `Promo Material Files (${materials.length})`),
      el("div", { className: "toolbar-row", style: "gap: 8px;" }, [matNotesIn, attachBtn]),
      buildMaterialsList(projectId, detail.song_folder_tilde || "", materials),
    ]),
  ]);

  return {
    node,
    streamSlot,
    getMixMeta: () => ({
      guest_mix: guestIn.value.trim() || null,
      due_date: dueIn.value.trim() || null,
      aired_date: airedIn.value.trim() || null,
      promo_materials_url: promoUrlIn.value.trim() || null,
      tracklist: tracklistIn.value.trim() || null,
    }),
  };
}

export async function openPlanMixModal(onCreated) {
  const titleIn = el("input", { type: "text", className: "text-input", placeholder: "e.g. House of Ed Vol. 110" });
  const typeSel = el("select", { className: "select-input" }, [
    el("option", { value: "dj_mix" }, "dj_mix"),
    el("option", { value: "radio_show" }, "radio_show"),
  ]);
  const guestIn = el("input", { type: "text", className: "text-input", placeholder: "Optional guest DJ" });
  const dueIn = el("input", { type: "date", className: "text-input mono" });
  const airedIn = el("input", { type: "date", className: "text-input mono" });
  const streamIn = el("input", { type: "url", className: "text-input", placeholder: "https://soundcloud.com/..." });

  const body = el("div", { className: "form-stack" }, [
    el("p", { className: "modal-copy" }, "Create a planned mix card before your Ableton .als file is ready."),
    fieldWrap("Mix / Show Title", titleIn),
    el("div", { className: "grid-2" }, [
      fieldWrap("Project Type", typeSel),
      fieldWrap("Guest Mix", guestIn),
      fieldWrap("Due Date", dueIn),
      fieldWrap("Aired Date", airedIn),
    ]),
    fieldWrap("Stream Link (SoundCloud)", streamIn),
  ]);

  const ok = await modal({
    title: "Plan New Mix / Radio Show",
    body,
    buttons: [
      { label: "Cancel", value: false },
      { label: "Create Planned Mix", value: true, primary: true },
    ],
  });
  if (!ok) return;
  if (!titleIn.value.trim()) {
    toast("Enter a mix title first.", { kind: "error" });
    return;
  }
  try {
    const detail = await api("create_planned_mix", {
      title: titleIn.value.trim(),
      project_type: typeSel.value,
      due_date: dueIn.value.trim(),
      aired_date: airedIn.value.trim(),
      guest_mix: guestIn.value.trim(),
      stream_url: streamIn.value.trim(),
    });
    toast("Created planned mix card", { kind: "ok" });
    if (typeof onCreated === "function") onCreated(detail);
  } catch (err) { toast(`Create failed: ${err.message}`, { kind: "error" }); }
}
