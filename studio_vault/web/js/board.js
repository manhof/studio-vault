/**
 * 10-Stage Kanban Status Board, Sortable Studio Table & Open Feedback Review Queue.
 */

import { api, coverUrl, el } from "./api.js";
import { isSelectMode, isTrackSelected, makeTrackSelectCheckbox, renderBulkActionBar, toggleTrackSelection } from "./bulk_select_ui.js";
import { Bus } from "./bus.js";
import { applyFilters, formatTypeLabel } from "./filters.js";
import { closeMixLauncherPopover, openAlsOrMixPicker } from "./mix_launcher.js";
import { playProjectBounce, togglePlayPause } from "./player.js";
import { S, effectiveStatuses, statusMeta } from "./state.js";
import { toast } from "./toasts.js";

let draggedProjectId = null;

function fmtShortAgo(isoStr) {
  const d = isoStr ? new Date(isoStr) : null;
  if (!d || Number.isNaN(d.getTime())) return "";
  const sec = Math.max(0, Math.floor((Date.now() - d.getTime()) / 1000));
  if (sec < 60) return "just now";
  if (sec < 3600) return `${Math.floor(sec / 60)}m`;
  if (sec < 86400) return `${Math.floor(sec / 3600)}h`;
  const days = Math.floor(sec / 86400);
  return days < 14 ? `${days}d` : d.toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

function monogramFor(title) {
  const words = String(title || "SV").trim().split(/\s+/).filter(Boolean);
  return (words.length >= 2 ? `${words[0][0]}${words[1][0]}` : String(words[0] || "SV").slice(0, 2)).toUpperCase();
}

function artistSubtitle(p) {
  const typeNoun = p.project_type === "bootleg" ? "Bootleg" : p.project_type === "edit" ? "Edit" : "Remix";
  const artistStr = String(p.artist || "").trim(), artistLow = artistStr.toLowerCase();
  const remStr = String(p.remixer || "").trim(), remLow = remStr.toLowerCase();
  const extraCollabs = (p.collaborators || []).filter((c) => c && !artistLow.includes(String(c).toLowerCase()) && !remLow.includes(String(c).toLowerCase()));
  const parts = [];
  if (artistStr) parts.push(artistStr);
  if (extraCollabs.length) parts.push(`w/ ${extraCollabs.join(", ")}`);
  if (p.featured_artists?.length) parts.push(`ft. ${p.featured_artists.join(", ")}`);
  if (remStr) parts.push(artistStr ? `(${remStr} ${typeNoun})` : `${remStr} (${typeNoun})`);
  return parts.join(" · ") || "Uncredited";
}

function renderArtworkThumb(p) {
  const wrap = el("div", { className: "card-art" }), mono = el("div", { className: "art-monogram" }, monogramFor(p.title));
  if (!p.has_artwork) { wrap.appendChild(mono); return wrap; }
  const img = el("img", { src: coverUrl(p.project_id, p.updated_at || ""), alt: "", loading: "lazy" });
  img.addEventListener("error", () => img.replaceWith(mono));
  wrap.appendChild(img);
  return wrap;
}

function handleCardPlay(ev, p) {
  ev.stopPropagation();
  if (S.player.projectId === p.project_id && S.player.bounceId) togglePlayPause();
  else playProjectBounce(p.project_id, p.primary_bounce_id || null, true);
}

const pinnedMixCount = (p) => (Array.isArray(p.pinned_mixes) && p.pinned_mixes.length >= 2 ? p.pinned_mixes.length : 0);
const alsTitle = (p, mixCount) => (mixCount ? `Choose from ${mixCount} pinned mixes` : p.active_als ? `Open ${p.active_als} in Ableton Live` : "Open .als in Ableton Live");
const openCardAls = (ev, p) => openAlsOrMixPicker(ev, { projectId: p.project_id, pinnedMixes: p.pinned_mixes || [], activeAls: p.active_als || "" });

function syncCardAndRefresh(projectId, card) {
  const idx = S.projects.findIndex((item) => item.project_id === projectId);
  if (idx >= 0 && card) S.projects[idx] = card;
  applyFilters();
  renderWorkspaceView();
  if (S.activeProjectId === projectId) Bus.emit("project:refresh", { projectId });
}

async function clearTableReleaseDate(ev, p) {
  ev.stopPropagation();
  try {
    const res = await api("clear_release_date", { project_id: p.project_id, field: "release_date" });
    syncCardAndRefresh(p.project_id, res.card);
    toast(`Cleared release date (${p.title || "Untitled"})`, {
      kind: "ok", actionLabel: "Undo",
      onAction: async () => {
        if (!res.previous_release_date) return;
        try {
          const restored = await api("clear_release_date", { project_id: p.project_id, field: "release_date", restore_value: res.previous_release_date });
          syncCardAndRefresh(p.project_id, restored.card);
          toast(`Restored release date ${res.previous_release_date}`, { kind: "info" });
        } catch (err) { toast(`Restore failed: ${err.message}`, { kind: "error" }); }
      },
    });
  } catch (err) { toast(`Clear release date failed: ${err.message}`, { kind: "error" }); }
}

export async function changeProjectStatus(projectId, newStatus, { recordUndo = true } = {}) {
  const existing = S.projects.find((item) => item.project_id === projectId);
  if (!existing || existing.status === newStatus) return;
  const prevStatus = existing.status;
  try {
    const updated = await api("update_project_status", { project_id: projectId, status: newStatus });
    const idx = S.projects.findIndex((item) => item.project_id === projectId);
    if (idx >= 0) S.projects[idx] = updated;
    if (S.activeProjectId === projectId && S.activeDetail) Bus.emit("project:refresh", { projectId });
    if (recordUndo) {
      S.lastStatusUndo = { projectId, prevStatus, newStatus: updated.status, title: updated.title };
      toast(`${updated.title} → ${statusMeta(updated.status).label}`, { kind: "ok", actionLabel: "Undo [Z]", onAction: () => undoLastStatusMove() });
    }
    applyFilters();
    renderWorkspaceView();
    Bus.emit("stats:refresh");
  } catch (err) { toast(`Status update failed: ${err.message}`, { kind: "error" }); }
}

export async function undoLastStatusMove() {
  const last = S.lastStatusUndo;
  if (!last) return;
  S.lastStatusUndo = null;
  await changeProjectStatus(last.projectId, last.prevStatus, { recordUndo: false });
  toast(`Reverted ${last.title} → ${statusMeta(last.prevStatus).label}`, { kind: "info" });
}

function buildProjectCard(p) {
  const isPlaying = S.player.projectId === p.project_id && S.player.playing;
  const hasBounce = Boolean(p.primary_bounce_id || p.bounce_count > 0);
  const mixCount = pinnedMixCount(p);
  const alsBtn = el("button", {
    type: "button", className: "ghost-btn card-als-btn mono", title: alsTitle(p, mixCount),
    onClick: (ev) => openCardAls(ev, p),
  }, mixCount ? `.als · ${mixCount}` : ".als");
  const playBtn = el("button", {
    type: "button", className: `${isPlaying ? "primary-btn" : "ghost-btn"} card-play-btn mono`,
    disabled: !hasBounce, title: hasBounce ? "Play bounce" : "No bounce indexed",
    dataset: { playProject: p.project_id }, onClick: (ev) => handleCardPlay(ev, p),
  }, isPlaying ? "⏸" : "▶");

  const chips = [];
  if (p.project_type && p.project_type !== "original") chips.push(el("span", { className: "chip chip-type" }, formatTypeLabel(p.project_type)));
  if (p.bpm) chips.push(el("span", { className: "chip mono" }, `${Number(p.bpm)} BPM`));
  if (p.camelot || p.scale) chips.push(el("span", { className: "chip chip-camelot" }, p.camelot && p.scale ? `${p.camelot} · ${p.scale}` : p.camelot || p.scale));
  if (p.open_feedback_count > 0) {
    chips.push(el("span", {
      className: "chip chip-warn mono", title: "Open feedback markers",
      onClick: (ev) => { ev.stopPropagation(); Bus.emit("project:open", { projectId: p.project_id, tab: "feedback" }); },
    }, `💬 ${p.open_feedback_count}`));
  }
  chips.push(el("span", { className: "card-flags" }, [
    el("span", { className: `health-dot health-${p.health_status || "unknown"}`, title: `Health: ${p.health_status || "unknown"}` }),
    p.dirty_git ? el("span", { className: "dirty-dot", title: "Pending Git changes" }) : null,
  ]));

  const changeAgo = fmtShortAgo(p.last_change_at);
  const stColor = statusMeta(p.status).color;
  const selMode = isSelectMode(), isSel = isTrackSelected(p.project_id);
  const card = el("article", {
    className: `proj-card${isPlaying ? " is-playing" : ""}${isSel ? " is-selected" : ""}`, draggable: selMode ? "false" : "true",
    dataset: { projectId: p.project_id }, style: { "--status-color": stColor },
    onClick: (ev) => (selMode ? toggleTrackSelection(p.project_id, ev) : Bus.emit("project:open", { projectId: p.project_id, tab: "feedback" })),
  }, [
    el("div", { className: "card-top" }, [
      selMode ? makeTrackSelectCheckbox(p.project_id) : null,
      renderArtworkThumb(p),
      el("div", { className: "card-headings" }, [
        el("div", { className: "card-title" }, p.title || "Untitled"),
        el("div", { className: "card-sub" }, artistSubtitle(p)),
      ]),
      el("div", { className: "card-actions" }, [alsBtn, playBtn]),
    ]),
    el("div", { className: "card-chips" }, chips),
    p.last_change_summary
      ? el("div", { className: "card-last-change", title: p.last_change_summary }, [
        el("strong", {}, "Latest: "), p.last_change_summary,
        changeAgo ? el("span", { className: "change-time" }, ` · ${changeAgo}`) : null,
      ])
      : null,
  ]);

  card.addEventListener("dragstart", (ev) => {
    draggedProjectId = p.project_id;
    card.classList.add("dragging");
    ev.dataTransfer?.setData("text/plain", p.project_id);
    if (ev.dataTransfer) ev.dataTransfer.effectAllowed = "move";
  });
  card.addEventListener("dragend", () => {
    draggedProjectId = null;
    card.classList.remove("dragging");
    document.querySelectorAll(".kanban-col.drag-over").forEach((c) => c.classList.remove("drag-over"));
  });
  return card;
}

function renderKanbanBoard(host) {
  const active = effectiveStatuses();
  const allCols = active.length ? active : [{ key: "wip", label: "WIP", color: "#F7C948" }];
  const visCols = S.filters?.statuses?.length ? allCols.filter((c) => S.filters.statuses.includes(c.key)) : allCols;
  const cols = visCols.length ? visCols : allCols;
  const grouped = new Map(cols.map((c) => [c.key, []]));
  for (const p of S.filteredProjects) grouped.get(grouped.has(p.status) ? p.status : cols[0].key).push(p);

  const scroller = el("div", { className: "kanban-scroll" });
  for (const col of cols) {
    const items = grouped.get(col.key) || [];
    const dotColor = statusMeta(col.key).color || col.color || "#8A8F98";
    const colEl = el("section", { className: "kanban-col", dataset: { status: col.key } }, [
      el("div", { className: "kanban-col-head" }, [
        el("div", { className: "col-title-wrap" }, [
          el("span", { className: "col-dot", style: { background: dotColor } }),
          el("span", {}, col.label),
        ]),
        el("span", { className: "chip mono" }, String(items.length)),
      ]),
      el("div", { className: "kanban-col-body" }, items.map(buildProjectCard)),
    ]);
    colEl.addEventListener("dragover", (ev) => { if (draggedProjectId) { ev.preventDefault(); colEl.classList.add("drag-over"); } });
    colEl.addEventListener("dragleave", (ev) => { if (!colEl.contains(ev.relatedTarget)) colEl.classList.remove("drag-over"); });
    colEl.addEventListener("drop", (ev) => {
      if (!draggedProjectId) return;
      ev.preventDefault(); colEl.classList.remove("drag-over");
      const pid = draggedProjectId; draggedProjectId = null; changeProjectStatus(pid, col.key);
    });
    scroller.appendChild(colEl);
  }
  host.appendChild(scroller);
}

function toggleTableSort(asc, desc) {
  S.filters.sortBy = S.filters.sortBy === asc ? desc : asc;
  applyFilters();
  Bus.emit("filters:changed");
}

function renderTableView(host) {
  if (!S.filteredProjects.length) {
    host.appendChild(el("div", { className: "empty-state", style: { margin: "16px" } }, "No studio projects match the active filters."));
    return;
  }
  const lifecycle = effectiveStatuses();
  const rows = S.filteredProjects.map((p) => {
    const isPlaying = S.player.projectId === p.project_id && S.player.playing;
    const stColor = statusMeta(p.status).color;
    const statusSel = el("select", {
      className: "set-select small-select", style: { borderColor: stColor }, onClick: (ev) => ev.stopPropagation(),
      onChange: (ev) => changeProjectStatus(p.project_id, ev.target.value),
    }, lifecycle.map((st) => el("option", { value: st.key, selected: p.status === st.key }, st.label)));
    const keyTxt = p.camelot && p.scale ? `${p.camelot} · ${p.scale}` : p.camelot || p.scale || "—";
    const changeAgo = fmtShortAgo(p.last_change_at);
    const mixCount = pinnedMixCount(p);
    const alsBtn = el("button", {
      type: "button", className: "ghost-btn small-btn mono", title: alsTitle(p, mixCount),
      onClick: (ev) => openCardAls(ev, p),
    }, mixCount ? `Open .als (${mixCount}) ▾` : "Open .als");
    const playBtn = el("button", {
      type: "button", className: `${isPlaying ? "primary-btn" : "ghost-btn"} small-btn mono`,
      disabled: !(p.primary_bounce_id || p.bounce_count > 0),
      dataset: { playProject: p.project_id }, onClick: (ev) => handleCardPlay(ev, p),
    }, isPlaying ? "⏸" : "▶");

    const selMode = isSelectMode(), isSel = isTrackSelected(p.project_id);
    return el("tr", {
      className: `${isPlaying ? "is-playing" : ""}${isSel ? " is-selected" : ""}`.trim(), dataset: { projectId: p.project_id },
      style: { "--status-color": stColor },
      onClick: (ev) => (selMode ? toggleTrackSelection(p.project_id, ev) : Bus.emit("project:open", { projectId: p.project_id, tab: "metadata" })),
    }, [
      el("td", {}, selMode ? el("div", { className: "pill-row" }, [makeTrackSelectCheckbox(p.project_id), el("strong", {}, p.title || "Untitled")]) : el("strong", {}, p.title || "Untitled")),
      el("td", {}, artistSubtitle(p)),
      el("td", {}, el("span", { className: `chip${p.project_type && p.project_type !== "original" ? " chip-type" : ""}` }, formatTypeLabel(p.project_type || "original"))),
      el("td", {}, statusSel),
      el("td", { className: "mono" }, p.bpm ? `${Number(p.bpm)}` : "—"),
      el("td", {}, keyTxt !== "—" ? el("span", { className: "chip chip-camelot" }, keyTxt) : "—"),
      el("td", {}, [p.album, p.label].filter(Boolean).join(" / ") || "—"),
      el("td", {}, p.release_date ? el("div", { className: "table-date-cell mono" }, [
        el("span", {}, p.release_date),
        el("button", { type: "button", className: "inline-clear-x", title: "Clear release date", onClick: (ev) => clearTableReleaseDate(ev, p) }, "×"),
      ]) : "—"),
      el("td", { className: "mono" }, String(p.bounce_count || 0)),
      el("td", {}, p.open_feedback_count > 0 ? el("span", { className: "chip chip-warn mono" }, `💬 ${p.open_feedback_count}`) : "0"),
      el("td", { className: "table-last-change", title: p.last_change_summary || "" }, p.last_change_summary
        ? [p.last_change_summary, changeAgo ? el("span", { className: "change-time" }, ` · ${changeAgo}`) : null]
        : "—"),
      el("td", {}, el("div", { className: "table-actions" }, [alsBtn, playBtn])),
    ]);
  });

  host.appendChild(el("div", { className: "table-scroll" }, el("table", { className: "proj-table" }, [
    el("thead", {}, el("tr", {}, [
      el("th", { className: "sortable", onClick: () => toggleTableSort("title_asc", "title_desc") }, "Title"),
      el("th", {}, "Artist / Collabs"),
      el("th", {}, "Type"),
      el("th", {}, "Status"),
      el("th", { className: "sortable", onClick: () => toggleTableSort("bpm_asc", "bpm_desc") }, "BPM"),
      el("th", {}, "Key / Camelot"),
      el("th", {}, "Album / Label"),
      el("th", { className: "sortable", onClick: () => toggleTableSort("release_date_desc", "release_date_asc") }, "Release Date"),
      el("th", {}, "Bounces"),
      el("th", { className: "sortable", onClick: () => toggleTableSort("feedback_desc", "updated_desc") }, "Feedback"),
      el("th", { className: "sortable", onClick: () => toggleTableSort("last_change_desc", "updated_desc") }, "Last Changed"),
      el("th", {}, "Actions"),
    ])),
    el("tbody", {}, rows),
  ])));
}

function renderFeedbackQueue(host) {
  const queue = S.filteredProjects.filter((p) => Number(p.open_feedback_count || 0) > 0 || p.status === "feedback required");
  if (!queue.length) {
    host.appendChild(el("div", { className: "empty-state", style: { margin: "16px" } }, "All mix feedback markers are resolved across filtered projects."));
    return;
  }
  host.appendChild(el("div", { className: "feedback-list" }, queue.map((p) => {
    const mixCount = pinnedMixCount(p);
    return el("div", { className: "feedback-card", style: { "--status-color": statusMeta(p.status).color } }, [
      el("div", { className: "card-top", style: { flex: "1" } }, [
        renderArtworkThumb(p),
        el("div", { className: "card-headings" }, [
          el("div", { className: "card-title" }, p.title),
          el("div", { className: "card-sub" }, `${artistSubtitle(p)} · ${statusMeta(p.status).label}`),
        ]),
      ]),
      el("div", { className: "card-chips" }, [
        el("span", { className: "chip chip-warn mono" }, `💬 ${p.open_feedback_count} open`),
        el("button", { type: "button", className: "ghost-btn small-btn mono", title: alsTitle(p, mixCount), onClick: (ev) => openCardAls(ev, p) }, mixCount ? `Open .als (${mixCount}) ▾` : "Open .als"),
        el("button", { type: "button", className: "ghost-btn small-btn", disabled: !(p.primary_bounce_id || p.bounce_count > 0), onClick: (ev) => handleCardPlay(ev, p) }, "▶ Audition"),
        el("button", { type: "button", className: "primary-btn small-btn", onClick: () => Bus.emit("project:open", { projectId: p.project_id, tab: "feedback" }) }, "Review Notes"),
      ]),
    ]);
  })));
}

export function renderWorkspaceView() {
  closeMixLauncherPopover();
  renderBulkActionBar();
  const host = document.getElementById("board-container");
  if (!host) return;
  host.innerHTML = "";
  if (S.viewMode === "table") renderTableView(host);
  else if (S.viewMode === "feedback") renderFeedbackQueue(host);
  else renderKanbanBoard(host);
}

export function initBoard() {
  Bus.on("theme:changed", () => { if (S.screen === "workspace") renderWorkspaceView(); });
  Bus.on("bulk:changed", () => { if (S.screen === "workspace") renderWorkspaceView(); });
  Bus.on("playback:state", () => {
    const syncPlaying = (n) => n.classList.toggle("is-playing", n.dataset.projectId === S.player.projectId && S.player.playing);
    document.querySelectorAll(".proj-card[data-project-id]").forEach(syncPlaying);
    document.querySelectorAll(".proj-table tbody tr[data-project-id]").forEach(syncPlaying);
    document.querySelectorAll("button[data-play-project]").forEach((btn) => {
      btn.textContent = btn.dataset.playProject === S.player.projectId && S.player.playing ? "⏸" : "▶";
    });
  });
}
