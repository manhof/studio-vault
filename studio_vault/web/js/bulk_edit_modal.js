/**
 * Full 3-tab "Bulk Edit (N Tracks)" modal:
 * 1) Track Details & Artwork (all shared fields; excludes Title, BPM, Scale, Bounce Date, individual links)
 * 2) Log New Demo Send (batch demo submission)
 * 3) Update Demo Sends (bulk update existing sends by recipient/label)
 */

import { api, el } from "./api.js";
import { Bus } from "./bus.js";
import { DEMO_OUTCOMES, todayIso } from "./demos_sent_log_ui.js";
import { S, effectiveStatuses } from "./state.js";
import { modal, toast } from "./toasts.js";

const DEFAULT_TYPES = ["original", "remix", "bootleg", "edit", "radio_show", "dj_mix"];

const parseCsv = (raw) => {
  const seen = new Set();
  return String(raw || "").split(",").map((s) => s.trim()).filter((s) => {
    const k = s.toLowerCase();
    if (!k || seen.has(k)) return false;
    seen.add(k);
    return true;
  });
};

function fieldWrap(label, control) {
  return el("label", { className: "field-label" }, [el("span", { className: "field-caption" }, label), control]);
}

export async function openBulkEditModal(projectIds) {
  const pids = Array.from(projectIds || []).filter(Boolean);
  if (!pids.length) {
    toast("Check at least one track first.", { kind: "error" });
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

  const recGroups = new Map();
  for (const s of existingSubs) {
    const label = String(s.recipient || "Unknown").trim() || "Unknown";
    const key = label.toLowerCase();
    if (!recGroups.has(key)) recGroups.set(key, { label, items: [] });
    recGroups.get(key).items.push(s);
  }

  let activeTab = "details";
  const bodyHost = el("div", { className: "form-stack" });

  // Tab 1: Track Details & Artwork
  const statuses = effectiveStatuses();
  const statusSel = el("select", { className: "select-input" }, [
    el("option", { value: "" }, "— Keep existing status —"),
    ...statuses.map((st) => el("option", { value: st.key }, st.label)),
  ]);
  const projTypes = S.staticDefaults?.project_types?.length ? S.staticDefaults.project_types : DEFAULT_TYPES;
  const typeSel = el("select", { className: "select-input" }, [
    el("option", { value: "" }, "— Keep existing type —"),
    ...projTypes.map((t) => el("option", { value: t }, t)),
  ]);
  const bootlegSel = el("select", { className: "select-input" }, [
    el("option", { value: "" }, "— Keep existing —"),
    el("option", { value: "true" }, "Yes (exclude from demos)"),
    el("option", { value: "false" }, "No (include in demos)"),
  ]);
  const artistIn = el("input", { type: "text", className: "text-input", placeholder: "Keep existing artist" });
  const remixerIn = el("input", { type: "text", className: "text-input", placeholder: "Keep existing remixer" });
  const genreIn = el("input", { type: "text", className: "text-input", placeholder: "Keep existing genre (e.g. Tech House)" });
  const albumIn = el("input", { type: "text", className: "text-input", placeholder: "Album or EP name" });
  const labelIn = el("input", { type: "text", className: "text-input", placeholder: "Record label (e.g. Defected)" });
  const relDateIn = el("input", { type: "date", className: "text-input" });
  const featModeSel = el("select", { className: "select-input" }, [
    el("option", { value: "add", selected: true }, "Add featured"),
    el("option", { value: "replace" }, "Replace featured"),
  ]);
  const featIn = el("input", { type: "text", className: "text-input", placeholder: "Comma-separated featured artists" });
  const collabModeSel = el("select", { className: "select-input" }, [
    el("option", { value: "add", selected: true }, "Add collabs"),
    el("option", { value: "replace" }, "Replace collabs"),
  ]);
  const collabIn = el("input", { type: "text", className: "text-input", placeholder: "Comma-separated collaborators" });
  const artIn = el("input", { type: "text", className: "text-input", placeholder: "Choose image file or paste https:// artwork URL" });
  const pickArtBtn = el("button", {
    type: "button", className: "ghost-btn small-btn",
    onClick: async () => {
      try {
        const picked = await api("choose_image_file");
        if (picked) artIn.value = picked;
      } catch (err) { toast(err.message, { kind: "error" }); }
    },
  }, "Choose Image…");

  // Tab 2: Log New Demo Sends (repeatable label rows + comma-separated labels)
  const makeLogRow = (seed = {}) => ({
    recIn: el("input", { type: "text", className: "text-input", placeholder: "Label(s), A&R, or DJ (comma-separated for multiple)" }),
    dateIn: el("input", { type: "date", className: "text-input", value: seed.date || todayIso() }),
    outSel: el("select", { className: "select-input" }, DEMO_OUTCOMES.map(([k, lbl]) => el("option", { value: k, selected: k === (seed.outcome || "sent") }, lbl))),
    fbIn: el("textarea", { className: "text-input", rows: 2, placeholder: "Optional feedback or send notes..." }),
  });
  const logRows = [makeLogRow()];

  // Tab 3: Update Existing Demo Sends (+ optional "Also Sent to Another Label")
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
  const updFbIn = el("textarea", { className: "text-input", rows: 2, placeholder: "Label reply, A&R feedback, or notes..." });
  updModeSel.addEventListener("change", () => { updFbIn.disabled = updModeSel.value === "clear"; });
  const extraRecIn = el("input", { type: "text", className: "text-input", placeholder: "Optional: another label(s) you also sent these to..." });
  const extraDateIn = el("input", { type: "date", className: "text-input", value: todayIso() });
  const extraOutSel = el("select", { className: "select-input" }, DEMO_OUTCOMES.map(([k, lbl]) => el("option", { value: k }, lbl)));
  const extraFbIn = el("input", { type: "text", className: "text-input", placeholder: "Optional notes for this additional label..." });

  const renderBody = () => {
    bodyHost.innerHTML = "";
    bodyHost.appendChild(el("div", { className: "segmented-group" }, [
      el("button", { type: "button", className: `seg-btn${activeTab === "details" ? " is-active" : ""}`, onClick: () => { activeTab = "details"; renderBody(); } }, "Details & Artwork"),
      el("button", { type: "button", className: `seg-btn${activeTab === "log" ? " is-active" : ""}`, onClick: () => { activeTab = "log"; renderBody(); } }, "Log Demo Send"),
      el("button", { type: "button", className: `seg-btn${activeTab === "update" ? " is-active" : ""}`, onClick: () => { activeTab = "update"; renderBody(); } }, `Update Sends (${existingSubs.length})`),
    ]));

    if (activeTab === "details") {
      bodyHost.append(
        el("p", { className: "muted-meta" }, "Only fields you fill in will be updated. Per-track fields (Title, BPM, Key, Bounce Date, links) stay untouched."),
        el("div", { className: "grid-2" }, [fieldWrap("Workflow Stage / Status", statusSel), fieldWrap("Track Type", typeSel)]),
        el("div", { className: "grid-2" }, [fieldWrap("Artist", artistIn), fieldWrap("Remixer", remixerIn)]),
        el("div", { className: "grid-2" }, [fieldWrap("Album / EP Name", albumIn), fieldWrap("Record Label", labelIn)]),
        el("div", { className: "grid-2" }, [fieldWrap("Genre", genreIn), fieldWrap("Release Date", relDateIn)]),
        el("div", { className: "grid-2" }, [fieldWrap("Bootleg Flag", bootlegSel), el("div")]),
        el("div", { className: "grid-2" }, [fieldWrap("Featured Artists", featIn), fieldWrap("Featured Action", featModeSel)]),
        el("div", { className: "grid-2" }, [fieldWrap("Collaborators", collabIn), fieldWrap("Collaborators Action", collabModeSel)]),
        fieldWrap("Album Artwork (Local Image or URL)", el("div", { className: "inline-form" }, [artIn, pickArtBtn])),
      );
    } else if (activeTab === "log") {
      if (recGroups.size) {
        bodyHost.appendChild(el("div", { className: "pill-row" }, [
          el("span", { className: "muted-meta" }, "Already sent to:"),
          ...Array.from(recGroups.values()).map((g) => el("span", { className: "chip" }, `${g.label} (${g.items.length})`)),
        ]));
      }
      logRows.forEach((row, idx) => {
        bodyHost.appendChild(el("div", { className: "card-subtle form-stack" }, [
          logRows.length > 1 ? el("div", { className: "section-header" }, [
            el("strong", { className: "muted-meta" }, `Label Send #${idx + 1}`),
            el("button", { type: "button", className: "ghost-btn small-btn", onClick: () => { logRows.splice(idx, 1); renderBody(); } }, "× Remove"),
          ]) : null,
          el("div", { className: "grid-2" }, [fieldWrap("Recipient / Label(s)", row.recIn), fieldWrap("Sent Date", row.dateIn)]),
          fieldWrap("Response / Outcome", row.outSel),
          fieldWrap("Feedback / Notes", row.fbIn),
        ]));
      });
      bodyHost.appendChild(el("div", { className: "row-actions" }, [
        el("button", {
          type: "button", className: "ghost-btn small-btn",
          onClick: () => {
            const last = logRows[logRows.length - 1];
            logRows.push(makeLogRow({ date: last?.dateIn.value || todayIso(), outcome: last?.outSel.value || "sent" }));
            renderBody();
          },
        }, "+ Add Another Label"),
      ]));
    } else if (!existingSubs.length) {
      bodyHost.appendChild(el("p", { className: "empty-hint" }, 'None of the selected tracks have logged demo sends yet. Switch to "Log Demo Send" to add one.'));
    } else {
      bodyHost.append(
        fieldWrap("Which Demo Sends to Update", targetRecSel),
        el("div", { className: "grid-2" }, [fieldWrap("Response / Outcome", updOutSel), fieldWrap("Sent Date", updDateIn)]),
        el("div", { className: "grid-2" }, [fieldWrap("Rename Label / Recipient", updRecIn), fieldWrap("Notes Action", updModeSel)]),
        fieldWrap("Feedback / Notes", updFbIn),
        el("div", { className: "card-subtle form-stack" }, [
          el("strong", { className: "muted-meta" }, "Also Sent to Another Label (Optional)"),
          el("div", { className: "grid-2" }, [fieldWrap("Additional Label(s)", extraRecIn), fieldWrap("Sent Date", extraDateIn)]),
          el("div", { className: "grid-2" }, [fieldWrap("Response / Outcome", extraOutSel), fieldWrap("Notes", extraFbIn)]),
        ]),
      );
    }
  };
  renderBody();

  const ok = await modal({
    title: `Bulk Edit (${pids.length} Track${pids.length === 1 ? "" : "s"})`,
    body: bodyHost,
    buttons: [{ label: "Cancel", value: false }, { label: "Apply to Selected Tracks", value: true, primary: true }],
  });
  if (!ok) return;

  let anyMutated = false;
  try {
    if (activeTab === "details") {
      const baseFields = {};
      if (typeSel.value) baseFields.project_type = typeSel.value;
      if (bootlegSel.value) baseFields.is_bootleg = bootlegSel.value === "true";
      if (artistIn.value.trim()) baseFields.artist = artistIn.value.trim();
      if (remixerIn.value.trim()) baseFields.remixer = remixerIn.value.trim();
      if (genreIn.value.trim()) baseFields.genre = genreIn.value.trim();
      const relPatch = {};
      if (albumIn.value.trim()) relPatch.album = albumIn.value.trim();
      if (labelIn.value.trim()) relPatch.label = labelIn.value.trim();
      if (relDateIn.value.trim()) relPatch.release_date = relDateIn.value.trim();
      if (Object.keys(relPatch).length) baseFields.release = relPatch;
      const featVals = parseCsv(featIn.value);
      const collabVals = parseCsv(collabIn.value);
      const artSrc = artIn.value.trim();
      const newStatus = statusSel.value;

      if (!newStatus && !Object.keys(baseFields).length && !featVals.length && !collabVals.length && !artSrc) {
        toast("Fill in at least one field or pick artwork to bulk edit.", { kind: "error" });
        return;
      }

      const byId = new Map((S.projects || []).map((p) => [p.project_id, p]));
      let okCount = 0;
      let failCount = 0;
      for (const pid of pids) {
        try {
          if (newStatus) await api("update_project_status", { project_id: pid, status: newStatus });
          const fields = { ...baseFields };
          const cur = byId.get(pid) || {};
          if (featVals.length) {
            fields.featured_artists = featModeSel.value === "add"
              ? Array.from(new Set([...(cur.featured_artists || []), ...featVals]))
              : featVals;
          }
          if (collabVals.length) {
            fields.collaborators = collabModeSel.value === "add"
              ? Array.from(new Set([...(cur.collaborators || []), ...collabVals]))
              : collabVals;
          }
          if (Object.keys(fields).length) await api("update_project_metadata", { project_id: pid, fields });
          if (artSrc) await api("set_project_artwork", { project_id: pid, source: artSrc });
          okCount += 1;
        } catch (_err) {
          failCount += 1;
        }
      }
      if (okCount > 0) Bus.emit("projects:reload");
      toast(
        failCount > 0 ? `Updated ${okCount}/${pids.length} track(s); ${failCount} failed.` : `Bulk updated ${okCount} track(s)`,
        { kind: failCount > 0 ? "error" : "ok" },
      );
      return;
    }

    if (activeTab === "log") {
      const entries = [];
      for (const row of logRows) {
        for (const rec of parseCsv(row.recIn.value)) {
          entries.push({ recipient: rec, sent_date: row.dateIn.value || todayIso(), outcome: row.outSel.value || "sent", feedback: row.fbIn.value.trim() });
        }
      }
      if (!entries.length) { toast("Enter at least one label or recipient first.", { kind: "error" }); return; }
      let loggedLabels = 0;
      for (const e of entries) {
        await api("batch_add_demo_submissions", { project_ids: pids, ...e });
        anyMutated = true;
        loggedLabels += 1;
      }
      const names = entries.map((e) => e.recipient).join(", ");
      toast(`Logged ${loggedLabels} label send(s) (${names}) on ${pids.length} track(s)`, { kind: "ok" });
    } else {
      const extraLabels = parseCsv(extraRecIn.value);
      const mode = updModeSel.value || "append";
      const hasUpd = Boolean(updRecIn.value.trim() || updDateIn.value.trim() || updOutSel.value || (mode !== "clear" && updFbIn.value.trim()) || mode === "clear");
      if (!hasUpd && !extraLabels.length) {
        toast("Choose at least one field to update or add an additional label.", { kind: "error" });
        return;
      }
      const msgs = [];
      if (hasUpd) {
        const targetKey = targetRecSel.value;
        const targets = targetKey === "__all__" ? existingSubs : (recGroups.get(targetKey)?.items || []);
        if (!targets.length) { toast("No matching demo sends to update.", { kind: "error" }); return; }
        const payload = { items: targets.map((s) => ({ project_id: s.project_id, submission_id: s.submission_id })), feedback_mode: mode };
        if (updRecIn.value.trim()) payload.recipient = updRecIn.value.trim();
        if (updDateIn.value.trim()) payload.sent_date = updDateIn.value.trim();
        if (updOutSel.value) payload.outcome = updOutSel.value;
        if (mode !== "clear" && updFbIn.value.trim()) payload.feedback = updFbIn.value.trim();
        const res = await api("batch_update_demo_submissions", payload);
        anyMutated = true;
        msgs.push(`updated ${res.updated_count} send(s)`);
      }
      for (const rec of extraLabels) {
        await api("batch_add_demo_submissions", {
          project_ids: pids, recipient: rec,
          sent_date: extraDateIn.value || todayIso(), outcome: extraOutSel.value || "sent", feedback: extraFbIn.value.trim(),
        });
        anyMutated = true;
      }
      if (extraLabels.length) msgs.push(`logged ${extraLabels.length} additional label(s) (${extraLabels.join(", ")})`);
      toast(`Bulk demo edit: ${msgs.join(" & ")}`, { kind: "ok" });
    }
    Bus.emit("projects:reload");
  } catch (err) {
    if (anyMutated) Bus.emit("projects:reload");
    toast(`Bulk edit failed: ${err.message}`, { kind: "error" });
  }
}
