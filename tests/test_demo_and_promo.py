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
