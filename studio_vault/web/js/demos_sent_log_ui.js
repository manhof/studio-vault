/**
 * Searchable Sent Demos Log & Group-Edit tab inside the Demos/Promos drawer.
 */

import { api, el } from "./api.js";
import { Bus } from "./bus.js";
import { modal, toast } from "./toasts.js";

export const DEMO_OUTCOMES = [
  ["sent", "Sent"],
  ["heard", "Heard"],
  ["interested", "Interested"],
  ["feedback_received", "Feedback Received"],
  ["signed", "Signed"],
  ["declined", "Declined"],
  ["no_response", "No Response"],
];

export function todayIso() {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

function outcomeLabel(val) {
  const found = DEMO_OUTCOMES.find(([k]) => k === String(val || "").toLowerCase());
  return found ? found[1] : String(val || "Sent");
}

export async function renderSentLogView(host) {
  host.innerHTML = "";
  host.appendChild(el("p", { className: "muted-meta" }, "Loading sent demo history..."));

  let allItems = [];
  const selectedKeys = new Map();
  let query = "";
  let outcomeFilter = "";

  const loadAll = async () => {
    try {
      allItems = await api("list_all_demo_submissions");
    } catch (err) {
      host.innerHTML = "";
      host.appendChild(el("p", { className: "empty-hint" }, `Failed loading sent log: ${err.message}`));
      return;
    }
    selectedKeys.clear();
    renderShell();
  };

  const getFiltered = () => {
    const q = query.trim().toLowerCase();
    return allItems.filter((it) => {
      if (outcomeFilter && String(it.outcome || "").toLowerCase() !== outcomeFilter) return false;
      if (!q) return true;
      const hay = `${it.title || ""} ${it.artist || ""} ${it.recipient || ""} ${it.sent_date || ""} ${it.outcome || ""} ${it.feedback || ""}`.toLowerCase();
      return hay.includes(q);
    });
  };

  const renderShell = () => {
    host.innerHTML = "";
    const searchIn = el("input", {
      type: "search", className: "text-input", value: query,
      placeholder: "Search sent demos by label, track, artist, date, or notes...",
    });
    const filterSel = el("select", { className: "select-input", style: { maxWidth: "180px" } }, [
      el("option", { value: "", selected: !outcomeFilter }, "All Outcomes"),
      ...DEMO_OUTCOMES.map(([k, lbl]) => el("option", { value: k, selected: outcomeFilter === k }, lbl)),
    ]);

    const headingEl = el("h3", {}, "");
    const listEl = el("div", { className: "checklist-list" });
    const recIn = el("input", { type: "text", className: "text-input", placeholder: "Keep existing recipient (or type new)" });
    const dateIn = el("input", { type: "date", className: "text-input" });
    const outSel = el("select", { className: "select-input" }, [
      el("option", { value: "" }, "— Keep existing outcome —"),
      ...DEMO_OUTCOMES.map(([k, lbl]) => el("option", { value: k }, lbl)),
    ]);
    const fbModeSel = el("select", { className: "select-input" }, [
      el("option", { value: "append", selected: true }, "Append to existing notes"),
      el("option", { value: "replace" }, "Replace existing notes"),
      el("option", { value: "clear" }, "Clear notes"),
    ]);
    const fbIn = el("textarea", { className: "text-input", rows: 2, placeholder: "Optional feedback/response notes (leave blank to keep existing)" });
    fbModeSel.addEventListener("change", () => { fbIn.disabled = fbModeSel.value === "clear"; });
    const applyBtn = el("button", { type: "button", className: "primary-btn", disabled: true }, "Apply Group Edit (0)");

    const promptEditOne = async (it) => {
      const eRec = el("input", { type: "text", className: "text-input", value: it.recipient || "" });
      const eDate = el("input", { type: "date", className: "text-input", value: it.sent_date || todayIso() });
      const eOut = el("select", { className: "select-input" }, DEMO_OUTCOMES.map(([k, lbl]) => el("option", { value: k, selected: k === String(it.outcome || "sent").toLowerCase() }, lbl)));
      const eFb = el("textarea", { className: "text-input", rows: 3, placeholder: "Feedback or response notes..." });
      eFb.value = it.feedback || "";
      const ok = await modal({
        title: `Edit Submission — ${it.title || "Track"}`,
        body: el("div", { className: "form-stack" }, [
          el("div", { className: "grid-2" }, [
            el("label", { className: "field-label" }, [el("span", { className: "field-caption" }, "Response / Outcome"), eOut]),
            el("label", { className: "field-label" }, [el("span", { className: "field-caption" }, "Sent Date"), eDate]),
          ]),
          el("label", { className: "field-label" }, [el("span", { className: "field-caption" }, "Recipient / Label"), eRec]),
          el("label", { className: "field-label" }, [el("span", { className: "field-caption" }, "Feedback / Notes"), eFb]),
        ]),
        buttons: [{ label: "Cancel", value: false }, { label: "Save Changes", value: true, primary: true }],
      });
      if (!ok) return;
      if (!eRec.value.trim()) {
        toast("Recipient cannot be empty.", { kind: "error" });
        return;
      }
      try {
        await api("update_demo_submission", {
          project_id: it.project_id, submission_id: it.submission_id,
          recipient: eRec.value.trim(), sent_date: eDate.value || todayIso(),
          outcome: eOut.value || "sent", feedback: eFb.value.trim(),
        });
        toast("Updated demo submission", { kind: "ok" });
        Bus.emit("projects:reload");
        await loadAll();
      } catch (err) { toast(`Update failed: ${err.message}`, { kind: "error" }); }
    };

    const batchKeyOf = (it) => `${String(it.recipient || "").trim().toLowerCase()}::${String(it.sent_date || "").trim()}`;

    const updateList = () => {
      const visible = getFiltered();
      const batchCounts = new Map();
      for (const it of visible) {
        const bk = batchKeyOf(it);
        batchCounts.set(bk, (batchCounts.get(bk) || 0) + 1);
      }
      headingEl.textContent = `Sent Demos (${selectedKeys.size} selected · ${visible.length}/${allItems.length} shown)`;
      applyBtn.disabled = selectedKeys.size === 0;
      applyBtn.textContent = `Apply Group Edit (${selectedKeys.size})`;
      listEl.innerHTML = "";
      if (!visible.length) {
        listEl.appendChild(el("p", { className: "empty-hint" }, allItems.length ? "No sent demos match your search." : "No demo submissions logged yet."));
        return;
      }
      for (const it of visible) {
        const key = `${it.project_id}::${it.submission_id}`;
        const bk = batchKeyOf(it);
        const bCount = batchCounts.get(bk) || 0;
        listEl.appendChild(el("div", { className: "checklist-row" }, [
          el("input", {
            type: "checkbox", checked: selectedKeys.has(key),
            onChange: (ev) => {
              if (ev.target.checked) selectedKeys.set(key, { project_id: it.project_id, submission_id: it.submission_id });
              else selectedKeys.delete(key);
              updateList();
            },
          }),
          el("div", { className: "form-stack", style: { flex: "1", minWidth: "0" } }, [
            el("div", { className: "pill-row" }, [
              el("strong", {}, it.artist ? `${it.artist} - ${it.title}` : it.title),
              el("span", { className: "chip" }, it.recipient || "Unknown"),
              el("span", { className: "chip" }, outcomeLabel(it.outcome)),
              el("span", { className: "muted-meta mono" }, it.sent_date || ""),
            ]),
            it.feedback ? el("span", { className: "muted-meta", style: { whiteSpace: "pre-line" } }, it.feedback) : null,
          ]),
          el("div", { className: "row-actions" }, [
            bCount >= 2 ? el("button", {
              type: "button", className: "ghost-btn small-btn",
              onClick: () => {
                for (const m of visible) {
                  if (batchKeyOf(m) === bk) selectedKeys.set(`${m.project_id}::${m.submission_id}`, { project_id: m.project_id, submission_id: m.submission_id });
                }
                updateList();
              },
            }, `Select Batch (${bCount})`) : null,
            el("button", { type: "button", className: "ghost-btn small-btn", onClick: () => promptEditOne(it) }, "Edit"),
          ]),
        ]));
      }
    };

    searchIn.addEventListener("input", () => { query = searchIn.value; updateList(); });
    filterSel.addEventListener("change", () => { outcomeFilter = filterSel.value; updateList(); });

    applyBtn.addEventListener("click", async () => {
      if (!selectedKeys.size) return;
      const mode = fbModeSel.value || "append";
      const payload = { items: Array.from(selectedKeys.values()), feedback_mode: mode };
      if (recIn.value.trim()) payload.recipient = recIn.value.trim();
      if (dateIn.value.trim()) payload.sent_date = dateIn.value.trim();
      if (outSel.value) payload.outcome = outSel.value;
      if (mode !== "clear" && fbIn.value.trim()) payload.feedback = fbIn.value.trim();
      if (!payload.recipient && !payload.sent_date && !payload.outcome && !payload.feedback && mode !== "clear") {
        toast("Choose at least one field (Outcome, Recipient, Date, or Notes) to update.", { kind: "error" });
        return;
      }
      applyBtn.disabled = true;
      try {
        const res = await api("batch_update_demo_submissions", payload);
        toast(`Updated ${res.updated_count} sent demo record(s)`, { kind: "ok" });
        Bus.emit("projects:reload");
        await loadAll();
      } catch (err) {
        toast(`Group edit failed: ${err.message}`, { kind: "error" });
        applyBtn.disabled = false;
      }
    });

    const selectVisBtn = el("button", {
      type: "button", className: "ghost-btn small-btn",
      onClick: () => {
        for (const it of getFiltered()) {
          selectedKeys.set(`${it.project_id}::${it.submission_id}`, { project_id: it.project_id, submission_id: it.submission_id });
        }
        updateList();
      },
    }, "Select Visible");
    const clearBtn = el("button", {
      type: "button", className: "ghost-btn small-btn",
      onClick: () => { selectedKeys.clear(); updateList(); },
    }, "Clear");

    host.appendChild(el("section", { className: "panel-section" }, [
      el("div", { className: "section-header" }, [headingEl, el("div", { className: "row-actions" }, [selectVisBtn, clearBtn])]),
      el("div", { className: "inline-form" }, [searchIn, filterSel]),
      listEl,
    ]));
    host.appendChild(el("section", { className: "panel-section" }, [
      el("h3", {}, "Group Edit Selected Sent Demos"),
      el("p", { className: "muted-meta" }, "Only fields you fill in will be updated; blank fields keep each track's existing value."),
      el("div", { className: "grid-2" }, [
        el("label", { className: "field-label" }, [el("span", { className: "field-caption" }, "Outcome"), outSel]),
        el("label", { className: "field-label" }, [el("span", { className: "field-caption" }, "Sent Date"), dateIn]),
      ]),
      el("div", { className: "grid-2" }, [
        el("label", { className: "field-label" }, [el("span", { className: "field-caption" }, "Recipient / Label"), recIn]),
        el("label", { className: "field-label" }, [el("span", { className: "field-caption" }, "Notes Action"), fbModeSel]),
      ]),
      el("label", { className: "field-label" }, [el("span", { className: "field-caption" }, "Feedback / Notes"), fbIn]),
      applyBtn,
    ]));
    updateList();
  };

  await loadAll();
}
