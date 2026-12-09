"""Tests for v1.4.0 Named Versions (project.json persistence, commit-now naming, restore & UI)."""

from __future__ import annotations

import gzip
import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from studio_vault.backend import AppBackend  # noqa: E402
from studio_vault.config.settings import AppSettings  # noqa: E402
from studio_vault.storage import StudioStorage  # noqa: E402
from studio_vault.storage.json_sync import ProjectJsonSync  # noqa: E402


def _write_als(path: Path, bpm: float) -> None:
    xml = (
        f'<?xml version="1.0" encoding="UTF-8"?>'
        f'<Ableton Creator="Ableton Live 12"><LiveSet>'
        f'<MainTrack><DeviceChain><Mixer><Tempo><Manual Value="{bpm}"/></Tempo></Mixer></DeviceChain></MainTrack>'
        f'<Tracks/></LiveSet></Ableton>'
    ).encode("utf-8")
    with gzip.open(path, "wb") as gz:
        gz.write(xml)


def _setup_git_project(tmp_path: Path) -> tuple[StudioStorage, AppBackend, str, Path, Path]:
    song_dir = tmp_path / "Midnight Drive"
    proj_dir = song_dir / "Midnight Drive Project"
    proj_dir.mkdir(parents=True)
    als = proj_dir / "Midnight Drive.als"
    _write_als(als, 124.0)
    (proj_dir / "project.json").write_text(
        json.dumps({"title": "Midnight Drive", "status": "wip", "als_file": als.name, "history": []}, indent=2),
        encoding="utf-8",
    )
    subprocess.run(["git", "init"], cwd=proj_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Studio Vault"], cwd=proj_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "noreply@studiovault.local"], cwd=proj_dir, check=True, capture_output=True)
    subprocess.run(["git", "add", "."], cwd=proj_dir, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "checkpoint: Initial groove"], cwd=proj_dir, check=True, capture_output=True)

    storage = StudioStorage(tmp_path / "vault_v130.db")
    storage.save_settings(AppSettings(watcher_enabled=False, spotlight_discovery_enabled=False))
    pid = ProjectJsonSync.ingest_project_json(storage, str(song_dir), str(proj_dir), str(proj_dir), force=True)
    assert pid is not None
    backend = AppBackend(storage, auto_start_background=False)
    return storage, backend, pid, proj_dir, als


def test_named_versions_create_rename_clear_and_restore(tmp_path: Path) -> None:
    storage, backend, pid, proj_dir, als = _setup_git_project(tmp_path)
    try:
        # 1. Clean working tree + version_name attaches the name to HEAD instead of failing
        r_head = backend.dispatch_rpc("git_commit_now", {"project_id": pid, "version_name": "Initial Groove"})
        assert r_head["ok"] is True and r_head["named_existing"] is True
        assert r_head["version_name"] == "Initial Groove"
        first_hash = r_head["commits"][0].commit_hash
        assert r_head["commits"][0].version_name == "Initial Groove"

        # 2. Dirty working tree + version_name commits AND attaches the friendly name
        _write_als(als, 128.0)
        r_new = backend.dispatch_rpc("git_commit_now", {"project_id": pid, "version_name": "Fast Drop Experiment"})
        assert r_new["ok"] is True and r_new.get("named_existing") is not True
        assert r_new["version_name"] == "Fast Drop Experiment"
        second_hash = r_new["commits"][0].commit_hash
        assert second_hash != first_hash

        # Verify portable persistence in project.json
        meta = json.loads((proj_dir / "project.json").read_text(encoding="utf-8"))
        assert meta["named_versions"][first_hash]["name"] == "Initial Groove"
        assert meta["named_versions"][second_hash]["name"] == "Fast Drop Experiment"

        # 3. Rename and clear a version label retroactively
        r_ren = backend.dispatch_rpc("git_name_version", {"project_id": pid, "commit_hash": second_hash, "name": "Club Tempo Cut"})
        assert r_ren["version_name"] == "Club Tempo Cut"
        assert r_ren["commits"][0].version_name == "Club Tempo Cut"

        r_clr = backend.dispatch_rpc("git_name_version", {"project_id": pid, "commit_hash": second_hash, "name": ""})
        assert r_clr["version_name"] is None
        assert r_clr["commits"][0].version_name is None

        # 4. Jump back (restore) to the named first version and verify .als + .bak safety copy
        r_res = backend.dispatch_rpc("git_restore_version", {"project_id": pid, "commit_hash": first_hash, "als_filename": als.name})
        assert r_res["ok"] is True and r_res["version_name"] == "Initial Groove"
        assert r_res["backup_tilde"] and ".bak-" in r_res["backup_tilde"]
        with gzip.open(als, "rb") as gz:
            assert b'Value="124.0"' in gz.read()
    finally:
        backend.shutdown()
        storage.close()


def test_git_and_doctor_named_versions_ui_in_jsc() -> None:
    jsc = Path("/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc")
    if not jsc.is_file():
        pytest.skip("JavaScriptCore jsc not present")
    js_dir = str(REPO_ROOT / "studio_vault" / "web" / "js")
    probe = f"""
const mk = (tag) => ({{ tagName: tag, className: "", style: {{}}, dataset: {{}}, children: [], _ev: {{}}, _at: {{}}, classList: {{ _s: new Set(), toggle(k, f){{ if (f) this._s.add(k); else this._s.delete(k); }}, add(k){{ this._s.add(k); }}, remove(k){{ this._s.delete(k); }} }}, setAttribute(k, v){{ this._at[k] = v; }}, append(...a){{ a.flat().forEach((c) => c && typeof c === "object" && this.children.push(c)); }}, appendChild(c){{ this.children.push(c); return c; }}, addEventListener(k, f){{ this._ev[k] = f; }}, remove(){{}}, querySelector(){{ return null; }}, querySelectorAll(){{ return []; }}, set innerHTML(v){{ if (!v) this.children = []; }}, textContent: "", value: "" }});
globalThis.window = globalThis; globalThis.location = {{ search: "?t=tok" }};
globalThis.URLSearchParams = class {{ get(){{ return "tok"; }} }}; globalThis.navigator = {{}};
globalThis.document = {{ body: mk("body"), documentElement: mk("html"), createElement: mk, createTextNode: (t) => ({{ textContent: t }}), getElementById: () => mk("div"), querySelector: () => ({{ content: "tok" }}), querySelectorAll: () => [], addEventListener(){{}} }};
globalThis.setTimeout ??= () => 0; globalThis.clearTimeout ??= () => {{}};
globalThis.fetch = async () => ({{ ok: true, json: async () => ({{ ok: true, result: {{ status: "unchanged", bullets: [] }} }}) }});
const tx = (n) => [n.textContent || "", ...(n.children || []).map(tx)].join(" ");
const findTag = (n, tag) => [...(n.tagName === tag ? [n] : []), ...(n.children || []).flatMap((c) => findTag(c, tag))];
(async () => {{
  const {{ renderGitTab }} = await import("{js_dir}/git_and_doctor.js");
  const host = mk("div");
  renderGitTab(host, {{
    project_id: "p1", als_file: "Song.als", versions: [{{ filename: "Song.als", is_active: true }}],
    commits: [
      {{ commit_hash: "aaaa1111", short_hash: "aaaa111", committed_at: "2026-12-09T11:00:00Z", subject: "auto: Tweaked bass", commit_kind: "auto", bullets: [], version_name: null }},
      {{ commit_hash: "bbbb2222", short_hash: "bbbb222", committed_at: "2026-12-09T10:00:00Z", subject: "checkpoint: Clean drop", commit_kind: "checkpoint", bullets: [], version_name: "Best Drop Mix" }},
    ],
  }});
  if (!tx(host).includes("★ Best Drop Mix") || !tx(host).includes("Named Only (1)")) throw new Error("Missing named version badge or filter");
  const opts = findTag(host, "option").map(tx).join(" ");
  if (!opts.includes("★ Best Drop Mix (bbbb222)")) throw new Error("Compare dropdown missing friendly version name");
  const namedBtn = findTag(host, "button").find((b) => tx(b).includes("Named Only (1)"));
  namedBtn._ev.click();
  const timelineText = tx(host.children[0].children[2]);
  if (!timelineText.includes("Best Drop Mix") || timelineText.includes("Tweaked bass")) throw new Error("Named Only filter did not hide unnamed commits");
  print("NAMED_VERSIONS_UI_OK");
}})().catch((e) => {{ print("ERR:" + e); quit(1); }});"""
    res = subprocess.run([str(jsc), "-m", "-e", probe], cwd=str(REPO_ROOT), capture_output=True, text=True, check=False)
    assert res.returncode == 0 and "NAMED_VERSIONS_UI_OK" in res.stdout, res.stdout + res.stderr
