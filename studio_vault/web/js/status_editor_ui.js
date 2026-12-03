/**
 * Interactive Settings card to add, rename, reorder, recolor (7 Finder tag colors), and safely remove statuses.
 */

import { api, el } from "./api.js";
import { Bus } from "./bus.js";
import { helpTip } from "./help_tips.js";
import { S, activeFinderTagPalette, effectiveStatuses, snapToFinderTag } from "./state.js";
import { modal, toast } from "./toasts.js";

const STAGE_ROLES = [
  ["unsigned", "Unsigned / In Progress"],
  ["signed_unreleased", "Signed / Unreleased"],
  ["signed", "Signed / Released"],
  ["archived", "Archived / Other"],
];

let closeOpenMenu = null;
if (typeof document !== "undefined") {
  document.addEventListener("click", () => { if (closeOpenMenu) closeOpenMenu(); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && closeOpenMenu) closeOpenMenu(); });
}

export function createFinderColorButton(rawColor, rawTag, onSelect, { label = "Stage", disabled = false } = {}) {
  const palette = activeFinderTagPalette();
  let cur = snapToFinderTag(rawColor, rawTag);
  const dot = el("span", { className: "finder-color-dot", style: { background: cur.color } });
  const caret = el("span", { className: "finder-color-caret", "aria-hidden": "true" }, "▾");
  const menu = el("div", { className: "finder-color-menu", hidden: true });
  const trigger = el("button", {
    type: "button", className: "finder-color-btn", disabled,
    title: `Finder Tag: ${cur.finder_tag} (click to choose one of 7 Finder colors)`,
    "aria-label": `${label} Finder tag color (${cur.finder_tag})`,
    onClick: (ev) => {
      ev.stopPropagation?.();
      const willOpen = Boolean(menu.hidden);
      if (closeOpenMenu) closeOpenMenu();
      if (!willOpen) return;
      menu.innerHTML = "";
      for (const item of palette) {
        const active = item.tag === cur.finder_tag;
        menu.appendChild(el("button", {
          type: "button", className: `finder-color-opt${active ? " is-active" : ""}`,
          onClick: (e) => {
            e.stopPropagation?.();
            cur = { finder_tag: item.tag, color: item.color };
            dot.style.background = cur.color;
            trigger.title = `Finder Tag: ${cur.finder_tag} (click to choose one of 7 Finder colors)`;
            menu.hidden = true;
            closeOpenMenu = null;
            onSelect?.(cur);
          },
        }, [
          el("span", { className: "finder-color-dot", style: { background: item.color } }),
          el("span", {}, item.tag),
          active ? el("span", { className: "finder-color-check" }, "✓") : null,
        ]));
      }
      menu.hidden = false;
      closeOpenMenu = () => { menu.hidden = true; closeOpenMenu = null; };
    },
  }, [dot, caret]);

  return el("div", { className: "finder-color-picker" }, [trigger, menu]);
}

function slugifyLabel(label, existingKeys) {
  let base = String(label || "").trim().toLowerCase().replace(/[^a-z0-9/_ -]+/g, "").replace(/\s+/g, " ").replace(/^[ /_-]+|[ /_-]+$/g, "");
  if (!base) base = "stage";
  if (!existingKeys.has(base)) return base;
  let n = 2;
  while (existingKeys.has(`${base} ${n}`)) n += 1;
  return `${base} ${n}`;
}

export function renderStatusEditorSection() {
  const cloneActive = () => effectiveStatuses().map((s) => {
    const snapped = snapToFinderTag(s.color, s.finder_tag);
    return {
      key: String(s.key), label: String(s.label || s.key),
      color: snapped.color, finder_tag: snapped.finder_tag,
      role: STAGE_ROLES.some(([r]) => r === s.role) ? s.role : "unsigned",
    };
  });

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
      .map((row) => {
        const snapped = snapToFinderTag(row.color, row.finder_tag);
        return {
          key: String(row.key || "").trim(),
          label: String(row.label || "").trim() || String(row.key || "Stage"),
          color: snapped.color,
          finder_tag: snapped.finder_tag,
          role: row.role || "unsigned",
        };
      })
      .filter((row) => row.key && row.label);
    if (!clean.length) return toast("Keep at least one workflow status.", { kind: "warn" });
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
        deleted_key: row.key, reassign_to: targetSel.value, status_lifecycle: draft,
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
      const rowEl = el("div", { className: "status-editor-row", style: { "--status-color": row.color } });
      const swatch = createFinderColorButton(row.color, row.finder_tag, ({ finder_tag, color }) => {
        row.finder_tag = finder_tag;
        row.color = color;
        rowEl.style.setProperty?.("--status-color", color);
        dirty = true;
        saveBtn.className = "primary-btn small-btn";
      }, { label: row.label, disabled: saving });

      const nameIn = el("input", {
        type: "text", className: "text-input", value: row.label, maxlength: "40",
        placeholder: "Stage name",
        onInput: () => { row.label = nameIn.value; dirty = true; saveBtn.className = "primary-btn small-btn"; },
      });
      const roleSel = el("select", {
        className: "select-input", "aria-label": `${row.label} stage behavior`,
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

      rowEl.append(
        swatch, nameIn, roleSel,
        el("span", { className: "chip mono status-count-chip", title: `${nTracks} ${nTracks === 1 ? "song" : "songs"} currently in "${row.label}"` }, `${nTracks}`),
        el("div", { className: "status-editor-actions" }, [upBtn, dnBtn, delBtn])
      );
      return rowEl;
    }));

    const addBtn = el("button", {
      type: "button", className: "ghost-btn small-btn", disabled: saving || draft.length >= 24,
      onClick: () => {
        const existingKeys = new Set(draft.map((d) => d.key.toLowerCase()));
        const palette = activeFinderTagPalette();
        const pick = palette[draft.length % palette.length];
        const label = `Stage ${draft.length + 1}`;
        draft.push({
          key: slugifyLabel(label, existingKeys), label,
          color: pick.color, finder_tag: pick.tag, role: "unsigned",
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
          body: "Restore the 10 built-in track stages and default Finder tag colors? Songs already using custom stages will keep their labels until you move them.",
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
          toast("Restored default statuses & Finder tag colors", { kind: "info" });
        } catch (err) {
          toast(err.message, { kind: "error" });
        } finally {
          saving = false;
          draw();
        }
      },
    }, "Reset Defaults");

    const colHeaders = el("div", { className: "status-editor-header" }, [
      el("span", { className: "field-caption" }, ["Color", helpTip("status_colors_finder")]),
      el("span", {}, "Stage Name"),
      el("span", { className: "field-caption" }, ["Stage", helpTip("status_roles")]),
      el("span", { className: "song-count-head" }, [
        el("span", { className: "song-count-stack" }, [el("span", {}, "Song"), el("span", {}, "Count")]),
        helpTip("status_counts"),
      ]),
      el("span", { style: { textAlign: "right" } }, "Order"),
    ]);

    host.append(
      el("div", { className: "section-header" }, [
        el("h3", { className: "field-caption" }, ["Workflow Statuses & Colors", helpTip("status_editor")]),
        saveBtn,
      ]),
      el("p", { className: "muted-meta" }, "Pick one of Finder's 7 folder tag colors, rename stages, choose how each stage behaves, or reorder columns."),
      colHeaders,
      listEl,
      el("div", { className: "row-actions", style: { marginLeft: "0" } }, [addBtn, resetBtn])
    );
  };

  draw();
  return host;
}
