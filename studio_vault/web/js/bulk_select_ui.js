/**
 * Always-on multi-track selection state, checkbox builders, and auto-appearing Bulk Action Bar.
 */

import { el } from "./api.js";
import { openBulkEditModal } from "./bulk_edit_modal.js";
import { Bus } from "./bus.js";
import { S } from "./state.js";

const selectedTrackIds = new Set();

export const isTrackSelected = (pid) => selectedTrackIds.has(pid);
export const selectedTrackCount = () => selectedTrackIds.size;

export function clearTrackSelection() {
  if (!selectedTrackIds.size) return;
  selectedTrackIds.clear();
  Bus.emit("bulk:changed");
}

export function toggleTrackSelection(pid, ev) {
  ev?.stopPropagation?.();
  if (!pid) return;
  if (selectedTrackIds.has(pid)) selectedTrackIds.delete(pid);
  else selectedTrackIds.add(pid);
  Bus.emit("bulk:changed");
}

export function makeTrackSelectCheckbox(pid) {
  return el("input", {
    type: "checkbox",
    className: "track-select-chk",
    checked: selectedTrackIds.has(pid),
    title: "Select track for bulk edit",
    "aria-label": "Select track",
    onClick: (ev) => ev.stopPropagation(),
    onChange: (ev) => {
      if (ev.target.checked) selectedTrackIds.add(pid);
      else selectedTrackIds.delete(pid);
      Bus.emit("bulk:changed");
    },
  });
}

export function makeSelectAllCheckbox() {
  const vis = S.filteredProjects || [];
  const allChecked = vis.length > 0 && vis.every((p) => selectedTrackIds.has(p.project_id));
  const chk = el("input", {
    type: "checkbox",
    className: "track-select-chk",
    checked: allChecked,
    title: allChecked ? "Deselect all visible tracks" : "Select all visible tracks",
    "aria-label": "Select all visible tracks",
    onClick: (ev) => ev.stopPropagation(),
    onChange: (ev) => {
      if (ev.target.checked) vis.forEach((p) => selectedTrackIds.add(p.project_id));
      else vis.forEach((p) => selectedTrackIds.delete(p.project_id));
      Bus.emit("bulk:changed");
    },
  });
  return chk;
}

export function renderBulkActionBar() {
  const host = document.getElementById("bulk-action-bar");
  if (!host) return;
  const count = selectedTrackIds.size;
  if (S.viewMode === "feedback" || count === 0) {
    host.hidden = true;
    host.innerHTML = "";
    return;
  }
  host.hidden = false;
  host.innerHTML = "";
  const visCount = (S.filteredProjects || []).length;
  host.append(
    el("strong", { className: "bulk-bar-count" }, `${count} track${count === 1 ? "" : "s"} selected`),
    el("div", { className: "row-actions" }, [
      el("button", {
        type: "button", className: "ghost-btn small-btn",
        onClick: () => { (S.filteredProjects || []).forEach((p) => selectedTrackIds.add(p.project_id)); Bus.emit("bulk:changed"); },
      }, `Select All Visible (${visCount})`),
      el("button", {
        type: "button", className: "ghost-btn small-btn",
        onClick: () => clearTrackSelection(),
      }, "Clear"),
      el("button", {
        type: "button", className: "primary-btn small-btn",
        onClick: () => openBulkEditModal(selectedTrackIds),
      }, `Bulk Edit (${count})`),
    ]),
  );
}
