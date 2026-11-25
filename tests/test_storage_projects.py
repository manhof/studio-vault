"""SQLite WAL pragmas, migrations, savepoints, concurrency, CRUD, and cascade deletes."""

from __future__ import annotations

import logging
import sqlite3
import threading
from pathlib import Path
from typing import Any

import pytest

from studio_vault.storage import (
    LATEST_SCHEMA_VERSION,
    SQLiteLogHandler,
    StudioStorage,
    apply_migrations,
    sanitize_log_text,
)
from studio_vault.types import GitCommitDTO, WindowLayout


def _sample_record(tmp_path: Path, slug: str, **overrides: Any) -> dict[str, Any]:
    song_dir = tmp_path / "songs" / slug
    proj_dir = song_dir / f"{slug} Project"
    proj_dir.mkdir(parents=True, exist_ok=True)
    base: dict[str, Any] = {
        "project_id": f"pid_{slug}",
        "song_folder": str(song_dir),
        "project_dir": str(proj_dir),
        "git_dir": str(song_dir),
        "meta_path": str(proj_dir / "project.json"),
        "title": slug.replace("_", " ").title(),
        "artist": "Test Producer",
        "project_type": "original",
        "status": "wip",
        "bpm": "126.5",
        "scale": "A Minor",
        "als_file": f"{slug}.als",
        "iteration": "v2",
        "engine": "Ableton Live 12",
        "featured_artists": ["Feat One"],
        "collaborators": ["Collab Studio"],
        "pinned_files": [f"{slug}.als"],
        "release": {"label": "Club Dubs", "album": "Warehouse Vol 1", "genre": "Melodic Techno"},
        "artwork": {"file": "Artwork/cover.jpg"},
        "updated_at": "2026-11-10T10:00:00+00:00",
    }
    base.update(overrides)
    return base


@pytest.mark.storage
def test_wal_pragmas_permissions_and_idempotent_migrations(tmp_path: Path) -> None:
    db_file = tmp_path / "vault_wal.db"
    store = StudioStorage(db_file)
    try:
        assert store.schema_version == LATEST_SCHEMA_VERSION
        assert store.db_path_tilde != ":memory:"
        assert (db_file.stat().st_mode & 0o777) == 0o600

        j_mode = store._conn.execute("PRAGMA journal_mode;").fetchone()[0]
        fk_on = store._conn.execute("PRAGMA foreign_keys;").fetchone()[0]
        busy_ms = store._conn.execute("PRAGMA busy_timeout;").fetchone()[0]
        assert str(j_mode).lower() == "wal"
        assert int(fk_on) == 1
        assert int(busy_ms) == 5000

        store.kv_set("probe", {"ok": True})
        again_ver = apply_migrations(store._conn, store._lock)
        assert again_ver == LATEST_SCHEMA_VERSION
        ver_rows = store._conn.execute("SELECT COUNT(*) FROM schema_versions;").fetchall()[0][0]
        assert int(ver_rows) == LATEST_SCHEMA_VERSION
        assert store.kv_get("probe") == {"ok": True}
    finally:
        store.close()


@pytest.mark.storage
def test_nested_savepoint_transactions(memory_storage: StudioStorage) -> None:
    assert memory_storage.db_path_tilde == ":memory:"
    with memory_storage.transaction():
        memory_storage.kv_set("outer", "kept")
        with pytest.raises(RuntimeError, match="abort inner"):
            with memory_storage.transaction():
                memory_storage.kv_set("inner", "discarded")
                raise RuntimeError("abort inner")
        assert memory_storage.kv_get("inner") is None

    assert memory_storage.kv_get("outer") == "kept"

    with pytest.raises(ValueError, match="abort outer"):
        with memory_storage.transaction():
            memory_storage.kv_set("outer", "overwritten")
            raise ValueError("abort outer")

    assert memory_storage.kv_get("outer") == "kept"


@pytest.mark.storage
def test_multithreaded_wal_writes_and_reads(tmp_path: Path) -> None:
    db_file = tmp_path / "concurrent.db"
    store = StudioStorage(db_file)
    errors: list[BaseException] = []

    def _worker(worker_idx: int) -> None:
        try:
            rec = _sample_record(tmp_path, f"track_{worker_idx}")
            store.upsert_project_record(rec, [{"filename": f"track_{worker_idx}.als", "is_active": True}])
            for n_idx in range(4):
                store.upsert_note(rec["project_id"], f"Note {n_idx} from {worker_idx}", category="session")
                _ = store.list_project_cards()
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    try:
        threads = [threading.Thread(target=_worker, args=(idx,)) for idx in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10.0)

        assert errors == []
        cards = store.list_project_cards()
        assert len(cards) == 6
        assert all(c.note_count == 4 for c in cards)
    finally:
        store.close()


@pytest.mark.storage
def test_project_crud_filters_camelot_and_git_cache(
    memory_storage: StudioStorage, tmp_path: Path
) -> None:
    rec_a = _sample_record(tmp_path, "alpha_wave", status="feedback required", scale="A Minor")
    versions_a = [
        {"filename": "alpha_wave.als", "mix_type": "Main / Original Mix", "iteration": "v2", "is_active": True},
        {"filename": "alpha_wave Club Mix.als", "mix_type": "Club Mix", "is_pinned": True, "previous_iterations": ["v1"]},
    ]
    memory_storage.upsert_project_record(rec_a, versions_a)

    rec_b = _sample_record(
        tmp_path,
        "beta_sunrise",
        project_type="remix",
        status="ready to send",
        scale="F# Major",
        remixer="Sunset Crew",
        updated_at="2026-11-11T10:00:00+00:00",
    )
    memory_storage.upsert_project_record(rec_b, [{"filename": "beta_sunrise.als", "is_active": True}])

    row_a = memory_storage.get_project_row("pid_alpha_wave")
    assert row_a is not None
    assert row_a["camelot"] == "8A"
    assert row_a["genre"] == "Melodic Techno"
    assert row_a["bpm"] == 126.5

    by_song = memory_storage.get_project_by_dir(rec_a["song_folder"])
    by_proj = memory_storage.get_project_by_dir(rec_a["project_dir"])
    assert by_song is not None and by_song["project_id"] == "pid_alpha_wave"
    assert by_proj is not None and by_proj["project_id"] == "pid_alpha_wave"

    als_list = memory_storage.list_als_versions("pid_alpha_wave")
    assert [v.filename for v in als_list] == ["alpha_wave.als", "alpha_wave Club Mix.als"]
    assert als_list[0].is_active is True
    assert als_list[1].is_pinned is True
    assert als_list[1].previous_iterations == ("v1",)

    assert [c.project_id for c in memory_storage.list_project_cards()] == ["pid_beta_sunrise", "pid_alpha_wave"]
    assert [c.project_id for c in memory_storage.list_project_cards(status="feedback required")] == ["pid_alpha_wave"]
    assert [c.project_id for c in memory_storage.list_project_cards(project_type="remix")] == ["pid_beta_sunrise"]
    assert [c.project_id for c in memory_storage.list_project_cards(search="2B")] == ["pid_beta_sunrise"]
    assert [c.project_id for c in memory_storage.list_project_cards(search="sunset crew")] == ["pid_beta_sunrise"]

    memory_storage.set_project_dirty_git("pid_alpha_wave", True)
    memory_storage.update_project_health("pid_alpha_wave", "warning", {"missing_samples": 2})
    updated_row = memory_storage.get_project_row("pid_alpha_wave")
    assert updated_row is not None
    assert updated_row["dirty_git"] is True
    assert updated_row["health_status"] == "warning"
    assert updated_row["health"] == {"missing_samples": 2}

    commits = [
        GitCommitDTO(
            commit_hash="abcdef1234567890",
            short_hash="abcdef1",
            committed_at="2026-11-11T12:00:00Z",
            author="Studio Vault",
            subject="auto(Alpha): Tempo 124 -> 126.5 BPM",
            body="",
            commit_kind="auto",
            bullets=("Tempo: 124 -> 126.5 BPM",),
        )
    ]
    memory_storage.cache_git_commits("pid_alpha_wave", commits)  # type: ignore[arg-type]
    cached = memory_storage.get_cached_git_commits("pid_alpha_wave")
    assert len(cached) == 1
    assert cached[0]["short_hash"] == "abcdef1"
    assert cached[0]["bullets"] == ["Tempo: 124 -> 126.5 BPM"]


@pytest.mark.storage
def test_foreign_key_cascade_deletes_and_diagnostics(
    memory_storage: StudioStorage, tmp_path: Path
) -> None:
    rec_drop = _sample_record(tmp_path, "obsolete_proj")
    rec_keep = _sample_record(tmp_path, "retained_proj")
    memory_storage.upsert_project_record(rec_drop, [{"filename": "obsolete.als", "is_active": True}])
    memory_storage.upsert_project_record(rec_keep, [{"filename": "retained.als", "is_active": True}])

    pid = rec_drop["project_id"]
    bounce_path = tmp_path / "obsolete_demo.wav"
    bounce_path.write_bytes(b"RIFF\x00\x00\x00\x00WAVE")
    memory_storage.replace_project_bounces(
        pid,
        [{"file_path": str(bounce_path), "source_kind": "project_demo", "format": "WAV", "pcm": True}],
    )
    memory_storage.upsert_note(pid, "Arrangement tighten", category="arrangement")
    memory_storage.upsert_marker(pid, "obsolete_demo.wav", 42.0, "Harsh hi-hat", category="mix")
    memory_storage.cache_git_commits(pid, [{"commit_hash": "111122223333", "subject": "init"}])
    with memory_storage.transaction():
        memory_storage._conn.execute(
            "INSERT INTO artwork_thumbs (project_id, mime_type, thumb_blob, source_mtime_ns, updated_at) "
            "VALUES (?, 'image/jpeg', ?, 100, '2026-11-10T00:00:00Z');",
            (pid, sqlite3.Binary(b"\xff\xd8\xff\xd9")),
        )

    removed = memory_storage.delete_missing_projects({rec_keep["project_id"]})
    assert removed == 1
    assert memory_storage.get_project_row(pid) is None
    assert memory_storage.get_project_row(rec_keep["project_id"]) is not None

    for table in ("als_versions", "bounces", "artwork_thumbs", "track_notes", "feedback_markers", "git_commits_cache"):
        cnt = memory_storage._conn.execute(f"SELECT COUNT(*) FROM {table} WHERE project_id = ?;", (pid,)).fetchone()[0]
        assert int(cnt) == 0, f"Expected cascade delete on {table}"

    memory_storage.save_window_layout(WindowLayout(width=320, height=200, x=50, y=60, is_fullscreen=True))
    layout = memory_storage.get_window_layout()
    assert (layout.width, layout.height, layout.x, layout.y, layout.is_fullscreen) == (640, 480, 50, 60, True)

    logger = logging.getLogger("studio_vault.test_diag")
    handler = SQLiteLogHandler(memory_storage)
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        sample_home_path = str(Path.home() / "Documents" / "SecretTrack.als")
        logger.warning("Failed opening %s", sample_home_path)
    finally:
        logger.removeHandler(handler)

    logs = memory_storage.list_logs(level="WARNING")
    assert len(logs) == 1
    assert "~/Documents/SecretTrack.als" in logs[0]["message"]
    assert str(Path.home()) not in logs[0]["message"]
    assert sanitize_log_text(sample_home_path) == "~/Documents/SecretTrack.als"

    stats = memory_storage.vacuum_db()
    assert stats["is_memory"] is True
    assert stats["table_counts"]["projects"] == 1
    assert memory_storage.clear_logs() == 1
