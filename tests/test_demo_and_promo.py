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
