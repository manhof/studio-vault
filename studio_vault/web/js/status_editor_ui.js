/**
 * Interactive Settings card to add, rename, reorder, recolor, and safely remove workflow statuses.
 */

import { api, el } from "./api.js";
import { Bus } from "./bus.js";
import { helpTip } from "./help_tips.js";
import { S, effectiveStatuses } from "./state.js";
import { modal, toast } from "./toasts.js";

const STAGE_ROLES = [
  ["unsigned", "Unsigned / In Progress"],
  ["signed_unreleased", "Signed / Unreleased"],
  ["signed", "Signed / Released"],
  ["archived", "Archived / Other"],
];
const NEW_PALETTE = ["#38bdf8", "#fbbf24", "#34d399", "#a78bfa", "#fb923c", "#f472b6", "#2dd4bf", "#94a3b8"];

function slugifyLabel(label, existingKeys) {
  let base = String(label || "").trim().toLowerCase().replace(/[^a-z0-9/_ -]+/g, "").replace(/\s+/g, " ").replace(/^[ /_-]+|[ /_-]+$/g, "");
  if (!base) base = "stage";
  if (!existingKeys.has(base)) return base;
  let n = 2;
  while (existingKeys.has(`${base} ${n}`)) n += 1;
  return `${base} ${n}`;
}

export function renderStatusEditorSection() {
  const cloneActive = () => effectiveStatuses().map((s) => ({
    key: String(s.key), label: String(s.label || s.key),
    color: String(s.color || "#38bdf8").toLowerCase(),
    role: STAGE_ROLES.some(([r]) => r === s.role) ? s.role : "unsigned",
  }));

  let draft = cloneActive();
  let dirty = false;
  let saving = false;

  const host = el("section", { className: "panel-section" });
  const trackCounts = () => {
    const map = new Map();
    for (const p of S.projects || []) {
      const k = String(p.status || "").trim().toLowerCase();
      map.set(k, (map.get(k) || 0) + 1);
    }
    return map;
  };

  const applySavedLifecycle = (updatedSettings) => {
    if (updatedSettings) S.settings = updatedSettings;
    Bus.emit("settings:updated", S.settings);
    Bus.emit("projects:reload");
    Bus.emit("theme:changed", { statusColorsUpdated: true });
    dirty = false;
    draw();
  };

  const saveDraft = async () => {
    const clean = draft
      .map((row) => ({
        key: String(row.key || "").trim(),
        label: String(row.label || "").trim() || String(row.key || "Stage"),
        color: String(row.color || "#38bdf8").trim().toLowerCase(),
        role: row.role || "unsigned",
      }))
      .filter((row) => row.key && row.label);
    if (!clean.length) {
      toast("Keep at least one workflow status.", { kind: "warn" });
      return;
    }
    saving = true;
    draw();
    try {
      const updated = await api("settings_update", { patch: { status_lifecycle: clean, status_colors: {} } });
      if (updated) S.settings = updated;
      draft = cloneActive();
      applySavedLifecycle(updated);
      toast("Workflow statuses & colors saved", { kind: "ok" });
    } catch (err) {
      toast(err.message, { kind: "error" });
    } finally {
      saving = false;
      draw();
    }
  };

  const confirmDeleteWithTracks = async (idx, row, count) => {
    const remaining = draft.filter((_, i) => i !== idx);
    if (!remaining.length) return toast("Keep at least one workflow status.", { kind: "warn" });
    const targetSel = el("select", { className: "select-input" },
      remaining.map((opt) => el("option", { value: opt.key }, opt.label)));
    const ok = await modal({
      title: `Move ${count} song(s) before removing "${row.label}"`,
      body: el("div", { className: "form-stack" }, [
        el("p", { className: "modal-copy" }, `There are currently ${count} song(s) in "${row.label}". Pick where you want to move them before deleting this stage:`),
        el("label", { className: "field-label" }, ["Move existing songs to", targetSel]),
      ]),
      buttons: [{ label: "Cancel", value: false }, { label: `Move ${count} & Remove`, value: true, primary: true }],
    });
    if (!ok) return;
    saving = true;
    draw();
    try {
      const res = await api("status_delete_reassign", {
        deleted_key: row.key,
        reassign_to: targetSel.value,
        status_lifecycle: draft,
      });
      if (Array.isArray(res?.projects)) S.projects = res.projects;
      if (res?.settings) S.settings = res.settings;
      draft = cloneActive();
      applySavedLifecycle(res?.settings);
      toast(`Moved ${res?.moved_count ?? count} song(s) and removed "${row.label}"`, { kind: "ok" });
    } catch (err) {
      toast(err.message, { kind: "error" });
    } finally {
      saving = false;
      draw();
    }
  };

  const draw = () => {
    host.innerHTML = "";
    const counts = trackCounts();
    const saveBtn = el("button", {
      type: "button", className: dirty ? "primary-btn small-btn" : "ghost-btn small-btn",
      disabled: saving, onClick: saveDraft,
    }, saving ? "Saving..." : "Save Statuses");

    const listEl = el("div", { className: "checklist-list" }, draft.map((row, idx) => {
      const nTracks = counts.get(row.key.toLowerCase()) || 0;
      const swatch = el("input", {
        type: "color", className: "color-picker-input",
        value: /^#[0-9a-fA-F]{6}$/.test(row.color) ? row.color : "#38bdf8",
        "aria-label": `${row.label} color`,
        onInput: () => { row.color = swatch.value.toLowerCase(); dirty = true; saveBtn.className = "primary-btn small-btn"; },
      });
      const nameIn = el("input", {
        type: "text", className: "text-input", value: row.label, maxlength: "40",
        placeholder: "Stage name",
        onInput: () => { row.label = nameIn.value; dirty = true; saveBtn.className = "primary-btn small-btn"; },
      });
      const roleSel = el("select", {
        className: "select-input", "aria-label": "How this stage behaves",
        onChange: () => { row.role = roleSel.value; dirty = true; saveBtn.className = "primary-btn small-btn"; },
      }, STAGE_ROLES.map(([val, lbl]) => el("option", { value: val, selected: row.role === val }, lbl)));

      const upBtn = el("button", {
        type: "button", className: "ghost-btn small-btn", disabled: idx === 0 || saving, title: "Move earlier",
        onClick: () => { [draft[idx - 1], draft[idx]] = [draft[idx], draft[idx - 1]]; dirty = true; draw(); },
      }, "↑");
      const dnBtn = el("button", {
        type: "button", className: "ghost-btn small-btn", disabled: idx === draft.length - 1 || saving, title: "Move later",
        onClick: () => { [draft[idx], draft[idx + 1]] = [draft[idx + 1], draft[idx]]; dirty = true; draw(); },
      }, "↓");
      const delBtn = el("button", {
        type: "button", className: "danger-btn small-btn", disabled: draft.length <= 1 || saving, title: "Remove status",
        onClick: () => {
          if (nTracks > 0) confirmDeleteWithTracks(idx, row, nTracks);
          else { draft.splice(idx, 1); dirty = true; draw(); }
        },
      }, "×");

      return el("div", { className: "status-editor-row" }, [
        swatch, nameIn, roleSel,
        el("span", { className: "chip mono", title: `${nTracks} song(s) currently using this status` }, `${nTracks} ${nTracks === 1 ? "song" : "songs"}`),
        el("div", { className: "status-editor-actions" }, [upBtn, dnBtn, delBtn]),
      ]);
    }));

    const addBtn = el("button", {
      type: "button", className: "ghost-btn small-btn", disabled: saving || draft.length >= 24,
      onClick: () => {
        const existingKeys = new Set(draft.map((d) => d.key.toLowerCase()));
        const label = `Stage ${draft.length + 1}`;
        draft.push({
          key: slugifyLabel(label, existingKeys), label,
          color: NEW_PALETTE[draft.length % NEW_PALETTE.length], role: "unsigned",
        });
        dirty = true;
        draw();
      },
    }, "+ Add Status");

    const resetBtn = el("button", {
      type: "button", className: "ghost-btn small-btn", disabled: saving,
      onClick: async () => {
        const ok = await modal({
          title: "Reset Default Statuses?",
          body: "Restore the 10 built-in track stages and default colors? Songs already using custom stages will keep their labels until you move them.",
          buttons: [{ label: "Cancel", value: false }, { label: "Reset Defaults", value: true, primary: true }],
        });
        if (!ok) return;
        saving = true;
        draw();
        try {
          const updated = await api("settings_update", { patch: { status_lifecycle: [], status_colors: {} } });
          S.settings = updated;
          draft = cloneActive();
          applySavedLifecycle(updated);
          toast("Restored default statuses & colors", { kind: "info" });
        } catch (err) {
          toast(err.message, { kind: "error" });
        } finally {
          saving = false;
          draw();
        }
      },
    }, "Reset Defaults");

    const colHeaders = el("div", { className: "status-editor-header" }, [
      el("span", {}, "Color"),
      el("span", { style: { flex: "1 1 130px" } }, "Stage Name"),
      el("span", { className: "field-caption", style: { flex: "0 1 165px" } }, ["What It Does", helpTip("status_roles")]),
      el("span", { className: "field-caption" }, ["Songs", helpTip("status_counts")]),
      el("span", { style: { marginLeft: "auto" } }, "Order"),
    ]);

    host.append(
      el("div", { className: "section-header" }, [
        el("h3", { className: "field-caption" }, ["Workflow Statuses & Colors", helpTip("status_editor")]),
        saveBtn,
      ]),
      el("p", { className: "muted-meta" }, "Pick a color, rename stages, choose what each stage behaves like, or see how many songs are in each column."),
      colHeaders,
      listEl,
      el("div", { className: "row-actions", style: { marginLeft: "0" } }, [addBtn, resetBtn])
    );
  };

  draw();
  return host;
}
