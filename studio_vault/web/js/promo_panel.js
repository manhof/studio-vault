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
  const list = el("div", { className: "stack-list" });
  const ordered = [...submissions].reverse();
  for (const sub of ordered) {
    const row = el("div", { className: "panel-card" }, [
      el("div", { className: "panel-card-head" }, [
        el("strong", {}, sub.recipient || "Unknown Recipient"),
        el("span", { className: "chip" }, outcomeLabel(sub.outcome)),
        el("span", { className: "mono muted-text" }, sub.sent_date || ""),
        el("button", {
          type: "button",
          className: "ghost-btn small-btn",
          onClick: async () => {
            try {
              const detail = await api("delete_demo_submission", {
                project_id: projectId,
                submission_id: sub.id,
              });
              Bus.emit("detail:updated", detail);
              toast("Removed demo submission", "info");
            } catch (err) {
              toast(String(err.message || err), "error");
            }
          },
        }, "Remove"),
      ]),
      sub.feedback ? el("p", { className: "muted-text", style: "margin: 6px 0 0;" }, sub.feedback) : null,
    ]);
    list.appendChild(row);
  }
  return list;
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
