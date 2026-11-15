/**
 * 10-Stage Kanban Status Board, Sortable Studio Table & Open Feedback Review Queue.
 */

import { api, coverUrl, el } from "./api.js";
import { Bus } from "./bus.js";
import { applyFilters, formatTypeLabel } from "./filters.js";
import { playProjectBounce, togglePlayPause } from "./player.js";
import { S, statusMeta } from "./state.js";
import { toast } from "./toasts.js";

let draggedProjectId = null;

function fmtShortAgo(isoStr) {
  if (!isoStr) return "";
  const d = new Date(isoStr);
  if (Number.isNaN(d.getTime())) return "";
  const sec = Math.max(0, Math.floor((Date.now() - d.getTime()) / 1000));
  if (sec < 60) return "just now";
  const m = Math.floor(sec / 60);
  if (m < 60) return `${m}m`;
  const h = Math.floor(m / 60);
  if (h < 24) return `${h}h`;
  const days = Math.floor(h / 24);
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
  const wrap = el("div", { className: "card-art" });
  const mono = el("div", { className: "art-monogram" }, monogramFor(p.title));
  if (p.has_artwork) {
    const img = el("img", { src: coverUrl(p.project_id, p.updated_at || ""), alt: "", loading: "lazy" });
    img.addEventListener("error", () => img.replaceWith(mono));
    wrap.appendChild(img);
  } else {
    wrap.appendChild(mono);
  }
  return wrap;
}

function handleCardPlay(ev, p) {
  ev.stopPropagation();
  if (S.player.projectId === p.project_id && S.player.bounceId) togglePlayPause();
  else playProjectBounce(p.project_id, p.primary_bounce_id || null, true);
}

async function handleOpenAls(ev, p) {
  ev.stopPropagation();
  try {
    const res = await api("open_project_als", { project_id: p.project_id });
    toast(`Opening ${res.als_file || p.active_als || "session"} in Ableton Live...`, { kind: "ok" });
  } catch (err) {
    toast(`Ableton launch failed: ${err.message}`, { kind: "error" });
  }
}

export async function changeProjectStatus(projectId, newStatus, { recordUndo = true } = {}) {
  const existing = S.projects.find((item) => item.project_id === projectId);
  if (!existing || existing.status === newStatus) return;
  const prevStatus = existing.status;

  try {
    const updated = await api("update_project_status", { project_id: projectId, status: newStatus });
    const idx = S.projects.findIndex((item) => item.project_id === projectId);
    if (idx >= 0) S.projects[idx] = updated;

    if (S.activeProjectId === projectId && S.activeDetail) {
      S.activeDetail.status = updated.status;
      S.activeDetail.card = updated;
      const sel = document.getElementById("proj-drawer-status-select");
      if (sel) sel.value = updated.status;
      const dirtyBtn = document.getElementById("btn-commit-dirty");
      if (dirtyBtn) dirtyBtn.hidden = !updated.dirty_git;
    }

    if (recordUndo) {
      S.lastStatusUndo = { projectId, prevStatus, newStatus: updated.status, title: updated.title };
      toast(`${updated.title} → ${statusMeta(updated.status).label}`, {
        kind: "ok",
        actionLabel: "Undo [Z]",
        onAction: () => undoLastStatusMove(),
      });
    }
    applyFilters();
    renderWorkspaceView();
    Bus.emit("stats:refresh");
  } catch (err) {
    toast(`Status update failed: ${err.message}`, { kind: "error" });
  }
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
  const alsBtn = el("button", {
    type: "button", className: "ghost-btn card-als-btn mono",
    title: p.active_als ? `Open ${p.active_als} in Ableton Live` : "Open .als in Ableton Live",
    onClick: (ev) => handleOpenAls(ev, p),
  }, ".als");
  const playBtn = el("button", {
    type: "button", className: `${isPlaying ? "primary-btn" : "ghost-btn"} card-play-btn mono`,
    disabled: !hasBounce, title: hasBounce ? "Play bounce" : "No bounce indexed",
    dataset: { playProject: p.project_id }, onClick: (ev) => handleCardPlay(ev, p),
  }, isPlaying ? "⏸" : "▶");

  const chips = [];
  if (p.project_type && p.project_type !== "original") chips.push(el("span", { className: "chip chip-type" }, formatTypeLabel(p.project_type)));
  if (p.bpm) chips.push(el("span", { className: "chip mono" }, `${Number(p.bpm)} BPM`));
  if (p.camelot || p.scale) chips.push(el("span", { className: "chip chip-camelot" }, p.camelot && p.scale ? `${p.camelot} · ${p.scale}` : p.camelot || p.scale));
  if (p.iteration) chips.push(el("span", { className: "chip mono" }, p.iteration));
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
  const card = el("article", {
    className: `proj-card${isPlaying ? " is-playing" : ""}`, draggable: "true", dataset: { projectId: p.project_id },
    onClick: () => Bus.emit("project:open", { projectId: p.project_id, tab: "feedback" }),
  }, [
    el("div", { className: "card-top" }, [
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
  const allCols = S.staticDefaults?.status_lifecycle?.length
    ? S.staticDefaults.status_lifecycle
    : [{ key: "wip", label: "WIP", color: "#F7C948" }];
  const visCols = Array.isArray(S.filters?.statuses) && S.filters.statuses.length
    ? allCols.filter((c) => S.filters.statuses.includes(c.key))
    : allCols;
  const cols = visCols.length ? visCols : allCols;
  const grouped = new Map(cols.map((c) => [c.key, []]));
  for (const p of S.filteredProjects) {
    grouped.get(grouped.has(p.status) ? p.status : cols[0].key).push(p);
  }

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
      ev.preventDefault();
      colEl.classList.remove("drag-over");
      const pid = draggedProjectId;
      draggedProjectId = null;
      changeProjectStatus(pid, col.key);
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
  const lifecycle = S.staticDefaults?.status_lifecycle || [];
  const rows = S.filteredProjects.map((p) => {
    const isPlaying = S.player.projectId === p.project_id && S.player.playing;
    const statusSel = el("select", {
      className: "set-select small-select", onClick: (ev) => ev.stopPropagation(),
      onChange: (ev) => changeProjectStatus(p.project_id, ev.target.value),
    }, lifecycle.map((st) => el("option", { value: st.key, selected: p.status === st.key }, st.label)));
    const keyTxt = p.camelot && p.scale ? `${p.camelot} · ${p.scale}` : p.camelot || p.scale || "—";
    const changeAgo = fmtShortAgo(p.last_change_at);
    const alsBtn = el("button", {
      type: "button", className: "ghost-btn small-btn mono",
      title: p.active_als ? `Open ${p.active_als} in Ableton Live` : "Open .als in Ableton Live",
      onClick: (ev) => handleOpenAls(ev, p),
    }, "Open .als");
    const playBtn = el("button", {
      type: "button", className: `${isPlaying ? "primary-btn" : "ghost-btn"} small-btn mono`,
      disabled: !(p.primary_bounce_id || p.bounce_count > 0),
      dataset: { playProject: p.project_id }, onClick: (ev) => handleCardPlay(ev, p),
    }, isPlaying ? "⏸" : "▶");

    return el("tr", {
      dataset: { projectId: p.project_id },
      onClick: () => Bus.emit("project:open", { projectId: p.project_id, tab: "metadata" }),
    }, [
      el("td", {}, el("strong", {}, p.title || "Untitled")),
      el("td", {}, artistSubtitle(p)),
      el("td", {}, el("span", { className: `chip${p.project_type && p.project_type !== "original" ? " chip-type" : ""}` }, formatTypeLabel(p.project_type || "original"))),
      el("td", {}, statusSel),
      el("td", { className: "mono" }, p.bpm ? `${Number(p.bpm)}` : "—"),
      el("td", {}, keyTxt !== "—" ? el("span", { className: "chip chip-camelot" }, keyTxt) : "—"),
      el("td", {}, [p.album, p.label].filter(Boolean).join(" / ") || "—"),
      el("td", { className: "mono" }, p.iteration || "—"),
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
      el("th", {}, "Version"),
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
  host.appendChild(el("div", { className: "feedback-list" }, queue.map((p) =>
    el("div", { className: "feedback-card" }, [
      el("div", { className: "card-top", style: { flex: "1" } }, [
        renderArtworkThumb(p),
        el("div", { className: "card-headings" }, [
          el("div", { className: "card-title" }, p.title),
          el("div", { className: "card-sub" }, `${artistSubtitle(p)} · ${statusMeta(p.status).label}`),
        ]),
      ]),
      el("div", { className: "card-chips" }, [
        el("span", { className: "chip chip-warn mono" }, `💬 ${p.open_feedback_count} open`),
        el("button", { type: "button", className: "ghost-btn small-btn mono", onClick: (ev) => handleOpenAls(ev, p) }, "Open .als"),
        el("button", { type: "button", className: "ghost-btn small-btn", disabled: !(p.primary_bounce_id || p.bounce_count > 0), onClick: (ev) => handleCardPlay(ev, p) }, "▶ Audition"),
        el("button", { type: "button", className: "primary-btn small-btn", onClick: () => Bus.emit("project:open", { projectId: p.project_id, tab: "feedback" }) }, "Review Notes"),
      ]),
    ])
  )));
}

export function renderWorkspaceView() {
  const host = document.getElementById("board-container");
  if (!host) return;
  host.innerHTML = "";
  if (S.viewMode === "table") renderTableView(host);
  else if (S.viewMode === "feedback") renderFeedbackQueue(host);
  else renderKanbanBoard(host);
}

export function initBoard() {
  Bus.on("theme:changed", () => { if (S.screen === "workspace") renderWorkspaceView(); });
  Bus.on("playback:state", () => {
    document.querySelectorAll(".proj-card[data-project-id]").forEach((card) => {
      card.classList.toggle("is-playing", card.dataset.projectId === S.player.projectId && S.player.playing);
    });
    document.querySelectorAll("button[data-play-project]").forEach((btn) => {
      btn.textContent = btn.dataset.playProject === S.player.projectId && S.player.playing ? "⏸" : "▶";
    });
  });
}
