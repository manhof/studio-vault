/**
 * Track-pinned Ableton .als mix launcher popover, drawer header pinned-mix strip,
 * and Mixes & Doctor tab (active/pinned mix cuts + full project folder .als discovery).
 */

import { api, el, fmtBytes, fmtTime } from "./api.js";
import { Bus } from "./bus.js";
import { openCombineDuplicatesModal } from "./duplicate_merge_ui.js";
import { helpTip } from "./help_tips.js";
import { playProjectBounce, promptImportBounce } from "./player.js";
import { S } from "./state.js";
import { modal, toast } from "./toasts.js";

const DEFAULT_MIX_CUTS = [
  "Main / Original Mix", "Extended Mix", "Radio Edit", "Instrumental Mix",
  "Dub Mix", "Club Mix", "Acapella Mix", "Stems Session",
  "Pre-Master", "Self-Master", "Remix",
];

let activePopover = null;
let activeAnchor = null;
let outsideHandler = null;

function joinTilde(dirTilde, filename) {
  const base = String(dirTilde || "").replace(/\/+$/, "");
  const name = String(filename || "").replace(/^\/+/, "");
  return base ? `${base}/${name}` : name;
}

async function launchProjectAls(projectId, filename = null, fallbackName = "") {
  if (!projectId) return;
  try {
    const res = await api("open_project_als", { project_id: projectId, filename });
    toast(`Opening ${res?.als_file || filename || fallbackName || "session"} in Ableton Live...`, { kind: "ok" });
  } catch (err) { toast(err.message, { kind: "error" }); }
}

async function refreshRpc(projectId, method, params) {
  try {
    await api(method, { project_id: projectId, ...params });
    Bus.emit("project:refresh", { projectId });
  } catch (err) { toast(err.message, { kind: "error" }); }
}

export function closeMixLauncherPopover() {
  if (!activePopover) return false;
  if (outsideHandler && typeof document !== "undefined") {
    document.removeEventListener("mousedown", outsideHandler, true);
    outsideHandler = null;
  }
  activeAnchor?.classList?.remove("is-mix-open");
  activePopover.remove();
  activePopover = null;
  activeAnchor = null;
  return true;
}

export async function openAlsOrMixPicker(ev, { projectId, pinnedMixes = [], activeAls = "" } = {}) {
  ev?.stopPropagation?.();
  const anchor = ev?.currentTarget instanceof HTMLElement ? ev.currentTarget : null;
  const items = (Array.isArray(pinnedMixes) ? pinnedMixes : []).filter((item) => item && item.filename);

  if (items.length <= 1) {
    closeMixLauncherPopover();
    await launchProjectAls(projectId, items[0]?.filename || null, activeAls);
    return;
  }
  if (activePopover && anchor && activeAnchor === anchor) { closeMixLauncherPopover(); return; }
  closeMixLauncherPopover();

  const pop = el("div", { className: "mix-launcher-popover", role: "menu" }, [
    el("div", { className: "mix-pop-head mono" }, "Open Pinned Mix in Ableton"),
    ...items.map((item) => el("button", {
      type: "button", className: "mix-pop-item", role: "menuitem",
      onClick: (clickEv) => {
        clickEv.stopPropagation();
        closeMixLauncherPopover();
        launchProjectAls(projectId, item.filename, activeAls);
      },
    }, [
      el("div", { className: "mix-pop-item-top" }, [
        el("strong", {}, item.mix_type || "Mix"),
        el("span", { className: `chip ${item.is_active ? "chip-accent" : "chip-warn"}` }, item.is_active ? "PRIMARY" : "PINNED"),
      ]),
      el("span", { className: "mix-pop-file mono muted-meta" }, item.filename),
    ])),
  ]);

  document.body.appendChild(pop);
  const rect = anchor ? anchor.getBoundingClientRect() : { left: 16, bottom: 56, top: 32 };
  const popRect = pop.getBoundingClientRect();
  const pad = 8;
  const left = Math.min(Math.max(pad, rect.left), Math.max(pad, window.innerWidth - popRect.width - pad));
  const fitsBelow = rect.bottom + 6 + popRect.height <= window.innerHeight - pad;
  pop.style.left = `${Math.round(left)}px`;
  pop.style.top = `${Math.round(fitsBelow ? rect.bottom + 6 : Math.max(pad, rect.top - popRect.height - 6))}px`;

  activePopover = pop;
  activeAnchor = anchor;
  anchor?.classList?.add("is-mix-open");
  outsideHandler = (downEv) => {
    const t = downEv.target;
    if (activePopover && !(t instanceof Node && (activePopover.contains(t) || activeAnchor?.contains?.(t)))) {
      closeMixLauncherPopover();
    }
  };
  document.addEventListener("mousedown", outsideHandler, true);
}

export function renderDrawerPinnedMixes(host, detail) {
  if (!host) return;
  const versions = Array.isArray(detail?.versions) ? detail.versions : [];
  if (!versions.some((v) => v && v.is_pinned)) { host.hidden = true; host.innerHTML = ""; return; }

  const projectId = detail.project_id;
  const items = versions.filter((v) => v && v.filename && (v.is_pinned || v.is_active));
  host.hidden = false;
  host.innerHTML = "";
  host.append(
    el("span", { className: "pinned-strip-label mono" }, "PINNED MIXES"),
    ...items.map((mix) => el("div", { className: "pinned-mix-pill", title: mix.filename }, [
      el("button", {
        type: "button", className: "pinned-mix-open", title: `Open ${mix.filename} in Ableton Live`,
        onClick: () => launchProjectAls(projectId, mix.filename, detail.als_file),
      }, [el("span", {}, mix.mix_type || "Mix"), el("span", { className: "mono muted-meta" }, "▶ .als")]),
      mix.is_pinned ? el("button", {
        type: "button", className: "pinned-mix-unpin", title: `Unpin ${mix.filename}`,
        onClick: (ev) => { ev.stopPropagation(); refreshRpc(projectId, "git_pin_als", { filename: mix.filename, pinned: false }); },
      }, "×") : null,
    ]))
  );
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
  const mixCutOpts = S.staticDefaults?.mix_cut_options?.length ? S.staticDefaults.mix_cut_options : DEFAULT_MIX_CUTS;
  const activePinned = versions.filter((v) => v.is_active || v.is_pinned);
  const otherAls = versions.filter((v) => !v.is_active && !v.is_pinned);

  const buildPinnedRow = (v) => {
    const alsPath = detail.als_paths_map?.[v.filename] || joinTilde(detail.project_dir_tilde, v.filename);
    const curType = v.mix_type || "Main / Original Mix";
    const opts = mixCutOpts.includes(curType) ? mixCutOpts : [curType, ...mixCutOpts];
    const typeSel = el("select", {
      className: "select-input small-input",
      onChange: () => refreshRpc(projectId, "git_pin_als", { filename: v.filename, pinned: Boolean(v.is_pinned), mix_type: typeSel.value }),
    }, opts.map((opt) => el("option", { value: opt, selected: opt === curType }, opt)));

    return el("div", { className: "checklist-row" }, [
      el("div", { className: "form-stack", style: { flex: "1", minWidth: "0" } }, [
        el("div", { className: "pill-row" }, [
          typeSel,
          v.is_active ? el("span", { className: "chip chip-accent" }, "ACTIVE") : null,
          v.is_pinned ? el("span", { className: "chip chip-warn" }, "PINNED") : null,
        ]),
        el("div", { className: "muted-meta mono" }, v.filename),
      ]),
      el("div", { className: "row-actions" }, [
        el("button", { type: "button", className: "primary-btn small-btn", onClick: () => launchProjectAls(projectId, v.filename, detail.als_file) }, "Open in Ableton"),
        !v.is_active ? el("button", { type: "button", className: "ghost-btn small-btn", onClick: () => refreshRpc(projectId, "git_activate_als", { filename: v.filename }) }, "Set Primary") : null,
        el("button", { type: "button", className: "ghost-btn small-btn", onClick: () => refreshRpc(projectId, "git_pin_als", { filename: v.filename, pinned: !v.is_pinned, mix_type: typeSel.value || v.mix_type }) }, v.is_pinned ? "Unpin" : "Pin Mix"),
        el("button", { type: "button", className: "ghost-btn small-btn", onClick: () => api("reveal_in_finder", { target_path: alsPath }) }, "Finder"),
      ]),
    ]);
  };

  const buildOtherRow = (v) => {
    const alsPath = detail.als_paths_map?.[v.filename] || joinTilde(detail.project_dir_tilde, v.filename);
    return el("div", { className: "checklist-row" }, [
      el("div", { className: "form-stack", style: { flex: "1", minWidth: "0" } }, [
        el("div", { className: "pill-row" }, [el("strong", {}, v.mix_type || "Mix")]),
        el("div", { className: "muted-meta mono" }, v.filename),
      ]),
      el("div", { className: "row-actions" }, [
        el("button", { type: "button", className: "ghost-btn small-btn", onClick: () => refreshRpc(projectId, "git_pin_als", { filename: v.filename, pinned: true, mix_type: v.mix_type }) }, "📌 Pin Mix"),
        el("button", { type: "button", className: "ghost-btn small-btn", onClick: () => launchProjectAls(projectId, v.filename, detail.als_file) }, "Open"),
        el("button", { type: "button", className: "ghost-btn small-btn", onClick: () => refreshRpc(projectId, "git_activate_als", { filename: v.filename }) }, "Set Primary"),
        el("button", { type: "button", className: "ghost-btn small-btn", onClick: () => api("reveal_in_finder", { target_path: alsPath }) }, "Finder"),
      ]),
    ]);
  };

  const alsChildren = [
    el("div", { className: "section-header" }, [
      el("h3", { className: "field-caption" }, [`Ableton .als Project Files (${versions.length})`, helpTip("mix_cuts_section")]),
      el("button", {
        type: "button", className: "ghost-btn small-btn",
        onClick: () => openCombineDuplicatesModal({ preselectProjectId: projectId }),
      }, "Combine With Another Track..."),
    ]),
  ];
  if (!versions.length) {
    alsChildren.push(el("p", { className: "empty-hint" }, "No Ableton .als files indexed."));
  } else {
    if (activePinned.length) alsChildren.push(el("div", { className: "muted-meta" }, `Active & Pinned Mix Cuts (${activePinned.length})`), el("div", { className: "checklist-list" }, activePinned.map(buildPinnedRow)));
    if (otherAls.length) alsChildren.push(el("div", { className: "muted-meta" }, `Other .als Files in Folder (${otherAls.length}) — Pin active mixes to keep them at the top of this track`), el("div", { className: "checklist-list" }, otherAls.map(buildOtherRow)));
  }
  const mergedDirs = Array.isArray(detail.merged_project_dirs) ? detail.merged_project_dirs.filter(Boolean) : [];
  if (mergedDirs.length > 0) {
    alsChildren.push(
      el("div", { className: "muted-meta" }, `Combined Sibling Project Folders (${mergedDirs.length})`),
      el("div", { className: "checklist-list" }, mergedDirs.map((mdir) => {
        const unmergeBtn = el("button", {
          type: "button", className: "danger-btn small-btn",
          onClick: async () => {
            const ok = await modal({
              title: "Unmerge Sibling Folder?",
              body: `Restore "${mdir}" as its own separate track in Studio Vault without modifying files on disk?`,
              buttons: [{ label: "Cancel", value: false }, { label: "Unmerge", value: true, danger: true }],
            });
            if (!ok) return;
            unmergeBtn.disabled = true;
            try {
              await api("unmerge_project_dir", { primary_id: projectId, merged_dir: mdir });
              toast(`Unmerged ${mdir}`, { kind: "ok" });
              Bus.emit("projects:reload");
              Bus.emit("project:refresh", { projectId });
            } catch (err) {
              unmergeBtn.disabled = false;
              toast(err.message, { kind: "error" });
            }
          },
        }, "Unmerge");
        return el("div", { className: "checklist-row" }, [
          el("span", { className: "mono checklist-text" }, mdir),
          el("div", { className: "row-actions" }, [
            el("button", { type: "button", className: "ghost-btn small-btn", onClick: () => api("reveal_in_finder", { target_path: mdir }).catch((e) => toast(e.message, { kind: "error" })) }, "Finder"),
            unmergeBtn,
          ]),
        ]);
      }))
    );
  }

  const sourceLabels = { managed_master: "Masters/", project_demo: "Demos/", external_bounce: "External" };
  const bounceRows = bounces.length
    ? bounces.map((b) => el("div", { className: "checklist-row" }, [
      el("button", { type: "button", className: "primary-btn small-btn", onClick: () => playProjectBounce(projectId, b.bounce_id, true) }, "▶"),
      el("div", { className: "form-stack", style: { flex: "1", minWidth: "0" } }, [
        el("div", { className: "pill-row" }, [el("strong", {}, b.display_name), el("span", { className: "chip" }, sourceLabels[b.source_kind] || b.source_kind), el("span", { className: "chip mono" }, b.format)]),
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
      scanBtn.disabled = true; scanBtn.textContent = "Scanning .als...";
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
    el("section", { className: "panel-section" }, alsChildren),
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
