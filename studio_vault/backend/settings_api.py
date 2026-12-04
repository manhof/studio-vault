"""Settings, notices polling, SQLite logs/diagnostics, and session close RPC mixin."""

from __future__ import annotations

import secrets
import subprocess
import threading
from collections import deque
from typing import TYPE_CHECKING, Any

from studio_vault.config.paths import bundle_dir, sanitize_tilde
from studio_vault.config.settings import AppSettings
from studio_vault.config.statuses import effective_status_lifecycle, reassign_deleted_status
from studio_vault.core.songstats_mcp import SONGSTATS_OAUTH
from studio_vault.core.songstats_rest import songstats_connection_info
from studio_vault.core.store_connectors import KeychainSecrets
from studio_vault.local_api import resolve_local_api_token
from studio_vault.local_api_runtime import LocalApiController
from studio_vault.platform import open_external_url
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
    local_api: LocalApiController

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
        prev_api = (
            bool(self._settings.local_api_enabled),
            int(self._settings.local_api_port),
            bool(self._settings.local_api_require_token),
        )

        merged = {**self._settings.to_dict(), **updates}
        if "status_lifecycle" in updates and "status_colors" not in updates:
            merged["status_colors"] = {}
        self._settings = self.storage.save_settings(AppSettings.from_dict(merged))
        self.git_queue.set_debounce_sec(float(self._settings.git_note_debounce_sec))

        one_time_token = ""
        if self._settings.local_api_require_token and not resolve_local_api_token():
            one_time_token = secrets.token_urlsafe(32)
            KeychainSecrets.set_secret("local_api_token", one_time_token)

        cur_api = (
            bool(self._settings.local_api_enabled),
            int(self._settings.local_api_port),
            bool(self._settings.local_api_require_token),
        )
        if hasattr(self, "local_api") and (cur_api != prev_api or self.local_api.is_running):
            self.local_api.sync()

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

        result = self._settings.to_dict()
        if one_time_token:
            result["local_api_one_time_token"] = one_time_token
        return result

    def api_local_api_status(self) -> dict[str, Any]:
        return self.local_api.status()

    def api_local_api_token_rotate(self) -> dict[str, Any]:
        tok = secrets.token_urlsafe(32)
        KeychainSecrets.set_secret("local_api_token", tok)
        if hasattr(self, "local_api") and self.local_api.is_running:
            self.local_api.sync()
        return {"ok": True, "token": tok, **self.local_api.status()}

    def api_local_api_token_clear(self) -> dict[str, Any]:
        KeychainSecrets.delete_secret("local_api_token")
        if self._settings.local_api_require_token:
            merged = {**self._settings.to_dict(), "local_api_require_token": False}
            self._settings = self.storage.save_settings(AppSettings.from_dict(merged))
        if hasattr(self, "local_api") and self.local_api.is_running:
            self.local_api.sync()
        return {"ok": True, **self.local_api.status()}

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

    def api_open_external_url(self, url: str) -> dict[str, Any]:
        clean = str(url or "").strip()
        cb = getattr(self, "_native_callbacks", {}).get("open_external_url", open_external_url)
        ok = bool(cb(clean)) if clean else False
        return {"ok": ok, "url": clean}

    def api_catalog_credentials_status(self) -> dict[str, bool]:
        return KeychainSecrets.credentials_status()

    def api_catalog_credentials_save(
        self,
        spotify_client_id: str = "",
        spotify_client_secret: str = "",
        odesli_api_key: str = "",
        songstats_api_key: str = "",
    ) -> dict[str, Any]:
        for acct, raw_val in (
            ("spotify_client_id", spotify_client_id),
            ("spotify_client_secret", spotify_client_secret),
            ("odesli_api_key", odesli_api_key),
            ("songstats_api_key", songstats_api_key),
        ):
            if str(raw_val or "").strip():
                KeychainSecrets.set_secret(acct, str(raw_val))
        return {"ok": True, **KeychainSecrets.credentials_status()}

    def api_catalog_credentials_clear(self, provider: str = "all") -> dict[str, Any]:
        prov = str(provider or "all").strip().lower()
        if prov not in ("all", "spotify", "odesli", "songlink", "song.link", "songstats"):
            raise ValueError(f"Unsupported credential provider: {provider}")
        if prov in ("all", "spotify"):
            KeychainSecrets.delete_secret("spotify_client_id")
            KeychainSecrets.delete_secret("spotify_client_secret")
        if prov in ("all", "odesli", "songlink", "song.link"):
            KeychainSecrets.delete_secret("odesli_api_key")
        if prov in ("all", "songstats"):
            SONGSTATS_OAUTH.disconnect()
        return {"ok": True, "provider": prov, **KeychainSecrets.credentials_status()}

    def api_songstats_connection_info(self) -> dict[str, Any]:
        """Return non-secret Songstats Account Login & API Key status for Settings UI."""
        return songstats_connection_info()

    def api_status_delete_reassign(
        self,
        deleted_key: str,
        reassign_to: str,
        status_lifecycle: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Safely reassign all projects on deleted_key to reassign_to and update status_lifecycle."""
        del_k = str(deleted_key or "").strip()
        tgt_k = str(reassign_to or "").strip()
        if not del_k or not tgt_k or del_k.lower() == tgt_k.lower():
            raise ValueError("Choose a different status to move existing tracks into.")
        source_list = (
            [dict(x) for x in status_lifecycle if isinstance(x, dict)]
            if status_lifecycle is not None
            else [dict(x) for x in effective_status_lifecycle(self._settings)]
        )
        filtered = [x for x in source_list if str(x.get("key") or "").strip().lower() != del_k.lower()]
        if not filtered:
            raise ValueError("At least one status stage must remain.")
        merged = {**self._settings.to_dict(), "status_lifecycle": filtered, "status_colors": {}}
        next_settings = AppSettings.from_dict(merged)
        active = effective_status_lifecycle(next_settings)
        tgt_match = next((s["key"] for s in active if s["key"].lower() == tgt_k.lower()), None)
        if not tgt_match:
            raise ValueError(f"Target status not found: {reassign_to}")
        self._settings = self.storage.save_settings(next_settings)
        moved = reassign_deleted_status(
            self.storage, self.git_queue, self.skill_bridge, del_k, tgt_match, settings=self._settings,
        )
        return {
            "ok": True,
            "moved_count": moved,
            "settings": self._settings.to_dict(),
            "projects": self.storage.list_project_cards(),
        }

    def api_open_user_guide_pdf(self) -> dict[str, Any]:
        """Open the bundled searchable Studio Vault User Guide PDF in macOS Preview."""
        base = bundle_dir()
        cands = (
            base / "docs" / "Studio-Vault-User-Guide.pdf",
            base.parent / "docs" / "Studio-Vault-User-Guide.pdf",
        )
        pdf_path = next((p for p in cands if p.is_file()), None)
        if pdf_path is None:
            raise FileNotFoundError("User Guide PDF not found in this Studio Vault installation.")
        res = subprocess.run(["/usr/bin/open", str(pdf_path)], capture_output=True, check=False)
        if res.returncode != 0:
            raise RuntimeError("macOS could not open Studio-Vault-User-Guide.pdf.")
        return {"ok": True, "path_tilde": sanitize_tilde(pdf_path)}
