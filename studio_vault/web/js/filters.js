/**
 * Instant search, lifecycle status, project type, collaborator & open-feedback filters.
 */

import { el } from "./api.js";
import { Bus } from "./bus.js";
import { S } from "./state.js";

let mounted = false;

function uniqueCollaborators() {
  const names = new Set();
  for (const p of S.projects || []) {
    for (const c of p.collaborators || []) {
      if (c && String(c).trim()) names.add(String(c).trim());
    }
    for (const f of p.featured_artists || []) {
      if (f && String(f).trim()) names.add(String(f).trim());
    }
  }
  return Array.from(names).sort((a, b) => a.localeCompare(b));
}

export function applyFilters() {
  const f = S.filters;
  const q = (f.search || "").trim().toLowerCase();

  const filtered = (S.projects || []).filter((p) => {
    if (f.status && p.status !== f.status) return false;
    if (f.projectType && p.project_type !== f.projectType) return false;
    if (f.onlyOpenFeedback && !(Number(p.open_feedback_count || 0) > 0)) return false;

    if (f.collaborator) {
      const pool = [...(p.collaborators || []), ...(p.featured_artists || [])];
      if (!pool.includes(f.collaborator)) return false;
    }

    if (q) {
      const hay = [
        p.title,
        p.artist,
        ...(p.featured_artists || []),
        ...(p.collaborators || []),
        p.remixer,
        p.album,
        p.label,
        p.genre,
        p.scale,
        p.camelot,
        p.iteration,
        p.last_change_summary,
        p.bpm ? `${p.bpm}` : "",
      ]
        .filter(Boolean)
        .join(" ")
        .toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  filtered.sort((a, b) => {
    switch (f.sortBy) {
      case "title_asc":
        return String(a.title || "").localeCompare(String(b.title || ""));
      case "title_desc":
        return String(b.title || "").localeCompare(String(a.title || ""));
      case "bpm_asc":
        return (Number(a.bpm) || 999) - (Number(b.bpm) || 999);
      case "bpm_desc":
        return (Number(b.bpm) || 0) - (Number(a.bpm) || 0);
      case "feedback_desc":
        return (Number(b.open_feedback_count) || 0) - (Number(a.open_feedback_count) || 0);
      case "last_change_desc":
        return String(b.last_change_at || b.updated_at || "").localeCompare(String(a.last_change_at || a.updated_at || ""));
      case "updated_desc":
      default:
        return String(b.updated_at || "").localeCompare(String(a.updated_at || ""));
    }
  });

  S.filteredProjects = filtered;
  return filtered;
}

function hasActiveFilter() {
  const f = S.filters;
  return Boolean(f.search || f.status || f.projectType || f.collaborator || f.onlyOpenFeedback);
}

export function resetFilters() {
  S.filters.search = "";
  S.filters.status = "";
  S.filters.projectType = "";
  S.filters.collaborator = "";
  S.filters.onlyOpenFeedback = false;
  S.filters.sortBy = "updated_desc";
  applyFilters();
  Bus.emit("filters:changed");
}

export function focusSearchInput() {
  const input = document.getElementById("filter-search-input");
  if (input) {
    input.focus();
    input.select();
  }
}

export function renderFilterBar() {
  const bar = document.getElementById("filter-bar");
  if (!bar) return;

  if (!mounted || !document.getElementById("filter-search-input")) {
    mounted = true;
    bar.innerHTML = "";

    const searchInput = el("input", {
      id: "filter-search-input",
      type: "search",
      className: "set-input",
      placeholder: "Search title, artist, key, BPM, label... (/)",
      value: S.filters.search,
      onInput: (e) => {
        S.filters.search = e.target.value;
        applyFilters();
        Bus.emit("filters:changed");
      },
    });

    const statusSel = el("select", {
      id: "filter-status-select",
      className: "set-select filter-select",
      "aria-label": "Filter by status",
      onChange: (e) => {
        S.filters.status = e.target.value;
        applyFilters();
        Bus.emit("filters:changed");
      },
    });

    const typeSel = el("select", {
      id: "filter-type-select",
      className: "set-select filter-select",
      "aria-label": "Filter by project type",
      onChange: (e) => {
        S.filters.projectType = e.target.value;
        applyFilters();
        Bus.emit("filters:changed");
      },
    });

    const collabSel = el("select", {
      id: "filter-collab-select",
      className: "set-select filter-select",
      "aria-label": "Filter by collaborator",
      onChange: (e) => {
        S.filters.collaborator = e.target.value;
        applyFilters();
        Bus.emit("filters:changed");
      },
    });

    const fbBtn = el(
      "button",
      {
        id: "filter-open-fb-btn",
        type: "button",
        className: "ghost-btn small-btn",
        onClick: () => {
          S.filters.onlyOpenFeedback = !S.filters.onlyOpenFeedback;
          applyFilters();
          Bus.emit("filters:changed");
        },
      },
      "Has Open Feedback"
    );

    const sortSel = el(
      "select",
      {
        id: "filter-sort-select",
        className: "set-select filter-select",
        "aria-label": "Sort projects",
        onChange: (e) => {
          S.filters.sortBy = e.target.value;
          applyFilters();
          Bus.emit("filters:changed");
        },
      },
      [
        el("option", { value: "updated_desc" }, "Sort: Recently Updated"),
        el("option", { value: "last_change_desc" }, "Sort: Latest Change"),
        el("option", { value: "title_asc" }, "Sort: Title A → Z"),
        el("option", { value: "bpm_asc" }, "Sort: BPM Low → High"),
        el("option", { value: "bpm_desc" }, "Sort: BPM High → Low"),
        el("option", { value: "feedback_desc" }, "Sort: Most Feedback"),
      ]
    );

    const countEl = el("span", { id: "filter-count-label", className: "mono" }, "");
    const resetBtn = el(
      "button",
      {
        id: "filter-reset-btn",
        type: "button",
        className: "ghost-btn small-btn",
        hidden: true,
        onClick: () => resetFilters(),
      },
      "Reset"
    );

    bar.append(
      el("div", { className: "filter-search-wrap" }, searchInput),
      statusSel,
      typeSel,
      collabSel,
      fbBtn,
      sortSel,
      el("div", { className: "filter-meta" }, [countEl, resetBtn])
    );
  }

  const searchEl = document.getElementById("filter-search-input");
  if (searchEl && document.activeElement !== searchEl && searchEl.value !== S.filters.search) {
    searchEl.value = S.filters.search;
  }

  const statusSel = document.getElementById("filter-status-select");
  if (statusSel) {
    const lifecycle = S.staticDefaults?.status_lifecycle || [];
    statusSel.innerHTML = "";
    statusSel.appendChild(el("option", { value: "" }, "All Statuses"));
    for (const st of lifecycle) {
      statusSel.appendChild(
        el("option", { value: st.key, selected: S.filters.status === st.key }, st.label)
      );
    }
  }

  const typeSel = document.getElementById("filter-type-select");
  if (typeSel) {
    const types = S.staticDefaults?.project_types || [];
    typeSel.innerHTML = "";
    typeSel.appendChild(el("option", { value: "" }, "All Types"));
    for (const t of types) {
      typeSel.appendChild(
        el("option", { value: t, selected: S.filters.projectType === t }, t.replace(/_/g, " "))
      );
    }
  }

  const collabSel = document.getElementById("filter-collab-select");
  if (collabSel) {
    const collabs = uniqueCollaborators();
    collabSel.innerHTML = "";
    collabSel.appendChild(el("option", { value: "" }, "All Collaborators"));
    for (const name of collabs) {
      collabSel.appendChild(
        el("option", { value: name, selected: S.filters.collaborator === name }, name)
      );
    }
  }

  const fbBtn = document.getElementById("filter-open-fb-btn");
  if (fbBtn) {
    fbBtn.className = S.filters.onlyOpenFeedback ? "primary-btn small-btn" : "ghost-btn small-btn";
  }

  const sortSel = document.getElementById("filter-sort-select");
  if (sortSel) sortSel.value = S.filters.sortBy;

  const countEl = document.getElementById("filter-count-label");
  if (countEl) {
    countEl.textContent = `${S.filteredProjects.length} / ${S.projects.length}`;
  }

  const resetBtn = document.getElementById("filter-reset-btn");
  if (resetBtn) resetBtn.hidden = !hasActiveFilter();
}

export function initFilters() {
  applyFilters();
  renderFilterBar();
}
