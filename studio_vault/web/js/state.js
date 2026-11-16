/**
 * Central application state singleton for Studio Vault.
 */

export const S = {
  version: "0.6.0",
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

export function statusMeta(statusKey) {
  const list = S.staticDefaults?.status_lifecycle || [];
  const found = list.find((item) => item.key === statusKey);
  const base = found || { key: statusKey || "wip", label: statusKey || "WIP", color: "#8A8F98" };
  const custom = S.settings?.status_colors?.[base.key];
  return custom ? { ...base, color: custom } : base;
}
