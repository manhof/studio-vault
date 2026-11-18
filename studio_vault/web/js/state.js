/**
 * Central application state singleton for Studio Vault.
 */

export const S = {
  version: "1.1.1",
  appName: "Studio Vault",
  screen: "hub", // "hub" | "workspace"
  viewMode: "board", // "board" | "table" | "feedback"
  focusMode: false,
  scanning: false,
  duplicateGroupsCount: 0,

  settings: {},
  staticDefaults: {
    status_lifecycle: [],
    signed_statuses: ["signed/unreleased", "signed/released"],
    no_catalog_date_types: ["bootleg", "edit"],
    mix_cut_options: [],
    project_types: [],
    master_types: [],
    note_categories: [],
    marker_categories: [],
    supported_links: [],
    link_labels: {},
    store_search_templates: {},
    help_tooltips: {},
    theme_presets: {},
  },

  projects: [],
  filteredProjects: [],

  filters: {
    search: "",
    statuses: [],
    projectTypes: [],
    collaborators: [],
    collabMode: "any", // "any" | "all"
    onlyOpenFeedback: false,
    sortBy: "updated_desc", // "updated_desc" | "last_change_desc" | "title_asc" | "bpm_asc" | "feedback_desc"
  },

  // Active Track Workspace Drawer
  activeProjectId: null,
  activeDetail: null, // { project, card, versions, bounces, notes, markers, commits, health }
  activeDrawer: null, // null | "project" | "watcher" | "demos" | "settings" | "appearance" | "shortcuts"
  activeProjectTab: "feedback", // "feedback" | "metadata" | "git" | "mixes"

  // Audio Player & Waveform State
  player: {
    projectId: null,
    projectTitle: "",
    projectArtist: "",
    bounceId: null,
    bounceFileKey: "",
    mixVersion: "Original Mix",
    bounces: [],
    playing: false,
    currentTime: 0,
    duration: 0,
    volume: 1.0,
    muted: false,
    peaks: null, // Uint8Array(800)
    markers: [],
    showAllBounceMarkers: false,
  },

  watcher: {
    running: false,
    watched_roots: [],
    watched_fd_count: 0,
    launchd: {},
  },
  discoveryItems: [],
  lastStatusUndo: null, // { projectId, prevStatus, newStatus }
};

export function effectiveStatuses() {
  const custom = S.settings?.status_lifecycle;
  const base = Array.isArray(custom) && custom.length
    ? custom
    : (S.staticDefaults?.status_lifecycle || []);
  const colors = S.settings?.status_colors || {};
  return base
    .filter((item) => item && item.key)
    .map((item) => {
      const ov = colors[item.key] || colors[String(item.key).toLowerCase()];
      return ov ? { ...item, color: ov } : item;
    });
}

export function statusMeta(statusKey) {
  const list = effectiveStatuses();
  const target = String(statusKey || "").trim().toLowerCase();
  const found = list.find((item) => String(item.key || "").toLowerCase() === target);
  if (found) return found;
  return { key: statusKey || "wip", label: statusKey || "WIP", color: "#8A8F98", role: "unsigned" };
}

export function isSignedStatus(statusKey) {
  const target = String(statusKey || "").trim().toLowerCase();
  if (!target) return false;
  const custom = S.settings?.status_lifecycle;
  if (Array.isArray(custom) && custom.length) {
    return custom.some((st) => String(st.key || "").trim().toLowerCase() === target && (st.role === "signed" || st.role === "signed_unreleased"));
  }
  const signedList = S.staticDefaults?.signed_statuses?.length
    ? S.staticDefaults.signed_statuses
    : ["signed/unreleased", "signed/released"];
  return signedList.some((s) => String(s || "").trim().toLowerCase() === target);
}
