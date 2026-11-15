/**
 * Floating toast notification stack and Promise-queued modal dialogs.
 */

import { el } from "./api.js";

let modalChain = Promise.resolve();
let activeModalResolve = null;

export function isModalOpen() {
  return Boolean(activeModalResolve);
}

export function closeActiveModal(value = null) {
  const overlay = document.getElementById("modal-overlay");
  if (overlay) {
    overlay.hidden = true;
    overlay.innerHTML = "";
  }
  if (activeModalResolve) {
    const resolve = activeModalResolve;
    activeModalResolve = null;
    resolve(value);
  }
}

export function modal({ title, body, buttons = [{ label: "OK", value: true, primary: true }] }) {
  const run = () =>
    new Promise((resolve) => {
      const overlay = document.getElementById("modal-overlay");
      if (!overlay) {
        resolve(null);
        return;
      }
      activeModalResolve = resolve;
      overlay.innerHTML = "";

      const bodyNode =
        typeof body === "string" ? el("p", { className: "modal-copy" }, body) : body;

      const btnRow = el(
        "div",
        { className: "modal-actions" },
        buttons.map((b) =>
          el(
            "button",
            {
              type: "button",
              className: b.danger
                ? "danger-btn small-btn"
                : b.primary
                  ? "primary-btn small-btn"
                  : "ghost-btn small-btn",
              onClick: () => closeActiveModal(b.value),
            },
            b.label
          )
        )
      );

      const dialog = el("div", { className: "modal-card", role: "dialog", "aria-modal": "true" }, [
        el("h2", { className: "modal-title" }, title || "Studio Vault"),
        bodyNode,
        btnRow,
      ]);
      overlay.appendChild(dialog);
      overlay.hidden = false;

      const focusTarget =
        dialog.querySelector("input, textarea, select") ||
        dialog.querySelector(".primary-btn, .danger-btn, button");
      if (focusTarget) {
        requestAnimationFrame(() => focusTarget.focus());
      }
    });

  modalChain = modalChain.then(run, run);
  return modalChain;
}

export function toast(message, { kind = "info", actionLabel = "", onAction = null, ttl = 3400 } = {}) {
  const host = document.getElementById("toast-stack");
  if (!host) return;
  while (host.children.length >= 3) {
    host.firstElementChild.remove();
  }
  const duration = kind === "error" ? Math.max(ttl, 6000) : ttl;
  const item = el("div", { className: `toast toast-${kind}` }, [
    el("span", { className: "toast-msg" }, message),
  ]);
  if (actionLabel && typeof onAction === "function") {
    item.appendChild(
      el(
        "button",
        {
          type: "button",
          className: "ghost-btn small-btn toast-action",
          onClick: () => {
            item.remove();
            onAction();
          },
        },
        actionLabel
      )
    );
  }
  host.appendChild(item);
  window.setTimeout(() => {
    if (item.isConnected) item.remove();
  }, duration);
}
