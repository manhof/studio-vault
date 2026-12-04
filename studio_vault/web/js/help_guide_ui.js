/**
 * Searchable in-app Help & User Guide drawer (with ELI5 Local-First guide, Shortcuts tab & PDF launcher).
 */

import { api, el } from "./api.js";
import { toast } from "./toasts.js";

let cachedGuide = null;

async function loadUserGuide() {
  if (cachedGuide) return cachedGuide;
  const res = await fetch("/static/user_guide.json");
  if (!res.ok) throw new Error(`Could not load user guide (${res.status})`);
  cachedGuide = await res.json();
  return cachedGuide;
}

export function filterGuideData(guide, rawQuery) {
  const q = String(rawQuery || "").trim().toLowerCase();
  const terms = q ? q.split(/\s+/).filter(Boolean) : [];
  const matches = (blob) => !terms.length || terms.every((t) => blob.includes(t));

  const tldr = guide?.tldr || {};
  const tldrBlob = [tldr.heading, tldr.summary, ...(tldr.points || [])].join(" ").toLowerCase();
  const showTldr = Boolean(tldr.heading) && matches(tldrBlob);

  const eli5 = guide?.eli5_local || {};
  const eli5Blob = [
    eli5.heading, eli5.local_first_title, eli5.local_first_body,
    eli5.local_access_title, eli5.local_access_body, "eli5", "local", "offline", "api", "privacy",
  ].join(" ").toLowerCase();
  const showEli5 = Boolean(eli5.heading) && matches(eli5Blob);

  const sections = (guide?.sections || []).filter((sec) => {
    const blob = [sec.title, sec.intro, ...(sec.tags || []), ...(sec.steps || [])].join(" ").toLowerCase();
    return matches(blob);
  });
  return { showTldr, showEli5, sections };
}

export async function renderHelpGuideDrawer(container, { tab = "guide" } = {}) {
  if (!container) return;
  let activeTab = tab === "shortcuts" ? "shortcuts" : "guide";
  let query = "";
  const openIds = new Set(["tldr"]);
  let toggleAllBtn = null;
  container.innerHTML = "";
  container.appendChild(el("p", { className: "muted-meta" }, "Loading Studio Vault User Guide..."));

  let guide;
  try {
    guide = await loadUserGuide();
  } catch (err) {
    container.innerHTML = "";
    container.appendChild(el("p", { className: "empty-hint" }, `Could not load User Guide: ${err.message}`));
    return;
  }

  const allSectionIds = () => [
    ...(guide.tldr?.heading ? ["tldr"] : []),
    ...(guide.eli5_local?.heading ? ["eli5_local"] : []),
    ...(guide.sections || []).map((s, idx) => s.id || `sec-${idx}`),
  ];

  const syncToggleAllLabel = () => {
    if (!toggleAllBtn) return;
    const ids = allSectionIds();
    const allOpen = ids.length > 0 && ids.every((id) => openIds.has(id));
    toggleAllBtn.textContent = allOpen ? "Collapse All" : "Expand All";
  };

  const makeCollapsible = (id, title, bodyNodes, extraClass = "") => {
    const isSearching = Boolean(query.trim());
    const details = el("details", {
      className: `panel-section guide-accordion${extraClass ? ` ${extraClass}` : ""}`,
      "data-guide-id": id,
    }, [
      el("summary", { className: "guide-summary" }, [
        el("span", { className: "guide-summary-title" }, title),
        el("span", { className: "guide-chevron", "aria-hidden": "true" }, "▾"),
      ]),
      el("div", { className: "guide-accordion-body" }, bodyNodes),
    ]);
    details.open = isSearching || openIds.has(id);
    details.addEventListener("toggle", () => {
      if (query.trim()) return;
      if (details.open) openIds.add(id);
      else openIds.delete(id);
      syncToggleAllLabel();
    });
    return details;
  };

  const openPdf = async (btn) => {
    btn.disabled = true;
    const prev = btn.textContent;
    btn.textContent = "Opening PDF...";
    try {
      await api("open_user_guide_pdf");
      toast("Opened searchable PDF User Guide in Preview", { kind: "ok" });
    } catch (err) {
      toast(err.message, { kind: "error" });
    } finally {
      btn.disabled = false;
      btn.textContent = prev;
    }
  };

  const resultsHost = el("div", { className: "drawer-stack" });

  const renderResults = () => {
    resultsHost.innerHTML = "";
    if (activeTab === "shortcuts") {
      const rows = (guide.shortcuts || []).map(([keys, desc]) =>
        el("div", { className: "als-row" }, [
          el("kbd", {}, keys),
          el("span", { style: { color: "var(--soft)", fontSize: "var(--fs-s)" } }, desc),
        ])
      );
      resultsHost.appendChild(el("section", { className: "panel-section" }, [
        el("h3", {}, "Keyboard Shortcuts"),
        el("div", { className: "root-list" }, rows),
      ]));
      return;
    }

    const { showTldr, showEli5, sections } = filterGuideData(guide, query);
    if (!showTldr && !showEli5 && !sections.length) {
      resultsHost.appendChild(el("div", { className: "empty-state" }, `No guide topics matched "${query}". Try words like "local", "BPM", "Finder", "demo", or "backup".`));
      return;
    }

    if (showTldr) {
      const t = guide.tldr;
      resultsHost.appendChild(makeCollapsible("tldr", t.heading, [
        el("p", { className: "about-copy" }, t.summary),
        el("ul", { className: "guide-step-list" }, (t.points || []).map((pt) => el("li", {}, pt))),
      ], "guide-callout"));
    }

    if (showEli5) {
      const e = guide.eli5_local;
      resultsHost.appendChild(makeCollapsible("eli5_local", e.heading, [
        el("div", { className: "guide-eli5-box" }, [
          el("strong", {}, e.local_first_title),
          el("p", { className: "about-copy" }, e.local_first_body),
        ]),
        el("div", { className: "guide-eli5-box" }, [
          el("strong", {}, e.local_access_title),
          el("p", { className: "about-copy" }, e.local_access_body),
        ]),
      ], "guide-callout guide-callout-local"));
    }

    sections.forEach((sec, idx) => {
      const secId = sec.id || `sec-${idx}`;
      resultsHost.appendChild(makeCollapsible(secId, sec.title, [
        sec.intro ? el("p", { className: "muted-meta" }, sec.intro) : null,
        el("ol", { className: "guide-step-list" }, (sec.steps || []).map((st) => el("li", {}, st))),
      ]));
    });
    syncToggleAllLabel();
  };

  const renderShell = () => {
    container.innerHTML = "";
    const tabs = el("div", { className: "segmented-group settings-tabs" }, [
      el("button", {
        type: "button", className: `seg-btn${activeTab === "guide" ? " is-active" : ""}`,
        onClick: () => { if (activeTab !== "guide") { activeTab = "guide"; renderShell(); } },
      }, "User Guide"),
      el("button", {
        type: "button", className: `seg-btn${activeTab === "shortcuts" ? " is-active" : ""}`,
        onClick: () => { if (activeTab !== "shortcuts") { activeTab = "shortcuts"; renderShell(); } },
      }, "Keyboard Shortcuts"),
    ]);

    const pdfBtn = el("button", {
      type: "button", className: "primary-btn small-btn",
      onClick: () => openPdf(pdfBtn),
    }, "Open Searchable PDF ↗");

    toggleAllBtn = el("button", {
      type: "button", className: "ghost-btn small-btn",
      onClick: () => {
        const ids = allSectionIds();
        const allOpen = ids.length > 0 && ids.every((id) => openIds.has(id));
        if (allOpen) openIds.clear();
        else ids.forEach((id) => openIds.add(id));
        renderResults();
      },
    }, "Expand All");

    const topTools = activeTab === "guide"
      ? el("div", { className: "guide-search-row" }, [
        el("input", {
          type: "search", className: "text-input", value: query,
          placeholder: "Search guide (e.g. local, BPM, Finder, demo, backup)...",
          "aria-label": "Search User Guide",
          onInput: (ev) => { query = ev.target.value; renderResults(); },
        }),
        toggleAllBtn,
        pdfBtn,
      ])
      : el("div", { className: "row-actions", style: { justifyContent: "flex-end" } }, [pdfBtn]);

    container.appendChild(el("div", { className: "drawer-stack" }, [tabs, topTools, resultsHost]));
    renderResults();
  };

  renderShell();
}
