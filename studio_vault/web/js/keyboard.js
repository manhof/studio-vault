/**
 * Layered Studio Vault keyboard shortcut router with modal, drawer, and input guards.
 */

import { api } from "./api.js";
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
import { closeActiveModal, isModalOpen } from "./toasts.js";

let bound = false;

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
  Bus.emit("drawer:open", { drawer: "help" });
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
