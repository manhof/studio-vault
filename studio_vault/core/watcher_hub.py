"""Multi-root recursive macOS kqueue watcher for Ableton .als saves and project.json sync."""

from __future__ import annotations

import json, logging, os, resource, select, subprocess, threading, time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from studio_vault.config.paths import expand_path, file_sha256, sanitize_tilde, stable_id, write_json_atomic
from studio_vault.config.settings import AppSettings, load_static_defaults
from studio_vault.core.rename_sync import refresh_all_external_bounces, reconcile_als_versions_and_title
from studio_vault.core.skill_bridge import SkillBridge
from studio_vault.storage.json_sync import ProjectJsonSync

logger = logging.getLogger("studio_vault.watcher")
_FALLBACK_IGNORED_DIRS: frozenset[str] = frozenset({".git", "backup", "samples", "masters", "demos", "artwork", "ableton project info", "old", "node_modules", "__pycache__"})
_OS_BOUNDARY_DIRS: frozenset[str] = frozenset({"desktop", "downloads", "documents", "music", "movies", "pictures", "public", "dropbox", "library"})
_VNODE_FFLAGS: int = select.KQ_NOTE_WRITE | select.KQ_NOTE_EXTEND | select.KQ_NOTE_ATTRIB | select.KQ_NOTE_RENAME | select.KQ_NOTE_DELETE


def load_ignored_dir_names() -> frozenset[str]:
    return _FALLBACK_IGNORED_DIRS | {str(it).strip().lower() for it in load_static_defaults().get("watcher_ignored_dirs", []) if it}


def resolve_project_dirs(proj_dir: Path, root_dir: Path | None = None, ignored_lower: frozenset[str] = _FALLBACK_IGNORED_DIRS) -> tuple[Path, Path, str | None]:
    """Resolve (song_folder, proj_dir, git_dir) safely at arbitrary directory depth."""
    proj, root = proj_dir.resolve(), (root_dir.resolve() if root_dir is not None else None)
    is_bound = lambda p: str(p) == "/" or p == Path.home() or (root is not None and p == root) or (p.parent == Path.home() and p.name.lower() in _OS_BOUNDARY_DIRS)
    if (proj / ".git").exists():
        return proj, proj, str(proj)
    for anc in proj.parents:
        if is_bound(anc) or (root is not None and root not in anc.parents):
            break
        if (anc / ".git").exists():
            return anc, proj, str(anc)
    parent = proj.parent
    if parent == proj or is_bound(parent) or (root is not None and root not in proj.parents):
        return proj, proj, None
    if proj.name.lower().endswith(" project"):
        stem = proj.name[:-8].strip().lower()
        if (stem and stem in parent.name.lower()) or any((parent / d).is_dir() for d in ("Masters", "Demos", "Artwork")):
            return parent, proj, None
    if root is not None and parent.parent == root:
        try:
            has_sib = any((s / ".git").exists() or (s / "project.json").is_file() or any(f.suffix == ".als" and not f.name.startswith(".") for f in s.iterdir() if f.is_file()) for s in parent.iterdir() if s != proj and s.is_dir() and not s.name.startswith(".") and s.name.lower() not in ignored_lower)
            return (proj if has_sib else parent), proj, None
        except OSError:
            pass
    return proj, proj, None


def _close_quietly(fd: int | None) -> None:
    try:
        if fd is not None:
            os.close(fd)
    except OSError:
        pass


class WatcherHub:
    """Multi-root macOS kqueue vnode watcher handling atomic Ableton saves and scaffolding."""

    def __init__(self, storage: Any, skill_bridge: SkillBridge, bounce_indexer: Any, settings_fn: Callable[[], AppSettings], on_notice: Callable[[str, str, str, str | None], None] | None = None) -> None:
        self._storage, self._skill_bridge, self._bounce_indexer, self._settings_fn, self._on_notice = storage, skill_bridge, bounce_indexer, settings_fn, on_notice
        self._ignored_lower, self._lock, self._kq, self._thread = load_ignored_dir_names(), threading.RLock(), None, None
        self._running, self._extra_dirs = False, set[str]()
        self._watched, self._fd_to_path = dict[str, tuple[int, int, bool]](), dict[int, str]()
        self._pending_saves, self._pending_meta, self._pending_scaffolds = dict[str, float](), dict[str, float](), dict[str, tuple[float, str]]()
        self._pending_bounces_at: float | None = None

    def _emit_notice(self, kind: str, title: str, message: str, project_id: str | None = None) -> None:
        if self._on_notice is not None:
            try:
                self._on_notice(kind, title, message, project_id)
            except (OSError, RuntimeError, ValueError, TypeError) as exc:
                logger.debug("Watcher notice callback error: %s", exc)

    def _is_ignored_name(self, name: str) -> bool:
        return name.startswith(".") or name.lower() in self._ignored_lower

    def _configured_roots(self) -> list[Path]:
        return list(dict.fromkeys(p for r in self._settings_fn().watched_library_dirs if r and str(r).strip() and (p := expand_path(r)).is_dir()))

    def _ext_bounce_roots(self) -> list[Path]:
        return list(dict.fromkeys(p for r in getattr(self._settings_fn(), "external_bounce_dirs", ()) if r and str(r).strip() and (p := expand_path(r)).is_dir()))

    def _watch_external_bounces(self, base_dir: Path) -> None:
        if not base_dir.is_dir():
            return
        excl = self._ignored_lower | {str(x).strip().lower() for x in getattr(self._settings_fn(), "external_excluded_subdirs", ()) if x}
        for dirpath, dirnames, _ in os.walk(base_dir):
            dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and d.lower() not in excl)
            self._watch_path(str(Path(dirpath).resolve()), is_dir=True)

    def _all_watch_roots(self) -> list[tuple[Path, bool]]:
        lib_roots = self._configured_roots()
        with self._lock:
            extras = sorted(self._extra_dirs)
        return [(r, True) for r in lib_roots] + [(Path(e), False) for e in extras if Path(e).is_dir() and not any(Path(e) == r or r in Path(e).parents for r in lib_roots)]

    def _resolve_for(self, target: Path) -> tuple[Path, Path, str | None, bool, Path | None]:
        root, is_lib = next(((r, lib) for r, lib in self._all_watch_roots() if target == r or r in target.parents), (None, False))
        return (*resolve_project_dirs(target if target.is_dir() else target.parent, root if is_lib else None, self._ignored_lower), is_lib, root)

    @staticmethod
    def _ensure_nofile_limit() -> None:
        try:
            soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
            if soft < (target := 65536 if (hard == resource.RLIM_INFINITY or hard > 65536) else hard):
                try:
                    resource.setrlimit(resource.RLIMIT_NOFILE, (target, hard))
                except (ValueError, OSError):
                    if soft < (fb := 10240 if hard == resource.RLIM_INFINITY else min(10240, hard)):
                        resource.setrlimit(resource.RLIMIT_NOFILE, (fb, hard))
        except (OSError, ValueError) as exc:
            logger.debug("Could not raise RLIMIT_NOFILE: %s", exc)

    def _watch_path(self, path_str: str, is_dir: bool) -> bool:
        with self._lock:
            if self._kq is None or not os.path.exists(path_str):
                return False
            try:
                curr_ino = os.stat(path_str).st_ino
            except OSError:
                return False
            if (ex := self._watched.get(path_str)) is not None and ex[1] == curr_ino:
                return False
            if ex is not None:
                self._unwatch_path(path_str)
            fd: int | None = None
            try:
                fd = os.open(path_str, getattr(os, "O_EVTONLY", os.O_RDONLY))
                self._kq.control([select.kevent(fd, filter=select.KQ_FILTER_VNODE, flags=select.KQ_EV_ADD | select.KQ_EV_CLEAR, fflags=_VNODE_FFLAGS)], 0, 0)
                self._watched[path_str], self._fd_to_path[fd] = (fd, os.fstat(fd).st_ino, is_dir), path_str
                return True
            except OSError as exc:
                _close_quietly(fd)
                logger.debug("Unable to watch %s: %s", sanitize_tilde(path_str), sanitize_tilde(str(exc)))
                return False

    def _unwatch_path(self, path_str: str) -> None:
        with self._lock:
            if (entry := self._watched.pop(path_str, None)) is not None:
                self._fd_to_path.pop(entry[0], None)
                _close_quietly(entry[0])

    def _scan_tree(self, base_dir: Path, initial: bool, now: float) -> None:
        if not base_dir.is_dir():
            return
        for dirpath, dirnames, filenames in os.walk(base_dir):
            dirnames[:] = sorted(d for d in dirnames if not self._is_ignored_name(d))
            curr = Path(dirpath).resolve()
            self._watch_path(str(curr), is_dir=True)
            for fname in sorted(f for f in filenames if not f.startswith(".") and (f.endswith(".als") or f == "project.json")):
                full_str, known = str(curr / fname), str(curr / fname) in self._watched
                if (self._watch_path(full_str, is_dir=False) or not known) and not initial:
                    self._queue_file_event(full_str, now)

    def _queue_file_event(self, full_str: str, now: float) -> None:
        if os.path.basename(full_str) == "project.json" and os.path.isfile(full_str):
            with self._lock:
                self._pending_meta[full_str] = now + 0.15
            return
        if not (als_file := Path(full_str)).is_file() or not full_str.endswith(".als"):
            return
        song_folder, proj_dir, git_dir, is_lib, root = self._resolve_for(als_file)
        rel_parts = als_file.relative_to(root).parts[:-1] if (root is not None and root in als_file.parents) else als_file.parts[1:-1]
        if not any(self._is_ignored_name(part) for part in rel_parts):
            cfg = self._settings_fn()
            with self._lock:
                if git_dir is not None:
                    self._pending_saves[full_str] = now + max(0.05, float(cfg.watcher_debounce_sec))
                elif is_lib:
                    self._pending_scaffolds[str(song_folder)] = (now + max(0.05, float(cfg.scaffold_debounce_sec)), str(proj_dir))

    def _handle_kevent(self, ev: select.kevent, now: float) -> None:
        with self._lock:
            path_str = self._fd_to_path.get(int(ev.ident))
            entry = self._watched.get(path_str or "")
        if not path_str or entry is None:
            return
        removed = bool(ev.fflags & (select.KQ_NOTE_DELETE | select.KQ_NOTE_RENAME))
        if entry[2]:
            p_obj = Path(path_str)
            is_ext = any(p_obj == r or r in p_obj.parents for r in self._ext_bounce_roots())
            if removed and not os.path.isdir(path_str):
                prefix = path_str.rstrip(os.sep) + os.sep
                with self._lock:
                    for p in [k for k in self._watched if k == path_str or k.startswith(prefix)]:
                        self._unwatch_path(p)
            elif is_ext:
                self._watch_external_bounces(p_obj)
            else:
                self._scan_tree(p_obj, initial=False, now=now)
            if is_ext:
                with self._lock:
                    self._pending_bounces_at = now + max(0.2, float(self._settings_fn().watcher_debounce_sec))
            return
        if removed:
            self._unwatch_path(path_str)
        if os.path.isfile(path_str):
            self._watch_path(path_str, is_dir=False)
            self._queue_file_event(path_str, now)

    def _ingest_and_notify(self, song_folder: Path, proj_dir: Path, git_dir: str | None, title: str | None = None, msg: str | None = None) -> None:
        try:
            pid = ProjectJsonSync.ingest_project_json(self._storage, str(song_folder), str(proj_dir), git_dir, force=True)
            if self._bounce_indexer is not None:
                self._bounce_indexer.index_project_bounces(pid)
            if title and msg:
                self._emit_notice("watcher", title, msg, pid)
        except (OSError, subprocess.SubprocessError, ValueError, KeyError, RuntimeError) as exc:
            logger.warning("Watcher SQLite sync failed for %s: %s", sanitize_tilde(proj_dir), sanitize_tilde(str(exc)))

    def _execute_save(self, als_str: str) -> None:
        if not (als_file := Path(als_str)).is_file():
            return
        self._watch_path(als_str, is_dir=False)
        song_folder, proj_dir, git_dir, is_lib, _ = self._resolve_for(als_file)
        if git_dir is None:
            if is_lib:
                with self._lock:
                    self._pending_scaffolds[str(song_folder)] = (time.monotonic() + max(0.05, float(self._settings_fn().scaffold_debounce_sec)), str(proj_dir))
            return
        committed = self._skill_bridge.commit_saved_als(als_file)
        if (meta := proj_dir / "project.json").is_file():
            self._watch_path(str(meta), is_dir=False)
            if not committed:
                try:
                    if isinstance(parsed := json.loads(meta.read_text(encoding="utf-8")), dict) and reconcile_als_versions_and_title(proj_dir, parsed, song_folder=song_folder, prefer_als=als_file.name):
                        write_json_atomic(meta, parsed)
                except (OSError, json.JSONDecodeError, ValueError):
                    pass
        self._ingest_and_notify(song_folder, proj_dir, git_dir, "Auto-Committed Ableton Save" if committed else None, f"Committed changes in {als_file.name} ({sanitize_tilde(proj_dir)})" if committed else None)

    def _execute_scaffold(self, song_str: str, proj_str: str) -> None:
        song_folder, proj_dir = Path(song_str), Path(proj_str)
        if not song_folder.is_dir() or not proj_dir.is_dir() or (song_folder / ".git").exists():
            return
        als_files = sorted(str(p) for p in proj_dir.glob("*.als") if p.is_file() and not p.name.startswith("."))
        if als_files and self._skill_bridge.scaffold_new_project(song_folder, proj_dir, als_files):
            self._scan_tree(song_folder, initial=True, now=time.monotonic())
            self._ingest_and_notify(song_folder, proj_dir, str(song_folder) if (song_folder / ".git").exists() else None, "Initialized New Ableton Repo", f"Auto-scaffolded {sanitize_tilde(song_folder)}")

    def _execute_meta_sync(self, meta_str: str) -> None:
        if not (meta_file := Path(meta_str)).is_file():
            return
        self._watch_path(meta_str, is_dir=False)
        song_folder, proj_resolved, git_dir, _, _ = self._resolve_for(meta_file)
        try:
            if (ex := self._storage.get_project_row(stable_id(str(proj_resolved)))) is not None and (ex.get("meta_mtime_ns") == meta_file.stat().st_mtime_ns or ex.get("meta_sha256") == file_sha256(meta_file)):
                return
        except OSError:
            return
        self._ingest_and_notify(song_folder, proj_resolved, git_dir)

    def _event_loop(self) -> None:
        while self._running and (kq := self._kq) is not None:
            try:
                events = kq.control([], 64, 0.15)
            except (OSError, InterruptedError, ValueError):
                if not self._running:
                    break
                continue
            now = time.monotonic()
            for ev in events:
                self._handle_kevent(ev, now)
            with self._lock:
                scaffolds = [(p, v[1]) for p, v in list(self._pending_scaffolds.items()) if now >= v[0] and self._pending_scaffolds.pop(p, None) is not None]
                saves = [p for p, ts in list(self._pending_saves.items()) if now >= ts and self._pending_saves.pop(p, None) is not None]
                metas = [p for p, ts in list(self._pending_meta.items()) if now >= ts and self._pending_meta.pop(p, None) is not None]
                refresh_bounces = self._pending_bounces_at is not None and now >= self._pending_bounces_at
                if refresh_bounces:
                    self._pending_bounces_at = None
            for parent, proj_d in scaffolds:
                self._execute_scaffold(parent, proj_d)
            for als_p in saves:
                self._execute_save(als_p)
            for meta_p in metas:
                self._execute_meta_sync(meta_p)
            if refresh_bounces and self._bounce_indexer is not None:
                refresh_all_external_bounces(self._storage, self._bounce_indexer)

    def _watch_all_roots_now(self, now: float) -> None:
        for root_path, _ in self._all_watch_roots():
            self._scan_tree(root_path, initial=True, now=now)
        for ext_root in self._ext_bounce_roots():
            self._watch_external_bounces(ext_root)

    def start(self) -> bool:
        with self._lock:
            if self._running and self._thread is not None and self._thread.is_alive():
                return True
            self._ensure_nofile_limit()
            try:
                self._kq = select.kqueue()
            except OSError as exc:
                logger.error("Failed to create kqueue handle: %s", exc)
                return False
            self._running = True
            self._watch_all_roots_now(time.monotonic())
            self._thread = threading.Thread(target=self._event_loop, name="studio-vault-kqueue", daemon=True)
            self._thread.start()
            return True

    def stop(self) -> None:
        with self._lock:
            self._running, thread, self._thread = False, self._thread, None
        if thread is not None and thread.is_alive() and threading.current_thread() is not thread:
            thread.join(timeout=2.0)
        with self._lock:
            for p in list(self._watched.keys()): self._unwatch_path(p)
            try:
                if self._kq is not None: self._kq.close()
            except OSError: pass
            self._kq, self._pending_bounces_at = None, None
            self._pending_saves.clear(), self._pending_scaffolds.clear(), self._pending_meta.clear()

    def reload_roots(self) -> dict[str, Any]:
        active = [*[r for r, _ in self._all_watch_roots()], *self._ext_bounce_roots()]
        with self._lock:
            if self._running and self._kq is not None:
                for w in [w for w in self._watched if not any(Path(w) == r or r in Path(w).parents for r in active)]:
                    self._unwatch_path(w)
                self._watch_all_roots_now(time.monotonic())
        return self.status()

    def add_extra_project_dir(self, project_dir: str | Path) -> None:
        if (resolved := expand_path(project_dir)).is_dir():
            with self._lock:
                self._extra_dirs.add(str(resolved))
                if self._running and self._kq is not None:
                    self._scan_tree(resolved, initial=True, now=time.monotonic())

    def adopt_launchd(self) -> dict[str, Any]:
        if (ld := self._skill_bridge.launchd_status()).get("running") or ld.get("loaded"):
            self._skill_bridge.launchd_stop()
        if not self._running:
            self.start()
        return self.status()

    def status(self) -> dict[str, Any]:
        roots = [sanitize_tilde(r) for r in self._configured_roots()]
        with self._lock:
            return {"running": bool(self._running and self._thread is not None and self._thread.is_alive()), "watched_roots": roots, "extra_dirs": sorted(sanitize_tilde(p) for p in self._extra_dirs), "watched_fd_count": len(self._watched), "pending_saves": len(self._pending_saves), "pending_scaffolds": len(self._pending_scaffolds), "launchd": self._skill_bridge.launchd_status()}
