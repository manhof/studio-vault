/**
 * Multi-track selection state, Bulk Action Bar, and 3-tab "Bulk Edit Labels & Feedback" modal
 * for Board and List views.
 */

import { api, el } from "./api.js";
import { Bus } from "./bus.js";
import { DEMO_OUTCOMES, todayIso } from "./demos_sent_log_ui.js";
import { S } from "./state.js";
import { modal, toast } from "./toasts.js";

let selectMode = false;
const selectedTrackIds = new Set();

export const isSelectMode = () => selectMode;
export const isTrackSelected = (pid) => selectedTrackIds.has(pid);
export const selectedTrackCount = () => selectedTrackIds.size;

export function toggleSelectMode(forceVal) {
  selectMode = typeof forceVal === "boolean" ? forceVal : !selectMode;
  if (!selectMode) selectedTrackIds.clear();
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
    "aria-label": "Select track",
    onClick: (ev) => ev.stopPropagation(),
    onChange: (ev) => {
      if (ev.target.checked) selectedTrackIds.add(pid);
      else selectedTrackIds.delete(pid);
      Bus.emit("bulk:changed");
    },
  });
}

export async function openBulkEditLabelsModal() {
  const pids = Array.from(selectedTrackIds);
  if (!pids.length) {
    toast("Select at least one track first.", { kind: "error" });
    return;
  }

  let existingSubs = [];
  try {
    const all = await api("list_all_demo_submissions");
    const pidSet = new Set(pids);
    existingSubs = (Array.isArray(all) ? all : []).filter((s) => pidSet.has(s.project_id));
  } catch (err) {
    toast(`Could not load existing demo sends: ${err.message}`, { kind: "error" });
  }

  let activeTab = existingSubs.length ? "update" : "log";
  const bodyHost = el("div", { className: "form-stack" });

  // Group existing demo submissions by normalized recipient label
  const recGroups = new Map();
  for (const s of existingSubs) {
    const label = String(s.recipient || "Unknown").trim() || "Unknown";
    const key = label.toLowerCase();
    if (!recGroups.has(key)) recGroups.set(key, { label, items: [] });
    recGroups.get(key).items.push(s);
  }

  // Tab 1: Update Existing Demo Sends
  const targetRecSel = el("select", { className: "select-input" }, [
    el("option", { value: "__all__" }, `All Demo Sends on Selected Tracks (${existingSubs.length})`),
    ...Array.from(recGroups.entries()).map(([k, g]) =>
      el("option", { value: k }, `${g.label} (${g.items.length} send${g.items.length === 1 ? "" : "s"})`)
    ),
  ]);
  const updOutSel = el("select", { className: "select-input" }, [
    el("option", { value: "" }, "— Keep existing response —"),
    ...DEMO_OUTCOMES.map(([k, lbl]) => el("option", { value: k }, lbl)),
  ]);
  const updDateIn = el("input", { type: "date", className: "text-input" });
  const updRecIn = el("input", { type: "text", className: "text-input", placeholder: "Keep existing label/recipient (or rename)" });
  const updModeSel = el("select", { className: "select-input" }, [
    el("option", { value: "append", selected: true }, "Append to existing notes"),
    el("option", { value: "replace" }, "Replace existing notes"),
    el("option", { value: "clear" }, "Clear notes"),
  ]);
  const updFbIn = el("textarea", { className: "text-input", rows: 3, placeholder: "Label reply, A&R feedback, or notes..." });
  updModeSel.addEventListener("change", () => { updFbIn.disabled = updModeSel.value === "clear"; });

  // Tab 2: Log New Demo Send
  const logRecIn = el("input", { type: "text", className: "text-input", placeholder: "Label, A&R, or DJ (e.g. Defected Records)" });
  const logDateIn = el("input", { type: "date", className: "text-input", value: todayIso() });
  const logOutSel = el("select", { className: "select-input" }, DEMO_OUTCOMES.map(([k, lbl]) => el("option", { value: k }, lbl)));
  const logFbIn = el("textarea", { className: "text-input", rows: 3, placeholder: "Optional feedback or send notes..." });

  // Tab 3: Set Track Record Label
  const metaLabelIn = el("input", { type: "text", className: "text-input", placeholder: "Record Label (e.g. Anjunadeep) — leave blank to clear" });

  const renderBody = () => {
    bodyHost.innerHTML = "";
    const tabBar = el("div", { className: "segmented-group" }, [
      el("button", { type: "button", className: `seg-btn${activeTab === "update" ? " is-active" : ""}`, onClick: () => { activeTab = "update"; renderBody(); } }, `Update Demo Sends (${existingSubs.length})`),
      el("button", { type: "button", className: `seg-btn${activeTab === "log" ? " is-active" : ""}`, onClick: () => { activeTab = "log"; renderBody(); } }, "Log New Demo Send"),
      el("button", { type: "button", className: `seg-btn${activeTab === "label" ? " is-active" : ""}`, onClick: () => { activeTab = "label"; renderBody(); } }, "Track Label Field"),
    ]);
    bodyHost.appendChild(tabBar);

    if (activeTab === "update") {
      if (!existingSubs.length) {
        bodyHost.appendChild(el("p", { className: "empty-hint" }, 'None of the selected tracks have logged demo sends yet. Switch to "Log New Demo Send" to add one.'));
        return;
      }
      bodyHost.appendChild(el("label", { className: "field-label" }, [el("span", { className: "field-caption" }, "Which Demo Sends to Update"), targetRecSel]));
      bodyHost.appendChild(el("div", { className: "grid-2" }, [
        el("label", { className: "field-label" }, [el("span", { className: "field-caption" }, "Response / Outcome"), updOutSel]),
        el("label", { className: "field-label" }, [el("span", { className: "field-caption" }, "Sent Date"), updDateIn]),
      ]));
      bodyHost.appendChild(el("div", { className: "grid-2" }, [
        el("label", { className: "field-label" }, [el("span", { className: "field-caption" }, "Rename Label / Recipient"), updRecIn]),
        el("label", { className: "field-label" }, [el("span", { className: "field-caption" }, "Notes Action"), updModeSel]),
      ]));
      bodyHost.appendChild(el("label", { className: "field-label" }, [el("span", { className: "field-caption" }, "Feedback / Notes"), updFbIn]));
    } else if (activeTab === "log") {
      bodyHost.appendChild(el("div", { className: "grid-2" }, [
        el("label", { className: "field-label" }, [el("span", { className: "field-caption" }, "Recipient / Label"), logRecIn]),
        el("label", { className: "field-label" }, [el("span", { className: "field-caption" }, "Sent Date"), logDateIn]),
      ]));
      bodyHost.appendChild(el("label", { className: "field-label" }, [el("span", { className: "field-caption" }, "Response / Outcome"), logOutSel]));
      bodyHost.appendChild(el("label", { className: "field-label" }, [el("span", { className: "field-caption" }, "Feedback / Notes"), logFbIn]));
    } else {
      bodyHost.appendChild(el("p", { className: "muted-meta" }, `Updates the Record Label metadata column on all ${pids.length} selected track(s).`));
      bodyHost.appendChild(el("label", { className: "field-label" }, [el("span", { className: "field-caption" }, "Record Label"), metaLabelIn]));
    }
  };
  renderBody();

  const ok = await modal({
    title: `Bulk Edit Labels & Feedback (${pids.length} Track${pids.length === 1 ? "" : "s"})`,
    body: bodyHost,
    buttons: [{ label: "Cancel", value: false }, { label: "Apply to Selected Tracks", value: true, primary: true }],
  });
  if (!ok) return;

  try {
    if (activeTab === "update") {
      const targetKey = targetRecSel.value;
      const targets = targetKey === "__all__" ? existingSubs : (recGroups.get(targetKey)?.items || []);
      if (!targets.length) { toast("No matching demo sends to update.", { kind: "error" }); return; }
      const mode = updModeSel.value || "append";
      const payload = {
        items: targets.map((s) => ({ project_id: s.project_id, submission_id: s.submission_id })),
        feedback_mode: mode,
      };
      if (updRecIn.value.trim()) payload.recipient = updRecIn.value.trim();
      if (updDateIn.value.trim()) payload.sent_date = updDateIn.value.trim();
      if (updOutSel.value) payload.outcome = updOutSel.value;
      if (mode !== "clear" && updFbIn.value.trim()) payload.feedback = updFbIn.value.trim();
      if (!payload.recipient && !payload.sent_date && !payload.outcome && !payload.feedback && mode !== "clear") {
        toast("Choose at least one field to update.", { kind: "error" });
        return;
      }
      const res = await api("batch_update_demo_submissions", payload);
      toast(`Updated ${res.updated_count} demo submission(s)`, { kind: "ok" });
    } else if (activeTab === "log") {
      if (!logRecIn.value.trim()) { toast("Enter a label or recipient first.", { kind: "error" }); return; }
      const res = await api("batch_add_demo_submissions", {
        project_ids: pids,
        recipient: logRecIn.value.trim(),
        sent_date: logDateIn.value || todayIso(),
        outcome: logOutSel.value || "sent",
        feedback: logFbIn.value.trim(),
      });
      toast(`Logged demo send to ${logRecIn.value.trim()} on ${res.updated_count} track(s)`, { kind: "ok" });
    } else {
      const lblVal = metaLabelIn.value.trim();
      let okCount = 0;
      let failCount = 0;
      for (const pid of pids) {
        try {
          await api("update_project_metadata", { project_id: pid, fields: { label: lblVal || null } });
          okCount += 1;
        } catch (_err) {
          failCount += 1;
        }
      }
      if (okCount > 0) Bus.emit("projects:reload");
      if (failCount > 0) {
        toast(`Updated ${okCount}/${pids.length} track(s); ${failCount} failed.`, { kind: "error" });
      } else {
        toast(lblVal ? `Set Record Label "${lblVal}" on ${okCount} track(s)` : `Cleared Record Label on ${okCount} track(s)`, { kind: "ok" });
      }
      return;
    }
    Bus.emit("projects:reload");
  } catch (err) {
    toast(`Bulk edit failed: ${err.message}`, { kind: "error" });
  }
}

export function renderBulkActionBar() {
  const host = document.getElementById("bulk-action-bar");
  if (!host) return;
  if (S.viewMode === "feedback" || (!selectMode && selectedTrackIds.size === 0)) {
    host.hidden = true;
    host.innerHTML = "";
    return;
  }
  host.hidden = false;
  host.innerHTML = "";
  const count = selectedTrackIds.size;
  host.append(
    el("strong", { className: "bulk-bar-count" }, `${count} track${count === 1 ? "" : "s"} selected`),
    el("span", { className: "muted-meta" }, "Click any card or row to select/deselect"),
    el("div", { className: "row-actions" }, [
      el("button", {
        type: "button", className: "ghost-btn small-btn",
        onClick: () => { (S.filteredProjects || []).forEach((p) => selectedTrackIds.add(p.project_id)); Bus.emit("bulk:changed"); },
      }, `Select Visible (${(S.filteredProjects || []).length})`),
      el("button", {
        type: "button", className: "ghost-btn small-btn", disabled: count === 0,
        onClick: () => { selectedTrackIds.clear(); Bus.emit("bulk:changed"); },
      }, "Clear"),
      el("button", {
        type: "button", className: "primary-btn small-btn", disabled: count === 0,
        onClick: () => openBulkEditLabelsModal(),
      }, `Edit Labels & Feedback (${count})`),
      el("button", {
        type: "button", className: "ghost-btn small-btn",
        onClick: () => toggleSelectMode(false),
      }, "Done"),
    ]),
  );
}
