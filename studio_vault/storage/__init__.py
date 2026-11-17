"""Unified StudioStorage SQLite facade and sync exports."""

from __future__ import annotations

from pathlib import Path

from studio_vault.storage.connection import StorageConnectionBase, sanitize_log_text, utc_now_iso
from studio_vault.storage.diagnostics import DiagnosticStorageMixin, SQLiteLogHandler
from studio_vault.storage.feedback import FeedbackStorageMixin
from studio_vault.storage.json_sync import GitSyncQueue, ProjectJsonSync
from studio_vault.storage.media import MediaStorageMixin
from studio_vault.storage.migrations import LATEST_SCHEMA_VERSION, apply_migrations
from studio_vault.storage.projects import ProjectStorageMixin


class StudioStorage(
    StorageConnectionBase,
    DiagnosticStorageMixin,
    ProjectStorageMixin,
    FeedbackStorageMixin,
    MediaStorageMixin,
):
    """Thread-safe SQLite WAL repository composing all Studio Vault domain mixins."""

    def __init__(self, db_path: str | Path | None = None, read_only: bool = False) -> None:
        super().__init__(db_path=db_path, read_only=read_only)
        if self.read_only:
            with self._lock:
                row = self._conn.execute("PRAGMA user_version;").fetchone()
            self.schema_version = int(row[0]) if row else 0
            return
        self.schema_version = apply_migrations(self._conn, self._lock)
        if not self._is_memory and not str(db_path or "").startswith("file:"):
            self._enforce_permissions(Path(self._db_path_raw))


__all__ = [
    "GitSyncQueue",
    "LATEST_SCHEMA_VERSION",
    "ProjectJsonSync",
    "SQLiteLogHandler",
    "StudioStorage",
    "apply_migrations",
    "sanitize_log_text",
    "utc_now_iso",
]
