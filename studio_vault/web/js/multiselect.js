/**
 * Accessible, Split-View-clamped multi-select checkbox popover component.
 */

import { el } from "./api.js";

let openInstance = null;
let docBound = false;

function ensureGlobalCloseListener() {
  if (docBound || typeof document === "undefined") return;
  docBound = true;
  document.addEventListener("mousedown", (ev) => {
    if (!openInstance) return;
    if (ev.target instanceof Node && openInstance.root.contains(ev.target)) return;
    closeOpenMultiSelect();
  });
}

export function isMultiSelectOpen() {
  return Boolean(openInstance);
}

export function closeOpenMultiSelect() {
  return openInstance ? openInstance.close() : false;
}

export function createMultiSelectDropdown(config) {
  ensureGlobalCloseListener();
  const {
    id, allLabel = "All", shortLabel = "Selected", searchable = false,
    searchPlaceholder = "Filter options...", emptyMessage = "No matching collaborators",
    modeToggle = false, onChange, onModeChange = null,
  } = config;

  let currentOptions = [];
  let currentSelected = [];
  let currentMode = "any";
  let searchQuery = "";
  let isOpen = false;

  const root = el("div", { id, className: "ms-dropdown" });
  const trigger = el("button", {
    id: `${id}-trigger`, type: "button", className: "ms-trigger",
    "aria-haspopup": "listbox", "aria-expanded": "false", "aria-label": allLabel,
  });
  const popover = el("div", { id: `${id}-popover`, className: "ms-popover", hidden: true });
  const listEl = el("div", {
    className: "ms-list", role: "listbox", "aria-multiselectable": "true", "aria-label": shortLabel,
  });

  function getVisibleOptions() {
    const q = searchQuery.trim().toLowerCase();
    if (!q) return currentOptions;
    return currentOptions.filter(
      (o) => String(o.label || "").toLowerCase().includes(q) || String(o.value || "").toLowerCase().includes(q)
    );
  }

  const selectAllBtn = el("button", {
    type: "button", className: "ms-link-btn",
    onClick: () => {
      const next = new Set(currentSelected);
      next.delete("__solo__");
      for (const opt of getVisibleOptions()) if (opt.value !== "__solo__") next.add(opt.value);
      onChange?.(Array.from(next));
    },
  }, "Select All");
  const clearBtn = el("button", { type: "button", className: "ms-link-btn", onClick: () => onChange?.([]) }, "Clear");

  let anyBtn = null, allBtn = null, modeGroup = null;
  if (modeToggle) {
    anyBtn = el("button", { type: "button", className: "ms-mode-btn active", dataset: { mode: "any" }, onClick: () => onModeChange?.("any") }, "Any");
    allBtn = el("button", { type: "button", className: "ms-mode-btn", dataset: { mode: "all" }, onClick: () => onModeChange?.("all") }, "All");
    modeGroup = el("div", {
      className: "ms-mode-toggle",
      title: "Match tracks with ANY selected collaborator vs ALL selected collaborators together",
    }, [el("span", { className: "ms-mode-label" }, "Match:"), anyBtn, allBtn]);
  }

  popover.appendChild(el("div", { className: "ms-head" }, [
    el("div", { className: "ms-actions" }, [selectAllBtn, clearBtn]),
    modeGroup,
  ]));

  let searchInput = null;
  if (searchable) {
    searchInput = el("input", {
      type: "search", className: "set-input ms-search", placeholder: searchPlaceholder, "aria-label": searchPlaceholder,
      onInput: (ev) => { searchQuery = ev.target.value; renderList(); },
    });
    popover.appendChild(el("div", { className: "ms-search-wrap" }, searchInput));
  }
  popover.appendChild(listEl);
  root.append(trigger, popover);

  function renderTrigger() {
    trigger.innerHTML = "";
    const count = currentSelected.length;
    trigger.classList.toggle("is-active", count > 0);
    const content = el("span", { className: "ms-trigger-content" });
    if (count === 0) {
      content.appendChild(el("span", { className: "ms-trigger-label" }, allLabel));
    } else if (count === 1) {
      const opt = currentOptions.find((item) => item.value === currentSelected[0]);
      if (opt?.color) content.appendChild(el("span", { className: "ms-dot", style: { background: opt.color } }));
      content.appendChild(el("span", { className: "ms-trigger-label" }, opt ? opt.label : currentSelected[0]));
    } else {
      content.append(
        el("span", { className: "ms-trigger-label" }, shortLabel),
        el("span", { className: "ms-badge mono" }, `(${count})`)
      );
    }
    trigger.append(content, el("span", { className: "ms-chevron", "aria-hidden": "true" }, "▾"));
  }

  function renderList() {
    const focusedVal = listEl.contains(document.activeElement) && document.activeElement?.tagName === "INPUT"
      ? document.activeElement.value : null;
    listEl.innerHTML = "";
    const selectedSet = new Set(currentSelected);
    const visible = getVisibleOptions();
    if (!visible.length) {
      listEl.appendChild(el("div", { className: "ms-empty" }, emptyMessage));
      return;
    }
    const hasSearch = Boolean(searchQuery.trim());
    for (const opt of visible) {
      const checked = selectedSet.has(opt.value);
      const count = Number(opt.count || 0);
      const box = el("input", {
        type: "checkbox", value: opt.value, checked: checked ? "checked" : false,
        onChange: () => {
          const next = currentSelected.slice();
          const idx = next.indexOf(opt.value);
          if (box.checked && idx === -1) next.push(opt.value);
          else if (!box.checked && idx >= 0) next.splice(idx, 1);
          onChange?.(next);
        },
      });
      box.checked = checked;
      listEl.appendChild(el("label", {
        className: `ms-option${checked ? " is-checked" : ""}${!checked && count === 0 ? " is-zero" : ""}`,
      }, [
        box,
        opt.color ? el("span", { className: "ms-dot", style: { background: opt.color } }) : null,
        el("span", { className: "ms-opt-label" }, opt.label),
        el("span", { className: "ms-opt-count mono" }, String(count)),
      ]));
      if (opt.dividerAfter && !hasSearch) listEl.appendChild(el("div", { className: "ms-divider", role: "separator" }));
    }
    if (focusedVal !== null) {
      Array.from(listEl.querySelectorAll('input[type="checkbox"]')).find((b) => b.value === focusedVal)?.focus({ preventScroll: true });
    }
  }

  function close() {
    if (!isOpen) return false;
    isOpen = false;
    if (openInstance === instance) openInstance = null;
    popover.hidden = true;
    root.classList.remove("is-open");
    trigger.setAttribute("aria-expanded", "false");
    if (searchInput && searchQuery) { searchQuery = ""; searchInput.value = ""; renderList(); }
    return true;
  }

  function open() {
    if (openInstance && openInstance !== instance) openInstance.close();
    isOpen = true;
    openInstance = instance;
    popover.hidden = false;
    root.classList.add("is-open");
    trigger.setAttribute("aria-expanded", "true");
    popover.classList.toggle("align-right", root.getBoundingClientRect().left + 290 > window.innerWidth);
    if (searchInput) requestAnimationFrame(() => searchInput.focus());
  }

  trigger.addEventListener("click", () => (isOpen ? close() : open()));
  root.addEventListener("keydown", (ev) => {
    if (!isOpen) return;
    if (ev.key === "Escape") { ev.preventDefault(); ev.stopPropagation(); close(); trigger.focus(); return; }
    if (ev.code === "Space" && ev.target?.tagName === "INPUT" && ev.target.type === "checkbox") { ev.stopPropagation(); return; }
    if ((ev.key === "ArrowDown" || ev.key === "ArrowUp") && popover.contains(ev.target)) {
      const boxes = Array.from(listEl.querySelectorAll('input[type="checkbox"]'));
      if (!boxes.length) return;
      ev.preventDefault(); ev.stopPropagation();
      const idx = boxes.indexOf(ev.target);
      boxes[ev.key === "ArrowDown" ? (idx < boxes.length - 1 ? idx + 1 : 0) : (idx > 0 ? idx - 1 : boxes.length - 1)]?.focus();
    }
  });

  const instance = {
    root, close,
    update({ options = [], selected = [], mode = "any" } = {}) {
      currentOptions = Array.isArray(options) ? options : [];
      currentSelected = Array.isArray(selected) ? selected.slice() : [];
      currentMode = mode === "all" ? "all" : "any";
      if (anyBtn && allBtn) {
        anyBtn.classList.toggle("active", currentMode === "any");
        allBtn.classList.toggle("active", currentMode === "all");
      }
      renderTrigger();
      renderList();
    },
  };
  renderTrigger();
  return { root, update: instance.update };
}
