"""Unified AppBackend composing domain RPC mixins, media path resolvers, and background services."""

from __future__ import annotations

import importlib
import inspect
import logging
import threading
import uuid
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any

from studio_vault.backend.about_and_update_api import AboutAndUpdateApiMixin
from studio_vault.backend.catalog_and_merge_api import CatalogAndMergeApiMixin
from studio_vault.backend.feedback_api import FeedbackApiMixin
from studio_vault.backend.git_api import GitApiMixin
from studio_vault.backend.lyrics_api import LyricsApiMixin
from studio_vault.backend.mix_api import MixApiMixin
from studio_vault.backend.player_api import PlayerApiMixin
from studio_vault.backend.projects_api import ProjectsApiMixin
from studio_vault.backend.promo_api import PromoApiMixin
from studio_vault.backend.settings_api import SettingsApiMixin
from studio_vault.backend.watcher_api import WatcherApiMixin
from studio_vault.config.paths import expand_path, sanitize_tilde
from studio_vault.core import (
    BatchLookupJobManager,
    BounceIndexer,
    DemoExporter,
    DoctorService,
    GitTimelineService,
    LibraryScanner,
    LookupService,
    SkillBridge,
)
from studio_vault.core.batch_lyrics_jobs import BatchLyricsJobManager
from studio_vault.core.updater import UpdateManager
from studio_vault.local_api_runtime import LocalApiController
from studio_vault.platform import open_external_url, open_in_ableton_live, reveal_in_macos_finder
from studio_vault.storage import GitSyncQueue, StudioStorage, utc_now_iso
from studio_vault.types import AppNotice

logger = logging.getLogger("studio_vault.backend")

_COVER_EXTS: tuple[str, ...] = ("jpg", "jpeg", "png", "webp")


class AppBackend(
    AboutAndUpdateApiMixin,
    ProjectsApiMixin,
    FeedbackApiMixin,
    PlayerApiMixin,
    GitApiMixin,
    WatcherApiMixin,
    SettingsApiMixin,
    CatalogAndMergeApiMixin,
    PromoApiMixin,
    MixApiMixin,
    LyricsApiMixin,
):
    """Central RPC dispatcher, media path resolver, and lifecycle coordinator for Studio Vault."""

    def __init__(self, storage: StudioStorage, auto_start_background: bool = True) -> None:
        self.storage = storage
        self._lock = threading.RLock()
        self._settings = storage.get_settings()
        self._notices: deque[AppNotice] = deque(maxlen=200)
        self._notified_jobs: dict[str, None] = {}
        self._active_project_id: str | None = None
        self._scanning: bool = False
        self._closed: bool = False

        self.skill_bridge = SkillBridge(lambda: self._settings)
        self.bounce_indexer = BounceIndexer(storage, lambda: self._settings)
        self.scanner = LibraryScanner(storage, self.skill_bridge, self.bounce_indexer)
        self.git_timeline = GitTimelineService(storage, self.skill_bridge)
        self.doctor_service = DoctorService(storage, self.skill_bridge)
        self.lookup_service = LookupService(storage, self.skill_bridge)
        self.batch_lookup_jobs = BatchLookupJobManager()
        self.batch_lyrics_jobs = BatchLyricsJobManager()
        self.demo_exporter = DemoExporter(storage, lambda: self._settings)
        self.git_queue = GitSyncQueue(
            storage,
            debounce_sec=self._settings.git_note_debounce_sec,
            on_committed=self._on_git_queue_committed,
        )
        self.local_api = LocalApiController(storage, lambda: self._settings, mode="gui")
        self.update_manager = UpdateManager()

        self._native_callbacks: dict[str, Callable[..., Any]] = {
            "open_in_ableton": lambda als_path, ableton_app_path=None: open_in_ableton_live(
                als_path, ableton_app_path or self._settings.ableton_app_path
            ),
            "reveal_in_finder": reveal_in_macos_finder,
            "open_external_url": open_external_url,
        }

        self.watcher_hub: Any | None = None
        self.spotlight_discovery: Any | None = None
        self._ensure_watcher_hub()
        self._ensure_spotlight_discovery()

        if auto_start_background:
            if self._settings.local_api_enabled:
                self.local_api.sync()
            startup = threading.Thread(
                target=self._startup_worker, name="studio-vault-startup", daemon=True
            )
            startup.start()

    def _ensure_watcher_hub(self) -> Any | None:
        if self.watcher_hub is not None:
            return self.watcher_hub
        try:
            mod = importlib.import_module("studio_vault.core.watcher_hub")
            hub_cls = getattr(mod, "WatcherHub", None)
            if hub_cls is not None:
                self.watcher_hub = hub_cls(
                    self.storage,
                    self.skill_bridge,
                    self.bounce_indexer,
                    lambda: self._settings,
                    on_notice=self._handle_service_notice,
                )
        except ImportError:
            logger.debug("WatcherHub module not yet available")
        except (OSError, RuntimeError, TypeError, ValueError) as exc:
            logger.warning("Failed initializing WatcherHub: %s", exc)
        return self.watcher_hub

    def _ensure_spotlight_discovery(self) -> Any | None:
        if self.spotlight_discovery is not None:
            return self.spotlight_discovery
        try:
            mod = importlib.import_module("studio_vault.core.spotlight_discovery")
            spot_cls = getattr(mod, "SpotlightDiscoveryService", None)
            if spot_cls is not None:
                self.spotlight_discovery = spot_cls(
                    self.storage,
                    self.skill_bridge,
                    self.bounce_indexer,
                    lambda: self._settings,
                    watcher_hub=self._ensure_watcher_hub(),
                    on_notice=self._handle_service_notice,
                )
        except ImportError:
            logger.debug("SpotlightDiscoveryService module not yet available")
        except (OSError, RuntimeError, TypeError, ValueError) as exc:
            logger.warning("Failed initializing SpotlightDiscoveryService: %s", exc)
        return self.spotlight_discovery

    def _handle_service_notice(self, *args: Any, **kwargs: Any) -> None:
        if len(args) == 1 and isinstance(args[0], AppNotice):
            n = args[0]
            self.push_notice(n.kind, n.title, n.message, project_id=n.project_id)
            return
        if len(args) == 1 and isinstance(args[0], dict):
            d = args[0]
            self.push_notice(
                str(d.get("kind") or "info"),
                str(d.get("title") or "Notice"),
                str(d.get("message") or ""),
                project_id=d.get("project_id"),
            )
            return
        kind = str(args[0] if len(args) > 0 else kwargs.get("kind", "info"))
        title = str(args[1] if len(args) > 1 else kwargs.get("title", "Studio Vault"))
        message = str(args[2] if len(args) > 2 else kwargs.get("message", ""))
        project_id = args[3] if len(args) > 3 else kwargs.get("project_id")
        self.push_notice(kind, title, message, project_id=project_id)

    def push_notice(
        self, kind: str, title: str, message: str, project_id: str | None = None
    ) -> AppNotice:
        notice = AppNotice(
            notice_id=uuid.uuid4().hex[:12],
            kind=str(kind or "info"),
            title=sanitize_tilde(str(title or "")),
            message=sanitize_tilde(str(message or "")),
            project_id=str(project_id) if project_id else None,
            created_at=utc_now_iso(),
        )
        with self._lock:
            self._notices.append(notice)
        return notice

    def _on_git_queue_committed(self, project_id: str, commit_hash: str) -> None:
        row = self.storage.get_project_row(project_id)
        title = str(row.get("title") or "Project") if row is not None else "Project"
        self.push_notice(
            "sync", "Metadata Committed", f"{title} -> {commit_hash[:7]}", project_id=project_id
        )

    def register_native(self, name: str, fn: Callable[..., Any]) -> None:
        """Register native window callbacks without shadowing domain api_* methods like close_session."""
        clean = str(name or "").strip()
        if not clean or not callable(fn):
            return
        if clean == "close_session" or hasattr(self, f"api_{clean}"):
            return
        self._native_callbacks[clean] = fn

    def dispatch_rpc(self, method: str, params: dict[str, Any] | None = None) -> Any:
        clean_method = str(method or "").strip()
        if not clean_method or clean_method.startswith("_") or "/" in clean_method:
            raise ValueError(f"Invalid RPC method: {method}")

        target = getattr(self, f"api_{clean_method}", None)
        if not callable(target):
            target = self._native_callbacks.get(clean_method)
        if not callable(target):
            raise ValueError(f"Unknown RPC method: {clean_method}")

        raw_params = dict(params or {})
        sig = inspect.signature(target)
        has_var_kw = any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        )
        accepted_names: set[str] = set()
        for param in sig.parameters.values():
            if param.kind in (
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
                inspect.Parameter.KEYWORD_ONLY,
            ):
                accepted_names.add(param.name)
                if param.default is inspect.Parameter.empty and param.name not in raw_params:
                    raise TypeError(
                        f"Missing required parameter '{param.name}' for RPC '{clean_method}'"
                    )

        bound_kwargs = (
            raw_params
            if has_var_kw
            else {k: v for k, v in raw_params.items() if k in accepted_names}
        )
        return target(**bound_kwargs)

    def resolve_audio_path(self, bounce_id: str) -> Path | None:
        if not bounce_id or not str(bounce_id).strip():
            return None
        row = self.storage.get_bounce_row(str(bounce_id).strip())
        if row is None or not row.get("file_path"):
            return None
        path = expand_path(str(row["file_path"]))
        return path if path.is_file() else None

    def resolve_artwork_path(self, project_id: str) -> Path | None:
        if not project_id or not str(project_id).strip():
            return None
        row = self.storage.get_project_row(str(project_id).strip())
        if row is None:
            return None
        proj_dir = Path(str(row["project_dir"])).resolve()
        song_folder = Path(str(row["song_folder"])).resolve()
        art = row.get("artwork")
        if isinstance(art, dict) and art.get("file"):
            raw_file = str(art["file"]).strip()
            for base in (proj_dir, song_folder):
                cand = (
                    expand_path(raw_file)
                    if raw_file.startswith(("~", "/"))
                    else (base / raw_file).resolve()
                )
                if cand.is_file() and cand.suffix.lower().lstrip(".") in _COVER_EXTS:
                    return cand

        for base in (song_folder, proj_dir):
            art_dir = base / "Artwork"
            for ext in _COVER_EXTS:
                cand = art_dir / f"cover.{ext}"
                if cand.is_file() and cand.suffix.lower().lstrip(".") in _COVER_EXTS:
                    return cand
        return None

    def _startup_worker(self) -> None:
        if self._closed:
            return
        self._scanning = True
        try:
            summary = self.scanner.scan_roots(self._settings.watched_library_dirs, force=False)
            if not self._closed and self._settings.watched_library_dirs:
                self.push_notice(
                    "info", "Library Synced", f"Indexed {summary['scanned']} project(s)."
                )
        except (OSError, ValueError, KeyError, RuntimeError) as exc:
            logger.warning("Startup incremental scan error: %s", exc)
        finally:
            self._scanning = False

        if self._closed:
            return
        if self._settings.watcher_enabled:
            hub = self._ensure_watcher_hub()
            if hub is not None:
                try:
                    hub.start()
                except (OSError, RuntimeError, ValueError) as exc:
                    logger.warning("WatcherHub startup error: %s", exc)

        if self._settings.spotlight_discovery_enabled and not self._closed:
            spot = self._ensure_spotlight_discovery()
            if spot is not None:
                try:
                    spot.start()
                except (OSError, RuntimeError, ValueError) as exc:
                    logger.warning("SpotlightDiscoveryService startup error: %s", exc)

        if self._settings.check_for_updates and not self._closed:
            try:
                upd = self.update_manager.check(force=True)
                if upd.get("ok") and upd.get("newer") and upd.get("latest"):
                    self.push_notice("info", "Update Available", f"Studio Vault v{upd['latest']} is available.")
            except (OSError, RuntimeError, ValueError) as exc:
                logger.debug("Startup update check skipped: %s", exc)

    def shutdown(self) -> None:
        self._closed = True
        try:
            self.local_api.stop()
        except (OSError, RuntimeError, ValueError) as exc:
            logger.warning("Local read-only API stop warning: %s", exc)
        if self.spotlight_discovery is not None:
            try:
                self.spotlight_discovery.stop()
            except (OSError, RuntimeError, ValueError) as exc:
                logger.warning("SpotlightDiscoveryService stop warning: %s", exc)
        if self.watcher_hub is not None:
            try:
                self.watcher_hub.stop()
            except (OSError, RuntimeError, ValueError) as exc:
                logger.warning("WatcherHub stop warning: %s", exc)
        self.git_queue.shutdown()


__all__ = ["AppBackend"]
