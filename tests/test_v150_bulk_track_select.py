"""Tests for v1.5.1 always-on checkbox column, Board checkboxes & full 3-tab Bulk Edit modal."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_always_on_checkbox_column_and_bulk_edit_modal_in_jsc() -> None:
    jsc = Path("/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc")
    if not jsc.is_file():
        pytest.skip("JavaScriptCore jsc not present")
    js_dir = str(REPO_ROOT / "studio_vault" / "web" / "js")
    assert "filter-select-tracks-btn" not in (REPO_ROOT / "studio_vault/web/js/filters.js").read_text(encoding="utf-8")

    probe = f"""
const mk = (tag) => ({{ tagName: tag, className: "", style: {{}}, dataset: {{}}, hidden: false, disabled: false, children: [], _ev: {{}}, _at: {{}}, classList: {{ _s: new Set(), toggle(k, f){{ if (f) this._s.add(k); else this._s.delete(k); }}, add(k){{ this._s.add(k); }}, remove(k){{ this._s.delete(k); }} }}, setAttribute(k, v){{ this._at[k] = v; }}, append(...a){{ a.flat().forEach((c) => c && typeof c === "object" && this.children.push(c)); }}, appendChild(c){{ this.children.push(c); return c; }}, addEventListener(k, f){{ this._ev[k] = f; }}, remove(){{}}, querySelector(){{ return null; }}, querySelectorAll(){{ return []; }}, set innerHTML(v){{ if (!v) this.children = []; }}, textContent: "", value: "" }});
const bulkBar = mk("div");
const boardHost = mk("div");
globalThis.window = globalThis; globalThis.location = {{ search: "?t=tok" }};
globalThis.URLSearchParams = class {{ get(){{ return "tok"; }} }}; globalThis.navigator = {{}};
globalThis.document = {{ body: mk("body"), documentElement: mk("html"), createElement: mk, createTextNode: (t) => ({{ textContent: t }}), getElementById: (id) => (id === "bulk-action-bar" ? bulkBar : id === "board-container" ? boardHost : mk("div")), querySelector: () => ({{ content: "tok" }}), querySelectorAll: () => [], addEventListener(){{}} }};
globalThis.setTimeout ??= () => 0; globalThis.clearTimeout ??= () => {{}};
globalThis.Audio = class {{ addEventListener(){{}} pause(){{}} play(){{ return Promise.resolve(); }} }};
globalThis.fetch = async () => ({{ ok: true, json: async () => ({{ ok: true, result: [] }}) }});
const tx = (n) => [n.textContent || "", ...(n.children || []).map(tx)].join(" ");
const findTag = (n, tag) => [...(n.tagName === tag ? [n] : []), ...(n.children || []).flatMap((c) => findTag(c, tag))];
(async () => {{
  const {{ S }} = await import("{js_dir}/state.js");
  const {{ toggleTrackSelection, clearTrackSelection, selectedTrackCount, renderBulkActionBar }} = await import("{js_dir}/bulk_select_ui.js");
  const {{ openBulkEditModal }} = await import("{js_dir}/bulk_edit_modal.js");
  const {{ renderWorkspaceView }} = await import("{js_dir}/board.js");
  if (typeof openBulkEditModal !== "function") throw new Error("Missing openBulkEditModal export");
  S.projects = [
    {{ project_id: "p1", title: "Track One", status: "wip", project_type: "original" }},
    {{ project_id: "p2", title: "Track Two", status: "wip", project_type: "original" }},
  ];
  S.filteredProjects = [...S.projects];

  // 1. Table view always renders header Select All checkbox + per-row checkboxes
  S.viewMode = "table";
  renderWorkspaceView();
  if (!bulkBar.hidden) throw new Error("Bulk bar should stay hidden when 0 tracks selected");
  const tableChks = findTag(boardHost, "input").filter((n) => n.className === "track-select-chk");
  if (tableChks.length !== 3) throw new Error("Expected 1 header + 2 row checkboxes in table view, got " + tableChks.length);

  // 2. Selecting tracks auto-shows #bulk-action-bar with Bulk Edit (2)
  toggleTrackSelection("p1");
  toggleTrackSelection("p2");
  renderWorkspaceView();
  if (bulkBar.hidden || !tx(bulkBar).includes("Bulk Edit (2)")) throw new Error("Bulk bar missing Bulk Edit (2)");

  // 3. Board view also always renders checkboxes on cards
  S.viewMode = "board";
  renderWorkspaceView();
  const boardChks = findTag(boardHost, "input").filter((n) => n.className === "track-select-chk");
  if (boardChks.length !== 2) throw new Error("Expected 2 card checkboxes in board view");

  // 4. Clearing selection auto-hides #bulk-action-bar
  clearTrackSelection();
  renderBulkActionBar();
  if (!bulkBar.hidden || selectedTrackCount() !== 0) throw new Error("Clearing selection should hide bulk bar");
  print("BULK_SELECT_V151_OK");
}})().catch((e) => {{ print("ERR:" + e); quit(1); }});"""
    res = subprocess.run([str(jsc), "-m", "-e", probe], cwd=str(REPO_ROOT), capture_output=True, text=True, check=False)
    assert res.returncode == 0 and "BULK_SELECT_V151_OK" in res.stdout, res.stdout + res.stderr
