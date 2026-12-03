"""macOS Spotlight (mdfind) Ableton .als discovery service with folder policy rules."""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import threading
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from studio_vault.config.paths import expand_path, sanitize_tilde, write_json_atomic
from studio_vault.config.settings import AppSettings, load_static_defaults
from studio_vault.core.skill_bridge import SkillBridge
from studio_vault.core.watcher_hub import load_ignored_dir_names, resolve_project_dirs
from studio_vault.storage.json_sync import ProjectJsonSync
from studio_vault.types import DiscoveryItemDTO

if TYPE_CHECKING:
    from studio_vault.core.watcher_hub import WatcherHub

logger = logging.getLogger("studio_vault.watcher")

_DEFAULT_IGNORED_FRAGMENTS: tuple[str, ...] = (
    "/.Trash/", "/Library/", "/Backup/", "/Samples/",
    "/Ableton Project Info/", "/node_modules/", "/.git/",
)
_DEFAULT_FALLBACK_DIRS: tuple[str, ...] = ("~/Music", "~/Desktop", "~/Downloads", "~/Documents")


def _load_ignored_fragments(defs: dict[str, Any] | None = None) -> tuple[str, ...]:
    configured = (defs if defs is not None else load_static_defaults()).get("spotlight_ignored_fragments", [])
    merged = {f.lower() for f in _DEFAULT_IGNORED_FRAGMENTS} | {str(x).lower() for x in configured if x}
    return tuple(sorted(merged))


def _clone_directory_apfs(src_dir: Path, dest_dir: Path) -> None:
    """Clone directory tree via APFS Copy-on-Write (`cp -c -R`), falling back to copytree."""
    if dest_dir.exists():
        raise FileExistsError(f"Refusing to overwrite existing destination directory: {sanitize_tilde(dest_dir)}")
    dest_dir.parent.mkdir(parents=True, exist_ok=True)
    res = subprocess.run(
        ["cp", "-c", "-R", str(src_dir), str(dest_dir)],
        capture_output=True, text=True, check=False, timeout=60.0,
    )
    if res.returncode != 0 or not dest_dir.is_dir():
        if dest_dir.exists():
            shutil.rmtree(dest_dir, ignore_errors=True)
        shutil.copytree(src_dir, dest_dir, symlinks=True)


class SpotlightDiscoveryService:
    """Sweeps macOS Spotlight for untracked .als files and applies folder tracking policies."""

    def __init__(
        self, storage: Any, skill_bridge: SkillBridge, bounce_indexer: Any,
        settings_fn: Callable[[], AppSettings], watcher_hub: WatcherHub | None = None,
        on_notice: Callable[[str, str, str, str | None], None] | None = None,
    ) -> None:
        self._storage, self._skill_bridge, self._bounce_indexer = storage, skill_bridge, bounce_indexer
        self._settings_fn, self._watcher_hub, self._on_notice = settings_fn, watcher_hub, on_notice
        defs = load_static_defaults()
        self._ignored_fragments, self._ignored_dirs = _load_ignored_fragments(defs), load_ignored_dir_names()
        self._timeout_sec = float(defs.get("spotlight_timeout_sec", 30.0))
        self._sweep_interval_sec = float(defs.get("spotlight_sweep_interval_sec", 180.0))
        self._warn_threshold = max(1, int(defs.get("spotlight_consecutive_warn_threshold", 3)))
        fb_raw = defs.get("spotlight_fallback_dirs") or list(_DEFAULT_FALLBACK_DIRS)
        self._fallback_dirs_raw = [str(d) for d in fb_raw if d and str(d).strip()]
        self._consecutive_timeouts, self._running = 0, False
        self._lock, self._stop_event = threading.RLock(), threading.Event()
        self._thread: threading.Thread | None = None
        self._search_root: Path | None = None

    def _emit_notice(self, kind: str, title: str, message: str, project_id: str | None = None) -> None:
        if self._on_notice is not None:
            try:
                self._on_notice(kind, title, message, project_id)
            except (OSError, RuntimeError, ValueError, TypeError) as exc:
                logger.debug("Discovery notice callback error: %s", exc)

    def _resolve_mdfind_scopes(self, cfg: AppSettings) -> tuple[list[Path], str]:
        if self._search_root is not None:
            return ([self._search_root] if self._search_root.is_dir() else [], "custom")
        watched = [w for r in cfg.watched_library_dirs if r and str(r).strip() and (w := expand_path(r)).is_dir()]
        if watched:
            return (watched, "watched")
        blocked = (expand_path("~/Library"), expand_path("~/.Trash"))
        fb = [
            p for d in self._fallback_dirs_raw
            if (p := expand_path(d)).is_dir() and not any(p == b or b in p.parents for b in blocked)
        ]
        return (fb, "fallback")

    def _query_mdfind(self, cfg: AppSettings | None = None) -> tuple[list[str], str]:
        scope_dirs, scope_mode = self._resolve_mdfind_scopes(cfg or self._settings_fn())
        if not scope_dirs:
            return ([], scope_mode)
        cmd = ["/usr/bin/mdfind", *[arg for d in scope_dirs for arg in ("-onlyin", str(d))], "kMDItemFSName == '*.als'"]
        scope_label = ", ".join(sanitize_tilde(d) for d in scope_dirs)
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=self._timeout_sec)
            self._consecutive_timeouts = 0
            lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()] if proc.returncode == 0 else []
            return (lines, scope_mode)
        except subprocess.TimeoutExpired as exc:
            self._consecutive_timeouts += 1
            if self._consecutive_timeouts >= self._warn_threshold:
                logger.warning(
                    "Spotlight mdfind timed out (%dx consecutive) in [%s]: %s",
                    self._consecutive_timeouts, scope_label, exc,
                )
            else:
                logger.debug(
                    "Transient Spotlight mdfind timeout (%d/%d) in [%s]: %s",
                    self._consecutive_timeouts, self._warn_threshold, scope_label, exc,
                )
            return ([], scope_mode)
        except (OSError, subprocess.SubprocessError) as exc:
            logger.warning("Spotlight mdfind sweep failed in [%s]: %s", scope_label, exc)
            return ([], scope_mode)

    def _is_ignored_path(
        self, resolved_als: Path, watched_roots: list[Path], *, ignore_watched_roots: bool = True,
    ) -> bool:
        if resolved_als.name.startswith(".") or resolved_als.suffix.lower() != ".als" or not resolved_als.is_file():
            return True
        norm_lower = resolved_als.as_posix().lower()
        if any(frag in norm_lower for frag in self._ignored_fragments):
            return True
        return bool(ignore_watched_roots and any(resolved_als == w or w in resolved_als.parents for w in watched_roots))

    def _tracked_project_dirs(self) -> set[Path]:
        dirs: set[Path] = set()
        for card in self._storage.list_project_cards():
            if card.project_dir_tilde:
                dirs.add(expand_path(card.project_dir_tilde))
            if card.song_folder_tilde:
                dirs.add(expand_path(card.song_folder_tilde))
        return dirs

    @staticmethod
    def _policy_for_parent(parent_dir: Path, cfg: AppSettings) -> str:
        parent_tilde = sanitize_tilde(parent_dir).rstrip("/")
        matched: list[tuple[int, str]] = []
        for raw_prefix, policy in cfg.discovery_folder_rules.items():
            clean_prefix = sanitize_tilde(expand_path(raw_prefix)).rstrip("/")
            if clean_prefix and (parent_tilde == clean_prefix or parent_tilde.startswith(clean_prefix + "/")):
                matched.append((len(clean_prefix), policy))
        if matched:
            return max(matched, key=lambda item: item[0])[1]
        return cfg.spotlight_default_policy if cfg.spotlight_default_policy in ("prompt", "auto_track") else "prompt"

    def _mark_folder_als_state(self, folder: Path, primary_als: Path, state: str) -> None:
        if not self._storage.update_discovery_state(str(primary_als), state):
            self._storage.upsert_discovery_item(str(primary_als), str(folder), detected_via="spotlight", state=state)
        if folder.is_dir():
            for p in folder.rglob("*.als"):
                if not p.name.startswith(".") and p != primary_als:
                    self._storage.update_discovery_state(str(p.resolve()), state)

    def _scaffold_and_ingest(self, song_folder: Path, proj_dir: Path, attach_extra_watch: bool) -> str:
        als_files = sorted(str(p) for p in proj_dir.iterdir() if p.is_file() and p.suffix == ".als" and not p.name.startswith("."))
        _, _, git_dir = resolve_project_dirs(proj_dir, None, self._ignored_dirs)
        if git_dir is None:
            self._skill_bridge.scaffold_new_project(song_folder, proj_dir, als_files)
            git_dir = str(song_folder) if (song_folder / ".git").exists() else (str(proj_dir) if (proj_dir / ".git").exists() else None)
        meta_file = proj_dir / "project.json"
        if not meta_file.is_file():
            self._skill_bridge.sync_project_metadata(proj_dir)
        elif song_folder == proj_dir and proj_dir.parent.name and proj_dir.name != proj_dir.parent.name:
            try:
                payload = json.loads(meta_file.read_text(encoding="utf-8"))
                if isinstance(payload, dict) and payload.get("title") == proj_dir.parent.name:
                    payload["title"] = proj_dir.name[:-8].strip() if proj_dir.name.lower().endswith(" project") else proj_dir.name
                    write_json_atomic(meta_file, payload)
            except (OSError, ValueError):
                pass
        pid = ProjectJsonSync.ingest_project_json(self._storage, str(song_folder), str(proj_dir), git_dir, force=True)
        if self._bounce_indexer is not None:
            self._bounce_indexer.index_project_bounces(pid)
        if attach_extra_watch and self._watcher_hub is not None:
            self._watcher_hub.add_extra_project_dir(song_folder)
        return pid

    def scan_once(self, candidate_paths: list[str] | None = None) -> list[DiscoveryItemDTO]:
        """Run one non-blocking Spotlight sweep and evaluate discovery rules."""
        cfg = self._settings_fn()
        scope_dirs, scope_mode = self._resolve_mdfind_scopes(cfg)
        raw_paths = self._query_mdfind(cfg)[0] if candidate_paths is None else candidate_paths
        if scope_mode == "watched" and hasattr(self._storage, "prune_discovery_inbox"):
            self._storage.prune_discovery_inbox(scope_dirs, self._ignored_fragments)
        watched_roots = [expand_path(r) for r in cfg.watched_library_dirs if r and str(r).strip()]
        ignore_watched = scope_mode != "watched"
        tracked_dirs = self._tracked_project_dirs()
        existing_items = self._storage.list_discovery_items(state=None)
        existing_states = {it.als_path_raw: it.state for it in existing_items}
        seen_proj_dirs = {
            str(p)
            for it in existing_items
            for p in (expand_path(it.parent_dir_tilde), expand_path(it.als_path_raw).parent)
        }

        for raw in sorted(set(raw_paths)):
            als_file = expand_path(raw)
            if self._is_ignored_path(als_file, watched_roots, ignore_watched_roots=ignore_watched):
                continue
            if any(als_file == td or td in als_file.parents for td in tracked_dirs):
                continue
            als_str = str(als_file)
            prev_state = existing_states.get(als_str)
            if prev_state in ("tracked", "ignored"):
                continue

            matched_root = next((r for r in scope_dirs if als_file == r or r in als_file.parents), None) if scope_mode == "watched" else None
            if scope_mode == "watched" and matched_root is None:
                continue
            song_folder, proj_dir, _ = resolve_project_dirs(als_file.parent, matched_root, self._ignored_dirs)
            if self._storage.get_project_by_dir(str(proj_dir)) or self._storage.get_project_by_dir(str(song_folder)):
                tracked_dirs.update((proj_dir, song_folder))
                continue
            if scope_mode == "watched" and (
                (proj_dir / "project.json").is_file() or (song_folder / "project.json").is_file()
                or (song_folder / ".git").exists() or (proj_dir / ".git").exists()
            ):
                tracked_dirs.update((proj_dir, song_folder))
                continue
            if prev_state != "pending" and (str(proj_dir) in seen_proj_dirs or str(song_folder) in seen_proj_dirs):
                continue
            seen_proj_dirs.update((str(proj_dir), str(song_folder)))

            policy = self._policy_for_parent(song_folder, cfg)
            if policy == "ignore":
                self._storage.upsert_discovery_item(als_str, str(song_folder), detected_via="spotlight", state="ignored")
            elif policy == "auto_track":
                try:
                    pid = self._scaffold_and_ingest(song_folder, proj_dir, attach_extra_watch=True)
                    self._mark_folder_als_state(song_folder, als_file, "tracked")
                    tracked_dirs.update((proj_dir, song_folder))
                    self._emit_notice("discovery", "Auto-Tracked Ableton Project", f"Tracking {als_file.stem} in {sanitize_tilde(song_folder)}", pid)
                except (OSError, subprocess.SubprocessError, ValueError, RuntimeError) as exc:
                    logger.warning("Auto-track failed for %s: %s", sanitize_tilde(als_file), exc)
            else:
                dto = self._storage.upsert_discovery_item(als_str, str(song_folder), detected_via="spotlight", state="pending")
                if dto is not None and prev_state != "pending":
                    self._emit_notice("discovery", "Untracked Ableton Project Found", f"Discovered {dto.title_guess} in {dto.parent_dir_tilde}", None)

        return self._storage.list_discovery_items(state="pending")

    def resolve_item(self, als_path: str, action: str, target_library_root: str | None = None) -> dict[str, Any]:
        """Resolve a discovered .als item via ignore, track_in_place, or move_and_track."""
        als_resolved = expand_path(als_path)
        clean_action = (action or "").strip().lower()

        if clean_action == "ignore":
            if not self._storage.update_discovery_state(str(als_resolved), "ignored"):
                self._storage.upsert_discovery_item(str(als_resolved), str(als_resolved.parent), detected_via="spotlight", state="ignored")
            return {"status": "ignored", "als_path": sanitize_tilde(als_resolved)}

        if not als_resolved.is_file():
            raise FileNotFoundError(f"Ableton project file not found: {sanitize_tilde(als_resolved)}")
        song_folder, proj_dir, _ = resolve_project_dirs(als_resolved.parent, None, self._ignored_dirs)

        if clean_action == "track_in_place":
            pid = self._scaffold_and_ingest(song_folder, proj_dir, attach_extra_watch=True)
            self._mark_folder_als_state(song_folder, als_resolved, "tracked")
            return {"status": "tracked", "project_id": pid}

        if clean_action == "move_and_track":
            cfg = self._settings_fn()
            raw_root = target_library_root or (cfg.watched_library_dirs[0] if cfg.watched_library_dirs else "")
            if not raw_root or not str(raw_root).strip():
                raise ValueError("No target library root configured for move_and_track.")
            lib_root = expand_path(raw_root)
            lib_root.mkdir(parents=True, exist_ok=True)

            rel_proj = os.path.relpath(str(proj_dir), str(song_folder))
            rel_als = os.path.relpath(str(als_resolved), str(song_folder))
            dest_song = (lib_root / song_folder.name).resolve()
            if dest_song != song_folder:
                idx = 2
                while dest_song.exists():
                    dest_song = (lib_root / f"{song_folder.name} ({idx})").resolve()
                    idx += 1
                _clone_directory_apfs(song_folder, dest_song)

            if not (dest_song / rel_als).resolve().is_file():
                raise RuntimeError(f"Cloned project verification failed at {sanitize_tilde(dest_song)}")
            dest_proj = (dest_song / rel_proj).resolve()
            watched_roots = {expand_path(r) for r in cfg.watched_library_dirs if r}
            pid = self._scaffold_and_ingest(dest_song, dest_proj, attach_extra_watch=(lib_root not in watched_roots))
            if self._watcher_hub is not None and lib_root in watched_roots:
                self._watcher_hub.reload_roots()
            self._mark_folder_als_state(song_folder, als_resolved, "tracked")
            return {"status": "tracked", "project_id": pid, "dest_dir": sanitize_tilde(dest_song)}

        raise ValueError(f"Unsupported discovery resolution action: {action}")

    def _daemon_loop(self) -> None:
        while self._running and not self._stop_event.is_set():
            if self._settings_fn().spotlight_discovery_enabled:
                try:
                    self.scan_once()
                except (OSError, subprocess.SubprocessError, ValueError, RuntimeError) as exc:
                    logger.warning("Periodic Spotlight discovery error: %s", exc)
            if self._stop_event.wait(self._sweep_interval_sec):
                break

    def start(self) -> None:
        """Start background Spotlight sweep daemon if discovery is enabled."""
        with self._lock:
            if not self._settings_fn().spotlight_discovery_enabled:
                return
            if self._running and self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._running = True
            self._thread = threading.Thread(target=self._daemon_loop, name="studio-vault-spotlight", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        """Stop background Spotlight sweep daemon cleanly."""
        with self._lock:
            self._running, thread, self._thread = False, self._thread, None
            self._stop_event.set()
        if thread is not None and thread.is_alive() and threading.current_thread() is not thread:
            thread.join(timeout=2.0)

    def status(self) -> dict[str, Any]:
        """Return Spotlight discovery configuration and pending inbox summary."""
        cfg = self._settings_fn()
        scope_dirs, scope_mode = self._resolve_mdfind_scopes(cfg)
        with self._lock:
            running = bool(self._running and self._thread is not None and self._thread.is_alive())
        return {
            "enabled": bool(cfg.spotlight_discovery_enabled),
            "running": running,
            "pending_count": len(self._storage.list_discovery_items(state="pending")),
            "default_policy": str(cfg.spotlight_default_policy),
            "scope_mode": scope_mode,
            "scope_dirs": [sanitize_tilde(d) for d in scope_dirs],
            "timeout_sec": self._timeout_sec,
        }
