"""FSEvents/kqueue WatcherHub, launchd adoption, and Spotlight discovery RPC mixin."""

from __future__ import annotations

from dataclasses import replace
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

from studio_vault.config.paths import expand_path, sanitize_tilde
from studio_vault.storage.json_sync import ProjectJsonSync
from studio_vault.types import DiscoveryItemDTO

if TYPE_CHECKING:
    from studio_vault.config.settings import AppSettings
    from studio_vault.core import BounceIndexer, LibraryScanner, SkillBridge
    from studio_vault.storage import StudioStorage

logger = logging.getLogger("studio_vault.backend")


def _sanitize_status_dict(payload: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, val in payload.items():
        if isinstance(val, str):
            out[key] = sanitize_tilde(val)
        elif isinstance(val, dict):
            out[key] = _sanitize_status_dict(val)
        elif isinstance(val, (list, tuple)):
            out[key] = [sanitize_tilde(x) if isinstance(x, str) else x for x in val]
        else:
            out[key] = val
    return out


def _sanitize_discovery_items(items: list[DiscoveryItemDTO]) -> list[DiscoveryItemDTO]:
    return [
        replace(
            it,
            als_path_tilde=sanitize_tilde(it.als_path_tilde),
            als_path_raw=sanitize_tilde(it.als_path_raw),
            parent_dir_tilde=sanitize_tilde(it.parent_dir_tilde),
        )
        for it in items
    ]


class WatcherApiMixin:
    """RPC endpoints for live filesystem watching, launchd handoff, and Spotlight .als inbox."""

    storage: StudioStorage
    _settings: AppSettings
    skill_bridge: SkillBridge
    bounce_indexer: BounceIndexer
    scanner: LibraryScanner

    def api_watcher_status(self) -> dict[str, Any]:
        hub = self._ensure_watcher_hub()  # type: ignore[attr-defined]
        spot = self._ensure_spotlight_discovery()  # type: ignore[attr-defined]
        if hub is not None:
            status_obj = _sanitize_status_dict(dict(hub.status()))
        else:
            status_obj = {
                "enabled": bool(self._settings.watcher_enabled),
                "running": False,
                "backend": "unavailable",
                "watched_roots": [sanitize_tilde(r) for r in self._settings.watched_library_dirs],
                "launchd": self.skill_bridge.launchd_status(),
            }
        status_obj.setdefault("enabled", bool(self._settings.watcher_enabled))
        status_obj.setdefault(
            "watched_roots", [sanitize_tilde(r) for r in self._settings.watched_library_dirs]
        )
        status_obj.setdefault("launchd", self.skill_bridge.launchd_status())
        if spot is not None:
            status_obj["spotlight"] = _sanitize_status_dict(dict(spot.status()))
        else:
            status_obj["spotlight"] = {
                "enabled": bool(self._settings.spotlight_discovery_enabled),
                "running": False,
            }
        return status_obj

    def api_watcher_toggle(self, enabled: bool) -> dict[str, Any]:
        self._settings.watcher_enabled = bool(enabled)
        self._settings = self.storage.save_settings(self._settings)
        hub = self._ensure_watcher_hub()  # type: ignore[attr-defined]
        if hub is not None:
            if self._settings.watcher_enabled:
                hub.start()
            else:
                hub.stop()
        return self.api_watcher_status()

    def api_watcher_add_root(self, folder: str) -> dict[str, Any]:
        if not folder or not str(folder).strip():
            raise ValueError("Folder path is required.")
        resolved = expand_path(folder)
        if not resolved.is_dir():
            raise ValueError(f"Folder does not exist: {sanitize_tilde(folder)}")
        tilde_root = sanitize_tilde(resolved)
        if tilde_root not in self._settings.watched_library_dirs:
            self._settings.watched_library_dirs.append(tilde_root)
            self._settings = self.storage.save_settings(self._settings)

        hub = self._ensure_watcher_hub()  # type: ignore[attr-defined]
        if hub is not None:
            hub.reload_roots()
            if self._settings.watcher_enabled:
                hub.start()

        scan_summary = self.scanner.scan_roots([tilde_root], force=False)
        return {
            "watcher": self.api_watcher_status(),
            "scan": scan_summary,
            "settings": self._settings.to_dict(),
            "projects": self.storage.list_project_cards(),
        }

    def api_watcher_remove_root(self, folder: str) -> dict[str, Any]:
        if not folder or not str(folder).strip():
            raise ValueError("Folder path is required.")
        candidates = {sanitize_tilde(folder), sanitize_tilde(expand_path(folder))}
        self._settings.watched_library_dirs = [
            r for r in self._settings.watched_library_dirs if sanitize_tilde(r) not in candidates
        ]
        self._settings = self.storage.save_settings(self._settings)
        hub = self._ensure_watcher_hub()  # type: ignore[attr-defined]
        if hub is not None:
            hub.reload_roots()
        return {
            "watcher": self.api_watcher_status(),
            "settings": self._settings.to_dict(),
        }

    def api_launchd_adopt(self) -> dict[str, Any]:
        hub = self._ensure_watcher_hub()  # type: ignore[attr-defined]
        if hub is not None:
            res = _sanitize_status_dict(dict(hub.adopt_launchd()))
        else:
            stopped = self.skill_bridge.launchd_stop()
            res = {"ok": stopped, "launchd": self.skill_bridge.launchd_status()}
        self._settings.watcher_enabled = True
        self._settings = self.storage.save_settings(self._settings)
        return {**res, "watcher": self.api_watcher_status()}

    def api_discovery_scan_now(self) -> list[DiscoveryItemDTO]:
        spot = self._ensure_spotlight_discovery()  # type: ignore[attr-defined]
        if spot is not None:
            return _sanitize_discovery_items(list(spot.scan_once()))
        return _sanitize_discovery_items(self.storage.list_discovery_items("pending"))

    def api_discovery_list(self, state: str | None = "pending") -> list[DiscoveryItemDTO]:
        clean_state = None if state in ("all", "") else state
        if clean_state == "pending" and self._settings.watched_library_dirs:
            watched = [
                w for r in self._settings.watched_library_dirs
                if r and str(r).strip() and (w := expand_path(r)).is_dir()
            ]
            if watched:
                spot = self._ensure_spotlight_discovery()  # type: ignore[attr-defined]
                frags = spot._ignored_fragments if spot is not None else ()
                self.storage.prune_discovery_inbox(watched, frags)
        return _sanitize_discovery_items(self.storage.list_discovery_items(state=clean_state))

    def api_discovery_ignore_folder(self, folder: str) -> dict[str, Any]:
        if not folder or not str(folder).strip():
            raise ValueError("Folder path is required.")
        resolved = expand_path(folder)
        tilde_folder = sanitize_tilde(resolved).rstrip("/") or "/"
        self._settings.discovery_folder_rules[tilde_folder] = "ignore"
        self._settings = self.storage.save_settings(self._settings)
        dismissed = self.storage.dismiss_pending_discovery(parent_prefix=str(resolved))
        items = self.api_discovery_list("pending")
        return {
            "ok": True,
            "ignored_folder": tilde_folder,
            "dismissed_count": dismissed,
            "settings": self._settings.to_dict(),
            "watcher": self.api_watcher_status(),
            "discovery_items": items,
        }

    def api_discovery_dismiss_all(self) -> dict[str, Any]:
        dismissed = self.storage.dismiss_pending_discovery()
        items = self.api_discovery_list("pending")
        return {
            "ok": True,
            "dismissed_count": dismissed,
            "watcher": self.api_watcher_status(),
            "discovery_items": items,
        }

    def api_discovery_resolve(
        self,
        als_path: str,
        action: str,
        target_library_root: str | None = None,
    ) -> dict[str, Any]:
        raw_action = (action or "").strip().lower()
        norm_action = {"track": "track_in_place", "move": "move_and_track"}.get(
            raw_action, raw_action
        )
        spot = self._ensure_spotlight_discovery()  # type: ignore[attr-defined]
        if spot is not None:
            res = _sanitize_status_dict(
                dict(
                    spot.resolve_item(
                        als_path, norm_action, target_library_root=target_library_root
                    )
                )
            )
            res.setdefault("ok", True)
            return {
                **res,
                "discovery_items": self.api_discovery_list("pending"),
                "projects": self.storage.list_project_cards(),
            }

        if norm_action == "ignore":
            self.storage.update_discovery_state(als_path, "ignored")
            return {
                "ok": True,
                "action": "ignore",
                "discovery_items": self.api_discovery_list("pending"),
                "projects": self.storage.list_project_cards(),
            }
        if norm_action in ("track_in_place", "auto_track"):
            target = expand_path(als_path)
            hier = self.skill_bridge.find_hierarchy(target)
            if not hier or not hier.get("project_dir"):
                raise FileNotFoundError(f"Ableton project not found: {sanitize_tilde(als_path)}")
            proj_dir = Path(str(hier["project_dir"])).resolve()
            song_folder = Path(str(hier.get("parent_folder") or proj_dir)).resolve()
            git_dir = hier.get("git_dir")
            if not git_dir and hier.get("als_files"):
                if self.skill_bridge.scaffold_new_project(song_folder, proj_dir, hier["als_files"]):
                    git_dir = str(song_folder)
            self.skill_bridge.sync_project_metadata(proj_dir)
            pid = ProjectJsonSync.ingest_project_json(
                self.storage, str(song_folder), str(proj_dir), git_dir, force=True
            )
            self.bounce_indexer.index_project_bounces(pid)
            self.storage.update_discovery_state(als_path, "tracked")
            return {
                "ok": True,
                "action": norm_action,
                "project_id": pid,
                "discovery_items": self.api_discovery_list("pending"),
                "projects": self.storage.list_project_cards(),
            }
        raise ValueError(f"Unsupported discovery action: {action}")
