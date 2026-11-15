"""Bidirectional project.json <-> SQLite sync and debounced GitSyncQueue integration tests."""

from __future__ import annotations

import json
import os
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from studio_vault.storage import GitSyncQueue, ProjectJsonSync, StudioStorage


@pytest.mark.storage
def test_ingest_project_json_legacy_active_version_and_hash_shortcircuit(
    memory_storage: StudioStorage, tmp_path: Path, als_writer: Callable[..., Path]
) -> None:
    song_dir = tmp_path / "library" / "Retro Pulse"
    proj_dir = song_dir / "Retro Pulse Project"
    proj_dir.mkdir(parents=True, exist_ok=True)
    als_writer(proj_dir / "Retro Pulse v3.als", tempo=124.0)

    meta_file = proj_dir / "project.json"
    legacy_payload = {
        "title": "Retro Pulse",
        "artist": "Analog Unit",
        "status": "wip",
        "bpm": "124",
        "scale": "C Minor",
        "active_version": "Retro Pulse v3.als",
        "notes": [{"id": "n_leg_1", "content": "Warm up tape saturation", "category": "session", "pinned": True}],
        "feedback_markers": [
            {
                "id": "m_leg_1",
                "bounce_file": "Demos/Retro Pulse.wav",
                "mix_version": "Original Mix",
                "timestamp_sec": 75.0,
                "content": "Bring clap forward 1.5 dB",
                "category": "mix",
                "resolved": False,
            }
        ],
    }
    meta_file.write_text(json.dumps(legacy_payload, indent=2) + "\n", encoding="utf-8")

    pid = ProjectJsonSync.ingest_project_json(memory_storage, str(song_dir), str(proj_dir), None)
    row = memory_storage.get_project_row(pid)
    assert row is not None
    assert row["als_file"] == "Retro Pulse v3.als"
    assert row["camelot"] == "5A"

    versions = memory_storage.list_als_versions(pid)
    assert len(versions) == 1
    assert versions[0].filename == "Retro Pulse v3.als"
    assert versions[0].is_active is True

    notes = memory_storage.list_notes(pid)
    markers = memory_storage.list_markers(pid)
    assert len(notes) == 1 and notes[0].note_id == "n_leg_1"
    assert len(markers) == 1 and markers[0].marker_id == "m_leg_1" and markers[0].timestamp_fmt == "01:15"

    # Bump mtime without changing file content -> sha256 short-circuit updates meta_mtime_ns only
    memory_storage.update_project_health(pid, "healthy", {"ok": True})
    old_mtime = row["meta_mtime_ns"]
    new_mtime_sec = (old_mtime / 1_000_000_000.0) + 5.0
    os.utime(meta_file, (new_mtime_sec, new_mtime_sec))

    ProjectJsonSync.ingest_project_json(memory_storage, str(song_dir), str(proj_dir), None, force=False)
    row_after = memory_storage.get_project_row(pid)
    assert row_after is not None
    assert row_after["meta_mtime_ns"] != old_mtime
    assert row_after["health_status"] == "healthy"


@pytest.mark.storage
def test_write_project_json_preserves_unknown_keys_and_roundtrips_feedback(
    memory_storage: StudioStorage, song_repo_factory: Callable[..., dict[str, Any]]
) -> None:
    repo = song_repo_factory(
        "Solar Echo",
        status="wip",
        extra_meta={
            "custom_hardware_patch": {"synth": "Prophet-6", "bank": "A4"},
            "unpinned_files": ["Solar Echo Sketch.als"],
        },
    )
    pid = ProjectJsonSync.ingest_project_json(
        memory_storage, str(repo["song_folder"]), str(repo["project_dir"]), repo["git_dir"]
    )

    memory_storage.upsert_note(pid, "Bounce stems at 24-bit 48kHz", category="todo", pinned=True, note_id="n_rt_1")
    memory_storage.upsert_marker(
        pid,
        bounce_file="../Masters/Solar Echo - Original Mix [PRE-MASTER].wav",
        timestamp_sec=128.0,
        content="Check stereo width on pad",
        mix_version="Original Mix",
        category="sound_design",
        resolved=False,
        marker_id="m_rt_1",
    )

    def _mutate(data: dict[str, Any]) -> None:
        data["status"] = "ready to send"
        data["genre"] = "Progressive House"

    written = ProjectJsonSync.write_project_json(
        memory_storage,
        pid,
        mutator_fn=_mutate,
        status_note="Mix approved for promo",
    )

    # Verify unknown top-level keys survived atomic write on disk
    disk_json = json.loads(repo["meta_path"].read_text(encoding="utf-8"))
    assert disk_json["custom_hardware_patch"] == {"synth": "Prophet-6", "bank": "A4"}
    assert disk_json["unpinned_files"] == ["Solar Echo Sketch.als"]
    assert disk_json["status"] == "ready to send"
    assert disk_json["history"][-1]["note"] == "Mix approved for promo"
    assert written["genre"] == "Progressive House"

    # Verify SQLite mtime & sha256 match disk immediately (prevents watcher echo loops)
    updated_row = memory_storage.get_project_row(pid)
    assert updated_row is not None
    assert updated_row["meta_mtime_ns"] == repo["meta_path"].stat().st_mtime_ns

    # Round-trip ingest into a brand-new StudioStorage instance
    fresh_store = StudioStorage(":memory:")
    try:
        pid2 = ProjectJsonSync.ingest_project_json(
            fresh_store, str(repo["song_folder"]), str(repo["project_dir"]), repo["git_dir"]
        )
        rt_notes = fresh_store.list_notes(pid2)
        rt_markers = fresh_store.list_markers(pid2)
        assert len(rt_notes) == 1
        assert rt_notes[0].note_id == "n_rt_1"
        assert rt_notes[0].content == "Bounce stems at 24-bit 48kHz"
        assert rt_notes[0].pinned is True

        assert len(rt_markers) == 1
        assert rt_markers[0].marker_id == "m_rt_1"
        assert rt_markers[0].timestamp_sec == 128.0
        assert rt_markers[0].timestamp_fmt == "02:08"
        assert rt_markers[0].category == "sound_design"
    finally:
        fresh_store.close()


@pytest.mark.storage
def test_write_project_json_bootstraps_missing_file(
    memory_storage: StudioStorage, tmp_path: Path
) -> None:
    proj_dir = tmp_path / "Bootstrap Track"
    proj_dir.mkdir(parents=True, exist_ok=True)
    meta_file = proj_dir / "project.json"
    memory_storage.upsert_project_record(
        {
            "project_id": "pid_boot",
            "song_folder": str(proj_dir),
            "project_dir": str(proj_dir),
            "meta_path": str(meta_file),
            "title": "Bootstrap Track",
            "status": "spark",
            "bpm": 122.0,
            "scale": "G Minor",
        },
        [],
    )
    assert not meta_file.exists()
    ProjectJsonSync.write_project_json(memory_storage, "pid_boot", status_note="Bootstrapped metadata")
    assert meta_file.is_file()
    parsed = json.loads(meta_file.read_text(encoding="utf-8"))
    assert parsed["title"] == "Bootstrap Track"
    assert parsed["history"][-1]["note"] == "Bootstrapped metadata"

    with pytest.raises(KeyError):
        ProjectJsonSync.write_project_json(memory_storage, "nonexistent_pid")


@pytest.mark.storage
@pytest.mark.slow
def test_git_sync_queue_debounce_coalescing_and_shutdown_flush(
    tmp_path: Path, song_repo_factory: Callable[..., dict[str, Any]]
) -> None:
    store = StudioStorage(tmp_path / "sync_queue.db")
    committed_events: list[tuple[str, str]] = []
    queue = GitSyncQueue(
        store,
        debounce_sec=0.06,
        on_committed=lambda pid, chash: committed_events.append((pid, chash)),
    )
    try:
        repo = song_repo_factory("Midnight Horizon", status="wip")
        pid = ProjectJsonSync.ingest_project_json(
            store, str(repo["song_folder"]), str(repo["project_dir"]), repo["git_dir"]
        )

        # Modify notes + write project.json, then schedule two rapid reasons
        store.upsert_note(pid, "Dial in sidechain release", category="session")
        store.upsert_marker(pid, "Demos/Midnight.wav", 62.0, "Check kick punch", category="mix")
        ProjectJsonSync.write_project_json(store, pid)

        queue.schedule(pid, "Added session note")
        queue.schedule(pid, "Added mix marker @01:02")
        queue.schedule(pid, "Added session note")  # Duplicate reason should coalesce

        row_dirty = store.get_project_row(pid)
        assert row_dirty is not None and row_dirty["dirty_git"] is True

        deadline = time.monotonic() + 2.5
        while not committed_events and time.monotonic() < deadline:
            time.sleep(0.03)

        assert len(committed_events) == 1
        committed_pid, commit_sha = committed_events[0]
        assert committed_pid == pid
        assert len(commit_sha) == 40

        row_clean = store.get_project_row(pid)
        assert row_clean is not None and row_clean["dirty_git"] is False

        log_proc = subprocess.run(
            ["git", "-C", str(repo["git_dir"]), "log", "-1", "--format=%an|%ae|%s"],
            capture_output=True,
            text=True,
            check=True,
        )
        assert log_proc.stdout.strip() == (
            "Studio Vault|vault@local|notes(Midnight Horizon): Added session note; Added mix marker @01:02"
        )

        # Flushing again with zero changes returns None cleanly
        assert queue.flush_project(pid) is None

        # Verify shutdown() flushes any pending scheduled update before closing
        store.upsert_note(pid, "Final pre-master check", category="todo")
        ProjectJsonSync.write_project_json(store, pid)
        queue.schedule(pid, "Final shutdown note")
        queue.shutdown()

        subj_proc = subprocess.run(
            ["git", "-C", str(repo["git_dir"]), "log", "-1", "--format=%s"],
            capture_output=True,
            text=True,
            check=True,
        )
        assert subj_proc.stdout.strip() == "notes(Midnight Horizon): Final shutdown note"
    finally:
        queue.shutdown()
        store.close()
