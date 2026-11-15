"""Settings, notices polling, SQLite logs/diagnostics, and session close RPC mixin."""

from __future__ import annotations

import threading
from collections import deque
from typing import TYPE_CHECKING, Any

from studio_vault.config.settings import AppSettings
from studio_vault.types import AppNotice

if TYPE_CHECKING:
    from studio_vault.storage import GitSyncQueue, StudioStorage


class SettingsApiMixin:
    """RPC endpoints for user preferences, toast notices, structured logs, DB maintenance, and hub return."""

    storage: StudioStorage
    _settings: AppSettings
    _notices: deque[AppNotice]
    _lock: threading.RLock
    _active_project_id: str | None
    git_queue: GitSyncQueue

    def api_settings_get(self) -> dict[str, Any]:
        if not self._settings.primary_artist:
            self._settings = self.storage.get_settings()
        return self._settings.to_dict()

    settings_get = api_settings_get

    def api_settings_update(
        self, patch: dict[str, Any] | None = None, **extra: Any
    ) -> dict[str, Any]:
        updates = {**extra, **(patch or {})}
        if "primary_artist" in updates and updates["primary_artist"] is None:
            updates["primary_artist"] = ""
        if "primary_artist_aliases" in updates and updates["primary_artist_aliases"] is None:
            updates["primary_artist_aliases"] = []
        prev_watched = list(self._settings.watched_library_dirs)
        prev_watcher_en = bool(self._settings.watcher_enabled)
        prev_spot_en = bool(self._settings.spotlight_discovery_enabled)

        merged = {**self._settings.to_dict(), **updates}
        self._settings = self.storage.save_settings(AppSettings.from_dict(merged))
        self.git_queue.set_debounce_sec(float(self._settings.git_note_debounce_sec))

        hub = self._ensure_watcher_hub()  # type: ignore[attr-defined]
        if hub is not None:
            if self._settings.watcher_enabled != prev_watcher_en:
                if self._settings.watcher_enabled:
                    hub.start()
                else:
                    hub.stop()
            elif self._settings.watched_library_dirs != prev_watched and self._settings.watcher_enabled:
                hub.reload_roots()

        spot = self._ensure_spotlight_discovery()  # type: ignore[attr-defined]
        if spot is not None and self._settings.spotlight_discovery_enabled != prev_spot_en:
            if self._settings.spotlight_discovery_enabled:
                spot.start()
            else:
                spot.stop()

        return self._settings.to_dict()

    def api_poll_notices(self) -> list[AppNotice]:
        with self._lock:
            items = list(self._notices)
            self._notices.clear()
        return items

    def api_logs_list(
        self, limit: int = 200, level: str | None = None
    ) -> list[dict[str, Any]]:
        clean_level = None if level in ("all", "") else level
        return self.storage.list_logs(limit=int(limit), level=clean_level)

    def api_logs_clear(self) -> dict[str, Any]:
        deleted = self.storage.clear_logs()
        return {"ok": True, "deleted": deleted}

    def api_db_diagnostics(self) -> dict[str, Any]:
        return self.storage.db_stats()

    def api_db_vacuum(self) -> dict[str, Any]:
        return self.storage.vacuum_db()

    def api_close_session(self) -> dict[str, Any]:
        """Flush pending debounced project.json Git commits and return to Hub without quitting."""
        flushed = self.git_queue.flush_all()
        self._active_project_id = None
        return {
            "ok": True,
            "flushed_commits": flushed,
            "active_project_id": None,
        }
