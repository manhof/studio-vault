/**
 * Multi-select lifecycle status, project type, collaborator & open-feedback filters + active chips.
 */

import { el } from "./api.js";
import { isSelectMode, toggleSelectMode } from "./bulk_select_ui.js";
import { Bus } from "./bus.js";
import { closeMixLauncherPopover } from "./mix_launcher.js";
import { closeOpenMultiSelect, createMultiSelectDropdown } from "./multiselect.js";
import { S, effectiveStatuses, statusMeta } from "./state.js";

const TYPE_LABELS = {
  original: "Original", remix: "Remix", bootleg: "Bootleg",
  edit: "Edit", radio_show: "Radio Show", dj_mix: "DJ Mix",
};

let mounted = false, themeBound = false;
let statusDropdown = null, typeDropdown = null, collabDropdown = null;

export function projectCollabPool(p) {
  if (!p) return [];
  const raw = Array.isArray(p.collaborator_pool)
    ? p.collaborator_pool
    : [...(p.collaborators || []), ...(p.featured_artists || [])];
  return raw.map((c) => String(c || "").trim()).filter(Boolean);
}

export function formatTypeLabel(t) {
  const key = String(t || "").trim();
  if (!key) return "Unknown";
  return TYPE_LABELS[key] || key.replace(/[_-]+/g, " ").replace(/\b\w/g, (ch) => ch.toUpperCase());
}

function normalizeFilterState() {
  const f = S.filters;
  f.statuses = Array.isArray(f.statuses) ? f.statuses : [];
  f.projectTypes = Array.isArray(f.projectTypes) ? f.projectTypes : [];
  f.collaborators = Array.isArray(f.collaborators) ? f.collaborators : [];
  f.collabMode = f.collabMode === "all" ? "all" : "any";
  f.onlyOpenFeedback = Boolean(f.onlyOpenFeedback);
  f.search = typeof f.search === "string" ? f.search : "";
  f.sortBy = f.sortBy || "updated_desc";
  return f;
}

function matchesSearchAndFeedback(p, q, onlyOpenFeedback) {
  if (onlyOpenFeedback && !(Number(p.open_feedback_count || 0) > 0)) return false;
  if (!q) return true;
  const hay = [
    p.title, p.artist, ...(p.featured_artists || []), ...(p.collaborators || []),
    ...projectCollabPool(p), p.remixer, p.project_type, p.album, p.label,
    p.genre, p.scale, p.camelot, p.release_date, p.last_change_summary, p.bpm ? String(p.bpm) : "",
  ].filter(Boolean).join(" ").toLowerCase();
  return hay.includes(q);
}

const matchesStatus = (p, statuses) => !statuses.length || statuses.includes(p.status);
const matchesType = (p, projectTypes) => !projectTypes.length || projectTypes.includes(p.project_type);

function matchesCollaborators(p, collaborators, collabMode) {
  if (!collaborators.length) return true;
  const poolLow = projectCollabPool(p).map((c) => c.toLowerCase());
  const matchesToken = (tok) => (tok === "__solo__" ? poolLow.length === 0 : poolLow.includes(String(tok).toLowerCase()));
  return collabMode === "all" ? collaborators.every(matchesToken) : collaborators.some(matchesToken);
}

export function applyFilters() {
  const f = normalizeFilterState();
  const q = f.search.trim().toLowerCase();
  const filtered = (S.projects || []).filter(
    (p) => matchesSearchAndFeedback(p, q, f.onlyOpenFeedback)
      && matchesStatus(p, f.statuses)
      && matchesType(p, f.projectTypes)
      && matchesCollaborators(p, f.collaborators, f.collabMode)
  );

  filtered.sort((a, b) => {
    switch (f.sortBy) {
      case "title_asc": return String(a.title || "").localeCompare(String(b.title || ""));
      case "title_desc": return String(b.title || "").localeCompare(String(a.title || ""));
      case "bpm_asc": return (Number(a.bpm) || 999) - (Number(b.bpm) || 999);
      case "bpm_desc": return (Number(b.bpm) || 0) - (Number(a.bpm) || 0);
      case "feedback_desc": return (Number(b.open_feedback_count) || 0) - (Number(a.open_feedback_count) || 0);
      case "release_date_desc":
      case "release_date_asc": {
        const da = String(a.release_date || "").trim(), db = String(b.release_date || "").trim();
        if (!da && !db) return String(b.updated_at || "").localeCompare(String(a.updated_at || ""));
        if (!da) return 1;
        if (!db) return -1;
        return f.sortBy === "release_date_asc" ? da.localeCompare(db) : db.localeCompare(da);
      }
      case "last_change_desc": return String(b.last_change_at || b.updated_at || "").localeCompare(String(a.last_change_at || a.updated_at || ""));
      case "updated_desc":
      default: return String(b.updated_at || "").localeCompare(String(a.updated_at || ""));
    }
  });

  S.filteredProjects = filtered;
  return filtered;
}

function hasActiveFilter() {
  const f = normalizeFilterState();
  return Boolean(f.search.trim() || f.statuses.length || f.projectTypes.length || f.collaborators.length || f.onlyOpenFeedback);
}

function emitChange() {
  applyFilters();
  renderFilterBar();
  Bus.emit("filters:changed");
}

export function resetFilters() {
  closeOpenMultiSelect();
  closeMixLauncherPopover();
  Object.assign(S.filters, {
    search: "", statuses: [], projectTypes: [], collaborators: [],
    collabMode: "any", onlyOpenFeedback: false, sortBy: "updated_desc",
  });
  const searchEl = document.getElementById("filter-search-input");
  if (searchEl) searchEl.value = "";
  emitChange();
}

export function focusSearchInput() {
  const input = document.getElementById("filter-search-input");
  if (input) { input.focus(); input.select(); }
}

function buildContextualFacetOptions() {
  const f = normalizeFilterState();
  const projects = S.projects || [];
  const q = f.search.trim().toLowerCase();
  const basePool = projects.filter((p) => matchesSearchAndFeedback(p, q, f.onlyOpenFeedback));

  const statusPool = basePool.filter((p) => matchesType(p, f.projectTypes) && matchesCollaborators(p, f.collaborators, f.collabMode));
  const typePool = basePool.filter((p) => matchesStatus(p, f.statuses) && matchesCollaborators(p, f.collaborators, f.collabMode));
  const collabPool = basePool.filter((p) => matchesStatus(p, f.statuses) && matchesType(p, f.projectTypes));

  const statusCounts = new Map();
  for (const p of statusPool) statusCounts.set(p.status, (statusCounts.get(p.status) || 0) + 1);
  const statusOptions = effectiveStatuses().map((st) => {
    const meta = statusMeta(st.key);
    return { value: st.key, label: meta.label || st.label, count: statusCounts.get(st.key) || 0, color: meta.color };
  });

  const typeCounts = new Map();
  for (const p of typePool) typeCounts.set(p.project_type, (typeCounts.get(p.project_type) || 0) + 1);
  const typeKeys = new Set(S.staticDefaults?.project_types || []);
  for (const p of projects) if (p.project_type) typeKeys.add(p.project_type);
  const typeOptions = Array.from(typeKeys).map((t) => ({
    value: t, label: formatTypeLabel(t), count: typeCounts.get(t) || 0,
  }));

  const canonicalNames = new Map();
  for (const p of projects) {
    for (const name of projectCollabPool(p)) {
      const low = name.toLowerCase();
      if (!canonicalNames.has(low)) canonicalNames.set(low, name);
    }
  }
  for (const sel of f.collaborators) {
    if (sel && sel !== "__solo__" && !canonicalNames.has(sel.toLowerCase())) canonicalNames.set(sel.toLowerCase(), sel);
  }

  let soloCount = 0;
  const collabCounts = new Map();
  for (const p of collabPool) {
    const pool = projectCollabPool(p);
    if (!pool.length) { soloCount += 1; continue; }
    for (const low of new Set(pool.map((n) => n.toLowerCase()))) {
      collabCounts.set(low, (collabCounts.get(low) || 0) + 1);
    }
  }

  const sortedCollabs = Array.from(canonicalNames.entries()).sort((a, b) => a[1].localeCompare(b[1]));
  const collabOptions = [
    { value: "__solo__", label: "Solo (No Collaborators)", count: soloCount, dividerAfter: true },
    ...sortedCollabs.map(([low, display]) => ({ value: display, label: display, count: collabCounts.get(low) || 0 })),
  ];
  return { statusOptions, typeOptions, collabOptions };
}

function renderActiveFilterChips(host) {
  if (!host) return;
  const f = normalizeFilterState();
  host.innerHTML = "";
  if (!hasActiveFilter()) { host.hidden = true; return; }
  host.hidden = false;

  const rmBtn = (label, onRemove) => el("button", { type: "button", className: "filter-chip-remove", "aria-label": label, onClick: onRemove }, "×");

  for (const stKey of f.statuses) {
    const meta = statusMeta(stKey);
    host.appendChild(el("span", { className: "filter-chip" }, [
      el("span", { className: "ms-dot", style: { background: meta.color } }),
      el("span", { className: "filter-chip-text" }, meta.label),
      rmBtn(`Remove status ${meta.label}`, () => { S.filters.statuses = S.filters.statuses.filter((k) => k !== stKey); emitChange(); }),
    ]));
  }
  for (const tKey of f.projectTypes) {
    const lbl = formatTypeLabel(tKey);
    host.appendChild(el("span", { className: "filter-chip" }, [
      el("span", { className: "filter-chip-prefix" }, "Type:"),
      el("span", { className: "filter-chip-text" }, lbl),
      rmBtn(`Remove type ${lbl}`, () => { S.filters.projectTypes = S.filters.projectTypes.filter((k) => k !== tKey); emitChange(); }),
    ]));
  }
  const showAllBadge = f.collabMode === "all" && f.collaborators.length > 1;
  for (const cVal of f.collaborators) {
    const isSolo = cVal === "__solo__";
    host.appendChild(el("span", { className: "filter-chip" }, [
      showAllBadge ? el("span", { className: "filter-chip-mode mono" }, "ALL:") : null,
      isSolo ? null : el("span", { className: "filter-chip-prefix" }, "Collab:"),
      el("span", { className: "filter-chip-text" }, isSolo ? "Solo Tracks" : cVal),
      rmBtn(`Remove collaborator ${isSolo ? "Solo Tracks" : cVal}`, () => { S.filters.collaborators = S.filters.collaborators.filter((k) => k !== cVal); emitChange(); }),
    ]));
  }
  if (f.onlyOpenFeedback) {
    host.appendChild(el("span", { className: "filter-chip is-warn" }, [
      el("span", { className: "filter-chip-text" }, "Open Feedback"),
      rmBtn("Remove Open Feedback filter", () => { S.filters.onlyOpenFeedback = false; emitChange(); }),
    ]));
  }
  if (f.search.trim()) {
    host.appendChild(el("span", { className: "filter-chip" }, [
      el("span", { className: "filter-chip-prefix" }, "Search:"),
      el("span", { className: "filter-chip-text" }, `"${f.search.trim()}"`),
      rmBtn("Clear search text", () => {
        S.filters.search = "";
        const inp = document.getElementById("filter-search-input");
        if (inp) inp.value = "";
        emitChange();
      }),
    ]));
  }
  host.appendChild(el("button", {
    id: "filter-chips-clear-all", type: "button", className: "filter-clear-all-btn", onClick: () => resetFilters(),
  }, "Clear All"));
}

export function renderFilterBar() {
  const bar = document.getElementById("filter-bar");
  if (!bar) return;
  const f = normalizeFilterState();

  if (!mounted || !document.getElementById("filter-search-input")) {
    mounted = true;
    bar.innerHTML = "";
    const searchInput = el("input", {
      id: "filter-search-input", type: "search", className: "set-input",
      placeholder: "Search title, artist, key, BPM, label... (/)", value: f.search,
      onInput: (e) => { S.filters.search = e.target.value; emitChange(); },
    });
    statusDropdown = createMultiSelectDropdown({
      id: "filter-status-dropdown", allLabel: "All Statuses", shortLabel: "Statuses", emptyMessage: "No matching statuses",
      onChange: (next) => { S.filters.statuses = next; emitChange(); },
    });
    typeDropdown = createMultiSelectDropdown({
      id: "filter-type-dropdown", allLabel: "All Types", shortLabel: "Types", emptyMessage: "No matching types",
      onChange: (next) => { S.filters.projectTypes = next; emitChange(); },
    });
    collabDropdown = createMultiSelectDropdown({
      id: "filter-collab-dropdown", allLabel: "All Collaborators", shortLabel: "Collaborators",
      searchable: true, searchPlaceholder: "Search collaborators...", emptyMessage: "No matching collaborators", modeToggle: true,
      onChange: (next) => { S.filters.collaborators = next; emitChange(); },
      onModeChange: (mode) => { S.filters.collabMode = mode; emitChange(); },
    });
    const fbBtn = el("button", {
      id: "filter-open-fb-btn", type: "button", className: "ghost-btn small-btn",
      onClick: () => { S.filters.onlyOpenFeedback = !S.filters.onlyOpenFeedback; emitChange(); },
    }, "Has Open Feedback");
    const selectBtn = el("button", {
      id: "filter-select-tracks-btn", type: "button", className: "ghost-btn small-btn",
      onClick: () => toggleSelectMode(),
    }, "Select Tracks");
    const sortSel = el("select", {
      id: "filter-sort-select", className: "set-select filter-select", "aria-label": "Sort projects",
      onChange: (e) => { S.filters.sortBy = e.target.value; emitChange(); },
    }, [
      el("option", { value: "updated_desc" }, "Sort: Recently Updated"),
      el("option", { value: "last_change_desc" }, "Sort: Latest Change"),
      el("option", { value: "release_date_desc" }, "Sort: Release Date"),
      el("option", { value: "title_asc" }, "Sort: Title A → Z"),
      el("option", { value: "bpm_asc" }, "Sort: BPM Low → High"),
      el("option", { value: "bpm_desc" }, "Sort: BPM High → Low"),
      el("option", { value: "feedback_desc" }, "Sort: Most Feedback"),
    ]);

    bar.append(
      el("div", { className: "filter-search-wrap" }, searchInput),
      statusDropdown.root, typeDropdown.root, collabDropdown.root, fbBtn, selectBtn, sortSel,
      el("div", { className: "filter-meta" }, [
        el("span", { id: "filter-count-label", className: "mono" }, ""),
        el("button", { id: "filter-reset-btn", type: "button", className: "ghost-btn small-btn", hidden: true, onClick: () => resetFilters() }, "Reset"),
      ]),
      el("div", { id: "active-filter-chips", className: "active-filter-chips", hidden: true })
    );
  }

  const searchEl = document.getElementById("filter-search-input");
  if (searchEl && document.activeElement !== searchEl && searchEl.value !== f.search) searchEl.value = f.search;

  const { statusOptions, typeOptions, collabOptions } = buildContextualFacetOptions();
  statusDropdown?.update({ options: statusOptions, selected: f.statuses });
  typeDropdown?.update({ options: typeOptions, selected: f.projectTypes });
  collabDropdown?.update({ options: collabOptions, selected: f.collaborators, mode: f.collabMode });

  const fbBtn = document.getElementById("filter-open-fb-btn");
  if (fbBtn) fbBtn.className = f.onlyOpenFeedback ? "primary-btn small-btn" : "ghost-btn small-btn";
  const selBtn = document.getElementById("filter-select-tracks-btn");
  if (selBtn) selBtn.className = isSelectMode() ? "primary-btn small-btn" : "ghost-btn small-btn";
  const sortSel = document.getElementById("filter-sort-select");
  if (sortSel) sortSel.value = f.sortBy;
  const countEl = document.getElementById("filter-count-label");
  if (countEl) countEl.textContent = `${S.filteredProjects.length} / ${S.projects.length}`;
  const resetBtn = document.getElementById("filter-reset-btn");
  if (resetBtn) resetBtn.hidden = !hasActiveFilter();
  renderActiveFilterChips(document.getElementById("active-filter-chips"));
}

export function initFilters() {
  if (!themeBound) {
    themeBound = true;
    Bus.on("theme:changed", () => { if (S.screen === "workspace") renderFilterBar(); });
    Bus.on("bulk:changed", () => {
      const selBtn = document.getElementById("filter-select-tracks-btn");
      if (selBtn) selBtn.className = isSelectMode() ? "primary-btn small-btn" : "ghost-btn small-btn";
    });
  }
  applyFilters();
  renderFilterBar();
}
