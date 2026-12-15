/**
 * Demo & Signed Promo Sharing drawer: searchable selection, per-track bounce version picker,
 * exact APFS CoW copy, batch demo-send logging, and Sent Log group editor.
 */

import { api, el, fmtBytes } from "./api.js";
import { Bus } from "./bus.js";
import { DEMO_OUTCOMES, renderSentLogView, todayIso } from "./demos_sent_log_ui.js";
import { helpTip } from "./help_tips.js";
import { S, statusMeta } from "./state.js";
import { toast } from "./toasts.js";

const MODES = {
  unsigned: {
    btnLabel: "Unsigned Demos",
    noun: "unsigned demo",
    nounPlural: "unsigned demos",
    listHeading: "Unsigned Demos",
    copyBtn: "Copy Selected Demos",
    copyPrompt: "Search and select the exact tracks & versions to copy into a clean sharing folder.",
    emptyHint: "No unsigned tracks with audio bounces found yet.",
    settingKey: "demo_export_dir",
    defaultDir: "~/Downloads/Studio Vault Demos",
  },
  signed_unreleased: {
    btnLabel: "Signed Promos",
    noun: "signed promo",
    nounPlural: "signed promos",
    listHeading: "Signed / Unreleased Promos",
    copyBtn: "Copy Selected Promos",
    copyPrompt: "Search and select the exact signed-but-unreleased tracks & versions to share as promos.",
    emptyHint: "No Signed / Unreleased tracks with audio bounces found yet.",
    settingKey: "promo_export_dir",
    defaultDir: "~/Downloads/Studio Vault Promos",
  },
  sent_log: {
    btnLabel: "Sent Log",
  },
};

function chosenBounce(cand, chosenMap) {
  const avail = Array.isArray(cand.available_bounces) && cand.available_bounces.length ? cand.available_bounces : null;
  const bid = chosenMap.get(cand.project_id) || cand.bounce_id;
  if (avail) {
    const found = avail.find((b) => b.bounce_id === bid);
    if (found) return found;
  }
  return {
    bounce_id: cand.bounce_id,
    bounce_name: cand.bounce_name,
    format: cand.format,
    file_size_bytes: cand.file_size_bytes,
    dest_filename: cand.dest_filename,
  };
}

export async function renderDemosDrawer(container, { mode = "unsigned" } = {}) {
  if (!container) return;
  let activeMode = MODES[mode] ? mode : "unsigned";
  let candidates = [];
  const selectedIds = new Set();
  const chosenBounceByPid = new Map();
  let query = "";
  let onlySelected = false;
  let includeBootlegs = false;
  let loadSeq = 0;

  const root = el("div", { className: "drawer-stack" });
  const tabsHost = el("div");
  const bodyHost = el("div", { className: "drawer-stack" });
  container.innerHTML = "";
  root.appendChild(tabsHost);
  root.appendChild(bodyHost);
  container.appendChild(root);

  const renderTabs = () => {
    tabsHost.innerHTML = "";
    tabsHost.appendChild(
      el("div", { className: "segmented-group settings-tabs" }, Object.entries(MODES).map(([k, cfg]) => el("button", {
        type: "button", className: `seg-btn${activeMode === k ? " is-active" : ""}`,
        onClick: () => { if (activeMode !== k) { activeMode = k; loadActiveMode(); } },
      }, cfg.btnLabel)))
    );
  };

  const loadActiveMode = async () => {
    const seq = ++loadSeq;
    renderTabs();
    if (activeMode === "sent_log") {
      await renderSentLogView(bodyHost);
      return;
    }
    const meta = MODES[activeMode];
    bodyHost.innerHTML = "";
    bodyHost.appendChild(el("p", { className: "muted-meta" }, `Finding ${meta.nounPlural}...`));
    let fetched = [];
    try {
      fetched = await api("export_demos_preview", { mode: activeMode, include_bootlegs: includeBootlegs });
    } catch (err) {
      if (seq !== loadSeq) return;
      bodyHost.innerHTML = "";
      bodyHost.appendChild(el("p", { className: "empty-hint" }, `Failed loading ${meta.nounPlural}: ${err.message}`));
      return;
    }
    if (seq !== loadSeq) return;
    candidates = fetched;
    selectedIds.clear();
    chosenBounceByPid.clear();
    candidates.forEach((c) => chosenBounceByPid.set(c.project_id, c.bounce_id));
    query = "";
    onlySelected = false;
    renderExportShell();
  };

  const getFiltered = () => {
    const q = query.trim().toLowerCase();
    return candidates.filter((c) => {
      if (onlySelected && !selectedIds.has(c.project_id)) return false;
      if (!q) return true;
      const b = chosenBounce(c, chosenBounceByPid);
      const st = statusMeta(c.status);
      const hay = `${c.title || ""} ${c.artist || ""} ${st.label || ""} ${c.status || ""} ${b.bounce_name || ""} ${b.dest_filename || ""} ${b.format || ""}`.toLowerCase();
      return hay.includes(q);
    });
  };

  const renderExportShell = () => {
    const m = MODES[activeMode];
    bodyHost.innerHTML = "";

    const destIn = el("input", { type: "text", className: "text-input mono", value: S.settings?.[m.settingKey] || m.defaultDir });
    const searchIn = el("input", { type: "search", className: "text-input", value: query, placeholder: "Search tracks by title, artist, status, bounce, or format..." });
    const selOnlyChk = el("input", { type: "checkbox", checked: onlySelected });
    const bootlegIncChk = el("input", { type: "checkbox", checked: includeBootlegs });
    const headingEl = el("h3", {}, "");
    const listEl = el("div", { className: "checklist-list" });
    const exportBtn = el("button", { type: "button", className: "primary-btn", disabled: true }, `${m.copyBtn} (0)`);

    const recIn = el("input", { type: "text", className: "text-input", placeholder: "Label(s), A&R, or DJ (comma-separated for multiple)" });
    const dateIn = el("input", { type: "date", className: "text-input", value: todayIso() });
    const outSel = el("select", { className: "select-input" }, DEMO_OUTCOMES.map(([k, lbl]) => el("option", { value: k }, lbl)));
    const fbIn = el("textarea", { className: "text-input", rows: 2, placeholder: "Optional notes or link sent..." });
    const logBtn = el("button", { type: "button", className: "ghost-btn", disabled: true }, "Log Demo Send (0)");

    const updateSummaryAndList = () => {
      const visible = getFiltered();
      const totalBytes = candidates
        .filter((c) => selectedIds.has(c.project_id))
        .reduce((acc, c) => acc + (chosenBounce(c, chosenBounceByPid).file_size_bytes || 0), 0);

      headingEl.textContent = `${m.listHeading} (${selectedIds.size} selected · ${visible.length}/${candidates.length} shown · ${fmtBytes(totalBytes)})`;
      exportBtn.disabled = selectedIds.size === 0;
      exportBtn.textContent = `${m.copyBtn} (${selectedIds.size})`;
      logBtn.disabled = selectedIds.size === 0;
      logBtn.textContent = `Log Demo Send (${selectedIds.size})`;

      listEl.innerHTML = "";
      if (!visible.length) {
        listEl.appendChild(el("p", { className: "empty-hint" }, candidates.length ? "No tracks match your search/filter." : m.emptyHint));
        return;
      }
      for (const c of visible) {
        const st = statusMeta(c.status);
        const cur = chosenBounce(c, chosenBounceByPid);
        const avail = Array.isArray(c.available_bounces) ? c.available_bounces : [];
        const versionPicker = avail.length > 1
          ? el("select", {
            className: "select-input",
            style: { marginTop: "4px" },
            onClick: (ev) => ev.stopPropagation(),
            onChange: (ev) => {
              chosenBounceByPid.set(c.project_id, ev.target.value);
              selectedIds.add(c.project_id);
              updateSummaryAndList();
            },
          }, avail.map((b) => el("option", { value: b.bounce_id, selected: b.bounce_id === cur.bounce_id }, `${b.bounce_name} (${b.format} · ${fmtBytes(b.file_size_bytes)})`)))
          : el("span", { className: "muted-meta mono" }, `${cur.bounce_name} -> ${cur.dest_filename}`);

        listEl.appendChild(el("div", { className: "checklist-row" }, [
          el("input", {
            type: "checkbox", checked: selectedIds.has(c.project_id),
            onChange: (ev) => {
              if (ev.target.checked) selectedIds.add(c.project_id); else selectedIds.delete(c.project_id);
              updateSummaryAndList();
            },
          }),
          el("div", { className: "form-stack", style: { flex: "1", minWidth: "0" } }, [
            el("div", { className: "pill-row" }, [
              el("strong", {}, c.artist ? `${c.artist} - ${c.title}` : c.title),
              el("span", { className: "chip", style: { borderColor: st.color } }, st.label),
              el("span", { className: "chip mono" }, `${cur.format} • ${fmtBytes(cur.file_size_bytes)}`),
            ]),
            versionPicker,
          ]),
        ]));
      }
    };

    searchIn.addEventListener("input", () => { query = searchIn.value; updateSummaryAndList(); });
    selOnlyChk.addEventListener("change", () => { onlySelected = selOnlyChk.checked; updateSummaryAndList(); });
    bootlegIncChk.addEventListener("change", () => { includeBootlegs = bootlegIncChk.checked; loadActiveMode(); });

    exportBtn.addEventListener("click", async () => {
      if (!selectedIds.size) return;
      exportBtn.disabled = true;
      exportBtn.textContent = "Copying tracks...";
      try {
        const destDir = destIn.value.trim();
        if (destDir && destDir !== S.settings?.[m.settingKey]) {
          S.settings = await api("settings_update", { patch: { [m.settingKey]: destDir } });
        }
        const selections = Array.from(selectedIds).map((pid) => ({
          project_id: pid,
          bounce_id: chosenBounceByPid.get(pid) || "",
        }));
        const res = await api("export_demos_run", { selections, dest_dir: destDir, mode: activeMode, include_bootlegs: includeBootlegs });
        toast(`Copied ${res.exported_count} ${res.exported_count === 1 ? m.noun : m.nounPlural} to ${res.dest_dir_tilde}`, {
          kind: "ok", actionLabel: "Open Folder",
          onAction: () => api("reveal_in_finder", { target_path: res.dest_dir_tilde }),
        });
      } catch (err) { toast(err.message, { kind: "error" }); }
      finally { updateSummaryAndList(); }
    });

    logBtn.addEventListener("click", async () => {
      if (!selectedIds.size) return;
      const labels = recIn.value.split(",").map((s) => s.trim()).filter(Boolean);
      if (!labels.length) {
        toast("Enter a recipient/label before logging a batch demo send.", { kind: "error" });
        return;
      }
      logBtn.disabled = true;
      try {
        const pids = Array.from(selectedIds);
        for (const rec of labels) {
          await api("batch_add_demo_submissions", {
            project_ids: pids,
            recipient: rec,
            sent_date: dateIn.value || todayIso(),
            outcome: outSel.value || "sent",
            feedback: fbIn.value.trim(),
          });
        }
        toast(`Logged demo send to ${labels.join(", ")} on ${pids.length} track(s)`, { kind: "ok" });
        fbIn.value = "";
        Bus.emit("projects:reload");
      } catch (err) {
        toast(`Batch log failed: ${err.message}`, { kind: "error" });
      } finally {
        updateSummaryAndList();
      }
    });

    const selectVisBtn = el("button", {
      type: "button", className: "ghost-btn small-btn",
      onClick: () => { getFiltered().forEach((c) => selectedIds.add(c.project_id)); updateSummaryAndList(); },
    }, "Select Visible");
    const clearBtn = el("button", {
      type: "button", className: "ghost-btn small-btn",
      onClick: () => { selectedIds.clear(); updateSummaryAndList(); },
    }, "Clear");

    bodyHost.appendChild(el("section", { className: "panel-section" }, [
      el("div", { className: "section-header" }, [el("h3", { className: "field-caption" }, ["Clean Sharing Folder", helpTip("demos_drawer")])]),
      el("p", { className: "muted-meta" }, m.copyPrompt),
      el("div", { className: "inline-form" }, [
        destIn,
        el("button", {
          type: "button", className: "ghost-btn small-btn",
          onClick: async () => {
            const picked = await api("choose_folder", { directory: destIn.value });
            if (picked) { destIn.value = picked; S.settings = await api("settings_update", { patch: { [m.settingKey]: picked } }); }
          },
        }, "Choose Folder"),
      ]),
    ]));
    bodyHost.appendChild(el("section", { className: "panel-section" }, [
      el("div", { className: "section-header" }, [headingEl, el("div", { className: "row-actions" }, [selectVisBtn, clearBtn])]),
      el("div", { className: "inline-form" }, [
        searchIn,
        el("label", { className: "checkbox-inline" }, [selOnlyChk, "Selected only"]),
        el("label", { className: "checkbox-inline" }, [bootlegIncChk, "Include bootlegs"]),
      ]),
      listEl,
      exportBtn,
    ]));
    bodyHost.appendChild(el("section", { className: "panel-section" }, [
      el("h3", {}, "Log Demo Send for Selected Tracks"),
      el("div", { className: "grid-2" }, [
        el("label", { className: "field-label" }, [el("span", { className: "field-caption" }, "Recipient / Label"), recIn]),
        el("label", { className: "field-label" }, [el("span", { className: "field-caption" }, "Sent Date"), dateIn]),
      ]),
      el("label", { className: "field-label" }, [el("span", { className: "field-caption" }, "Outcome"), outSel]),
      el("label", { className: "field-label" }, [el("span", { className: "field-caption" }, "Feedback / Notes"), fbIn]),
      logBtn,
    ]));
    updateSummaryAndList();
  };

  await loadActiveMode();
}
