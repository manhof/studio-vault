/**
 * Musical Key / Scale editor with 3 input modes:
 * 1) Type any musical scale manually (auto-syncs Camelot)
 * 2) Pick a Camelot key directly (1A-12B, auto-fills canonical scale)
 * 3) Pull key from the active Ableton .als file ("From .als")
 */

import { api, el } from "./api.js";
import { S } from "./state.js";
import { toast } from "./toasts.js";

const CAMELOT_FALLBACK = {
  "ab minor": "1A", "g# minor": "1A", "b major": "1B", "cb major": "1B", "eb minor": "2A", "d# minor": "2A", "f# major": "2B", "gb major": "2B",
  "bb minor": "3A", "a# minor": "3A", "db major": "3B", "c# major": "3B", "f minor": "4A", "ab major": "4B", "g# major": "4B",
  "c minor": "5A", "eb major": "5B", "d# major": "5B", "g minor": "6A", "bb major": "6B", "a# major": "6B",
  "d minor": "7A", "f major": "7B", "a minor": "8A", "c major": "8B", "e minor": "9A", "g major": "9B",
  "b minor": "10A", "d major": "10B", "f# minor": "11A", "gb minor": "11A", "a major": "11B", "db minor": "12A", "c# minor": "12A", "e major": "12B",
};

export const CAMELOT_KEYS = [
  ["1A", "Ab Minor"], ["1B", "B Major"], ["2A", "Eb Minor"], ["2B", "F# Major"],
  ["3A", "Bb Minor"], ["3B", "Db Major"], ["4A", "F Minor"], ["4B", "Ab Major"],
  ["5A", "C Minor"], ["5B", "Eb Major"], ["6A", "G Minor"], ["6B", "Bb Major"],
  ["7A", "D Minor"], ["7B", "F Major"], ["8A", "A Minor"], ["8B", "C Major"],
  ["9A", "E Minor"], ["9B", "G Major"], ["10A", "B Minor"], ["10B", "D Major"],
  ["11A", "F# Minor"], ["11B", "A Major"], ["12A", "Db Minor"], ["12B", "E Major"],
];

const CAMELOT_TO_SCALE = Object.fromEntries(CAMELOT_KEYS);

export function computeCamelot(scaleStr) {
  let norm = String(scaleStr || "").trim().toLowerCase().replace(/\s+/g, " ");
  if (!norm) return "";
  if (norm.endsWith(" min")) norm = `${norm.slice(0, -4)} minor`;
  if (norm.endsWith(" maj")) norm = `${norm.slice(0, -4)} major`;
  const map = S.staticDefaults?.camelot_map || CAMELOT_FALLBACK;
  return map[norm] || CAMELOT_FALLBACK[norm] || "";
}

export function createScaleControl({ projectId, initialScale = "", initialCamelot = "" }) {
  const initCam = String(initialCamelot || computeCamelot(initialScale) || "").trim().toUpperCase();
  const scaleIn = el("input", {
    type: "text", className: "text-input", value: initialScale || "", placeholder: "e.g. A Minor (or pick Camelot)",
  });
  const camelotSel = el("select", {
    className: "select-input mono", style: { maxWidth: "152px" }, "aria-label": "Camelot Key",
  }, [
    el("option", { value: "", selected: !initCam }, "Camelot —"),
    ...CAMELOT_KEYS.map(([code, scale]) =>
      el("option", { value: code, selected: code === initCam }, `${code} · ${scale}`)
    ),
  ]);

  scaleIn.addEventListener("input", () => {
    const matched = computeCamelot(scaleIn.value);
    if (matched) camelotSel.value = matched;
    else if (!scaleIn.value.trim()) camelotSel.value = "";
  });

  camelotSel.addEventListener("change", () => {
    const code = camelotSel.value;
    if (code && CAMELOT_TO_SCALE[code]) {
      scaleIn.value = CAMELOT_TO_SCALE[code];
    } else if (!code && CAMELOT_TO_SCALE[initCam] && scaleIn.value.trim() === CAMELOT_TO_SCALE[initCam]) {
      scaleIn.value = "";
    }
  });

  const pullBtn = el("button", {
    type: "button", className: "ghost-btn small-btn", title: "Read musical scale from active Ableton .als file",
    onClick: async () => {
      pullBtn.disabled = true;
      const prev = pullBtn.textContent;
      pullBtn.textContent = "Reading…";
      try {
        const res = await api("pull_als_scale", { project_id: projectId });
        if (res?.ok && res.scale) {
          scaleIn.value = res.scale;
          camelotSel.value = res.camelot || computeCamelot(res.scale) || "";
          toast(`Pulled ${res.scale}${camelotSel.value ? ` (${camelotSel.value})` : ""} from ${res.als_file || ".als"}`, { kind: "ok" });
        } else {
          toast(res?.message || "No musical scale set inside this Ableton project.", { kind: "info" });
        }
      } catch (err) {
        toast(`Could not read .als scale: ${err.message}`, { kind: "error" });
      } finally {
        pullBtn.disabled = false;
        pullBtn.textContent = prev;
      }
    },
  }, "From .als");

  const node = el("div", { className: "inline-form" }, [scaleIn, camelotSel, pullBtn]);
  return {
    node,
    scaleIn,
    camelotSel,
    pullBtn,
    getValues: () => ({
      scale: scaleIn.value.trim() || null,
      camelot: camelotSel.value || computeCamelot(scaleIn.value) || null,
    }),
  };
}
