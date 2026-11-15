/**
 * Splice-style Git commit timeline, in-memory semantic .als XML diff inspector,
 * version rollback / experiment branching, Ableton mix cuts, and Doctor diagnostics.
 */

import { api, el, fmtBytes, fmtTime } from "./api.js";
import { Bus } from "./bus.js";
import { modal, toast } from "./toasts.js";
import { playProjectBounce, promptImportBounce } from "./player.js";

let inspectListenerBound = false;
let activeInspectHandler = null;

function fmtIsoShort(isoStr) {
  if (!isoStr) return "";
  const d = new Date(isoStr);
  return Number.isNaN(d.getTime()) ? String(isoStr).slice(0, 16)
    : d.toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
}

function joinTilde(dirTilde, filename) {
  const base = String(dirTilde || "").replace(/\/+$/, "");
  const name = String(filename || "").replace(/^\/+/, "");
  return base ? `${base}/${name}` : name;
}

function renderDiffCards(host, diff) {
  host.innerHTML = "";
  if (!diff || diff.status === "missing" || diff.status === "unreadable") {
    host.appendChild(el("p", { className: "empty-hint" }, diff?.summary || "No .als snapshot available for diff."));
    return;
  }
  const pills = [
    el("span", { className: "chip chip-accent mono" }, `${diff.rev_old} -> ${diff.rev_new}`),
    el("span", { className: "chip" }, diff.als_file || ".als"),
    el("span", { className: `chip ${diff.bullets?.length ? "chip-warn" : ""}` }, diff.summary || diff.status),
  ];
  if (diff.tempo?.changed) pills.push(el("span", { className: "chip chip-accent mono" }, `Tempo: ${diff.tempo.old ?? "—"} -> ${diff.tempo.new ?? "—"} BPM`));
  if (diff.scale?.changed) pills.push(el("span", { className: "chip chip-camelot" }, `Key: ${diff.scale.old || "—"} -> ${diff.scale.new || "—"}`));

  const groups = [];
  const mAdd = diff.master_devices?.added || [];
  const mRem = diff.master_devices?.removed || [];
  if (mAdd.length || mRem.length) groups.push(["Master Chain", [...mAdd.map((d) => `+ ${d}`), ...mRem.map((d) => `- ${d}`)]]);
  if (diff.tracks_added?.length || diff.tracks_removed?.length) {
    groups.push(["Tracks", [...(diff.tracks_added || []).map((t) => `+ Added track "${t}"`), ...(diff.tracks_removed || []).map((t) => `- Removed track "${t}"`)]]);
  }
  if (diff.plugin_deltas?.length) groups.push(["Plugins & Devices", diff.plugin_deltas]);
  if (diff.mixer_deltas?.length) groups.push(["Mixer (Vol / Pan / Mute)", diff.mixer_deltas]);
  if (diff.automation_deltas?.length) groups.push(["Automation", diff.automation_deltas]);

  const covered = new Set(groups.flatMap(([, items]) => items));
  const otherBullets = (diff.bullets || []).filter((b) => !covered.has(b));
  if (otherBullets.length) groups.push(["Musical Changes", otherBullets]);

  host.appendChild(el("div", { className: "card-subtle form-stack" }, [
    el("div", { className: "pill-row" }, pills),
    ...(groups.length
      ? groups.map(([title, list]) => el("div", { className: "diff-group" }, [
        el("strong", { className: "muted-meta" }, title),
        el("ul", { className: "compact-list" }, list.map((item) => el("li", {}, item))),
      ]))
      : [el("p", { className: "empty-hint" }, "No musical parameter differences between selected snapshots.")]),
  ]));
}

export function renderGitTab(container, detail) {
  if (!container || !detail) return;
  container.innerHTML = "";
  const projectId = detail.project_id;
  const commits = detail.commits || [];
  const versions = detail.versions || [];

  const msgIn = el("input", { type: "text", className: "text-input", placeholder: "Checkpoint note (e.g. Locked kick + bass balance)..." });
  const commitForm = el("form", {
    className: "inline-form",
    onSubmit: async (ev) => {
      ev.preventDefault();
      try {
        const res = await api("git_commit_now", { project_id: projectId, message: msgIn.value.trim() || "Session checkpoint" });
        msgIn.value = "";
        toast(res.noop ? "Working tree already clean" : `Committed: ${res.subject}`, { kind: "ok" });
        Bus.emit("project:refresh", { projectId });
      } catch (err) { toast(err.message, { kind: "error" }); }
    },
  }, [
    msgIn,
    el("button", { type: "submit", className: "primary-btn small-btn" }, "Commit Checkpoint"),
    el("button", {
      type: "button", className: "ghost-btn small-btn",
      onClick: async () => {
        const brIn = el("input", { type: "text", className: "text-input mono", placeholder: "exp/club-arrangement" });
        const ok = await modal({
          title: "Create Experiment Branch",
          body: el("div", { className: "form-stack" }, [el("p", { className: "muted-meta" }, "Creates and switches to an isolated Git branch for safe experiments."), brIn]),
          buttons: [{ label: "Cancel", value: false }, { label: "Create Branch", value: true, primary: true }],
        });
        if (!ok || !brIn.value.trim()) return;
        try {
          const res = await api("git_experiment_branch", { project_id: projectId, branch_name: brIn.value.trim() });
          toast(`Switched to branch ${res.branch}`, { kind: "ok" });
          Bus.emit("project:refresh", { projectId });
        } catch (err) { toast(err.message, { kind: "error" }); }
      },
    }, "Create Experiment Branch"),
  ]);

  const revOptions = (defaultVal, includeWorktree) => {
    const base = includeWorktree ? [["WORKTREE", "WORKTREE (On Disk)"], ["HEAD", "HEAD"]] : [["HEAD~1", "HEAD~1 (Previous)"], ["HEAD", "HEAD"]];
    for (const c of commits) base.push([c.commit_hash, `${c.short_hash} — ${c.subject.slice(0, 36)}`]);
    return base.map(([val, label]) => el("option", { value: val, selected: val === defaultVal }, label));
  };

  const alsSel = el("select", { className: "select-input small-input" },
    versions.length ? versions.map((v) => el("option", { value: v.filename, selected: v.is_active }, v.filename))
      : [el("option", { value: detail.als_file || "" }, detail.als_file || "Active .als")]);
  const oldSel = el("select", { className: "select-input small-input mono" }, revOptions("HEAD~1", false));
  const newSel = el("select", { className: "select-input small-input mono" }, revOptions("WORKTREE", true));
  const diffHost = el("div", { className: "diff-host" }, [el("p", { className: "muted-meta" }, "Computing semantic .als diff...")]);

  const runDiff = async () => {
    try {
      const res = await api("git_diff_als", { project_id: projectId, als_filename: alsSel.value || null, rev_old: oldSel.value, rev_new: newSel.value });
      renderDiffCards(diffHost, res);
    } catch (err) {
      diffHost.innerHTML = "";
      diffHost.appendChild(el("p", { className: "empty-hint" }, `Diff unavailable: ${err.message}`));
    }
  };

  activeInspectHandler = ({ projectId: targetId, commitHash, dirtyGit } = {}) => {
    if (targetId && targetId !== projectId) return;
    if (dirtyGit && !commitHash) {
      oldSel.value = "HEAD";
      newSel.value = "WORKTREE";
    } else if (commitHash) {
      const idx = commits.findIndex((c) => c.commit_hash === commitHash);
      if (idx >= 0) {
        newSel.value = commitHash;
        oldSel.value = commits[idx + 1]?.commit_hash || "HEAD~1";
      } else if (dirtyGit) {
        oldSel.value = "HEAD";
        newSel.value = "WORKTREE";
      }
    }
    runDiff();
    diffHost.scrollIntoView?.({ behavior: "smooth", block: "nearest" });
  };
  if (!inspectListenerBound) {
    inspectListenerBound = true;
    Bus.on("git:inspect-commit", (payload = {}) => activeInspectHandler?.(payload));
  }

  const commitRows = commits.length
    ? commits.map((c) => el("div", { className: "timeline-item" }, [
      el("div", { className: "section-header" }, [
        el("span", { className: `chip kind-${c.commit_kind || "other"}` }, c.commit_kind || "other"),
        el("span", { className: "mono muted-meta" }, c.short_hash),
        el("span", { className: "muted-meta" }, fmtIsoShort(c.committed_at)),
        el("div", { className: "row-actions" }, [
          el("button", { type: "button", className: "ghost-btn small-btn", onClick: () => { oldSel.value = c.commit_hash; newSel.value = "WORKTREE"; runDiff(); } }, "Diff vs Current"),
          el("button", {
            type: "button", className: "ghost-btn small-btn",
            onClick: async () => {
              const targetAls = alsSel.value || detail.als_file || ".als";
              const ok = await modal({
                title: `Restore ${targetAls} from ${c.short_hash}?`,
                body: `Current ${targetAls} will be saved to an automatic APFS .bak safety backup before restoring commit ${c.short_hash}.`,
                buttons: [{ label: "Cancel", value: false }, { label: "Restore .als Version", value: true, danger: true }],
              });
              if (!ok) return;
              try {
                const res = await api("git_restore_version", { project_id: projectId, commit_hash: c.commit_hash, als_filename: targetAls });
                toast(`Restored ${res.als_file} (backup: ${res.backup_tilde || ".bak"})`, { kind: "ok" });
                Bus.emit("project:refresh", { projectId });
              } catch (err) { toast(err.message, { kind: "error" }); }
            },
          }, "Restore .als Version"),
        ]),
      ]),
      el("div", { className: "timeline-subject" }, c.subject),
      c.bullets?.length ? el("ul", { className: "compact-list muted-meta" }, c.bullets.map((b) => el("li", {}, b))) : null,
    ]))
    : [el("p", { className: "empty-hint" }, "No Git commits recorded for this project yet.")];

  container.appendChild(el("div", { className: "drawer-stack" }, [
    el("section", { className: "panel-section" }, [el("h3", {}, "Manual Checkpoint & Branching"), commitForm]),
    el("section", { className: "panel-section" }, [
      el("div", { className: "section-header" }, [el("h3", {}, "Semantic .als Diff Inspector")]),
      el("div", { className: "inline-form" }, [
        alsSel, oldSel, el("span", { className: "muted-meta" }, "vs"), newSel,
        el("button", { type: "button", className: "ghost-btn small-btn", onClick: runDiff }, "Compare"),
      ]),
      diffHost,
    ]),
    el("section", { className: "panel-section" }, [
      el("h3", {}, `Commit Timeline (${commits.length})`),
      el("div", { className: "timeline-list" }, commitRows),
    ]),
  ]));
  runDiff();
}

function renderDoctorBody(host, health) {
  host.innerHTML = "";
  const st = health?.status || "unknown";
  const samples = health?.samples || {};
  const missingSamples = samples.missing_list || [];
  const extSamples = samples.external_list || [];
  const missingPlugins = health?.plugins?.missing_list || [];

  host.appendChild(el("div", { className: "card-subtle form-stack" }, [
    el("div", { className: "pill-row" }, [
      el("span", { className: `chip health-${st}` }, `Health: ${st.toUpperCase()}`),
      samples.total !== undefined
        ? el("span", { className: "muted-meta mono" }, `Samples: ${samples.local_collected || 0}/${samples.total} local | ${samples.external_uncollected || 0} external | ${samples.missing || 0} missing`)
        : el("span", { className: "muted-meta" }, "Run a scan to inspect audio samples & AU/VST3 plugins."),
    ]),
    missingSamples.length ? el("div", {}, [
      el("strong", { className: "text-danger" }, `Missing Samples (${missingSamples.length})`),
      el("ul", { className: "compact-list mono" }, missingSamples.map((s) => el("li", {}, `${s.name} -> ${s.expected_path}`))),
    ]) : null,
    extSamples.length ? el("div", {}, [
      el("strong", { className: "text-warn" }, `Uncollected External Samples (${extSamples.length})`),
      el("ul", { className: "compact-list mono" }, extSamples.slice(0, 12).map((s) => el("li", {}, `${s.name} (${s.external_path})`))),
    ]) : null,
    missingPlugins.length ? el("div", {}, [
      el("strong", { className: "text-danger" }, `Uninstalled AU/VST3 Plugins (${missingPlugins.length})`),
      el("ul", { className: "compact-list mono" }, missingPlugins.map((p) => el("li", {}, typeof p === "string" ? p : p.name || JSON.stringify(p)))),
    ]) : null,
  ]));
}

export function renderMixesTab(container, detail) {
  if (!container || !detail) return;
  container.innerHTML = "";
  const projectId = detail.project_id;
  const versions = detail.versions || [];
  const bounces = detail.bounces || [];

  const versionRows = versions.length
    ? versions.map((v) => {
      const alsPath = joinTilde(detail.project_dir_tilde, v.filename);
      return el("div", { className: "checklist-row" }, [
        el("div", { className: "form-stack", style: { flex: "1", minWidth: "0" } }, [
          el("div", { className: "pill-row" }, [
            el("strong", {}, v.mix_type || "Main Mix"),
            v.is_active ? el("span", { className: "chip chip-accent" }, "ACTIVE") : null,
            v.is_pinned ? el("span", { className: "chip chip-warn" }, "PINNED") : null,
            v.iteration ? el("span", { className: "chip mono" }, v.iteration) : null,
          ]),
          el("div", { className: "muted-meta mono" }, `${v.filename}${v.previous_iterations?.length ? ` (+${v.previous_iterations.length} older)` : ""}`),
        ]),
        el("div", { className: "row-actions" }, [
          el("button", { type: "button", className: "primary-btn small-btn", onClick: () => api("open_in_ableton", { als_path: alsPath }) }, "Open in Ableton"),
          !v.is_active ? el("button", {
            type: "button", className: "ghost-btn small-btn",
            onClick: async () => { await api("git_activate_als", { project_id: projectId, filename: v.filename }); Bus.emit("project:refresh", { projectId }); },
          }, "Set Active") : null,
          el("button", {
            type: "button", className: "ghost-btn small-btn",
            onClick: async () => { await api("git_pin_als", { project_id: projectId, filename: v.filename, pinned: !v.is_pinned }); Bus.emit("project:refresh", { projectId }); },
          }, v.is_pinned ? "Unpin" : "Pin"),
          el("button", { type: "button", className: "ghost-btn small-btn", onClick: () => api("reveal_in_finder", { target_path: alsPath }) }, "Finder"),
        ]),
      ]);
    })
    : [el("p", { className: "empty-hint" }, "No Ableton .als files indexed.")];

  const sourceLabels = { managed_master: "Masters/", project_demo: "Demos/", external_bounce: "External" };
  const bounceRows = bounces.length
    ? bounces.map((b) => el("div", { className: "checklist-row" }, [
      el("button", { type: "button", className: "primary-btn small-btn", onClick: () => playProjectBounce(projectId, b.bounce_id, true) }, "▶"),
      el("div", { className: "form-stack", style: { flex: "1", minWidth: "0" } }, [
        el("div", { className: "pill-row" }, [
          el("strong", {}, b.display_name),
          el("span", { className: "chip" }, sourceLabels[b.source_kind] || b.source_kind),
          el("span", { className: "chip mono" }, b.format),
        ]),
        el("div", { className: "muted-meta mono" }, `${b.mix_version} | ${b.master_type} | ${b.specs || ""} | ${fmtTime(b.duration_sec)} | ${fmtBytes(b.file_size_bytes)}`),
      ]),
      el("button", { type: "button", className: "ghost-btn small-btn", onClick: () => api("reveal_in_finder", { target_path: b.file_path_tilde }) }, "Finder"),
    ]))
    : [el("p", { className: "empty-hint" }, "No bounces indexed in Masters/, Demos/, or External folders.")];

  const doctorHost = el("div", {});
  renderDoctorBody(doctorHost, detail.health);

  const scanBtn = el("button", {
    type: "button", className: "ghost-btn small-btn",
    onClick: async () => {
      scanBtn.disabled = true;
      scanBtn.textContent = "Scanning .als...";
      try {
        const rep = await api("doctor_check", { project_id: projectId });
        renderDoctorBody(doctorHost, rep);
        toast(`Health scan: ${(rep.status || "healthy").toUpperCase()}`, { kind: "ok" });
        Bus.emit("project:refresh", { projectId });
      } catch (err) { toast(err.message, { kind: "error" }); }
      finally { scanBtn.disabled = false; scanBtn.textContent = "Run Health Scan"; }
    },
  }, "Run Health Scan");

  container.appendChild(el("div", { className: "drawer-stack" }, [
    el("section", { className: "panel-section" }, [el("h3", {}, `Ableton .als Mix Cuts (${versions.length})`), el("div", { className: "checklist-list" }, versionRows)]),
    el("section", { className: "panel-section" }, [
      el("div", { className: "section-header" }, [
        el("h3", {}, `Bounces & Masters (${bounces.length})`),
        el("button", { type: "button", className: "primary-btn small-btn", onClick: () => promptImportBounce(projectId) }, "+ Archive New Bounce (APFS CoW)"),
      ]),
      el("div", { className: "checklist-list" }, bounceRows),
    ]),
    el("section", { className: "panel-section" }, [el("div", { className: "section-header" }, [el("h3", {}, "Project Health (Doctor)"), scanBtn]), doctorHost]),
  ]));
}
