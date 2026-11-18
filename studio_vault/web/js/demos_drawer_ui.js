/**
 * Demo & Signed Promo Sharing drawer: copies top bounces for unsigned demos or signed unreleased promos.
 */

import { api, el, fmtBytes } from "./api.js";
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
    copyPrompt: "Copy your latest unsigned tracks to a clean folder to make it easier to share.",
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
    copyPrompt: "Copy your signed-but-unreleased tracks to a clean folder to share promos with DJs or press.",
    emptyHint: "No Signed / Unreleased tracks with audio bounces found yet.",
    settingKey: "promo_export_dir",
    defaultDir: "~/Downloads/Studio Vault Promos",
  },
};

export async function renderDemosDrawer(container, { mode = "unsigned" } = {}) {
  if (!container) return;
  let activeMode = mode === "signed_unreleased" ? "signed_unreleased" : "unsigned";
  let candidates = [];
  const selectedIds = new Set();

  const loadCandidates = async () => {
    const meta = MODES[activeMode];
    container.innerHTML = "";
    container.appendChild(el("p", { className: "muted-meta" }, `Finding ${meta.nounPlural}...`));
    try {
      candidates = await api("export_demos_preview", { mode: activeMode });
    } catch (err) {
      container.innerHTML = "";
      container.appendChild(el("p", { className: "empty-hint" }, `Failed loading ${meta.nounPlural}: ${err.message}`));
      return;
    }
    selectedIds.clear();
    candidates.forEach((c) => selectedIds.add(c.project_id));
    renderBody();
  };

  const renderBody = () => {
    const m = MODES[activeMode];
    container.innerHTML = "";
    const destIn = el("input", {
      type: "text", className: "text-input mono",
      value: S.settings?.[m.settingKey] || m.defaultDir,
    });
    const totalBytes = candidates.filter((c) => selectedIds.has(c.project_id)).reduce((acc, c) => acc + (c.file_size_bytes || 0), 0);

    const exportBtn = el("button", {
      type: "button", className: "primary-btn", disabled: selectedIds.size === 0,
      onClick: async () => {
        exportBtn.disabled = true;
        exportBtn.textContent = "Copying tracks...";
        try {
          const destDir = destIn.value.trim();
          if (destDir && destDir !== S.settings?.[m.settingKey]) {
            S.settings = await api("settings_update", { patch: { [m.settingKey]: destDir } });
          }
          const res = await api("export_demos_run", { project_ids: Array.from(selectedIds), dest_dir: destDir, mode: activeMode });
          toast(`Copied ${res.exported_count} ${res.exported_count === 1 ? m.noun : m.nounPlural} to ${res.dest_dir_tilde}`, {
            kind: "ok", actionLabel: "Open Folder",
            onAction: () => api("reveal_in_finder", { target_path: res.dest_dir_tilde }),
          });
        } catch (err) { toast(err.message, { kind: "error" }); }
        finally { exportBtn.disabled = false; exportBtn.textContent = `${m.copyBtn} (${selectedIds.size})`; }
      },
    }, `${m.copyBtn} (${selectedIds.size})`);

    const rows = candidates.length
      ? candidates.map((c) => {
        const st = statusMeta(c.status);
        return el("label", { className: "checklist-row" }, [
          el("input", {
            type: "checkbox", checked: selectedIds.has(c.project_id),
            onChange: (ev) => {
              if (ev.target.checked) selectedIds.add(c.project_id); else selectedIds.delete(c.project_id);
              renderBody();
            },
          }),
          el("div", { className: "form-stack", style: { flex: "1", minWidth: "0" } }, [
            el("div", { className: "pill-row" }, [
              el("strong", {}, c.artist ? `${c.artist} - ${c.title}` : c.title),
              el("span", { className: "chip", style: { borderColor: st.color } }, st.label),
              el("span", { className: "chip mono" }, `${c.format} • ${fmtBytes(c.file_size_bytes)}`),
            ]),
            el("span", { className: "muted-meta mono" }, `${c.bounce_name} -> ${c.dest_filename}`),
          ]),
        ]);
      })
      : [el("p", { className: "empty-hint" }, m.emptyHint)];

    const modeTabs = el("div", { className: "segmented-group settings-tabs" }, Object.entries(MODES).map(([k, cfg]) => el("button", {
      type: "button", className: `seg-btn${activeMode === k ? " is-active" : ""}`,
      onClick: () => { if (activeMode !== k) { activeMode = k; loadCandidates(); } },
    }, cfg.btnLabel)));

    container.appendChild(el("div", { className: "drawer-stack" }, [
      modeTabs,
      el("section", { className: "panel-section" }, [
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
      ]),
      el("section", { className: "panel-section" }, [
        el("div", { className: "section-header" }, [
          el("h3", {}, `${m.listHeading} (${selectedIds.size}/${candidates.length} · ${fmtBytes(totalBytes)})`),
          el("button", {
            type: "button", className: "ghost-btn small-btn",
            onClick: () => {
              if (selectedIds.size === candidates.length) selectedIds.clear();
              else candidates.forEach((c) => selectedIds.add(c.project_id));
              renderBody();
            },
          }, selectedIds.size === candidates.length ? "Deselect All" : "Select All"),
        ]),
        el("div", { className: "checklist-list" }, rows),
        exportBtn,
      ]),
    ]));
  };

  await loadCandidates();
}
