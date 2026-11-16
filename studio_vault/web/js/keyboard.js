/**
 * Layered Studio Vault keyboard shortcut router with modal, drawer, and input guards.
 */

import { api, el } from "./api.js";
import { undoLastStatusMove } from "./board.js";
import { Bus } from "./bus.js";
import { openQuickMarkerPopover } from "./feedback_panel.js";
import { focusSearchInput } from "./filters.js";
import { closeActiveHelpTip } from "./help_tips.js";
import { closeMixLauncherPopover } from "./mix_launcher.js";
import { closeOpenMultiSelect, isMultiSelectOpen } from "./multiselect.js";
import { seekRelative, togglePlayPause } from "./player.js";
import { S } from "./state.js";
import { adjustFontScale, resetFontScale } from "./theme.js";
import { closeActiveModal, isModalOpen, modal } from "./toasts.js";

let bound = false;

const SHORTCUT_ROWS = [
  ["Space", "Play / pause active studio bounce"],
  ["M", "Drop timestamped @ MM:SS feedback marker"],
  ["← / →", "Seek ±5s (hold Shift for ±15s)"],
  ["Z", "Undo last project status change"],
  ["1 / 2 / 3", "Switch Board / Table / Open Feedback view"],
  ["/", "Jump to Workspace search bar"],
  ["⌘+ / ⌘- / ⌘0", "Increase, decrease, or reset UI font scale (12px–22px)"],
  ["Esc", "Close active modal, popover, or workspace drawer"],
  ["H or ?", "Open keyboard shortcuts reference"],
  ["⌘F", "Toggle native macOS fullscreen window"],
];

function isTextEditableTarget(target) {
  if (!target || !(target instanceof HTMLElement)) return false;
  if (target.isContentEditable) return true;
  const tag = target.tagName;
  if (tag === "TEXTAREA" || tag === "SELECT") return true;
  if (tag === "INPUT") {
    const t = (target.getAttribute("type") || "text").toLowerCase();
    return !["range", "checkbox", "radio", "button", "submit", "color"].includes(t);
  }
  return false;
}

export function openShortcutsModal() {
  const rows = SHORTCUT_ROWS.map(([keys, desc]) =>
    el("div", { className: "als-row" }, [
      el("kbd", {}, keys),
      el("span", { style: { color: "var(--soft)", fontSize: "var(--fs-s)" } }, desc),
    ])
  );
  const body = el("div", { className: "root-list" }, rows);
  return modal({
    title: "Keyboard Shortcuts",
    body,
    buttons: [{ label: "Done", value: true, primary: true }],
  });
}

function handleKeydown(ev) {
  if (ev.isComposing) return;

  if (ev.metaKey && !ev.ctrlKey && !ev.altKey) {
    if (!ev.shiftKey && ev.key.toLowerCase() === "f") {
      ev.preventDefault();
      api("toggle_fullscreen").catch(() => {});
      return;
    }
    if (ev.key === "=" || ev.key === "+") {
      ev.preventDefault();
      adjustFontScale(1);
      return;
    }
    if (ev.key === "-" || ev.key === "_") {
      ev.preventDefault();
      adjustFontScale(-1);
      return;
    }
    if (!ev.shiftKey && ev.key === "0") {
      ev.preventDefault();
      resetFontScale();
      return;
    }
  }

  if (isModalOpen()) {
    if (ev.key === "Escape") {
      ev.preventDefault();
      closeActiveModal(null);
    }
    return;
  }

  const popover = document.getElementById("marker-popover");
  if (popover && !popover.hidden && ev.key === "Escape") {
    ev.preventDefault();
    popover.hidden = true;
    return;
  }

  if (ev.key === "Escape" && closeActiveHelpTip()) {
    ev.preventDefault();
    return;
  }

  if (ev.key === "Escape" && closeMixLauncherPopover()) {
    ev.preventDefault();
    return;
  }

  if (ev.key === "Escape" && isMultiSelectOpen()) {
    ev.preventDefault();
    closeOpenMultiSelect();
    return;
  }

  const editable = isTextEditableTarget(ev.target);
  if (editable) {
    if (ev.key === "Escape") {
      ev.preventDefault();
      ev.target.blur();
    }
    return;
  }

  if (ev.key === "Escape" && S.activeDrawer) {
    ev.preventDefault();
    Bus.emit("drawer:close");
    return;
  }

  if (ev.metaKey || ev.ctrlKey || ev.altKey) return;

  if (ev.code === "Space") {
    if (ev.target?.tagName === "BUTTON") return;
    ev.preventDefault();
    togglePlayPause();
    return;
  }

  const key = ev.key;
  if (key === "m" || key === "M") {
    if (S.player.projectId || S.activeProjectId) {
      ev.preventDefault();
      openQuickMarkerPopover();
    }
    return;
  }

  if (key === "ArrowLeft") {
    ev.preventDefault();
    seekRelative(ev.shiftKey ? -15 : -5);
    return;
  }

  if (key === "ArrowRight") {
    ev.preventDefault();
    seekRelative(ev.shiftKey ? 15 : 5);
    return;
  }

  if (key === "z" || key === "Z") {
    ev.preventDefault();
    undoLastStatusMove();
    return;
  }

  if (key === "1") {
    ev.preventDefault();
    Bus.emit("view:switch", { view: "board" });
    return;
  }
  if (key === "2") {
    ev.preventDefault();
    Bus.emit("view:switch", { view: "table" });
    return;
  }
  if (key === "3") {
    ev.preventDefault();
    Bus.emit("view:switch", { view: "feedback" });
    return;
  }

  if (key === "/") {
    ev.preventDefault();
    Bus.emit("screen:workspace");
    requestAnimationFrame(() => focusSearchInput());
    return;
  }

  if (key === "h" || key === "H" || key === "?") {
    ev.preventDefault();
    openShortcutsModal();
  }
}

export function initKeyboard() {
  if (bound) return;
  bound = true;
  window.addEventListener("keydown", handleKeydown);
}
