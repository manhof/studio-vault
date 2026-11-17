"""Batch catalog lookup jobs, credential checks, and duplicate track merge/unmerge RPC mixin."""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING, Any

from studio_vault.config.paths import sanitize_tilde
from studio_vault.core.duplicate_merger import (
    find_duplicate_project_groups,
    merge_duplicate_projects,
    unmerge_project_dir,
)
from studio_vault.core.rename_sync import rename_project_folders_on_disk
from studio_vault.core.songstats_mcp import SONGSTATS_OAUTH
from studio_vault.core.store_connectors import test_catalog_credentials
from studio_vault.platform import open_external_url

if TYPE_CHECKING:
    from studio_vault.core import BatchLookupJobManager, BounceIndexer, LookupService, SkillBridge
    from studio_vault.storage import GitSyncQueue, StudioStorage

_NOTICE_FALLBACK_LOCK = threading.Lock()


def _coerce_id_list(raw: Any) -> list[str]:
    if isinstance(raw, str):
        return [item.strip() for item in raw.split(",") if item.strip()]
    if isinstance(raw, (list, tuple, set)):
        return [str(item).strip() for item in raw if item is not None and str(item).strip()]
    return []


class CatalogAndMergeApiMixin:
    """RPC endpoints for background batch catalog lookup jobs, credential test, and duplicate merge/unmerge."""

    storage: StudioStorage
    skill_bridge: SkillBridge
    bounce_indexer: BounceIndexer
    lookup_service: LookupService
    git_queue: GitSyncQueue
    batch_lookup_jobs: BatchLookupJobManager
    watcher_hub: Any | None
    _notified_jobs: dict[str, None]

    def _claim_job_notice(self, job_id: str) -> bool:
        lock = getattr(self, "_lock", None) or _NOTICE_FALLBACK_LOCK
        with lock:
            seen = getattr(self, "_notified_jobs", None)
            if not isinstance(seen, dict):
                seen = {}
                self._notified_jobs = seen
            if job_id in seen:
                return False
            seen[job_id] = None
            if len(seen) > 200:
                seen.pop(next(iter(seen)))
            return True

    def api_batch_lookup_start(
        self,
        dry_run: bool = True,
        include_unreleased: bool = False,
        project_ids: list[str] | str | None = None,
        download_artwork: bool = True,
        fill_smart_link: bool = False,
        overwrite_existing: bool = False,
        repair_polluted: bool = True,
    ) -> dict[str, Any]:
        """Start an asynchronous batch catalog enrichment job and return initial job metadata."""
        if project_ids is None:
            clean_ids: list[str] | None = None
        elif isinstance(project_ids, str) and not project_ids.strip():
            clean_ids = None
        else:
            clean_ids = _coerce_id_list(project_ids)
        return self.batch_lookup_jobs.start_job(
            self.storage,
            self.skill_bridge,
            self.git_queue,
            self.lookup_service,
            dry_run=bool(dry_run),
            include_unreleased=bool(include_unreleased),
            project_ids=clean_ids,
            download_artwork=bool(download_artwork),
            fill_smart_link=bool(fill_smart_link),
            overwrite_existing=bool(overwrite_existing),
            repair_polluted=bool(repair_polluted),
        )

    def api_batch_lookup_status(self, job_id: str) -> dict[str, Any]:
        """Return live progress snapshot for a batch lookup job and emit one completion notice."""
        clean_id = str(job_id or "").strip()
        st = self.batch_lookup_jobs.get_status(clean_id)
        res = st.get("result")
        if (
            not st.get("dry_run")
            and st.get("state") == "completed"
            and isinstance(res, dict)
            and res.get("updated_count")
            and self._claim_job_notice(clean_id)
        ):
            self.push_notice(  # type: ignore[attr-defined]
                "ok",
                "Catalog Enriched",
                f"Applied release metadata to {res['updated_count']} project(s).",
            )
        return st

    def api_batch_lookup_cancel(self, job_id: str) -> dict[str, Any]:
        """Cancel an in-flight batch lookup job and return partial results."""
        return self.batch_lookup_jobs.cancel_job(str(job_id or "").strip())

    def api_catalog_credentials_test(self) -> dict[str, Any]:
        """Verify Keychain Spotify/Odesli credentials without leaking secret values."""
        return test_catalog_credentials()

    def api_songstats_connect_start(self) -> dict[str, Any]:
        """Start Songstats OAuth 2.1 PKCE authorization flow in the default browser."""
        cb = getattr(self, "_native_callbacks", {}).get("open_external_url", open_external_url)
        return SONGSTATS_OAUTH.start_flow(cb)

    def api_songstats_auth_status(self) -> dict[str, Any]:
        """Return non-secret Songstats OAuth flow and Keychain status."""
        return SONGSTATS_OAUTH.status()

    def api_songstats_disconnect(self) -> dict[str, Any]:
        """Cancel active Songstats OAuth flow and remove Songstats Keychain secrets."""
        return SONGSTATS_OAUTH.disconnect()

    def api_find_duplicate_projects(self) -> dict[str, Any]:
        """Scan tracked library projects for duplicate sibling folders."""
        return find_duplicate_project_groups(self.storage)

    def api_merge_duplicate_projects(
        self, primary_id: str, secondary_ids: list[str] | str
    ) -> dict[str, Any]:
        """Non-destructively combine duplicate sibling folders into primary_id."""
        clean_primary = str(primary_id or "").strip()
        sec_list = _coerce_id_list(secondary_ids)
        res = merge_duplicate_projects(
            self.storage, self.bounce_indexer, self.git_queue, clean_primary, sec_list
        )
        row = self.storage.get_project_row(clean_primary)
        title = str(row.get("title") or clean_primary) if row is not None else clean_primary
        merged_n = len(res.get("merged_ids") or sec_list)
        self.push_notice(  # type: ignore[attr-defined]
            "ok",
            "Combined Duplicate Tracks",
            f"Combined {merged_n} duplicate folder(s) into {title}.",
            project_id=clean_primary,
        )
        return {**res, "projects": self.storage.list_project_cards()}

    def api_unmerge_project_dir(self, primary_id: str, merged_dir: str) -> dict[str, Any]:
        """Restore a merged sibling project folder back to its own independent track."""
        clean_primary = str(primary_id or "").strip()
        clean_dir = str(merged_dir or "").strip()
        res = unmerge_project_dir(
            self.storage, self.bounce_indexer, self.git_queue, clean_primary, clean_dir
        )
        restored_dir = str(res.get("restored_dir") or sanitize_tilde(clean_dir))
        self.push_notice(  # type: ignore[attr-defined]
            "info",
            "Restored Merged Folder",
            f"Restored {restored_dir} as an independent track.",
            project_id=clean_primary,
        )
        return {
            **res,
            "detail": self.api_get_project_detail(clean_primary),  # type: ignore[attr-defined]
            "projects": self.storage.list_project_cards(),
        }

    def api_rename_project_folder(
        self, project_id: str, new_title: str | None = None
    ) -> dict[str, Any]:
        """Safely rename a dedicated single-track folder on disk and migrate SQLite/Git state."""
        clean_pid = str(project_id or "").strip()
        res = rename_project_folders_on_disk(
            self.storage,
            self.skill_bridge,
            getattr(self, "watcher_hub", None),
            self.bounce_indexer,
            self.git_queue,
            clean_pid,
            new_title=new_title,
        )
        self._active_project_id = res["project_id"]  # type: ignore[attr-defined]
        self.push_notice(  # type: ignore[attr-defined]
            "ok",
            "Renamed Project Folder",
            f"Renamed folder to {res['song_folder_tilde']}",
            project_id=res["project_id"],
        )
        return {
            **res,
            "detail": self.api_get_project_detail(res["project_id"]),  # type: ignore[attr-defined]
            "projects": self.storage.list_project_cards(),
        }
