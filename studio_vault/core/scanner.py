"""Incremental Ableton library scanner indexing project.json and 3-source bounces."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any, Callable

from studio_vault.config.paths import expand_path, file_sha256, sanitize_tilde, stable_id, write_json_atomic
from studio_vault.core.bounce_indexer import BounceIndexer
from studio_vault.core.rename_sync import (
    _clean_folder_title,
    als_needs_resync,
    reconcile_als_versions_and_title,
    reconcile_moved_or_deleted_projects,
)
from studio_vault.core.skill_bridge import SkillBridge
from studio_vault.storage.json_sync import ProjectJsonSync

logger = logging.getLogger("studio_vault.core")

_SCAN_IGNORED_DIRS: frozenset[str] = frozenset({
    ".git",
    "backup",
    "samples",
    "masters",
    "demos",
    "artwork",
    "ableton project info",
    "old",
    "node_modules",
    "__pycache__",
})


def _resolve_song_and_git_dirs(proj_dir: Path, root_dir: Path, skill_bridge: SkillBridge) -> tuple[Path, str | None]:
    """Determine (song_folder, git_dir) for a discovered project directory."""
    hier = skill_bridge.find_hierarchy(proj_dir)
    git_dir: str | None = hier.get("git_dir") if hier else None
    parent = proj_dir.parent

    if parent != root_dir and root_dir in proj_dir.parents:
        song_folder = parent
    else:
        song_folder = proj_dir

    if not git_dir:
        for cand in (proj_dir, song_folder):
            if (cand / ".git").exists():
                git_dir = str(cand)
                break
    return song_folder, git_dir


def _read_merged_into(proj_dir: Path) -> str:
    meta_file = proj_dir / "project.json"
    if not meta_file.is_file():
        return ""
    try:
        parsed = json.loads(meta_file.read_text(encoding="utf-8"))
        return str(parsed.get("merged_into") or "").strip() if isinstance(parsed, dict) else ""
    except (OSError, json.JSONDecodeError, ValueError):
        return ""


class LibraryScanner:
    """Recursively discovers Ableton projects across watched roots and syncs SQLite."""

    def __init__(self, storage: Any, skill_bridge: SkillBridge, bounce_indexer: BounceIndexer) -> None:
        self._storage = storage
        self._skill_bridge = skill_bridge
        self._bounce_indexer = bounce_indexer

    def scan_roots(
        self,
        roots: list[str] | None = None,
        force: bool = False,
        progress_cb: Callable[[int, int, str], None] | None = None,
    ) -> dict[str, Any]:
        """Discover tracked project.json repos, flag untracked .als folders, and index bounces."""
        configured_roots = roots if roots is not None else self._skill_bridge.settings().watched_library_dirs
        valid_roots: list[Path] = []
        for raw in configured_roots:
            if not raw or not str(raw).strip():
                continue
            resolved = expand_path(raw)
            if resolved.is_dir() and resolved not in valid_roots:
                valid_roots.append(resolved)

        discovered: list[tuple[Path, Path, str | None]] = []
        seen_proj_dirs: set[str] = set()
        untracked_als: list[str] = []

        for root in valid_roots:
            for dirpath, dirnames, filenames in os.walk(root):
                dirnames[:] = sorted(
                    d for d in dirnames if not d.startswith(".") and d.lower() not in _SCAN_IGNORED_DIRS
                )
                curr = Path(dirpath).resolve()
                has_meta = "project.json" in filenames
                als_names = sorted(f for f in filenames if f.endswith(".als") and not f.startswith("."))

                if has_meta:
                    curr_str = str(curr)
                    if curr_str not in seen_proj_dirs:
                        seen_proj_dirs.add(curr_str)
                        song_folder, git_dir = _resolve_song_and_git_dirs(curr, root, self._skill_bridge)
                        discovered.append((song_folder, curr, git_dir))
                    dirnames.clear()
                elif als_names:
                    song_folder, git_dir = _resolve_song_and_git_dirs(curr, root, self._skill_bridge)
                    if git_dir:
                        try:
                            self._skill_bridge.sync_project_metadata(curr)
                            curr_str = str(curr)
                            if curr_str not in seen_proj_dirs:
                                seen_proj_dirs.add(curr_str)
                                discovered.append((song_folder, curr, git_dir))
                        except OSError as exc:
                            logger.warning("Failed syncing metadata in %s: %s", sanitize_tilde(curr), exc)
                    else:
                        first_als = curr / als_names[0]
                        untracked_als.append(sanitize_tilde(first_als))
                        if hasattr(self._storage, "upsert_discovery_item"):
                            self._storage.upsert_discovery_item(
                                str(first_als), str(song_folder), detected_via="manual_scan", state="pending"
                            )
                    dirnames.clear()

        external_map = self._bounce_indexer.scan_external_bounces_map()
        pass1 = [(sf, pd, gd, False) for sf, pd, gd in discovered if not _read_merged_into(pd)]
        pass2 = [(sf, pd, gd, True) for sf, pd, gd in discovered if _read_merged_into(pd)]
        ordered = [*pass1, *pass2]
        total = len(ordered)
        scanned_count = 0
        indexed_pids: set[str] = set()
        pre_sync_shas: dict[str, str] = {}
        single_folder_counts: dict[str, int] = {}
        for sf, _pd, _gd, is_t in ordered:
            if not is_t:
                single_folder_counts[str(sf)] = single_folder_counts.get(str(sf), 0) + 1

        for idx, (song_folder, proj_dir, git_dir, is_tombstone) in enumerate(ordered, 1):
            label = song_folder.name if song_folder != proj_dir else proj_dir.name
            if progress_cb is not None:
                progress_cb(idx, total, label)
            try:
                resynced = False
                meta_file = proj_dir / "project.json"
                is_single = (not is_tombstone) and song_folder not in valid_roots and single_folder_counts.get(str(song_folder), 0) == 1
                if not is_tombstone and meta_file.is_file():
                    try:
                        parsed = json.loads(meta_file.read_text(encoding="utf-8"))
                    except (OSError, json.JSONDecodeError, ValueError):
                        parsed = None
                    if isinstance(parsed, dict) and (
                        als_needs_resync(proj_dir, parsed)
                        or (is_single and (ft := _clean_folder_title(song_folder.name)) and ft.lower() != str(parsed.get("title") or "").strip().lower() and ft.lower() not in {str(x).strip().lower() for x in (parsed.get("previous_titles") or []) if x})
                    ):
                        pre_sync_shas[str(proj_dir)] = file_sha256(meta_file)
                        if reconcile_als_versions_and_title(proj_dir, parsed, single_track_folder=is_single, song_folder=song_folder):
                            write_json_atomic(meta_file, parsed)
                            resynced = True
                expected_pid = stable_id(str(proj_dir))
                pid = ProjectJsonSync.ingest_project_json(
                    self._storage,
                    str(song_folder),
                    str(proj_dir),
                    git_dir,
                    force=(force or is_tombstone or resynced),
                )
                if pid not in indexed_pids:
                    self._bounce_indexer.index_project_bounces(pid, external_map=external_map)
                    indexed_pids.add(pid)
                if not is_tombstone or pid == expected_pid:
                    scanned_count += 1
            except (OSError, ValueError, KeyError) as exc:
                logger.warning("Scan ingest error for %s: %s", sanitize_tilde(proj_dir), exc)

        recon = reconcile_moved_or_deleted_projects(self._storage, valid_roots, seen_proj_dirs, pre_sync_shas=pre_sync_shas)
        for mpid in recon.get("migrated_pids", ()):
            if mpid not in indexed_pids:
                self._bounce_indexer.index_project_bounces(mpid, external_map=external_map)

        return {
            "scanned": scanned_count,
            "roots": [sanitize_tilde(r) for r in valid_roots],
            "untracked": untracked_als,
            "migrated": recon.get("migrated", 0),
            "pruned": recon.get("pruned", 0),
        }
