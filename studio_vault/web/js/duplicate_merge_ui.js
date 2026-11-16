/**
 * Duplicate project detection badge and interactive Combine Duplicates modal
 * (auto-detected duplicate clusters with Primary swap + manual two-track merge).
 */

import { api, el } from "./api.js";
import { Bus } from "./bus.js";
import { helpTip } from "./help_tips.js";
import { S, statusMeta } from "./state.js";
import { closeActiveModal, modal, toast } from "./toasts.js";

const btn = (label, cls, onClick, attrs = {}) => el("button", { type: "button", className: cls, onClick, ...attrs }, label);

function folderBasename(tildePath) {
  const raw = String(tildePath || "").replace(/\/+$/, "");
  const idx = raw.lastIndexOf("/");
  return idx >= 0 ? raw.slice(idx + 1) : raw || "—";
}

function countStoreLinks(item) {
  if (typeof item?.store_link_count === "number") return item.store_link_count;
  if (typeof item?.links_count === "number") return item.links_count;
  if (typeof item?.populated_links_count === "number") return item.populated_links_count;
  const links = item?.links || item?.release?.links;
  return links && typeof links === "object" ? Object.values(links).filter((v) => Boolean(String(v || "").trim())).length : 0;
}

function syncDupBadge(count) {
  const clean = Math.max(0, Number(count) || 0);
  S.duplicateGroupsCount = clean;
  const badge = typeof document !== "undefined" ? document.getElementById("dup-badge") : null;
  if (badge) { badge.textContent = String(clean); badge.hidden = clean <= 0; }
}

export async function refreshDuplicateBadge() {
  try {
    const res = await api("find_duplicate_projects");
    syncDupBadge(res?.duplicate_count ?? res?.groups?.length ?? 0);
    return res;
  } catch (_err) {
    return null;
  }
}

function normalizeGroups(res, projectMap) {
  const rawList = Array.isArray(res?.groups) ? res.groups : (Array.isArray(res?.clusters) ? res.clusters : []);
  const out = [];
  for (const g of rawList) {
    const rawMembers = Array.isArray(g?.projects) ? g.projects
      : Array.isArray(g?.members) ? g.members
      : Array.isArray(g?.items) ? g.items
      : (g?.primary ? [g.primary, ...(Array.isArray(g.secondaries) ? g.secondaries : [])] : []);
    const members = rawMembers.map((m) => {
      const card = projectMap.get(m?.project_id) || {};
      return { ...card, ...(m || {}) };
    }).filter((m) => m.project_id);
    if (members.length < 2) continue;
    const pIdx = g?.primary_id ? Math.max(0, members.findIndex((m) => m.project_id === g.primary_id)) : 0;
    out.push({
      members,
      primaryIdx: pIdx,
      checked: true,
      reason: g?.reason || g?.match_reason || g?.basis || (g?.base_title ? `Title: ${g.base_title}` : ""),
    });
  }
  return out;
}

function renderMemberBox(member, isPrimary) {
  const st = statusMeta(member.status);
  const mixCount = Number(member.als_count ?? member.mix_count ?? (Array.isArray(member.versions) ? member.versions.length : 0)) || 0;
  const bounceCount = Number(member.bounce_count ?? (Array.isArray(member.bounces) ? member.bounces.length : 0)) || 0;
  const linkCount = countStoreLinks(member);
  const folder = folderBasename(member.project_dir_tilde || member.song_folder_tilde);

  return el("div", { className: `dup-side-box${isPrimary ? " is-primary" : ""}` }, [
    el("span", { className: isPrimary ? "dup-primary-tag" : "chip mono" }, isPrimary ? "PRIMARY TARGET" : "MERGE SOURCE"),
    el("strong", { className: "batch-track-title" }, member.title || member.project_id),
    el("div", { className: "muted-meta mono", title: member.project_dir_tilde || "" }, folder),
    el("div", { className: "pill-row" }, [
      el("span", { className: "chip", style: { borderColor: st.color } }, st.label),
      el("span", { className: "chip mono" }, `${mixCount} .als`),
      el("span", { className: "chip mono" }, `${bounceCount} bounce${bounceCount === 1 ? "" : "s"}`),
      el("span", { className: "chip mono" }, `${linkCount} link${linkCount === 1 ? "" : "s"}`),
    ]),
  ]);
}

export async function openCombineDuplicatesModal({ preselectProjectId = null } = {}) {
  let closed = false;
  const bodyWrap = el("div", { className: "dup-merge-modal" }, [
    el("p", { className: "modal-copy" }, "Scanning library for duplicate song folders..."),
  ]);
  modal({
    title: "Combine Duplicate Tracks",
    body: bodyWrap,
    buttons: [{ label: "Close", value: false }],
  }).then(() => { closed = true; });

  let dupRes = null;
  let allProjects = Array.isArray(S.projects) ? [...S.projects] : [];
  try {
    const [found, listed] = await Promise.all([
      api("find_duplicate_projects"),
      allProjects.length ? Promise.resolve(allProjects) : api("list_projects").catch(() => []),
    ]);
    dupRes = found;
    if (Array.isArray(listed) && listed.length) allProjects = listed;
  } catch (err) {
    if (closed) return;
    bodyWrap.innerHTML = "";
    bodyWrap.appendChild(el("p", { className: "text-danger" }, `Duplicate scan failed: ${err.message}`));
    toast(err.message, { kind: "error" });
    return;
  }
  if (closed) return;

  syncDupBadge(dupRes?.duplicate_count ?? dupRes?.groups?.length ?? 0);
  const projectMap = new Map(allProjects.map((p) => [p.project_id, p]));
  const groups = normalizeGroups(dupRes, projectMap);
  const sortedProjects = [...allProjects].sort((a, b) => String(a.title || "").localeCompare(String(b.title || "")));

  const finalizeMerge = async (merges) => {
    const freshProjects = await api("list_projects").catch(() => null);
    if (Array.isArray(freshProjects)) S.projects = freshProjects;
    for (const { primaryId, secondaryIds } of merges) {
      if (S.activeProjectId && secondaryIds.includes(S.activeProjectId)) S.activeProjectId = primaryId;
    }
    await refreshDuplicateBadge();
    Bus.emit("projects:reload");
    if (S.activeProjectId && S.activeDrawer === "project") {
      Bus.emit("project:refresh", { projectId: S.activeProjectId });
    }
  };

  let manualPrimaryId = preselectProjectId && projectMap.has(preselectProjectId) ? preselectProjectId : "";
  let manualSecondaryId = "";
  if (manualPrimaryId) {
    const matchedGroup = groups.find((g) => g.members.some((m) => m.project_id === manualPrimaryId));
    const partner = matchedGroup?.members.find((m) => m.project_id !== manualPrimaryId);
    if (partner) manualSecondaryId = partner.project_id;
  }

  const render = () => {
    if (closed) return;
    bodyWrap.innerHTML = "";
    bodyWrap.appendChild(el("div", { className: "batch-tip-row" }, [
      el("span", { className: "muted-meta" }, "Merge sibling Ableton folders into one Primary track without moving or deleting files on disk."),
      helpTip("combine_duplicates"),
    ]));

    if (groups.length) {
      const combineBtn = btn("Combine Checked Groups", "primary-btn small-btn", async () => {
        const checked = groups.filter((g) => g.checked);
        if (!checked.length) { toast("Select at least one duplicate group to combine", { kind: "warn" }); return; }
        combineBtn.disabled = true; combineBtn.textContent = "Combining...";
        const completed = [];
        try {
          for (const g of checked) {
            const primary = g.members[g.primaryIdx];
            const secondaryIds = g.members.filter((_, idx) => idx !== g.primaryIdx).map((m) => m.project_id);
            await api("merge_duplicate_projects", { primary_id: primary.project_id, secondary_ids: secondaryIds });
            completed.push({ primaryId: primary.project_id, secondaryIds });
          }
          await finalizeMerge(completed);
          toast(`Combined ${completed.length} duplicate group(s)`, { kind: "ok" });
          closeActiveModal(true);
        } catch (err) {
          if (completed.length) await finalizeMerge(completed);
          toast(err.message, { kind: "error" });
          combineBtn.disabled = false; combineBtn.textContent = "Combine Checked Groups";
        }
      });

      const syncCombineBtn = () => {
        const cnt = groups.filter((g) => g.checked).length;
        combineBtn.disabled = cnt === 0;
        combineBtn.textContent = cnt ? `Combine Checked Groups (${cnt})` : "Combine Checked Groups";
      };
      syncCombineBtn();

      bodyWrap.appendChild(el("div", { className: "section-header" }, [
        el("strong", {}, `Detected Duplicate Groups (${groups.length})`),
        combineBtn,
      ]));

      for (const g of groups) {
        const primary = g.members[g.primaryIdx];
        const secondaries = g.members.filter((_, idx) => idx !== g.primaryIdx);
        const chk = el("input", { type: "checkbox", checked: g.checked });
        chk.addEventListener("change", () => { g.checked = chk.checked; syncCombineBtn(); });

        bodyWrap.appendChild(el("div", { className: "dup-group-card" }, [
          el("div", { className: "dup-group-head" }, [
            el("label", { className: "checkbox-inline" }, [
              chk,
              el("strong", {}, primary.title || primary.project_id),
              g.reason ? el("span", { className: "chip mono" }, g.reason) : null,
            ]),
            btn("⇄ Swap Primary", "ghost-btn small-btn", () => {
              g.primaryIdx = (g.primaryIdx + 1) % g.members.length;
              render();
            }),
          ]),
          el("div", { className: "dup-side-grid" }, [
            renderMemberBox(primary, true),
            el("div", { className: "dup-secondary-stack" }, secondaries.map((sec) => renderMemberBox(sec, false))),
          ]),
        ]));
      }
    } else {
      bodyWrap.appendChild(el("div", { className: "empty-state" }, "No automatic duplicate track folders detected. Use manual combine below if two folders belong to the same song."));
    }

    const buildSelect = (placeholder, selectedId) => el("select", { className: "select-input" }, [
      el("option", { value: "" }, placeholder),
      ...sortedProjects.map((p) => el("option", { value: p.project_id, selected: p.project_id === selectedId }, `${p.title || p.project_id} — ${folderBasename(p.project_dir_tilde)}`)),
    ]);

    const priSel = buildSelect("— Select Primary Track (Keep) —", manualPrimaryId);
    const secSel = buildSelect("— Select Secondary Track (Merge In) —", manualSecondaryId);
    const pairBtn = btn("Combine Pair Now", "primary-btn small-btn", async () => {
      if (!manualPrimaryId || !manualSecondaryId || manualPrimaryId === manualSecondaryId) {
        toast("Choose two different tracks to combine", { kind: "warn" });
        return;
      }
      pairBtn.disabled = true; pairBtn.textContent = "Combining...";
      try {
        await api("merge_duplicate_projects", { primary_id: manualPrimaryId, secondary_ids: [manualSecondaryId] });
        await finalizeMerge([{ primaryId: manualPrimaryId, secondaryIds: [manualSecondaryId] }]);
        const targetTitle = projectMap.get(manualPrimaryId)?.title || "Primary track";
        toast(`Merged track into "${targetTitle}"`, { kind: "ok" });
        closeActiveModal(true);
      } catch (err) {
        toast(err.message, { kind: "error" });
        pairBtn.disabled = false; pairBtn.textContent = "Combine Pair Now";
      }
    });
    const syncPairBtn = () => { pairBtn.disabled = !manualPrimaryId || !manualSecondaryId || manualPrimaryId === manualSecondaryId; };
    priSel.addEventListener("change", () => { manualPrimaryId = priSel.value; syncPairBtn(); });
    secSel.addEventListener("change", () => { manualSecondaryId = secSel.value; syncPairBtn(); });
    syncPairBtn();

    bodyWrap.appendChild(el("details", { className: "dup-manual-details", open: Boolean(preselectProjectId) || groups.length === 0 }, [
      el("summary", { className: "dup-manual-summary" }, "Combine Any Two Tracks Manually"),
      el("div", { className: "dup-side-grid" }, [
        el("label", { className: "field-label" }, ["Primary Track (Target)", priSel]),
        el("label", { className: "field-label" }, ["Secondary Track (Merge Into Primary)", secSel]),
      ]),
      el("div", { className: "row-actions", style: { marginLeft: "0" } }, [pairBtn]),
    ]));
  };
  render();
}
