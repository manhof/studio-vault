/**
 * Central application state singleton for Studio Vault.
 */

export const S = {
  version: "1.1.3",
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

export const FINDER_TAG_PALETTE = [
  { tag: "Blue", color: "#38bdf8", rgb: [45, 136, 255] },
  { tag: "Yellow", color: "#facc15", rgb: [255, 204, 0] },
  { tag: "Orange", color: "#fb923c", rgb: [255, 149, 0] },
  { tag: "Green", color: "#34d399", rgb: [40, 205, 65] },
  { tag: "Purple", color: "#a78bfa", rgb: [175, 82, 222] },
  { tag: "Gray", color: "#94a3b8", rgb: [142, 142, 147] },
  { tag: "Red", color: "#f87171", rgb: [255, 59, 48] },
];

export function activeFinderTagPalette() {
  const cfgMap = S.staticDefaults?.finder_tag_colors || {};
  return FINDER_TAG_PALETTE.map((item) => ({
    ...item,
    color: String(cfgMap[item.tag] || item.color).toLowerCase(),
  }));
}

export function snapToFinderTag(rawColor, rawTag = "") {
  const palette = activeFinderTagPalette();
  const byTag = Object.fromEntries(palette.map((p) => [p.tag.toLowerCase(), p]));
  const hex = String(rawColor || "").trim().toLowerCase();
  const validHex = /^#[0-9a-f]{6}$/.test(hex) && hex !== "#000000" ? hex : "";
  const cleanTag = byTag[String(rawTag || "").trim().toLowerCase()];
  if (cleanTag && (!validHex || validHex === cleanTag.color)) {
    return { finder_tag: cleanTag.tag, color: cleanTag.color };
  }
  if (validHex) {
    const exact = palette.find((p) => p.color === validHex);
    if (exact) return { finder_tag: exact.tag, color: exact.color };
    const [r, g, b] = [1, 3, 5].map((i) => parseInt(validHex.slice(i, i + 2), 16));
    let best = palette[5];
    let bestDist = Infinity;
    for (const p of palette) {
      const dist = (r - p.rgb[0]) ** 2 + (g - p.rgb[1]) ** 2 + (b - p.rgb[2]) ** 2;
      if (dist < bestDist) { bestDist = dist; best = p; }
    }
    return { finder_tag: best.tag, color: best.color };
  }
  return cleanTag ? { finder_tag: cleanTag.tag, color: cleanTag.color } : { finder_tag: "Gray", color: byTag.gray.color };
}

export function effectiveStatuses() {
  const custom = S.settings?.status_lifecycle;
  const base = Array.isArray(custom) && custom.length
    ? custom
    : (S.staticDefaults?.status_lifecycle || []);
  const colors = S.settings?.status_colors || {};
  return base
    .filter((item) => item && item.key)
    .map((item) => {
      const ov = String(colors[item.key] || colors[String(item.key).toLowerCase()] || "").trim().toLowerCase();
      const snapped = ov && ov !== "#000000"
        ? snapToFinderTag(ov, "")
        : snapToFinderTag(item.color, item.finder_tag);
      return { ...item, color: snapped.color, finder_tag: snapped.finder_tag };
    });
}

export function statusMeta(statusKey) {
  const list = effectiveStatuses();
  const target = String(statusKey || "").trim().toLowerCase();
  const found = list.find((item) => String(item.key || "").toLowerCase() === target);
  if (found) return found;
  const gray = snapToFinderTag("", "Gray");
  return { key: statusKey || "wip", label: statusKey || "WIP", color: gray.color, finder_tag: gray.finder_tag, role: "unsigned" };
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
