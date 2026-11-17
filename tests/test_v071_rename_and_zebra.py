"""Integration tests for v0.7.1 rename sync, .als Vxx/lock reconciliation, and external bounce watch."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from studio_vault.backend import AppBackend  # noqa: E402
from studio_vault.config.paths import sanitize_tilde  # noqa: E402
from studio_vault.config.settings import AppSettings  # noqa: E402
from studio_vault.core.bounce_indexer import BounceIndexer  # noqa: E402
from studio_vault.core.rename_sync import (  # noqa: E402
    als_needs_resync,
    extract_previous_titles,
    reconcile_als_versions_and_title,
    refresh_all_external_bounces,
)
from studio_vault.core.skill_bridge import SkillBridge  # noqa: E402
from studio_vault.core.watcher_hub import WatcherHub  # noqa: E402
from studio_vault.storage import ProjectJsonSync, StudioStorage  # noqa: E402


def _make_env(tmp_path: Path, *, lib_dir: Path | None = None, ext_dir: Path | None = None) -> tuple[StudioStorage, AppBackend]:
    storage = StudioStorage(tmp_path / "studio_vault_v071.db")
    storage.save_settings(AppSettings(
        primary_artist="Test Producer",
        ableton_skill_dir=str(tmp_path / "isolated_skill"),
        watched_library_dirs=[str(lib_dir)] if lib_dir else [],
        external_bounce_dirs=[str(ext_dir)] if ext_dir else [],
        watcher_enabled=False,
        spotlight_discovery_enabled=False,
    ))
    return storage, AppBackend(storage, auto_start_background=False)


def _write_project_files(song_dir: Path, proj_dir: Path, meta: dict[str, Any], als_names: tuple[str, ...] = ()) -> None:
    proj_dir.mkdir(parents=True, exist_ok=True)
    for idx, als_name in enumerate(als_names):
        als_path = proj_dir / als_name
        als_path.write_bytes(f"ALS_BYTES_{idx}".encode("ascii"))
        os.utime(als_path, (1_760_000_000 + idx * 10, 1_760_000_000 + idx * 10))
    payload: dict[str, Any] = {
        "schema_version": "2.0.0",
        "title": meta.get("title", song_dir.name),
        "artist": meta.get("artist", "Test Producer"),
        "project_type": meta.get("project_type", "original"),
        "status": meta.get("status", "wip"),
        "als_file": meta.get("als_file", als_names[0] if als_names else ""),
        "versions": dict(meta.get("versions", {})),
        "release": dict(meta.get("release", {})),
        "history": [],
    }
    if "created_at" in meta:
        payload["created_at"] = meta["created_at"]
    (proj_dir / "project.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")


def _seed_project(storage: StudioStorage, base: Path, folder_name: str, meta: dict[str, Any], als_names: tuple[str, ...] = ()) -> tuple[str, Path]:
    song_dir = base / folder_name
    proj_dir = song_dir / f"{folder_name} Project"
    _write_project_files(song_dir, proj_dir, meta, als_names)
    return ProjectJsonSync.ingest_project_json(storage, str(song_dir), str(proj_dir), None, force=True), proj_dir


def _disk_json(proj_dir: Path) -> dict[str, Any]:
    return json.loads((proj_dir / "project.json").read_text(encoding="utf-8"))


def test_vxx_promotion_main_mix_rename_and_explicit_lock(tmp_path: Path) -> None:
    lib_root = tmp_path / "library"
    storage, backend = _make_env(tmp_path, lib_dir=lib_root)
    try:
        song_dir = lib_root / "Old Idea"
        proj_dir = song_dir / "Old Idea Project"
        proj_dir.mkdir(parents=True, exist_ok=True)
        for idx, fname in enumerate(("Old Idea - V2.als", "Old Idea - V7.als", "Old Idea (Radio Edit).als")):
            p = proj_dir / fname
            p.write_bytes(b"ALS_DATA")
            os.utime(p, (1_760_000_010 + idx * 10, 1_760_000_010 + idx * 10))

        data: dict[str, Any] = {
            "title": "Old Idea",
            "artist": "Test Producer",
            "status": "wip",
            "als_file": "Old Idea - V2.als",
            "versions": {"Old Idea - V2.als": {"mix_type": "Main / Original Mix"}},
            "history": [],
        }
        assert als_needs_resync(proj_dir, data) is True
        assert reconcile_als_versions_and_title(proj_dir, data) is True
        assert data["als_file"] == "Old Idea - V7.als"
        assert data["iteration"] == "V7"
        assert data["versions"]["Old Idea - V7.als"]["previous_iterations"] == ["V2"]
        assert data["versions"]["Old Idea (Radio Edit).als"]["mix_type"] == "Radio Edit"
        assert als_needs_resync(proj_dir, data) is False

        new_als = proj_dir / "New Groove.als"
        new_als.write_bytes(b"ALS_NEW")
        os.utime(new_als, (1_760_000_050, 1_760_000_050))
        data["title"] = "New Groove"

        assert als_needs_resync(proj_dir, data) is True
        assert reconcile_als_versions_and_title(proj_dir, data) is True
        assert data["als_file"] == "New Groove.als"
        assert "Old Idea" in data.get("previous_titles", [])
        assert als_needs_resync(proj_dir, data) is False

        (proj_dir / "project.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
        pid = ProjectJsonSync.ingest_project_json(storage, str(song_dir), str(proj_dir), None, force=True)

        act = backend.dispatch_rpc("git_activate_als", {"project_id": pid, "filename": "Old Idea - V2.als"})
        assert act["ok"] is True and act["active_als"] == "Old Idea - V2.als"
        disk_locked = _disk_json(proj_dir)
        assert disk_locked["als_file"] == "Old Idea - V2.als"
        assert disk_locked.get("active_als_locked") is True

        backend.dispatch_rpc("scan_library", {"roots": [str(lib_root)]})
        after_scan = _disk_json(proj_dir)
        assert after_scan["als_file"] == "Old Idea - V2.als"
        assert after_scan.get("active_als_locked") is True
        assert als_needs_resync(proj_dir, after_scan) is False
    finally:
        backend.shutdown()
        storage.close()


def test_title_rename_updates_previous_titles_and_matches_former_bounces(tmp_path: Path, wav_writer: Callable[..., Path]) -> None:
    lib_root, ext_dir = tmp_path / "library", tmp_path / "external_bounces"
    former_dir = ext_dir / "Struggle Bus Groove (Formerly Flash Tune)"
    wav_writer(former_dir / "Artist - Flash Tune.wav", duration_sec=0.1)
    wav_writer(former_dir / "Artist - Flash Tune - 11-14-2026.wav", duration_sec=0.1)
    (former_dir / "Artist - Struggle Bus Groove - 11-17-2026.mp3").write_bytes(b"ID3" + b"\x00" * 64)

    storage, backend = _make_env(tmp_path, lib_dir=lib_root, ext_dir=ext_dir)
    try:
        pid, _ = _seed_project(storage, lib_root, "Flash Tune", {"title": "Flash Tune"}, als_names=("Flash Tune.als",))
        detail = backend.dispatch_rpc("update_project_metadata", {"project_id": pid, "fields": {"title": "Struggle Bus Groove"}})
        assert detail["title"] == "Struggle Bus Groove"
        assert "Flash Tune" in detail["previous_titles"]
        assert len(detail["bounces"]) == 3
        assert {Path(b.file_path_tilde).name for b in detail["bounces"]} == {
            "Artist - Flash Tune.wav",
            "Artist - Flash Tune - 11-14-2026.wav",
            "Artist - Struggle Bus Groove - 11-17-2026.mp3",
        }
        assert len(storage.list_bounces(pid)) == 3
    finally:
        backend.shutdown()
        storage.close()


def test_finder_folder_rename_migrates_sqlite_and_prunes_ghost(tmp_path: Path) -> None:
    lib_root = tmp_path / "library"
    lib_root.mkdir(parents=True, exist_ok=True)
    storage, backend = _make_env(tmp_path, lib_dir=lib_root)
    try:
        old_song = lib_root / "Old Folder"
        old_proj = old_song / "Old Folder Project"
        _write_project_files(old_song, old_proj, {"title": "Demo Track", "created_at": "2026-11-10T10:00:00+00:00"}, als_names=("Demo Track.als",))
        assert backend.scanner.scan_roots()["scanned"] == 1
        old_row = storage.get_project_by_dir(str(old_proj))
        assert old_row is not None
        old_pid = str(old_row["project_id"])

        with storage.transaction():
            storage._conn.execute(
                "INSERT INTO artwork_thumbs (project_id, mime_type, thumb_blob, source_mtime_ns, updated_at) VALUES (?, ?, ?, ?, ?);",
                (old_pid, "image/png", b"PNG_THUMB", 12345, "2026-11-10T10:00:00+00:00"),
            )
            storage._conn.execute(
                "INSERT INTO git_commits_cache (project_id, commit_hash, committed_at, author, subject, body, commit_kind, semantic_diff_json, seq_order) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);",
                (old_pid, "deadbeef1234", "2026-11-10T10:00:00+00:00", "Test Producer", "checkpoint: Init", "", "checkpoint", "[]", 0),
            )

        renamed_song = lib_root / "Renamed Folder"
        old_song.rename(renamed_song)
        recon = backend.scanner.scan_roots()
        assert recon["migrated"] == 1 and recon["pruned"] == 1
        rows = storage.list_raw_project_rows()
        assert len(rows) == 1
        new_pid = str(rows[0]["project_id"])
        assert new_pid != old_pid
        assert "Old Folder" in extract_previous_titles(rows[0])

        for tbl in ("artwork_thumbs", "git_commits_cache"):
            assert storage._conn.execute(f"SELECT COUNT(*) FROM {tbl} WHERE project_id = ?;", (new_pid,)).fetchone()[0] == 1
            assert storage._conn.execute(f"SELECT COUNT(*) FROM {tbl} WHERE project_id = ?;", (old_pid,)).fetchone()[0] == 0

        shutil.rmtree(renamed_song)
        del_recon = backend.scanner.scan_roots()
        assert del_recon["pruned"] == 1 and del_recon["migrated"] == 0
        assert storage.list_raw_project_rows() == []
    finally:
        backend.shutdown()
        storage.close()


def test_rename_project_folder_rpc_and_shared_ep_guard(
    tmp_path: Path, song_repo_factory: Callable[..., dict[str, Any]], wav_writer: Callable[..., Path]
) -> None:
    lib_root = tmp_path / "library"
    lib_root.mkdir(parents=True, exist_ok=True)
    storage, backend = _make_env(tmp_path, lib_dir=lib_root)
    try:
        repo = song_repo_factory("Old Track", status="wip", init_git=True)
        old_song, old_proj = repo["song_folder"], repo["project_dir"]
        wav_writer(old_song / "Demos" / "Old Track Demo.wav", duration_sec=0.1)

        backend.dispatch_rpc("scan_library", {"roots": [str(lib_root)]})
        old_row = storage.get_project_by_dir(str(old_proj))
        assert old_row is not None
        old_pid = str(old_row["project_id"])
        backend.dispatch_rpc("note_save", {"project_id": old_pid, "content": "Tighten sub drop", "category": "mix"})

        res = backend.dispatch_rpc("rename_project_folder", {"project_id": old_pid, "new_title": "New Title"})
        assert res["ok"] is True and res["old_project_id"] == old_pid
        new_pid = res["project_id"]
        assert new_pid != old_pid

        new_song = lib_root / "New Title"
        new_proj = new_song / "New Title Project"
        assert new_song.is_dir() and new_proj.is_dir() and not old_song.exists()
        assert (new_song / ".git").exists()
        commits = subprocess.run(["git", "-C", str(new_song), "log", "--oneline"], capture_output=True, text=True, check=True).stdout.strip().splitlines()
        assert len(commits) >= 2 and storage.get_project_row(old_pid) is None

        detail = res["detail"]
        assert detail["title"] == "New Title"
        assert detail["song_folder_tilde"] == sanitize_tilde(new_song) == res["song_folder_tilde"]
        assert detail["project_dir_tilde"] == sanitize_tilde(new_proj) == res["project_dir_tilde"]
        assert "Old Track" in detail["previous_titles"]
        assert [n.content for n in detail["notes"]] == ["Tighten sub drop"]
        assert [b.display_name for b in detail["bounces"]] == ["Old Track Demo"]

        ep_dir = lib_root / "EP Folder"
        for track in ("Track A", "Track B"):
            _write_project_files(ep_dir, ep_dir / f"{track} Project", {"title": track}, als_names=(f"{track}.als",))
        backend.dispatch_rpc("scan_library", {"roots": [str(lib_root)]})
        row_a = storage.get_project_by_dir(str(ep_dir / "Track A Project"))
        assert row_a is not None
        pid_a = str(row_a["project_id"])
        assert backend.dispatch_rpc("get_project_detail", {"project_id": pid_a})["folder_rename_available"] is False
        with pytest.raises(ValueError):
            backend.dispatch_rpc("rename_project_folder", {"project_id": pid_a, "new_title": "Blocked Rename"})
    finally:
        backend.shutdown()
        storage.close()


@pytest.mark.watcher
def test_watcher_hub_registers_and_refreshes_external_bounce_dirs(
    tmp_path: Path, als_writer: Callable[..., Path], wav_writer: Callable[..., Path]
) -> None:
    lib_root = tmp_path / "library"
    ext_root = tmp_path / "external_bounces"
    nested_ext, excluded_ext = ext_root / "Demo Track", ext_root / "OLD"
    lib_root.mkdir(parents=True, exist_ok=True)
    nested_ext.mkdir(parents=True, exist_ok=True)
    excluded_ext.mkdir(parents=True, exist_ok=True)

    store = StudioStorage(tmp_path / "watcher_ext.db")
    proj_dir = lib_root / "Demo Track" / "Demo Track Project"
    _write_project_files(lib_root / "Demo Track", proj_dir, {"title": "Demo Track", "als_file": "Demo Track.als"})
    als_writer(proj_dir / "Demo Track.als", tempo=126.0)
    pid = ProjectJsonSync.ingest_project_json(store, str(lib_root / "Demo Track"), str(proj_dir), None, force=True)

    settings = AppSettings(
        watched_library_dirs=[str(lib_root)],
        external_bounce_dirs=[str(ext_root)],
        external_excluded_subdirs=["OLD", "Archive"],
        watcher_debounce_sec=0.06,
        spotlight_discovery_enabled=False,
        ableton_skill_dir=str(tmp_path / "isolated_skill"),
    )
    hub = WatcherHub(store, SkillBridge(lambda: settings), BounceIndexer(store, lambda: settings), lambda: settings)
    try:
        assert [p.resolve() for p in hub._ext_bounce_roots()] == [ext_root.resolve()]
        wav_writer(nested_ext / "Demo Track - Direct.wav", duration_sec=0.1)
        assert refresh_all_external_bounces(store, hub._bounce_indexer) == 1
        assert "Demo Track - Direct" in [b.display_name for b in store.list_bounces(pid)]

        assert hub.start() is True
        watched_paths = set(hub._watched.keys())
        assert str(ext_root.resolve()) in watched_paths and str(nested_ext.resolve()) in watched_paths
        assert str(excluded_ext.resolve()) not in watched_paths

        wav_writer(nested_ext / "Demo Track - Live Drop.wav", duration_sec=0.1)
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if "Demo Track - Live Drop" in [b.display_name for b in store.list_bounces(pid)]:
                break
            time.sleep(0.05)
        assert "Demo Track - Live Drop" in [b.display_name for b in store.list_bounces(pid)]
    finally:
        hub.stop()
        assert hub.status()["watched_fd_count"] == 0
        store.close()


def test_case_only_apfs_rename_and_merged_locked_als(tmp_path: Path, als_writer: Callable[..., Path]) -> None:
    lib_root = tmp_path / "library"
    old_song, merged_song = lib_root / "pulse track", lib_root / "pulse track Disc 2"
    old_proj, merged_proj = old_song / "pulse track Project", merged_song / "pulse track Disc 2 Project"
    _write_project_files(old_song, old_proj, {"title": "Pulse Track", "als_file": "Pulse Main.als"}, als_names=("Pulse Main.als",))
    _write_project_files(merged_song, merged_proj, {"title": "Pulse Disc 2"}, als_names=("Bonus Cut.als",))
    als_writer(old_proj / "Pulse Main.als", tempo=126.0); als_writer(merged_proj / "Bonus Cut.als", tempo=126.0)
    storage, backend = _make_env(tmp_path, lib_dir=lib_root)
    try:
        backend.dispatch_rpc("scan_library", {"roots": [str(lib_root)]})
        row_main, row_disc2 = storage.get_project_by_dir(str(old_proj)), storage.get_project_by_dir(str(merged_proj))
        assert row_main is not None and row_disc2 is not None
        backend.dispatch_rpc("merge_duplicate_projects", {"primary_id": row_main["project_id"], "secondary_ids": [row_disc2["project_id"]]})
        ProjectJsonSync.write_project_json(storage, row_main["project_id"], mutator_fn=lambda d: d.update({"als_file": "Bonus Cut.als", "active_als_locked": True}))
        with storage.transaction():
            storage._conn.execute("INSERT OR IGNORE INTO artwork_thumbs (project_id, mime_type, thumb_blob, source_mtime_ns, updated_at) VALUES (?, 'image/jpeg', ?, 1, '2026-11-17T00:00:00Z');", (row_main["project_id"], b"jpg"))
        backend.dispatch_rpc("note_save", {"project_id": row_main["project_id"], "content": "Keep across case rename"})
        hop, new_song = lib_root / "_tmp_case", lib_root / "Pulse Track"
        old_song.rename(hop); hop.rename(new_song)
        (new_song / "pulse track Project").rename(hop2 := new_song / "_tmp_proj"); hop2.rename(new_proj := new_song / "Pulse Track Project")
        scan = backend.dispatch_rpc("scan_library", {"roots": [str(lib_root)]})["scan"]
        assert scan["migrated"] >= 1 and len(storage.list_project_cards()) == 1
        migrated_row = storage.get_project_by_dir(str(new_proj))
        assert migrated_row is not None and migrated_row["als_file"] == "Bonus Cut.als"
        assert [n.content for n in storage.list_notes(migrated_row["project_id"])] == ["Keep across case rename"]
        assert storage._conn.execute("SELECT COUNT(*) FROM artwork_thumbs WHERE project_id = ?;", (migrated_row["project_id"],)).fetchone()[0] == 1
    finally:
        backend.shutdown(); storage.close()
