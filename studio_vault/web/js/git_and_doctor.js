/**
 * Splice-style Git commit timeline, in-memory semantic .als XML diff inspector,
 * and version rollback / experiment branching.
 */

import { api, el } from "./api.js";
import { Bus } from "./bus.js";
import { helpTip } from "./help_tips.js";
import { modal, toast } from "./toasts.js";

let inspectListenerBound = false;
let activeInspectHandler = null;

function fmtIsoShort(isoStr) {
  if (!isoStr) return "";
  const d = new Date(isoStr);
  return Number.isNaN(d.getTime()) ? String(isoStr).slice(0, 16)
    : d.toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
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

  const msgIn = el("input", { type: "text", className: "text-input", placeholder: "Name this version (e.g. Before vocal rewrite, Best drop)..." });
  const commitForm = el("form", {
    className: "inline-form",
    onSubmit: async (ev) => {
      ev.preventDefault();
      const rawName = msgIn.value.trim();
      try {
        const res = await api("git_commit_now", {
          project_id: projectId,
          message: rawName || "Session checkpoint",
          version_name: rawName || null,
        });
        msgIn.value = "";
        const msg = res.named_existing
          ? `Named latest version "${res.version_name}"`
          : (res.noop ? "No new edits since last saved version" : (res.version_name ? `Saved named version "${res.version_name}"` : `Saved: ${res.subject}`));
        toast(msg, { kind: "ok" });
        Bus.emit("project:refresh", { projectId });
      } catch (err) { toast(err.message, { kind: "error" }); }
    },
  }, [
    msgIn,
    el("button", { type: "submit", className: "primary-btn small-btn" }, "Save Named Version"),
    el("button", {
      type: "button", className: "ghost-btn small-btn",
      onClick: async () => {
        const brIn = el("input", { type: "text", className: "text-input mono", placeholder: "club-arrangement-idea" });
        const ok = await modal({
          title: "Create Safe Experiment Copy",
          body: el("div", { className: "form-stack" }, [el("p", { className: "muted-meta" }, "Creates a safe side copy of this project so you can try new ideas without losing your main mix."), brIn]),
          buttons: [{ label: "Cancel", value: false }, { label: "Create Copy", value: true, primary: true }],
        });
        if (!ok || !brIn.value.trim()) return;
        try {
          const res = await api("git_experiment_branch", { project_id: projectId, branch_name: brIn.value.trim() });
          toast(`Switched to version "${res.branch}"`, { kind: "ok" });
          Bus.emit("project:refresh", { projectId });
        } catch (err) { toast(err.message, { kind: "error" }); }
      },
    }, "Try Separate Idea"),
  ]);

  const revOptions = (defaultVal, includeWorktree) => {
    const base = includeWorktree ? [["WORKTREE", "Current File on Disk"], ["HEAD", "Latest Saved"]] : [["HEAD~1", "Previous Saved"], ["HEAD", "Latest Saved"]];
    for (const c of commits) {
      const lbl = c.version_name ? `★ ${c.version_name} (${c.short_hash})` : `${c.short_hash} — ${c.subject.slice(0, 36)}`;
      base.push([c.commit_hash, lbl]);
    }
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

  const promptRenameVersion = async (c) => {
    const nameIn = el("input", { type: "text", className: "text-input", value: c.version_name || "", placeholder: "e.g. Best drop mix, Before vocal rewrite..." });
    const choice = await modal({
      title: c.version_name ? `Rename Version (${c.short_hash})` : `Name Version (${c.short_hash})`,
      body: el("div", { className: "form-stack" }, [
        el("p", { className: "muted-meta" }, "Give this saved version a simple label so you can spot it and jump back anytime."),
        nameIn,
      ]),
      buttons: [
        { label: "Cancel", value: null },
        ...(c.version_name ? [{ label: "Clear Name", value: "__clear__", danger: true }] : []),
        { label: "Save Name", value: "__save__", primary: true },
      ],
    });
    if (!choice) return;
    const nextName = choice === "__clear__" ? "" : nameIn.value.trim();
    if (choice === "__save__" && !nextName) return;
    try {
      await api("git_name_version", { project_id: projectId, commit_hash: c.commit_hash, name: nextName });
      toast(nextName ? `Named version "${nextName}"` : `Cleared label on ${c.short_hash}`, { kind: "ok" });
      Bus.emit("project:refresh", { projectId });
    } catch (err) { toast(err.message, { kind: "error" }); }
  };

  let namedOnly = false;
  const namedCount = commits.filter((c) => Boolean(c.version_name)).length;
  const timelineList = el("div", { className: "timeline-list" });
  const buildCommitRow = (c) => el("div", { className: `timeline-item${c.version_name ? " is-named" : ""}` }, [
    el("div", { className: "section-header" }, [
      c.version_name ? el("span", { className: "chip chip-named-version" }, `★ ${c.version_name}`) : null,
      el("span", { className: `chip kind-${c.commit_kind || "other"}` }, c.commit_kind || "other"),
      el("span", { className: "mono muted-meta" }, c.short_hash),
      el("span", { className: "muted-meta" }, fmtIsoShort(c.committed_at)),
      el("div", { className: "row-actions" }, [
        el("button", { type: "button", className: "ghost-btn small-btn", onClick: () => promptRenameVersion(c) }, c.version_name ? "Rename" : "Name"),
        el("button", { type: "button", className: "ghost-btn small-btn", onClick: () => { oldSel.value = c.commit_hash; newSel.value = "WORKTREE"; runDiff(); } }, "Diff vs Current"),
        el("button", {
          type: "button", className: "ghost-btn small-btn",
          onClick: async () => {
            const targetAls = alsSel.value || detail.als_file || ".als";
            const vLabel = c.version_name ? `"${c.version_name}" (${c.short_hash})` : c.short_hash;
            const ok = await modal({
              title: `Jump back to ${vLabel}?`,
              body: `Restores ${targetAls} to ${vLabel}. Your current ${targetAls} is automatically saved to an APFS .bak safety backup first.`,
              buttons: [{ label: "Cancel", value: false }, { label: "Restore .als Version", value: true, danger: true }],
            });
            if (!ok) return;
            try {
              const res = await api("git_restore_version", { project_id: projectId, commit_hash: c.commit_hash, als_filename: targetAls });
              toast(`Restored ${res.als_file} from ${vLabel} (backup: ${res.backup_tilde || ".bak"})`, { kind: "ok" });
              Bus.emit("project:refresh", { projectId });
            } catch (err) { toast(err.message, { kind: "error" }); }
          },
        }, "Jump Back"),
      ]),
    ]),
    el("div", { className: "timeline-subject" }, c.subject),
    c.bullets?.length ? el("ul", { className: "compact-list muted-meta" }, c.bullets.map((b) => el("li", {}, b))) : null,
  ]);

  const filterBtns = { all: null, named: null };
  const renderTimeline = () => {
    timelineList.innerHTML = "";
    const visible = namedOnly ? commits.filter((c) => Boolean(c.version_name)) : commits;
    if (visible.length) visible.forEach((c) => timelineList.appendChild(buildCommitRow(c)));
    else timelineList.appendChild(el("p", { className: "empty-hint" }, namedOnly ? 'No named versions yet. Type a name above or click "Name" on any saved version.' : "No Git commits recorded for this project yet."));
    filterBtns.all?.classList.toggle("is-active", !namedOnly);
    filterBtns.named?.classList.toggle("is-active", namedOnly);
  };
  filterBtns.all = el("button", { type: "button", className: "seg-btn is-active", onClick: () => { namedOnly = false; renderTimeline(); } }, `All (${commits.length})`);
  filterBtns.named = el("button", { type: "button", className: "seg-btn", onClick: () => { namedOnly = true; renderTimeline(); } }, `Named Only (${namedCount})`);
  renderTimeline();

  container.appendChild(el("div", { className: "drawer-stack" }, [
    el("section", { className: "panel-section" }, [el("h3", {}, "Save Named Version & Try Ideas"), commitForm]),
    el("section", { className: "panel-section" }, [
      el("div", { className: "section-header" }, [
        el("h3", { className: "field-caption" }, ["Compare Ableton Versions", helpTip("git_diff_section")]),
      ]),
      el("div", { className: "inline-form" }, [
        alsSel, oldSel, el("span", { className: "muted-meta" }, "vs"), newSel,
        el("button", { type: "button", className: "ghost-btn small-btn", onClick: runDiff }, "Compare"),
      ]),
      diffHost,
    ]),
    el("section", { className: "panel-section" }, [
      el("div", { className: "section-header" }, [
        el("h3", {}, `Saved Version History (${commits.length})`),
        el("div", { className: "segmented-group" }, [filterBtns.all, filterBtns.named]),
      ]),
      timelineList,
    ]),
  ]));
  runDiff();
}

function renderDoctorBody(host, health) {
  host.innerHTML = "";
  const st = health?.status || "unknown";
  const samples = health?.samples || {};
  const plugins = health?.plugins || {};
  const missingSamples = samples.missing_list || [];
  const extSamples = samples.external_list || [];
  const missingPlugins = plugins.missing_list || [];
  const installedPlugins = plugins.installed_list || [];
  const fmtPlugin = (p) => (typeof p === "string" ? p : `${p?.name || JSON.stringify(p)} [${p?.format || "Plugin"}]`);

  const pills = [el("span", { className: `chip health-${st}` }, `Health: ${st.toUpperCase()}`)];
  if (health?.als_file) pills.push(el("span", { className: "chip mono" }, health.als_file));
  pills.push(
    samples.total !== undefined
      ? el("span", { className: "muted-meta mono" }, `Samples: ${samples.local_collected || 0}/${samples.total} local | ${samples.external_uncollected || 0} external | ${samples.missing || 0} missing`)
      : el("span", { className: "muted-meta" }, "Run a scan to inspect audio samples & AU/VST3 plugins.")
  );
  if (plugins.total !== undefined) {
    pills.push(el("span", { className: "chip mono" }, `Plugins: ${plugins.installed || 0}/${plugins.total} installed`));
  }

  host.appendChild(el("div", { className: "card-subtle form-stack" }, [
    el("div", { className: "pill-row" }, pills),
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
      el("ul", { className: "compact-list mono" }, missingPlugins.map((p) => {
        if (typeof p === "string") return el("li", {}, p);
        const alt = Array.isArray(p.alt_formats) && p.alt_formats.length ? ` — installed as ${p.alt_formats.join(", ")}` : "";
        return el("li", {}, `${p.name} [${p.format || "Plugin"}]${alt}`);
      })),
    ]) : null,
    installedPlugins.length ? el("details", {}, [
      el("summary", { className: "muted-meta", style: { cursor: "pointer" } }, `Installed & Verified Plugins (${installedPlugins.length})`),
      el("div", { className: "pill-row", style: { marginTop: "6px" } }, installedPlugins.map((p) => el("span", { className: "chip mono" }, fmtPlugin(p)))),
    ]) : null,
  ]));
}

export function renderDoctorSection(projectId, detail) {
  const doctorHost = el("div", {});
  renderDoctorBody(doctorHost, detail?.health);
  const scanBtn = el("button", {
    type: "button", className: "ghost-btn small-btn",
    onClick: async () => {
      scanBtn.disabled = true; scanBtn.textContent = "Scanning .als...";
      try {
        const rep = await api("doctor_check", { project_id: projectId });
        renderDoctorBody(doctorHost, rep);
        toast(`Project health check: ${(rep.status || "healthy").toUpperCase()}`, { kind: "ok" });
        Bus.emit("project:refresh", { projectId });
      } catch (err) { toast(err.message, { kind: "error" }); }
      finally { scanBtn.disabled = false; scanBtn.textContent = "Check Samples & Plugins"; }
    },
  }, "Check Samples & Plugins");
  return el("section", { className: "panel-section" }, [
    el("div", { className: "section-header" }, [el("h3", { className: "field-caption" }, ["Project Health Check", helpTip("doctor_section")]), scanBtn]),
    doctorHost,
  ]);
}
