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


def test_bulk_edit_modal_multi_label_sends_in_jsc() -> None:
    jsc = Path("/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc")
    if not jsc.is_file():
        pytest.skip("JavaScriptCore jsc not present")
    js_dir = str(REPO_ROOT / "studio_vault" / "web" / "js")
    probe = f"""
const mk = (tag) => ({{ tagName: tag, className: "", style: {{}}, dataset: {{}}, hidden: false, disabled: false, children: [], _ev: {{}}, _at: {{}}, classList: {{ _s: new Set(), toggle(k, f){{ if (f) this._s.add(k); else this._s.delete(k); }}, add(k){{ this._s.add(k); }}, remove(k){{ this._s.delete(k); }} }}, setAttribute(k, v){{ this._at[k] = v; }}, append(...a){{ a.flat().forEach((c) => c && typeof c === "object" && this.children.push(c)); }}, appendChild(c){{ this.children.push(c); return c; }}, addEventListener(k, f){{ this._ev[k] = f; }}, remove(){{}}, querySelector(){{ return null; }}, querySelectorAll(){{ return []; }}, set innerHTML(v){{ if (!v) this.children = []; }}, textContent: "", value: "" }});
const modalHost = mk("div");
globalThis.window = globalThis; globalThis.location = {{ search: "?t=tok" }};
globalThis.URLSearchParams = class {{ get(){{ return "tok"; }} }}; globalThis.navigator = {{}};
globalThis.document = {{ body: mk("body"), documentElement: mk("html"), createElement: mk, createTextNode: (t) => ({{ textContent: t }}), getElementById: (id) => (id === "modal-overlay" ? modalHost : mk("div")), querySelector: () => ({{ content: "tok" }}), querySelectorAll: () => [], addEventListener(){{}} }};
globalThis.setTimeout ??= (fn) => {{ fn?.(); return 0; }}; globalThis.clearTimeout ??= () => {{}}; globalThis.requestAnimationFrame ??= () => 0;
const calls = [];
globalThis.fetch = async (url, opts) => {{
  const body = opts?.body ? JSON.parse(opts.body) : {{}};
  calls.push({{ url, body }});
  if (url.includes("list_all_demo_submissions")) {{
    return {{ ok: true, json: async () => ({{ ok: true, result: [{{ project_id: "p1", submission_id: "s1", recipient: "Toolroom", sent_date: "2026-12-10", outcome: "sent", feedback: "" }}] }}) }};
  }}
  return {{ ok: true, json: async () => ({{ ok: true, result: {{ ok: true, updated_count: 2 }} }}) }};
}};
const tx = (n) => [n.textContent || "", ...(n.children || []).map(tx)].join(" ");
const findTag = (n, tag) => [...(n.tagName === tag ? [n] : []), ...(n.children || []).flatMap((c) => findTag(c, tag))];
(async () => {{
  const {{ openBulkEditModal }} = await import("{js_dir}/bulk_edit_modal.js");
  const doneP = openBulkEditModal(["p1", "p2"]);
  await new Promise((r) => setTimeout(r, 0));
  const logTabBtn = findTag(modalHost, "button").find((b) => tx(b).includes("Log Demo Send"));
  logTabBtn._ev.click();
  if (!tx(modalHost).includes("Already sent to:") || !tx(modalHost).includes("Toolroom (1)")) throw new Error("Missing Already sent to summary");
  const addBtn = findTag(modalHost, "button").find((b) => tx(b).includes("+ Add Another Label"));
  if (!addBtn) throw new Error("Missing + Add Another Label button");
  addBtn._ev.click();
  const textIns = findTag(modalHost, "input").filter((i) => (i.type || i._at?.type) === "text");
  if (textIns.length < 2) throw new Error("Expected 2 label inputs after clicking + Add Another Label");
  textIns[0].value = "Defected, Glitterbox";
  textIns[1].value = "Anjunadeep";
  const applyBtn = findTag(modalHost, "button").find((b) => tx(b).includes("Apply to Selected Tracks"));
  applyBtn._ev.click();
  await doneP;
  const addCalls = calls.filter((c) => c.url.includes("batch_add_demo_submissions")).map((c) => c.body.recipient);
  if (addCalls.join("|") !== "Defected|Glitterbox|Anjunadeep") throw new Error("Unexpected label calls: " + addCalls.join("|"));
  print("MULTI_LABEL_BULK_OK");
}})().catch((e) => {{ print("ERR:" + e); quit(1); }});"""
    res = subprocess.run([str(jsc), "-m", "-e", probe], cwd=str(REPO_ROOT), capture_output=True, text=True, check=False)
    assert res.returncode == 0 and "MULTI_LABEL_BULK_OK" in res.stdout, res.stdout + res.stderr


def test_update_project_metadata_persists_top_level_and_nested_release_fields(tmp_path: Path) -> None:
    import json
    from studio_vault.backend import AppBackend
    from studio_vault.config.settings import AppSettings
    from studio_vault.storage import StudioStorage
    from studio_vault.storage.json_sync import ProjectJsonSync

    song_dir = tmp_path / "EP Track"
    proj_dir = song_dir / "EP Track Project"
    proj_dir.mkdir(parents=True)
    (proj_dir / "project.json").write_text(
        json.dumps({"title": "EP Track", "artist": "Art", "status": "signed/released", "release": {}}),
        encoding="utf-8",
    )
    storage = StudioStorage(tmp_path / "vault_v153.db")
    storage.save_settings(AppSettings(watcher_enabled=False, spotlight_discovery_enabled=False))
    pid = ProjectJsonSync.ingest_project_json(storage, str(song_dir), str(proj_dir), None, force=True)
    backend = AppBackend(storage, auto_start_background=False)
    try:
        # Top-level album/label/release_date must persist into release
        d1 = backend.api_update_project_metadata(pid, fields={"album": "303s EP", "label": "Quack Squawk Honk", "release_date": "2026-12-18"})
        assert d1["release"]["album"] == "303s EP"
        assert d1["release"]["label"] == "Quack Squawk Honk"
        assert d1["release"]["release_date"] == "2026-12-18"
        # Nested release overrides cleanly too
        d2 = backend.api_update_project_metadata(pid, fields={"release": {"album": "303s Deluxe"}})
        assert d2["release"]["album"] == "303s Deluxe"
        on_disk = json.loads((proj_dir / "project.json").read_text(encoding="utf-8"))
        assert on_disk["release"]["album"] == "303s Deluxe" and on_disk["release"]["label"] == "Quack Squawk Honk"
    finally:
        backend.shutdown()
        storage.close()


def test_batch_enrich_includes_past_due_signed_unreleased_tracks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import json
    from studio_vault.backend import AppBackend
    from studio_vault.config.settings import AppSettings
    from studio_vault.core import release_enricher
    from studio_vault.storage import StudioStorage
    from studio_vault.storage.json_sync import ProjectJsonSync

    storage = StudioStorage(tmp_path / "vault_pastdue.db")
    storage.save_settings(AppSettings(watcher_enabled=False, spotlight_discovery_enabled=False))
    pids = {}
    for name, rdate in (("Past Due Track", "2020-01-01"), ("Future Track", "2099-12-31")):
        sdir = tmp_path / name
        pdir = sdir / f"{name} Project"
        pdir.mkdir(parents=True)
        (pdir / "project.json").write_text(
            json.dumps({"title": name, "artist": "Art", "status": "signed/unreleased", "release": {"release_date": rdate}}),
            encoding="utf-8",
        )
        pids[name] = ProjectJsonSync.ingest_project_json(storage, str(sdir), str(pdir), None, force=True)
    backend = AppBackend(storage, auto_start_background=False)
    seen: list[str] = []
    monkeypatch.setattr(release_enricher, "infer_profile_urls", lambda *_a, **_k: (None, []))
    monkeypatch.setattr(release_enricher, "fetch_soundcloud_catalog_index", lambda *_a, **_k: [])
    monkeypatch.setattr(release_enricher, "fetch_bandcamp_catalog_index", lambda *_a, **_k: [])
    monkeypatch.setattr(release_enricher, "prefetch_link_ownership_map", lambda *_a, **_k: {})
    monkeypatch.setattr(release_enricher, "enrich_single_project", lambda *_a, project_id="", **_k: (pid := project_id or (_a[2] if len(_a) > 2 else "")) and seen.append(pid) or {"found": False, "project_id": pid})
    try:
        backend.api_batch_release_lookup(dry_run=True, include_unreleased=False)
        assert pids["Past Due Track"] in seen
        assert pids["Future Track"] not in seen
    finally:
        backend.shutdown()
        storage.close()


def test_manual_scale_camelot_and_pull_als_scale(tmp_path: Path) -> None:
    import gzip
    import json
    from studio_vault.backend import AppBackend
    from studio_vault.config.settings import AppSettings
    from studio_vault.storage import StudioStorage
    from studio_vault.storage.json_sync import ProjectJsonSync

    song_dir = tmp_path / "Key Test"
    proj_dir = song_dir / "Key Test Project"
    proj_dir.mkdir(parents=True)
    als = proj_dir / "Key Test.als"
    xml = b'<?xml version="1.0" encoding="UTF-8"?><Ableton Creator="Ableton Live 12"><LiveSet><ScaleInformation><Root Value="9"/><Name Value="1"/></ScaleInformation><Tracks/></LiveSet></Ableton>'
    with gzip.open(als, "wb") as gz:
        gz.write(xml)
    (proj_dir / "project.json").write_text(
        json.dumps({"title": "Key Test", "artist": "Art", "status": "wip", "als_file": als.name}),
        encoding="utf-8",
    )
    storage = StudioStorage(tmp_path / "vault_keys.db")
    storage.save_settings(AppSettings(watcher_enabled=False, spotlight_discovery_enabled=False))
    pid = ProjectJsonSync.ingest_project_json(storage, str(song_dir), str(proj_dir), None, force=True)
    backend = AppBackend(storage, auto_start_background=False)
    try:
        # 1. Setting Camelot directly derives canonical musical scale
        d1 = backend.api_update_project_metadata(pid, fields={"camelot": "6A", "scale": ""})
        assert d1["camelot"] == "6A" and d1["scale"] == "G Minor"

        # 2. Setting custom mode + explicit Camelot preserves both
        d2 = backend.api_update_project_metadata(pid, fields={"scale": "D Dorian", "camelot": "7A"})
        assert d2["scale"] == "D Dorian" and d2["camelot"] == "7A"

        # 3. Pulling scale from Ableton .als reads Root=9 (A), Name=1 (Minor) -> A Minor / 8A
        pulled = backend.dispatch_rpc("pull_als_scale", {"project_id": pid})
        assert pulled["ok"] is True and pulled["scale"] == "A Minor" and pulled["camelot"] == "8A"
    finally:
        backend.shutdown()
        storage.close()
