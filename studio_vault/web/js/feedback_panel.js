/**
 * Timestamped @MM:SS waveform feedback popover, sortable mix checklist,
 * clipboard exporter, and general session notes panel.
 */

import { api, el, fmtTime } from "./api.js";
import { Bus } from "./bus.js";
import { S } from "./state.js";
import { modal, toast } from "./toasts.js";
import { playProjectBounce, seekToTime } from "./player.js";
import { renderWaveformPins } from "./wave.js";

const DEFAULT_MARKER_CATS = ["mix", "arrangement", "sound_design", "mastering", "vocal", "general"];
const DEFAULT_NOTE_CATS = ["general", "session", "arrangement", "todo", "collaborator"];

let markerFilter = "all"; // "all" | "open" | "resolved" | "current_bounce"
let panelInitialized = false;

const markerCategories = () => S.staticDefaults?.marker_categories?.length ? S.staticDefaults.marker_categories : DEFAULT_MARKER_CATS;
const noteCategories = () => S.staticDefaults?.note_categories?.length ? S.staticDefaults.note_categories : DEFAULT_NOTE_CATS;

function parseTimeInput(raw) {
  const txt = String(raw || "").trim();
  if (!txt) return 0;
  if (/^\d+(\.\d+)?$/.test(txt)) return Math.max(0, parseFloat(txt));
  const parts = txt.split(":").map((p) => parseFloat(p));
  if (parts.some((n) => Number.isNaN(n))) return 0;
  if (parts.length === 3) return Math.max(0, parts[0] * 3600 + parts[1] * 60 + parts[2]);
  return parts.length === 2 ? Math.max(0, parts[0] * 60 + parts[1]) : 0;
}

async function copyText(text) {
  if (navigator.clipboard?.writeText) { await navigator.clipboard.writeText(text); return; }
  const ta = el("textarea", { value: text, style: { position: "fixed", opacity: "0" } });
  document.body.appendChild(ta);
  ta.select();
  document.execCommand("copy");
  ta.remove();
}

function ensurePopoverNode() {
  let pop = document.getElementById("marker-popover");
  if (!pop) {
    const anchor = document.getElementById("wave-wrap") || document.getElementById("player-bar") || document.body;
    pop = el("div", { id: "marker-popover", className: "marker-popover", hidden: true });
    anchor.appendChild(pop);
  }
  return pop;
}

export function closeQuickMarkerPopover() {
  const pop = document.getElementById("marker-popover");
  if (pop) { pop.hidden = true; pop.innerHTML = ""; }
}

export function openQuickMarkerPopover(lockedTimeSec = null) {
  const t = Math.max(0, Number(lockedTimeSec ?? S.player.currentTime ?? 0));
  const projectId = S.player.projectId || S.activeProjectId;
  if (!projectId) {
    toast("Play a bounce or open a track first to add timestamped feedback.", { kind: "warn" });
    return;
  }
  if (S.settings?.pause_on_marker_hotkey) Bus.emit("player:pause");

  const pop = ensurePopoverNode();
  pop.innerHTML = "";
  const catSel = el("select", { className: "select-input small-input" },
    markerCategories().map((c) => el("option", { value: c }, c)));
  const input = el("input", { type: "text", className: "text-input", placeholder: "Describe mix, arrangement, or vocal note..." });

  const submit = async () => {
    const content = input.value.trim();
    if (!content) return;
    const samePlayer = S.player.projectId === projectId;
    const fbBounce = S.activeDetail?.bounces?.[0];
    const bounceFile = (samePlayer && S.player.bounceFileKey) || fbBounce?.bounce_file_key || "bounce";
    const mixVersion = (samePlayer && S.player.mixVersion) || fbBounce?.mix_version || "Original Mix";
    const bounceId = samePlayer ? S.player.bounceId : fbBounce?.bounce_id || null;
    try {
      const saved = await api("marker_save", {
        project_id: projectId, bounce_file: bounceFile, timestamp_sec: t,
        content, mix_version: mixVersion, category: catSel.value, bounce_id: bounceId,
      });
      if (samePlayer) {
        S.player.markers = [...(S.player.markers || []).filter((m) => m.marker_id !== saved.marker_id), saved]
          .sort((a, b) => a.timestamp_sec - b.timestamp_sec);
        renderWaveformPins(S.player.markers);
      }
      closeQuickMarkerPopover();
      Bus.emit("project:refresh", { projectId });
      toast(`Feedback saved @ ${saved.timestamp_fmt || fmtTime(t)}`, { kind: "ok" });
    } catch (err) { toast(err.message, { kind: "error" }); }
  };

  input.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter") { ev.preventDefault(); submit(); }
    else if (ev.key === "Escape") { ev.preventDefault(); closeQuickMarkerPopover(); }
  });

  pop.appendChild(el("div", { className: "inline-form" }, [
    el("span", { className: "chip chip-accent mono" }, `@ ${fmtTime(t)}`),
    catSel, input,
    el("button", { type: "button", className: "primary-btn small-btn", onClick: submit }, "Save"),
    el("button", { type: "button", className: "ghost-btn small-btn", onClick: closeQuickMarkerPopover }, "Esc"),
  ]));
  pop.hidden = false;
  requestAnimationFrame(() => input.focus());
}

async function jumpToMarker(projectId, detail, marker) {
  const bounces = detail.bounces || [];
  const matched = bounces.find((b) => b.bounce_id === marker.bounce_id)
    || bounces.find((b) => b.bounce_file_key === marker.bounce_file) || bounces[0];
  if (S.player.projectId === projectId && (!matched || S.player.bounceId === matched.bounce_id)) {
    seekToTime(marker.timestamp_sec);
    if (!S.player.playing) await playProjectBounce(projectId, S.player.bounceId, true, marker.timestamp_sec);
    return;
  }
  await playProjectBounce(projectId, matched?.bounce_id || null, true, marker.timestamp_sec);
}

async function editTextDialog({ title, categories, currentCat, currentText }) {
  const catSel = el("select", { className: "select-input" },
    categories.map((c) => el("option", { value: c, selected: c === currentCat }, c)));
  const txt = el("textarea", { className: "text-input", rows: 3 }, currentText);
  const ok = await modal({
    title,
    body: el("div", { className: "form-stack" }, [
      el("label", { className: "field-label" }, ["Category", catSel]),
      el("label", { className: "field-label" }, ["Note", txt]),
    ]),
    buttons: [{ label: "Cancel", value: false }, { label: "Save", value: true, primary: true }],
  });
  return ok && txt.value.trim() ? { category: catSel.value, content: txt.value.trim() } : null;
}

export function renderFeedbackTab(container, detail) {
  if (!container || !detail) return;
  container.innerHTML = "";
  const projectId = detail.project_id;
  const allMarkers = [...(detail.markers || [])].sort((a, b) => a.timestamp_sec - b.timestamp_sec);
  const bounces = detail.bounces || [];

  if (S.player.projectId === projectId) {
    S.player.markers = allMarkers;
    renderWaveformPins(allMarkers);
  }

  const filteredMarkers = allMarkers.filter((m) => {
    if (markerFilter === "open") return !m.resolved;
    if (markerFilter === "resolved") return Boolean(m.resolved);
    if (markerFilter === "current_bounce" && S.player.projectId === projectId && S.player.bounceFileKey) {
      return m.bounce_id === S.player.bounceId || m.bounce_file === S.player.bounceFileKey;
    }
    return true;
  });

  const filterBar = el("div", { className: "mode-switch" }, [
    ["all", `All (${allMarkers.length})`],
    ["open", `Open (${allMarkers.filter((m) => !m.resolved).length})`],
    ["resolved", "Resolved"],
    ["current_bounce", "Current Bounce Only"],
  ].map(([key, label]) => el("button", {
    type: "button", className: `mode-btn ${markerFilter === key ? "active" : ""}`,
    onClick: () => { markerFilter = key; renderFeedbackTab(container, detail); },
  }, label)));

  const copyBtn = el("button", {
    type: "button", className: "ghost-btn small-btn",
    onClick: async () => {
      try {
        const txt = await api("format_feedback_clipboard", {
          project_id: projectId, only_open: markerFilter === "open",
          bounce_file: markerFilter === "current_bounce" && S.player.projectId === projectId ? S.player.bounceFileKey : null,
        });
        await copyText(txt);
        toast("Mix notes copied to clipboard", { kind: "ok" });
      } catch (err) { toast(err.message, { kind: "error" }); }
    },
  }, "Copy Mix Notes");

  const defaultTime = S.player.projectId === projectId ? fmtTime(S.player.currentTime || 0) : "00:00";
  const timeIn = el("input", { type: "text", className: "text-input mono small-input", value: defaultTime, placeholder: "MM:SS" });
  const bounceSel = el("select", { className: "select-input small-input" },
    bounces.length
      ? bounces.map((b) => el("option", { value: b.bounce_id, selected: b.bounce_id === S.player.bounceId }, `${b.mix_version} — ${b.display_name}`))
      : [el("option", { value: "" }, "Original Mix")]);
  const mCatSel = el("select", { className: "select-input small-input" }, markerCategories().map((c) => el("option", { value: c }, c)));
  const mContentIn = el("input", { type: "text", className: "text-input", placeholder: "+ Add timestamped feedback..." });

  const submitInlineMarker = async (ev) => {
    ev.preventDefault();
    if (!mContentIn.value.trim()) return;
    const chosenB = bounces.find((b) => b.bounce_id === bounceSel.value) || bounces[0];
    await api("marker_save", {
      project_id: projectId, bounce_file: chosenB?.bounce_file_key || "bounce",
      timestamp_sec: parseTimeInput(timeIn.value), content: mContentIn.value.trim(),
      mix_version: chosenB?.mix_version || "Original Mix", category: mCatSel.value, bounce_id: chosenB?.bounce_id || null,
    });
    Bus.emit("project:refresh", { projectId });
    toast("Timestamped feedback added", { kind: "ok" });
  };

  const markerRows = filteredMarkers.length
    ? filteredMarkers.map((m) => el("div", { className: `checklist-row ${m.resolved ? "is-resolved" : ""}` }, [
      el("input", {
        type: "checkbox", checked: Boolean(m.resolved),
        onChange: async () => { await api("marker_toggle_resolved", { project_id: projectId, marker_id: m.marker_id, resolved: !m.resolved }); Bus.emit("project:refresh", { projectId }); },
      }),
      el("button", {
        type: "button", className: "chip chip-accent mono marker-jump-btn", title: "Play bounce from this timestamp",
        onClick: () => jumpToMarker(projectId, detail, m),
      }, `@ ${m.timestamp_fmt || fmtTime(m.timestamp_sec)}`),
      el("span", { className: "chip" }, m.category || "mix"),
      el("span", { className: "muted-meta" }, m.mix_version || m.bounce_file || ""),
      el("span", { className: "checklist-text" }, m.content),
      el("div", { className: "row-actions" }, [
        el("button", {
          type: "button", className: "ghost-btn small-btn",
          onClick: async () => {
            const ed = await editTextDialog({ title: `Edit Feedback @ ${m.timestamp_fmt || fmtTime(m.timestamp_sec)}`, categories: markerCategories(), currentCat: m.category, currentText: m.content });
            if (!ed) return;
            await api("marker_save", { project_id: projectId, bounce_file: m.bounce_file, timestamp_sec: m.timestamp_sec, content: ed.content, mix_version: m.mix_version, category: ed.category, bounce_id: m.bounce_id, resolved: m.resolved, marker_id: m.marker_id });
            Bus.emit("project:refresh", { projectId });
          },
        }, "Edit"),
        el("button", {
          type: "button", className: "ghost-btn small-btn",
          onClick: async () => { await api("marker_delete", { project_id: projectId, marker_id: m.marker_id }); Bus.emit("project:refresh", { projectId }); },
        }, "Delete"),
      ]),
    ]))
    : [el("p", { className: "empty-hint" }, "No timestamped markers match this filter. Press M during playback or double-click the waveform.")];

  const nContentIn = el("textarea", { className: "text-input", rows: 2, placeholder: "Add general session, arrangement, or collaborator note..." });
  const nCatSel = el("select", { className: "select-input small-input" }, noteCategories().map((c) => el("option", { value: c }, c)));
  const nPinChk = el("input", { type: "checkbox" });

  const submitNote = async (ev) => {
    ev.preventDefault();
    if (!nContentIn.value.trim()) return;
    await api("note_save", { project_id: projectId, content: nContentIn.value.trim(), category: nCatSel.value, pinned: nPinChk.checked, resolved: false });
    Bus.emit("project:refresh", { projectId });
    toast("Track note saved", { kind: "ok" });
  };

  const notes = detail.notes || [];
  const noteRows = notes.length
    ? notes.map((n) => el("div", { className: `checklist-row ${n.resolved ? "is-resolved" : ""}` }, [
      el("input", {
        type: "checkbox", checked: Boolean(n.resolved),
        onChange: async () => { await api("note_save", { project_id: projectId, content: n.content, category: n.category, pinned: n.pinned, resolved: !n.resolved, note_id: n.note_id }); Bus.emit("project:refresh", { projectId }); },
      }),
      n.pinned ? el("span", { className: "chip chip-warn" }, "Top Note") : null,
      el("span", { className: "chip" }, n.category || "general"),
      el("span", { className: "checklist-text" }, n.content),
      el("div", { className: "row-actions" }, [
        el("button", {
          type: "button", className: "ghost-btn small-btn",
          onClick: async () => { await api("note_save", { project_id: projectId, content: n.content, category: n.category, pinned: !n.pinned, resolved: n.resolved, note_id: n.note_id }); Bus.emit("project:refresh", { projectId }); },
        }, n.pinned ? "Unstick" : "Top"),
        el("button", {
          type: "button", className: "ghost-btn small-btn",
          onClick: async () => {
            const ed = await editTextDialog({ title: "Edit Track Note", categories: noteCategories(), currentCat: n.category, currentText: n.content });
            if (!ed) return;
            await api("note_save", { project_id: projectId, content: ed.content, category: ed.category, pinned: n.pinned, resolved: n.resolved, note_id: n.note_id });
            Bus.emit("project:refresh", { projectId });
          },
        }, "Edit"),
        el("button", {
          type: "button", className: "ghost-btn small-btn",
          onClick: async () => { await api("note_delete", { project_id: projectId, note_id: n.note_id }); Bus.emit("project:refresh", { projectId }); },
        }, "Delete"),
      ]),
    ]))
    : [el("p", { className: "empty-hint" }, "No general session notes yet.")];

  container.appendChild(el("div", { className: "drawer-stack" }, [
    el("section", { className: "panel-section" }, [
      el("div", { className: "section-header" }, [el("h3", {}, "Timestamped Bounce Feedback"), copyBtn]),
      filterBar,
      el("form", { className: "inline-form", onSubmit: submitInlineMarker }, [
        timeIn,
        el("button", { type: "button", className: "ghost-btn small-btn", onClick: () => { timeIn.value = fmtTime(S.player.currentTime || 0); } }, "@ Now"),
        bounceSel, mCatSel, mContentIn,
        el("button", { type: "submit", className: "primary-btn small-btn" }, "+ Add"),
      ]),
      el("div", { className: "checklist-list" }, markerRows),
    ]),
    el("section", { className: "panel-section" }, [
      el("div", { className: "section-header" }, [el("h3", {}, "General Track & Session Notes")]),
      el("form", { className: "form-stack", onSubmit: submitNote }, [
        nContentIn,
        el("div", { className: "inline-form" }, [
          nCatSel, el("label", { className: "checkbox-inline" }, [nPinChk, "Keep at top"]),
          el("button", { type: "submit", className: "primary-btn small-btn" }, "Add Note"),
        ]),
      ]),
      el("div", { className: "checklist-list" }, noteRows),
    ]),
  ]));
}

export function initFeedbackPanel() {
  if (panelInitialized) return;
  panelInitialized = true;
  Bus.on("marker:quick-open", ({ timeSec = null } = {}) => openQuickMarkerPopover(timeSec));
}
