/**
 * Accessible, Split-View-clamped hover/focus/click-to-pin `?` help tooltips.
 */

import { el } from "./api.js";
import { S } from "./state.js";

let activePopover = null;
let activeAnchor = null;
let activePinned = false;
let bound = false;

const onOutsideMouseDown = (ev) => {
  if (!activePopover) return;
  const t = ev.target;
  if (t instanceof Node && (activePopover.contains(t) || activeAnchor?.contains(t))) return;
  closeActiveHelpTip();
};

const onEscapeKey = (ev) => {
  if (activePopover && ev.key === "Escape") {
    ev.preventDefault();
    ev.stopPropagation();
    closeActiveHelpTip();
  }
};

const onViewportResize = () => { if (activePopover) closeActiveHelpTip(); };

function setGlobalListeners(enable) {
  if (typeof document === "undefined" || bound === enable) return;
  bound = enable;
  const fn = enable ? "addEventListener" : "removeEventListener";
  document[fn]("mousedown", onOutsideMouseDown, true);
  document[fn]("keydown", onEscapeKey, true);
  window[fn]("resize", onViewportResize);
}

export function closeActiveHelpTip() {
  if (!activePopover) return false;
  setGlobalListeners(false);
  activeAnchor?.classList?.remove("is-open");
  activeAnchor?.setAttribute?.("aria-expanded", "false");
  activePopover.remove();
  activePopover = null;
  activeAnchor = null;
  activePinned = false;
  return true;
}

function positionPopover(pop, anchor) {
  const pad = 8;
  const rect = anchor.getBoundingClientRect();
  const popRect = pop.getBoundingClientRect();
  const maxLeft = Math.max(pad, window.innerWidth - popRect.width - pad);
  const left = Math.min(Math.max(pad, rect.left + rect.width / 2 - popRect.width / 2), maxLeft);
  const spaceBelow = window.innerHeight - rect.bottom - pad;
  const rawTop = spaceBelow >= popRect.height + 6 || rect.top - pad < popRect.height + 6
    ? rect.bottom + 6
    : rect.top - popRect.height - 6;
  const top = Math.min(Math.max(pad, rawTop), Math.max(pad, window.innerHeight - popRect.height - pad));
  pop.style.left = `${Math.round(left)}px`;
  pop.style.top = `${Math.round(top)}px`;
}

function openHelpTip(anchor, text, pinned) {
  if (!text || typeof document === "undefined") return;
  if (activeAnchor === anchor && activePopover) {
    activePinned = Boolean(pinned);
    activePopover.classList.toggle("is-pinned", activePinned);
    return;
  }
  closeActiveHelpTip();
  const pop = el("div", { className: `help-tip-popover${pinned ? " is-pinned" : ""}`, role: "tooltip" }, text);
  document.body.appendChild(pop);
  positionPopover(pop, anchor);
  pop.addEventListener("mouseleave", (ev) => {
    if (!activePinned && ev.relatedTarget !== anchor) closeActiveHelpTip();
  });
  activePopover = pop;
  activeAnchor = anchor;
  activePinned = Boolean(pinned);
  anchor.classList.add("is-open");
  anchor.setAttribute("aria-expanded", "true");
  setGlobalListeners(true);
}

export function helpTip(key, fallbackText = "") {
  const getText = () => String(S.staticDefaults?.help_tooltips?.[key] || fallbackText || "").trim();
  const btn = el("button", {
    type: "button",
    className: "help-tip-btn mono",
    "aria-label": "Show explanation",
    "aria-expanded": "false",
  }, "?");

  btn.addEventListener("mouseenter", () => { if (activeAnchor !== btn || !activePopover) openHelpTip(btn, getText(), false); });
  btn.addEventListener("focus", () => { if (activeAnchor !== btn || !activePopover) openHelpTip(btn, getText(), false); });
  btn.addEventListener("mouseleave", (ev) => {
    if (activeAnchor === btn && !activePinned && !(ev.relatedTarget instanceof Node && activePopover?.contains(ev.relatedTarget))) {
      closeActiveHelpTip();
    }
  });
  btn.addEventListener("blur", () => { if (activeAnchor === btn && !activePinned) closeActiveHelpTip(); });
  btn.addEventListener("click", (ev) => {
    ev.preventDefault();
    ev.stopPropagation();
    if (activeAnchor === btn && activePopover && activePinned) closeActiveHelpTip();
    else openHelpTip(btn, getText(), true);
  });
  return btn;
}
