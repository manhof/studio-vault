"""WatcherHub kqueue atomic inode-swap, ignored-dir pruning, FD teardown, and Spotlight policy tests."""

from __future__ import annotations

import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from studio_vault.config.paths import sanitize_tilde
from studio_vault.config.settings import AppSettings
from studio_vault.core.bounce_indexer import BounceIndexer
from studio_vault.core.skill_bridge import SkillBridge
from studio_vault.core.spotlight_discovery import SpotlightDiscoveryService
from studio_vault.core.watcher_hub import WatcherHub, resolve_project_dirs
from studio_vault.storage import ProjectJsonSync, StudioStorage


@pytest.mark.watcher
def test_resolve_project_dirs_hierarchies(tmp_path: Path) -> None:
    lib_root = tmp_path / "Library"
    song_dir = lib_root / "Deep Horizon"
    proj_dir = song_dir / "Deep Horizon Project"
    (song_dir / "Masters").mkdir(parents=True, exist_ok=True)
    proj_dir.mkdir(parents=True, exist_ok=True)

    # Without .git, sibling Masters/ promotes parent as song_folder
    s_folder, p_folder, g_dir = resolve_project_dirs(proj_dir, lib_root)
    assert (s_folder, p_folder, g_dir) == (song_dir.resolve(), proj_dir.resolve(), None)

    # With .git at song_dir, git_dir resolves to song_dir
    (song_dir / ".git").mkdir()
    s_git, p_git, g_found = resolve_project_dirs(proj_dir, lib_root)
    assert (s_git, p_git, g_found) == (song_dir.resolve(), proj_dir.resolve(), str(song_dir.resolve()))

    # Direct child of library root never climbs into library root itself
    flat_proj = lib_root / "Flat Idea"
    flat_proj.mkdir(parents=True, exist_ok=True)
    assert resolve_project_dirs(flat_proj, lib_root) == (flat_proj.resolve(), flat_proj.resolve(), None)


@pytest.mark.watcher
@pytest.mark.slow
def test_watcher_hub_kqueue_atomic_inode_swap_pruning_and_fd_teardown(
    tmp_path: Path,
    als_writer: Callable[..., Path],
    song_repo_factory: Callable[..., dict[str, Any]],
) -> None:
    store = StudioStorage(tmp_path / "watcher.db")
    lib_root = tmp_path / "library"
    repo = song_repo_factory("Midnight Horizon", bpm=126.0)
    song_dir: Path = repo["song_folder"]
    proj_dir: Path = repo["project_dir"]
    als_path: Path = repo["als_path"]

    # Create ignored subdirectories populated with decoy .als files
    for ignored_sub in ("Backup", "Samples", "Masters", "Demos", "OLD", "Ableton Project Info"):
        als_writer(proj_dir / ignored_sub / f"Decoy_{ignored_sub}.als", tempo=99.0)

    settings = AppSettings(
        watched_library_dirs=[str(lib_root)],
        watcher_debounce_sec=0.06,
        scaffold_debounce_sec=0.06,
        spotlight_discovery_enabled=False,
    )
    bridge = SkillBridge(lambda: settings)
    indexer = BounceIndexer(store, lambda: settings)
    notices: list[tuple[str, str, str, str | None]] = []
    hub = WatcherHub(
        store,
        bridge,
        indexer,
        lambda: settings,
        on_notice=lambda kind, title, msg, pid: notices.append((kind, title, msg, pid)),
    )

    commit_calls: list[Path] = []
    orig_commit_saved = bridge.commit_saved_als

    def _spy_commit(target: str | Path) -> bool:
        p = Path(target)
        commit_calls.append(p)
        committed = orig_commit_saved(p)
        if committed:
            return True
        # Portable fallback if host machine lacks external skill scripts
        _, data = bridge.sync_project_metadata(p.parent)
        data["bpm"] = "130"
        bridge.commit_checkpoint(p.parent, "Atomic save fallback")
        return True

    bridge.commit_saved_als = _spy_commit  # type: ignore[method-assign]
    ProjectJsonSync.ingest_project_json(store, str(song_dir), str(proj_dir), repo["git_dir"])

    try:
        assert hub.start() is True
        st = hub.status()
        assert st["running"] is True
        assert st["watched_fd_count"] > 0

        # Verify ignored directories and decoy .als files are completely pruned from kqueue
        watched_paths = set(hub._watched.keys())
        assert str(als_path.resolve()) in watched_paths
        for ignored_token in ("/Backup", "/Samples", "/Masters", "/Demos", "/OLD", "/.git"):
            assert not any(ignored_token in wp for wp in watched_paths), f"Leaked watch on {ignored_token}"

        # Modifying decoy file inside Backup/ must NOT trigger commit_saved_als
        als_writer(proj_dir / "Backup" / "Decoy_Backup.als", tempo=140.0, atomic=True)
        time.sleep(0.18)
        assert commit_calls == []

        # Atomic os.replace #1: swap inode and update tempo 126 -> 130 BPM
        ino_before = als_path.stat().st_ino
        als_writer(als_path, tempo=130.0, atomic=True)
        ino_swap_1 = als_path.stat().st_ino
        assert ino_swap_1 != ino_before

        deadline = time.monotonic() + 3.0
        while len(commit_calls) < 1 and time.monotonic() < deadline:
            time.sleep(0.04)
        assert len(commit_calls) == 1

        # Verify WatcherHub rebound its vnode watch to the new inode and handles a 2nd atomic swap!
        als_writer(
            als_path,
            tempo=132.0,
            tracks=[
                {"name": "Kick", "type": "AudioTrack", "volume": 0.85, "devices": []},
                {"name": "Lead Arp", "type": "MidiTrack", "volume": 0.8, "devices": [{"tag": "Operator", "name": "Arp"}]},
            ],
            atomic=True,
        )
        ino_swap_2 = als_path.stat().st_ino
        assert ino_swap_2 != ino_swap_1

        deadline = time.monotonic() + 3.0
        while len(commit_calls) < 2 and time.monotonic() < deadline:
            time.sleep(0.04)
        assert len(commit_calls) >= 2
        assert hub._watched[str(als_path.resolve())][1] == ino_swap_2
        assert any(kind == "watcher" and "Auto-Committed" in title for kind, title, _, _ in notices)

        # Drop a brand-new untracked project into watched library root -> auto-scaffold
        new_proj = lib_root / "Fresh Spark" / "Fresh Spark Project"
        als_writer(new_proj / "Fresh Spark.als", tempo=122.0, atomic=True)

        deadline = time.monotonic() + 3.5
        while store.get_project_by_dir(str(new_proj)) is None and time.monotonic() < deadline:
            time.sleep(0.05)

        scaffolded = store.get_project_by_dir(str(new_proj))
        assert scaffolded is not None
        assert (lib_root / "Fresh Spark" / ".git").exists()
    finally:
        hub.stop()
        post = hub.status()
        assert post["running"] is False
        assert post["watched_fd_count"] == 0
        store.close()


@pytest.mark.watcher
def test_spotlight_discovery_filtering_policies_and_resolutions(
    memory_storage: StudioStorage,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    als_writer: Callable[..., Path],
) -> None:
    lib_root = tmp_path / "library"
    lib_root.mkdir(parents=True, exist_ok=True)

    # Candidate 1: inside watched_library_dirs (must be ignored by Spotlight)
    in_watched = als_writer(lib_root / "Already Watched" / "Already Watched.als", tempo=125.0)
    # Candidate 2: inside /Backup/ fragment (must be ignored)
    in_backup = als_writer(tmp_path / "loose" / "SongA" / "Backup" / "SongA [2026].als", tempo=125.0)
    # Candidate 3: folder rule = ignore
    ignored_dir = tmp_path / "scratchpad"
    in_ignored_rule = als_writer(ignored_dir / "Throwaway" / "Throwaway.als", tempo=120.0)
    # Candidate 4: folder rule = auto_track
    autotrack_dir = tmp_path / "collaborations"
    in_autotrack = als_writer(autotrack_dir / "Collab Heater" / "Collab Heater.als", tempo=128.0)
    # Candidate 5 & 6: folder rule = prompt (default)
    prompt_a = als_writer(tmp_path / "downloads" / "Club Weapon" / "Club Weapon_v3.als", tempo=131.0)
    prompt_b = als_writer(tmp_path / "downloads" / "Roaming Sketch" / "Roaming Sketch.als", tempo=118.0)

    mdfind_candidates = [
        str(in_watched),
        str(in_backup),
        str(in_ignored_rule),
        str(in_autotrack),
        str(prompt_a),
        str(prompt_b),
    ]

    # Mock ONLY the /usr/bin/mdfind subprocess boundary; keep real git and APFS cp!
    real_run = subprocess.run

    def _boundary_run(cmd: Any, *args: Any, **kwargs: Any) -> subprocess.CompletedProcess[Any]:
        if isinstance(cmd, (list, tuple)) and cmd and str(cmd[0]) == "/usr/bin/mdfind":
            return subprocess.CompletedProcess(cmd, 0, stdout="\n".join(mdfind_candidates) + "\n", stderr="")
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", _boundary_run)

    settings = AppSettings(
        watched_library_dirs=[str(lib_root)],
        spotlight_discovery_enabled=True,
        spotlight_default_policy="prompt",
        discovery_folder_rules={
            sanitize_tilde(ignored_dir): "ignore",
            sanitize_tilde(autotrack_dir): "auto_track",
        },
    )
    bridge = SkillBridge(lambda: settings)
    indexer = BounceIndexer(memory_storage, lambda: settings)
    hub = WatcherHub(memory_storage, bridge, indexer, lambda: settings)
    notices: list[tuple[str, str]] = []
    svc = SpotlightDiscoveryService(
        memory_storage,
        bridge,
        indexer,
        lambda: settings,
        watcher_hub=hub,
        on_notice=lambda kind, title, _msg, _pid: notices.append((kind, title)),
    )
    svc._search_root = tmp_path

    pending = svc.scan_once()
    pending_paths = {it.als_path_raw for it in pending}
    assert pending_paths == {str(prompt_a.resolve()), str(prompt_b.resolve())}

    weapon_dto = next(it for it in pending if it.als_path_raw == str(prompt_a.resolve()))
    assert weapon_dto.title_guess == "Club Weapon"

    # Verify auto_track scaffolded Git + ingested Collab Heater + attached extra watch dir
    auto_proj = memory_storage.get_project_by_dir(str(in_autotrack.parent))
    assert auto_proj is not None
    assert (in_autotrack.parent / ".git").exists()
    assert sanitize_tilde(in_autotrack.parent) in hub.status()["extra_dirs"]

    # Verify ignore rule recorded item as 'ignored'
    ignored_items = memory_storage.list_discovery_items(state="ignored")
    assert {it.als_path_raw for it in ignored_items} == {str(in_ignored_rule.resolve())}

    # Re-scanning emits zero duplicate pending notices
    notice_count_before = len(notices)
    svc.scan_once()
    assert len(notices) == notice_count_before

    # Resolve prompt_b via track_in_place, and prompt_a via move_and_track (with collision suffix check!)
    (lib_root / "Club Weapon").mkdir(parents=True, exist_ok=True)
    res_place = svc.resolve_item(str(prompt_b), "track_in_place")
    assert res_place["status"] == "tracked"
    assert memory_storage.get_project_row(res_place["project_id"]) is not None

    res_move = svc.resolve_item(str(prompt_a), "move_and_track")
    assert res_move["status"] == "tracked"
    cloned_dest = lib_root / "Club Weapon (2)"
    assert (cloned_dest / "Club Weapon_v3.als").is_file()
    assert (cloned_dest / ".git").exists()

    assert svc.status()["pending_count"] == 0


@pytest.mark.watcher
def test_spotlight_watched_scope_dedup_timeout_backoff_and_bulk_rpcs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, als_writer: Callable[..., Path],
) -> None:
    import logging
    from studio_vault.backend import AppBackend
    from studio_vault.storage.diagnostics import SQLiteLogHandler

    store = StudioStorage(tmp_path / "spot_v041.db")
    handler = SQLiteLogHandler(store, level=logging.WARNING)
    watcher_logger = logging.getLogger("studio_vault.watcher")
    watcher_logger.addHandler(handler)
    watched_dir, archive_dir = tmp_path / "WatchedStudio", tmp_path / "LegacyArchive"
    watched_dir.mkdir(parents=True, exist_ok=True)
    archive_dir.mkdir(parents=True, exist_ok=True)

    tracked_proj = watched_dir / "Tracked Song" / "Tracked Song Project"
    tracked_als = als_writer(tracked_proj / "Tracked Song.als", tempo=126.0)
    (tracked_proj / "project.json").write_text('{"title": "Tracked Song", "status": "wip"}', encoding="utf-8")

    untracked_proj = watched_dir / "New Idea" / "New Idea Project"
    mixes = [als_writer(untracked_proj / fn, tempo=128.0) for fn in ("New Idea.als", "New Idea - Extended Mix.als", "New Idea - Radio Edit.als")]

    stale_als = als_writer(archive_dir / "Old2020" / "Old2020.als", tempo=120.0)
    store.upsert_discovery_item(str(stale_als), str(stale_als.parent), state="pending")

    recorded_cmds: list[tuple[list[str], float]] = []
    mode = {"timeout": False}
    real_run = subprocess.run

    def _mock_mdfind(cmd: Any, *args: Any, **kwargs: Any) -> subprocess.CompletedProcess[Any]:
        if isinstance(cmd, (list, tuple)) and cmd and str(cmd[0]) == "/usr/bin/mdfind":
            recorded_cmds.append(([str(c) for c in cmd], float(kwargs.get("timeout") or 0.0)))
            if mode["timeout"]:
                raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout", 30.0))
            return subprocess.CompletedProcess(cmd, 0, stdout="\n".join(str(p) for p in (tracked_als, *mixes, stale_als)) + "\n", stderr="")
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", _mock_mdfind)
    backend = AppBackend(store, auto_start_background=False)
    try:
        backend.dispatch_rpc("settings_update", {"patch": {"watched_library_dirs": [str(watched_dir)]}})
        items = backend.dispatch_rpc("discovery_scan_now")
        cmd_args, timeout_val = recorded_cmds[-1]
        assert "-onlyin" in cmd_args and str(watched_dir.resolve()) in cmd_args and timeout_val == 30.0
        assert len(items) == 1 and items[0].parent_dir_tilde == sanitize_tilde(untracked_proj.parent.resolve())
        assert backend.dispatch_rpc("watcher_status")["spotlight"]["scope_mode"] == "watched"

        mode["timeout"] = True
        backend.dispatch_rpc("discovery_scan_now")
        backend.dispatch_rpc("discovery_scan_now")
        assert store.list_logs(level="WARNING") == []
        backend.dispatch_rpc("discovery_scan_now")
        assert len(store.list_logs(level="WARNING")) == 1

        ign_res = backend.dispatch_rpc("discovery_ignore_folder", {"folder": str(untracked_proj.parent)})
        assert ign_res["dismissed_count"] == 1 and ign_res["discovery_items"] == []
        extra = als_writer(watched_dir / "Extra Sketch" / "Extra Sketch.als", tempo=124.0)
        store.upsert_discovery_item(str(extra), str(extra.parent), state="pending")
        assert backend.dispatch_rpc("discovery_dismiss_all")["dismissed_count"] == 1

        mode["timeout"] = False
        backend.dispatch_rpc("settings_update", {"patch": {"watched_library_dirs": []}})
        st_fb = backend.dispatch_rpc("watcher_status")["spotlight"]
        assert st_fb["scope_mode"] == "fallback" and not any("/Library" in d or "/.Trash" in d for d in st_fb["scope_dirs"])
    finally:
        watcher_logger.removeHandler(handler)
        backend.shutdown()
        store.close()
