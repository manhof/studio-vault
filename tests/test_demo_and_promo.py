"""Tests for multi-send demo submissions and promo feedback report attachments."""

from __future__ import annotations

import json
from pathlib import Path

from studio_vault.backend import AppBackend
from studio_vault.core.readonly_api import ReadOnlyVaultService
from studio_vault.storage import StudioStorage
from studio_vault.storage.json_sync import ProjectJsonSync


def _make_project(tmp_path: Path) -> tuple[StudioStorage, AppBackend, str, Path, Path]:
    db_path = tmp_path / "vault.db"
    storage = StudioStorage(db_path)
    song_dir = tmp_path / "Library" / "Test Track"
    proj_dir = song_dir / "Test Track Project"
    proj_dir.mkdir(parents=True)
    meta = {
        "title": "Test Track",
        "artist": "Test Artist",
        "status": "ready to send",
        "project_type": "original",
        "bpm": 126,
        "scale": "F Minor",
    }
    (proj_dir / "project.json").write_text(json.dumps(meta), encoding="utf-8")
    pid = ProjectJsonSync.ingest_project_json(storage, str(song_dir), str(proj_dir), None, force=True)
    backend = AppBackend(storage, auto_start_background=False)
    return storage, backend, pid, song_dir, proj_dir


def test_migration_v2_adds_demo_and_promo_columns(tmp_path: Path) -> None:
    db_path = tmp_path / "v2.db"
    storage = StudioStorage(db_path)
    try:
        cols = {r[1] for r in storage._conn.execute("PRAGMA table_info(projects);").fetchall()}
        assert "demo_submissions_json" in cols
        assert "promo_reports_json" in cols
        ver = storage._conn.execute("SELECT MAX(version) FROM schema_versions;").fetchone()[0]
        assert ver >= 2
    finally:
        storage.close()


def test_multi_demo_submissions_crud_and_json_roundtrip(tmp_path: Path) -> None:
    storage, backend, pid, _song_dir, proj_dir = _make_project(tmp_path)
    try:
        d1 = backend.api_add_demo_submission(pid, "Defected Records", "2026-11-20", "sent", "Initial promo")
        d2 = backend.api_add_demo_submission(pid, "Toolroom", "2026-11-22", "feedback_received", "Strong groove")
        assert len(d2["demo_submissions"]) == 2
        sub_id = d1["demo_submissions"][0]["id"]

        d3 = backend.api_update_demo_submission(pid, sub_id, outcome="interested", feedback="Requested extended mix")
        updated_sub = [s for s in d3["demo_submissions"] if s["id"] == sub_id][0]
        assert updated_sub["outcome"] == "interested"
        assert updated_sub["feedback"] == "Requested extended mix"

        # Verify persisted in project.json and readable by ReadOnlyVaultService
        on_disk = json.loads((proj_dir / "project.json").read_text(encoding="utf-8"))
        assert len(on_disk["demo_submissions"]) == 2

        ro = ReadOnlyVaultService(storage)
        ro_detail = ro.get_project_detail(pid)
        assert len(ro_detail["demo_submissions"]) == 2

        d4 = backend.api_delete_demo_submission(pid, sub_id)
        assert len(d4["demo_submissions"]) == 1
    finally:
        backend.shutdown()
        storage.close()


def test_attach_and_delete_promo_report_file(tmp_path: Path) -> None:
    storage, backend, pid, song_dir, _proj_dir = _make_project(tmp_path)
    try:
        src = tmp_path / "Inflyte_Report.pdf"
        src.write_bytes(b"%PDF-1.4 mock report")
        detail = backend.api_attach_promo_report(pid, str(src), notes="8.6/10 avg")
        assert len(detail["promo_reports"]) == 1
        rep = detail["promo_reports"][0]
        assert rep["filename"] == "Inflyte_Report.pdf"
        assert rep["rel_path"] == "Promo Feedback/Inflyte_Report.pdf"
        assert (song_dir / "Promo Feedback" / "Inflyte_Report.pdf").is_file()

        after = backend.api_delete_promo_report(pid, rep["id"], delete_file=True)
        assert after["promo_reports"] == []
        assert not (song_dir / "Promo Feedback" / "Inflyte_Report.pdf").exists()
    finally:
        backend.shutdown()
        storage.close()


def test_demo_export_exact_selection_and_version_picker(tmp_path: Path) -> None:
    storage, backend, pid1, _song_dir, proj_dir1 = _make_project(tmp_path)
    song_dir2 = tmp_path / "Library" / "Second Track"
    proj_dir2 = song_dir2 / "Second Track Project"
    proj_dir2.mkdir(parents=True)
    (proj_dir2 / "project.json").write_text(
        json.dumps({"title": "Second Track", "artist": "Test Artist", "status": "wip", "project_type": "original"}),
        encoding="utf-8",
    )
    pid2 = ProjectJsonSync.ingest_project_json(storage, str(song_dir2), str(proj_dir2), None, force=True)
    try:
        wav1 = proj_dir1 / "Test Track (Extended Mix).wav"
        mp3_1 = proj_dir1 / "Test Track (Radio Edit).mp3"
        wav2 = proj_dir2 / "Second Track.wav"
        for f in (wav1, mp3_1, wav2):
            f.write_bytes(b"RIFFDATA")

        with storage.transaction():
            for bid, pid, path, fmt, mtime in (
                ("b_wav1", pid1, wav1, "WAV", 200),
                ("b_mp3_1", pid1, mp3_1, "MP3", 100),
                ("b_wav2", pid2, wav2, "WAV", 300),
            ):
                storage._conn.execute(
                    "INSERT INTO bounces (bounce_id, project_id, source_kind, mix_version, master_type, display_name, "
                    "file_path, bounce_file_key, content_key, format, specs, duration_sec, file_size_bytes, pcm, mtime_ns) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);",
                    (bid, pid, "managed_master", "Main", "self-master", path.stem, str(path), path.name, bid, fmt, "48k", 180.0, 8, 1, mtime),
                )

        cands = backend.api_export_demos_preview(mode="unsigned")
        c1 = next(c for c in cands if c.project_id == pid1)
        assert len(c1.available_bounces) == 2

        out_dir = tmp_path / "ExportOut"
        empty_res = backend.api_export_demos_run(selections=[], dest_dir=str(out_dir), mode="unsigned")
        assert empty_res["exported_count"] == 0

        picked_res = backend.api_export_demos_run(
            selections=[{"project_id": pid1, "bounce_id": "b_mp3_1"}],
            dest_dir=str(out_dir),
            mode="unsigned",
        )
        assert picked_res["exported_count"] == 1
        assert picked_res["files"][0]["dest_filename"] == mp3_1.name
        assert (out_dir / mp3_1.name).is_file()
        assert not (out_dir / wav1.name).exists()
        assert not (out_dir / wav2.name).exists()
    finally:
        backend.shutdown()
        storage.close()


def test_batch_add_list_and_group_update_demo_submissions(tmp_path: Path) -> None:
    storage, backend, pid1, _song_dir, _proj_dir1 = _make_project(tmp_path)
    song_dir2 = tmp_path / "Library" / "Track Two"
    proj_dir2 = song_dir2 / "Track Two Project"
    proj_dir2.mkdir(parents=True)
    (proj_dir2 / "project.json").write_text(
        json.dumps({"title": "Track Two", "artist": "Test Artist", "status": "ready to send", "project_type": "original"}),
        encoding="utf-8",
    )
    pid2 = ProjectJsonSync.ingest_project_json(storage, str(song_dir2), str(proj_dir2), None, force=True)
    try:
        added = backend.api_batch_add_demo_submissions(
            [pid1, pid2], recipient="Toolroom", sent_date="2026-12-07", outcome="sent", feedback="Winter promo pack",
        )
        assert added["updated_count"] == 2

        all_subs = backend.api_list_all_demo_submissions()
        assert len(all_subs) == 2

        # Group-edit outcome only; feedback must be preserved
        upd = backend.api_batch_update_demo_submissions(
            [{"project_id": s["project_id"], "submission_id": s["submission_id"]} for s in all_subs],
            outcome="heard",
        )
        assert upd["updated_count"] == 2

        after = backend.api_list_all_demo_submissions()
        assert all(s["outcome"] == "heard" for s in after)
        assert all(s["feedback"] == "Winter promo pack" for s in after)

        # Append mode preserves original notes + adds reply on a new line
        items = [{"project_id": s["project_id"], "submission_id": s["submission_id"]} for s in after]
        backend.api_batch_update_demo_submissions(items, outcome="feedback_received", feedback="A&R loved the groove", feedback_mode="append")
        appended = backend.api_list_all_demo_submissions()
        assert all(s["outcome"] == "feedback_received" and s["feedback"] == "Winter promo pack\nA&R loved the groove" for s in appended)

        # Replace & clear modes
        backend.api_batch_update_demo_submissions(items, feedback="Final verdict: hold", feedback_mode="replace")
        assert all(s["feedback"] == "Final verdict: hold" for s in backend.api_list_all_demo_submissions())
        backend.api_batch_update_demo_submissions(items, feedback_mode="clear")
        assert all(s["feedback"] == "" for s in backend.api_list_all_demo_submissions())
    finally:
        backend.shutdown()
        storage.close()


def test_bootleg_flag_excludes_from_demos_and_youtube_link_persists(tmp_path: Path) -> None:
    storage, backend, pid, _song_dir, proj_dir = _make_project(tmp_path)
    try:
        wav = proj_dir / "Track (Bootleg Flip).wav"
        wav.write_bytes(b"RIFFDATA")
        with storage.transaction():
            storage._conn.execute(
                "INSERT INTO bounces (bounce_id, project_id, source_kind, mix_version, master_type, display_name, "
                "file_path, bounce_file_key, content_key, format, specs, duration_sec, file_size_bytes, pcm, mtime_ns) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);",
                ("b_boot", pid, "managed_master", "Main", "self-master", wav.stem, str(wav), wav.name, "ck_b", "WAV", "48k", 180.0, 8, 1, 200),
            )

        assert len(backend.api_export_demos_preview(mode="unsigned")) == 1

        backend.api_update_project_metadata(pid, fields={
            "is_bootleg": True,
            "release": {"links": {"youtube": "https://www.youtube.com/watch?v=dQw4w9WgXcQ"}},
        })
        detail = backend.api_get_project_detail(pid)
        assert detail["is_bootleg"] is True
        assert detail["release"]["links"]["youtube"] == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"

        # Excluded from demos by default, included only when include_bootlegs=True
        assert backend.api_export_demos_preview(mode="unsigned") == []
        assert len(backend.api_export_demos_preview(mode="unsigned", include_bootlegs=True)) == 1
    finally:
        backend.shutdown()
        storage.close()


def test_promo_panel_and_sent_log_edit_and_batch_ui_in_jsc() -> None:
    import subprocess
    import pytest

    jsc = Path("/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc")
    if not jsc.is_file():
        pytest.skip("JavaScriptCore jsc not present")
    repo_root = Path(__file__).resolve().parent.parent
    js_dir = str(repo_root / "studio_vault" / "web" / "js")
    probe = f"""
const mk = (tag) => ({{ tagName: tag, className: "", style: {{}}, dataset: {{}}, children: [], _ev: {{}}, _at: {{}}, classList: {{ toggle(){{}}, add(){{}}, remove(){{}} }}, setAttribute(k, v){{ this._at[k] = v; }}, append(...a){{ a.flat().forEach((c) => c && typeof c === "object" && this.children.push(c)); }}, appendChild(c){{ this.children.push(c); return c; }}, addEventListener(k, f){{ this._ev[k] = f; }}, remove(){{}}, querySelector(){{ return null; }}, querySelectorAll(){{ return []; }}, set innerHTML(v){{ if (!v) this.children = []; }}, textContent: "", value: "" }});
globalThis.window = globalThis; globalThis.location = {{ search: "?t=tok" }};
globalThis.URLSearchParams = class {{ get(){{ return "tok"; }} }}; globalThis.navigator = {{}};
globalThis.document = {{ body: mk("body"), documentElement: mk("html"), createElement: mk, createTextNode: (t) => ({{ textContent: t }}), getElementById: () => mk("div"), querySelector: () => ({{ content: "tok" }}), querySelectorAll: () => [], addEventListener(){{}} }};
globalThis.setTimeout ??= () => 0; globalThis.clearTimeout ??= () => {{}};
const batchRows = [
  {{ project_id: "p1", title: "Track A", artist: "Art", submission_id: "s1", recipient: "Toolroom", sent_date: "2026-12-10", outcome: "sent", feedback: "Initial" }},
  {{ project_id: "p2", title: "Track B", artist: "Art", submission_id: "s2", recipient: "Toolroom", sent_date: "2026-12-10", outcome: "sent", feedback: "Initial" }},
];
globalThis.fetch = async () => ({{ ok: true, json: async () => ({{ ok: true, result: batchRows }}) }});
const tx = (n) => [n.textContent || "", ...(n.children || []).map(tx)].join(" ");
const findTag = (n, tag) => [...(n.tagName === tag ? [n] : []), ...(n.children || []).flatMap((c) => findTag(c, tag))];
(async () => {{
  const {{ renderPromoTab }} = await import("{js_dir}/promo_panel.js");
  const pHost = mk("div");
  renderPromoTab(pHost, {{
    project_id: "p1", song_folder_tilde: "~/Music",
    demo_submissions: [
      {{ id: "s1", recipient: "Defected", sent_date: "2026-12-09", outcome: "sent", feedback: "First send" }},
      {{ id: "s2", recipient: "Toolroom", sent_date: "2026-12-10", outcome: "heard", feedback: "Second send" }},
    ],
    promo_reports: [],
  }});
  if (!tx(pHost).includes("Bulk Edit Checked Submissions")) throw new Error("Missing per-track bulk edit bar");
  const editBtn = findTag(pHost, "button").find((b) => tx(b).trim() === "Edit");
  if (!editBtn) throw new Error("Missing inline Edit button");
  editBtn._ev.click();
  if (!tx(pHost).includes("Save Changes")) throw new Error("Clicking Edit did not open inline editor");

  const {{ renderSentLogView }} = await import("{js_dir}/demos_sent_log_ui.js");
  const lHost = mk("div");
  await renderSentLogView(lHost);
  if (!tx(lHost).includes("Select Batch (2)") || !tx(lHost).includes("Append to existing notes")) throw new Error("Missing Select Batch or Notes Action");
  const selBatch = findTag(lHost, "button").find((b) => tx(b).includes("Select Batch (2)"));
  selBatch._ev.click();
  if (!tx(lHost).includes("Apply Group Edit (2)")) throw new Error("Select Batch did not select both rows");
  print("DEMO_EDIT_UI_OK");
}})().catch((e) => {{ print("ERR:" + e); quit(1); }});"""
    res = subprocess.run([str(jsc), "-m", "-e", probe], cwd=str(repo_root), capture_output=True, text=True, check=False)
    assert res.returncode == 0 and "DEMO_EDIT_UI_OK" in res.stdout, res.stdout + res.stderr
