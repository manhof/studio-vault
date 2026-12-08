"""Unit tests for SQLite v4 migration, lyrics.txt <-> project.json sync, and LyricsApiMixin."""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

from studio_vault.backend import AppBackend
from studio_vault.storage import ProjectJsonSync, StudioStorage
from studio_vault.storage.migrations import LATEST_SCHEMA_VERSION, apply_migrations


def _seed_project(tmp_path: Path) -> tuple[StudioStorage, Path, str]:
    db_path = tmp_path / "vault.db"
    storage = StudioStorage(db_path)
    song_dir = tmp_path / "For The Love Of House"
    proj_dir = song_dir / "For The Love Of House Project"
    proj_dir.mkdir(parents=True)
    meta = proj_dir / "project.json"
    meta.write_text(
        json.dumps({"title": "For The Love Of House", "artist": "Test Artist", "status": "wip"}),
        encoding="utf-8",
    )
    pid = ProjectJsonSync.ingest_project_json(storage, str(song_dir), str(proj_dir), None, force=True)
    return storage, proj_dir, pid


def test_migration_v4_adds_lyrics_json_column(tmp_path: Path) -> None:
    db_path = tmp_path / "test_mig.db"
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    ver = apply_migrations(conn)
    assert ver == LATEST_SCHEMA_VERSION and ver >= 4
    cols = {r[1] for r in conn.execute("PRAGMA table_info(projects);").fetchall()}
    assert "lyrics_json" in cols
    conn.close()


def test_write_lyrics_creates_sidecar_and_updates_json_and_search(tmp_path: Path) -> None:
    storage, proj_dir, pid = _seed_project(tmp_path)
    backend = AppBackend(storage, auto_start_background=False)
    try:
        res = backend.api_update_project_lyrics(pid, text="Welcome in, everyone.\nFor the love of house.")
        assert res["ok"] is True
        sidecar = proj_dir / "lyrics.txt"
        assert sidecar.is_file()
        assert "For the love of house." in sidecar.read_text(encoding="utf-8")

        saved_json = json.loads((proj_dir / "project.json").read_text(encoding="utf-8"))
        assert saved_json["lyrics"]["file"] == "lyrics.txt"
        assert saved_json["lyrics"]["edited_manually"] is True

        # Searchable via list_project_cards
        hits = storage.list_project_cards(search="Welcome in")
        assert len(hits) == 1
        assert hits[0].project_id == pid

        # Marking instrumental removes empty sidecar
        backend.api_update_project_lyrics(pid, text="", is_instrumental=True)
        assert not sidecar.exists()
    finally:
        backend.shutdown()
        storage.close()


def test_external_lyrics_txt_edit_is_ingested_and_protected(tmp_path: Path) -> None:
    storage, proj_dir, pid = _seed_project(tmp_path)
    try:
        sidecar = proj_dir / "lyrics.txt"
        sidecar.write_text("Edited in an external app.\nLine two.\n", encoding="utf-8")
        # Ensure sidecar mtime is strictly newer than project.json
        meta = proj_dir / "project.json"
        newer_ns = meta.stat().st_mtime_ns + 5_000_000_000
        os.utime(sidecar, ns=(newer_ns, newer_ns))

        ProjectJsonSync.ingest_project_json(storage, str(proj_dir.parent), str(proj_dir), None)
        row = storage.get_project_row(pid)
        assert row is not None
        assert row["lyrics"]["text"] == "Edited in an external app.\nLine two."
        assert row["lyrics"]["edited_manually"] is True

        updated_json = json.loads(meta.read_text(encoding="utf-8"))
        assert updated_json["lyrics"]["text"] == "Edited in an external app.\nLine two."
    finally:
        storage.close()


def test_plan_batch_lyrics_respects_edited_manually_and_sanitizes_paths(tmp_path: Path) -> None:
    storage, proj_dir, pid = _seed_project(tmp_path)
    backend = AppBackend(storage, auto_start_background=False)
    try:
        audio = proj_dir / "Track (Self Master).wav"
        audio.write_bytes(b"RIFF")
        with storage.transaction():
            storage._conn.execute(
                "INSERT INTO bounces (bounce_id, project_id, source_kind, mix_version, master_type, display_name, "
                "file_path, bounce_file_key, content_key, format, specs, duration_sec, file_size_bytes, pcm, mtime_ns) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);",
                ("b1", pid, "managed_master", "Main", "self-master", audio.name, str(audio), audio.name, "ck1", "WAV", "48kHz", 180.0, 4, 1, 100),
            )

        plan = backend.api_plan_batch_lyrics(force=False)
        assert plan["extract_count"] == 1
        assert str(Path.home()) not in plan["candidates"][0]["file_path"]

        backend.api_update_project_lyrics(pid, text="Manual lyrics line.")
        plan_after = backend.api_plan_batch_lyrics(force=False)
        assert plan_after["extract_count"] == 0
        assert plan_after["skipped"][0]["reason"] == "edited_manually"
    finally:
        backend.shutdown()
        storage.close()
