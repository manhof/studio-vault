/**
 * Demos & Promo drawer tab: multi-send demo submission log and promo feedback report uploads.
 */

import { api, el } from "./api.js";
import { Bus } from "./bus.js";
import { toast } from "./toasts.js";

const OUTCOMES = [
  ["sent", "Sent"],
  ["heard", "Heard"],
  ["interested", "Interested"],
  ["feedback_received", "Feedback Received"],
  ["signed", "Signed"],
  ["declined", "Declined"],
  ["no_response", "No Response"],
];

function todayIso() {
  return new Date().toISOString().slice(0, 10);
}

function outcomeLabel(val) {
  const found = OUTCOMES.find(([k]) => k === String(val || "").toLowerCase());
  return found ? found[1] : String(val || "Sent");
}

function buildSubmissionsList(projectId, submissions) {
  if (!submissions.length) {
    return el("p", { className: "muted-text" }, "No demo submissions logged yet.");
  }
  const wrap = el("div", { className: "stack-list" });
  const ordered = [...submissions].reverse();
  const selectedIds = new Set();
  const showBulk = ordered.length >= 2;
  let bulkBar = null;
  let bulkBtn = null;

  const syncBulk = () => {
    if (!bulkBtn) return;
    bulkBtn.disabled = selectedIds.size === 0;
    bulkBtn.textContent = `Apply Bulk Edit (${selectedIds.size})`;
  };

  if (showBulk) {
    const bOutcome = el("select", { className: "text-input" }, [
      el("option", { value: "" }, "— Keep existing response —"),
      ...OUTCOMES.map(([k, lbl]) => el("option", { value: k }, lbl)),
    ]);
    const bMode = el("select", { className: "text-input" }, [
      el("option", { value: "append", selected: true }, "Append to notes"),
      el("option", { value: "replace" }, "Replace notes"),
      el("option", { value: "clear" }, "Clear notes"),
    ]);
    const bFeedback = el("textarea", { className: "text-input", rows: "2", placeholder: "Batch feedback / response notes..." });
    bMode.addEventListener("change", () => { bFeedback.disabled = bMode.value === "clear"; });
    bulkBtn = el("button", {
      type: "button", className: "primary-btn small-btn", disabled: true,
      onClick: async () => {
        if (!selectedIds.size) return;
        const payload = {
          items: Array.from(selectedIds).map((sid) => ({ project_id: projectId, submission_id: sid })),
          feedback_mode: bMode.value,
        };
        if (bOutcome.value) payload.outcome = bOutcome.value;
        if (bMode.value !== "clear" && bFeedback.value.trim()) payload.feedback = bFeedback.value.trim();
        if (!payload.outcome && !payload.feedback && bMode.value !== "clear") {
          toast("Pick a response or enter notes before applying bulk edit.", { kind: "error" });
          return;
        }
        bulkBtn.disabled = true;
        try {
          const res = await api("batch_update_demo_submissions", payload);
          const updated = await api("get_project_detail", { project_id: projectId });
          Bus.emit("detail:updated", updated);
          toast(`Updated ${res.updated_count} submission(s)`, { kind: "ok" });
        } catch (err) {
          toast(String(err.message || err), { kind: "error" });
          syncBulk();
        }
      },
    }, "Apply Bulk Edit (0)");
    bulkBar = el("div", { className: "panel-card form-stack" }, [
      el("div", { className: "panel-card-head" }, [
        el("strong", {}, "Bulk Edit Checked Submissions"),
        el("button", {
          type: "button", className: "ghost-btn small-btn",
          onClick: () => {
            const allChecked = selectedIds.size === ordered.length;
            selectedIds.clear();
            if (!allChecked) ordered.forEach((s) => selectedIds.add(s.id));
            wrap.querySelectorAll?.('input[data-sub-check="1"]')?.forEach((cb) => { cb.checked = selectedIds.has(cb.dataset.subId); });
            syncBulk();
          },
        }, "Toggle All"),
      ]),
      el("div", { className: "meta-grid" }, [bOutcome, bMode]),
      bFeedback,
      el("div", { className: "toolbar-row" }, [bulkBtn]),
    ]);
    wrap.appendChild(bulkBar);
  }

  for (const sub of ordered) {
    const editHost = el("div", {});
    let editing = false;
    const renderEditor = () => {
      editHost.innerHTML = "";
      if (!editing) return;
      const eRec = el("input", { type: "text", className: "text-input", value: sub.recipient || "", placeholder: "Recipient / Label" });
      const eDate = el("input", { type: "date", className: "text-input", value: sub.sent_date || todayIso() });
      const eOut = el("select", { className: "text-input" }, OUTCOMES.map(([k, lbl]) => el("option", { value: k, selected: k === String(sub.outcome || "sent").toLowerCase() }, lbl)));
      const eFb = el("textarea", { className: "text-input", rows: "2", value: sub.feedback || "", placeholder: "Feedback / response notes..." });
      eFb.value = sub.feedback || "";
      editHost.appendChild(el("form", {
        className: "form-stack", style: "margin-top: 8px; padding-top: 8px; border-top: 1px solid var(--line);",
        onSubmit: async (ev) => {
          ev.preventDefault();
          if (!eRec.value.trim()) { toast("Recipient cannot be empty.", { kind: "error" }); return; }
          try {
            const detail = await api("update_demo_submission", {
              project_id: projectId, submission_id: sub.id,
              recipient: eRec.value.trim(), sent_date: eDate.value || todayIso(),
              outcome: eOut.value || "sent", feedback: eFb.value.trim(),
            });
            Bus.emit("detail:updated", detail);
            toast("Updated demo submission", { kind: "ok" });
          } catch (err) { toast(String(err.message || err), { kind: "error" }); }
        },
      }, [
        el("div", { className: "meta-grid" }, [eRec, eDate, eOut]),
        eFb,
        el("div", { className: "toolbar-row", style: "gap: 6px;" }, [
          el("button", { type: "submit", className: "primary-btn small-btn" }, "Save Changes"),
          el("button", { type: "button", className: "ghost-btn small-btn", onClick: () => { editing = false; renderEditor(); } }, "Cancel"),
        ]),
      ]));
    };

    const headNodes = [];
    if (showBulk) {
      headNodes.push(el("input", {
        type: "checkbox", "data-sub-check": "1", "data-sub-id": sub.id,
        onChange: (ev) => {
          if (ev.target.checked) selectedIds.add(sub.id); else selectedIds.delete(sub.id);
          syncBulk();
        },
      }));
    }
    headNodes.push(
      el("strong", {}, sub.recipient || "Unknown Recipient"),
      el("span", { className: "chip" }, outcomeLabel(sub.outcome)),
      el("span", { className: "mono muted-text" }, sub.sent_date || ""),
      el("button", {
        type: "button", className: "ghost-btn small-btn",
        onClick: () => { editing = !editing; renderEditor(); },
      }, "Edit"),
      el("button", {
        type: "button", className: "ghost-btn small-btn",
        onClick: async () => {
          try {
            const detail = await api("delete_demo_submission", { project_id: projectId, submission_id: sub.id });
            Bus.emit("detail:updated", detail);
            toast("Removed demo submission", { kind: "info" });
          } catch (err) { toast(String(err.message || err), { kind: "error" }); }
        },
      }, "Remove"),
    );

    wrap.appendChild(el("div", { className: "panel-card" }, [
      el("div", { className: "panel-card-head" }, headNodes),
      sub.feedback ? el("p", { className: "muted-text", style: "margin: 6px 0 0; white-space: pre-line;" }, sub.feedback) : null,
      editHost,
    ]));
  }
  return wrap;
}

function buildReportsList(projectId, songFolder, reports) {
  if (!reports.length) {
    return el("p", { className: "muted-text" }, "No promo feedback reports attached yet.");
  }
  const list = el("div", { className: "stack-list" });
  for (const rep of [...reports].reverse()) {
    const fullPath = songFolder && rep.rel_path ? `${songFolder.replace(/\/$/, "")}/${rep.rel_path}` : rep.rel_path || "";
    const row = el("div", { className: "panel-card" }, [
      el("div", { className: "panel-card-head" }, [
        el("strong", {}, rep.filename || "Report"),
        el("span", { className: "mono muted-text" }, String(rep.uploaded_at || "").slice(0, 10)),
        fullPath ? el("button", {
          type: "button",
          className: "ghost-btn small-btn",
          onClick: () => api("reveal_in_finder", { path: fullPath }).catch((e) => toast(String(e), "error")),
        }, "Finder") : null,
        el("button", {
          type: "button",
          className: "ghost-btn small-btn",
          onClick: async () => {
            try {
              const detail = await api("delete_promo_report", {
                project_id: projectId,
                report_id: rep.id,
                delete_file: false,
              });
              Bus.emit("detail:updated", detail);
              toast("Detached promo report", "info");
            } catch (err) {
              toast(String(err.message || err), "error");
            }
          },
        }, "Remove"),
      ]),
      rep.notes ? el("p", { className: "muted-text", style: "margin: 6px 0 0;" }, rep.notes) : null,
    ]);
    list.appendChild(row);
  }
  return list;
}

export function renderPromoTab(container, detail) {
  if (!container || !detail) return;
  container.innerHTML = "";

  const projectId = detail.project_id;
  const submissions = Array.isArray(detail.demo_submissions) ? detail.demo_submissions : [];
  const reports = Array.isArray(detail.promo_reports) ? detail.promo_reports : [];

  const recInput = el("input", { type: "text", className: "text-input", placeholder: "Label, A&R, or DJ (e.g. Defected Records)" });
  const dateInput = el("input", { type: "date", className: "text-input", value: todayIso() });
  const outcomeSel = el("select", { className: "text-input" }, OUTCOMES.map(([k, lbl]) => el("option", { value: k }, lbl)));
  const fbInput = el("textarea", { className: "text-input", rows: "2", placeholder: "Feedback or notes from this send..." });

  const subForm = el("form", {
    className: "meta-section",
    onSubmit: async (ev) => {
      ev.preventDefault();
      if (!recInput.value.trim()) {
        toast("Enter a recipient before logging a demo send.", "error");
        return;
      }
      try {
        const updated = await api("add_demo_submission", {
          project_id: projectId,
          recipient: recInput.value.trim(),
          sent_date: dateInput.value || todayIso(),
          outcome: outcomeSel.value || "sent",
          feedback: fbInput.value.trim(),
        });
        Bus.emit("detail:updated", updated);
        toast("Logged demo submission", "success");
      } catch (err) {
        toast(String(err.message || err), "error");
      }
    },
  }, [
    el("h3", { className: "section-heading" }, `Demo Submissions (${submissions.length})`),
    el("div", { className: "meta-grid" }, [recInput, dateInput, outcomeSel]),
    fbInput,
    el("div", { className: "toolbar-row", style: "margin-top: 8px;" }, [
      el("button", { type: "submit", className: "primary-btn small-btn" }, "+ Log Demo Send"),
    ]),
  ]);

  const notesInput = el("input", { type: "text", className: "text-input", placeholder: "Optional promo report summary (e.g. 8.5/10 avg rating)" });
  const uploadBtn = el("button", {
    type: "button",
    className: "primary-btn small-btn",
    onClick: async () => {
      try {
        const chosen = await api("choose_report_file", { directory: detail.song_folder_tilde || "" });
        if (!chosen) return;
        const updated = await api("attach_promo_report", {
          project_id: projectId,
          source_path: chosen,
          notes: notesInput.value.trim(),
        });
        Bus.emit("detail:updated", updated);
        toast("Attached promo feedback report", "success");
      } catch (err) {
        toast(String(err.message || err), "error");
      }
    },
  }, "Upload Report File…");

  const reportSection = el("div", { className: "meta-section", style: "margin-top: 16px;" }, [
    el("h3", { className: "section-heading" }, `Promo Feedback Reports (${reports.length})`),
    el("div", { className: "toolbar-row", style: "gap: 8px; margin-bottom: 8px;" }, [notesInput, uploadBtn]),
    buildReportsList(projectId, detail.song_folder_tilde || "", reports),
  ]);

  container.append(subForm, buildSubmissionsList(projectId, submissions), reportSection);
}
