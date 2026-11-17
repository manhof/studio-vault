"""KV settings store, structured app_logs, DB maintenance, and Spotlight discovery inbox."""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
import traceback as tb_mod
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from studio_vault.config.paths import expand_path, sanitize_tilde
from studio_vault.config.settings import AppSettings, build_seeded_settings
from studio_vault.storage.connection import sanitize_log_text, utc_now_iso
from studio_vault.types import DiscoveryItemDTO, WindowLayout, to_wire

if TYPE_CHECKING:
    from studio_vault.storage import StudioStorage

_DISCOVERY_STATES = frozenset({"pending", "tracked", "ignored"})
_VERSION_SUFFIX_RE = re.compile(r"[-_\s]+[vV]\d+$")
_STAT_TABLES: tuple[str, ...] = (
    "projects", "als_versions", "bounces", "waveform_peaks",
    "track_notes", "feedback_markers", "git_commits_cache", "discovery_inbox", "app_logs",
)


def _guess_title_from_als(als_path: str) -> str:
    stem = Path(als_path).stem.strip()
    cleaned = _VERSION_SUFFIX_RE.sub("", stem).strip()
    return cleaned or stem or "Untitled"


def _row_to_discovery_dto(row: sqlite3.Row) -> DiscoveryItemDTO:
    als_raw = str(row["als_path"])
    parent_raw = str(row["parent_dir"])
    return DiscoveryItemDTO(
        als_path_tilde=sanitize_tilde(als_raw),
        als_path_raw=als_raw,
        parent_dir_tilde=sanitize_tilde(parent_raw),
        title_guess=_guess_title_from_als(als_raw),
        detected_via=str(row["detected_via"]),
        state=str(row["state"]),
        detected_at=str(row["detected_at"]),
    )


class SQLiteLogHandler(logging.Handler):
    """Thread-safe Python logging handler backed by the SQLite app_logs table."""

    def __init__(self, storage: StudioStorage, level: int = logging.INFO) -> None:
        super().__init__(level=level)
        self._storage = storage
        self._local = threading.local()

    def emit(self, record: logging.LogRecord) -> None:
        if getattr(self._local, "in_emit", False):
            return
        self._local.in_emit = True
        try:
            exc_type: str | None = None
            tb_text: str | None = None
            if record.exc_info and record.exc_info[0] is not None:
                exc_type = record.exc_info[0].__name__
                tb_text = "".join(tb_mod.format_exception(*record.exc_info))
            self._storage.log_event(
                level=record.levelname,
                module=record.name,
                message=record.getMessage(),
                exc_type=exc_type,
                tb=tb_text,
            )
        except (sqlite3.Error, OSError, ValueError, TypeError):
            pass
        finally:
            self._local.in_emit = False


class DiagnosticStorageMixin:
    """Mixin for kv_store, settings, layout, app_logs, DB stats, and discovery inbox."""

    _conn: sqlite3.Connection
    _lock: threading.RLock
    _is_memory: bool
    _db_path_raw: str

    def kv_get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            row = self._conn.execute(
                "SELECT value_json FROM kv_store WHERE key = ?;", (str(key),)
            ).fetchone()
        if row is None:
            return default
        try:
            return json.loads(row["value_json"])
        except (json.JSONDecodeError, TypeError, ValueError):
            return default

    def kv_set(self, key: str, value: Any) -> None:
        payload = json.dumps(to_wire(value), ensure_ascii=False)
        with self.transaction():  # type: ignore[attr-defined]
            self._conn.execute(
                "INSERT INTO kv_store (key, value_json, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at;",
                (str(key), payload, utc_now_iso()),
            )

    def get_settings(self) -> AppSettings:
        stored = self.kv_get("settings")
        if isinstance(stored, dict):
            return AppSettings.from_dict(stored)
        seeded = build_seeded_settings()
        if not getattr(self, "read_only", False):
            self.kv_set("settings", seeded.to_dict())
        return seeded

    def save_settings(self, settings: AppSettings) -> AppSettings:
        raw = settings.to_dict() if isinstance(settings, AppSettings) else dict(settings)
        normalized = AppSettings.from_dict(raw)
        self.kv_set("settings", normalized.to_dict())
        return normalized

    def get_window_layout(self) -> WindowLayout:
        raw = self.kv_get("window_layout")
        if not isinstance(raw, dict):
            return WindowLayout()
        try:
            return WindowLayout(
                width=max(640, int(raw.get("width", 1360))),
                height=max(480, int(raw.get("height", 880))),
                x=int(raw["x"]) if raw.get("x") is not None else None,
                y=int(raw["y"]) if raw.get("y") is not None else None,
                is_fullscreen=bool(raw.get("is_fullscreen", False)),
            )
        except (TypeError, ValueError):
            return WindowLayout()

    def save_window_layout(self, layout: WindowLayout) -> None:
        self.kv_set("window_layout", to_wire(layout))

    def log_event(
        self, level: str, module: str, message: str,
        exc_type: str | None = None, tb: str | None = None, context: dict | None = None,
    ) -> None:
        ctx_json = sanitize_log_text(json.dumps(to_wire(context), ensure_ascii=False)) if context is not None else None
        clean_msg, clean_tb = sanitize_log_text(str(message)) or "", sanitize_log_text(tb)
        with self.transaction():  # type: ignore[attr-defined]
            cur = self._conn.execute(
                "INSERT INTO app_logs (created_at, level, module, message, exception_type, traceback, context_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?);",
                (utc_now_iso(), str(level).upper(), str(module), clean_msg, exc_type, clean_tb, ctx_json),
            )
            last_id = cur.lastrowid or 0
        if last_id > 0 and last_id % 250 == 0:
            self.prune_logs()

    def list_logs(self, limit: int = 200, level: str | None = None) -> list[dict[str, Any]]:
        safe_limit = max(1, min(2000, int(limit)))
        cols = "id, created_at, level, module, message, exception_type, traceback, context_json"
        with self._lock:
            if level:
                rows = self._conn.execute(
                    f"SELECT {cols} FROM app_logs WHERE UPPER(level) = UPPER(?) ORDER BY id DESC LIMIT ?;",
                    (str(level).strip(), safe_limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    f"SELECT {cols} FROM app_logs ORDER BY id DESC LIMIT ?;",
                    (safe_limit,),
                ).fetchall()

        results: list[dict[str, Any]] = []
        for row in rows:
            ctx: dict[str, Any] | None = None
            if row["context_json"]:
                try:
                    parsed = json.loads(row["context_json"])
                    ctx = parsed if isinstance(parsed, dict) else None
                except (json.JSONDecodeError, TypeError, ValueError):
                    ctx = None
            results.append({
                "id": int(row["id"]),
                "created_at": str(row["created_at"]),
                "level": str(row["level"]),
                "module": str(row["module"]),
                "message": str(row["message"]),
                "exception_type": row["exception_type"],
                "traceback": row["traceback"],
                "context": ctx,
            })
        return results

    def clear_logs(self) -> int:
        with self.transaction():  # type: ignore[attr-defined]
            cur = self._conn.execute("DELETE FROM app_logs;")
            return int(cur.rowcount if cur.rowcount is not None and cur.rowcount >= 0 else 0)

    def prune_logs(self, max_rows: int = 2000) -> None:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat(timespec="seconds")
        with self.transaction():  # type: ignore[attr-defined]
            self._conn.execute("DELETE FROM app_logs WHERE created_at < ?;", (cutoff,))
            self._conn.execute(
                "DELETE FROM app_logs WHERE id NOT IN (SELECT id FROM app_logs ORDER BY id DESC LIMIT ?);",
                (max(1, int(max_rows)),),
            )

    def db_stats(self) -> dict[str, Any]:
        with self._lock:
            page_count = int(self._conn.execute("PRAGMA page_count;").fetchone()[0])
            page_size = int(self._conn.execute("PRAGMA page_size;").fetchone()[0])
            freelist_count = int(self._conn.execute("PRAGMA freelist_count;").fetchone()[0])
            counts = {
                tbl: int(self._conn.execute(f"SELECT COUNT(*) FROM {tbl};").fetchone()[0])
                for tbl in _STAT_TABLES
            }
        file_bytes, wal_bytes = page_count * page_size, 0
        if not self._is_memory:
            db_file, wal_file = Path(self._db_path_raw), Path(f"{self._db_path_raw}-wal")
            try:
                if db_file.exists():
                    file_bytes = db_file.stat().st_size
                if wal_file.exists():
                    wal_bytes = wal_file.stat().st_size
            except OSError:
                pass
        return {
            "db_path": ":memory:" if self._is_memory else sanitize_tilde(self._db_path_raw),
            "is_memory": self._is_memory,
            "file_size_bytes": file_bytes,
            "wal_size_bytes": wal_bytes,
            "total_size_bytes": file_bytes + wal_bytes,
            "page_count": page_count,
            "page_size": page_size,
            "freelist_count": freelist_count,
            "table_counts": counts,
        }

    def vacuum_db(self) -> dict[str, Any]:
        if getattr(self, "read_only", False):
            raise sqlite3.OperationalError("attempt to write a readonly database")
        with self._lock:
            if not self._is_memory:
                self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
            self._conn.execute("VACUUM;")
        return self.db_stats()

    def upsert_discovery_item(
        self, als_path: str, parent_dir: str, detected_via: str = "spotlight", state: str = "pending",
    ) -> DiscoveryItemDTO | None:
        if not als_path or not str(als_path).strip():
            return None
        norm_state = state if state in _DISCOVERY_STATES else "pending"
        als_resolved = str(expand_path(als_path))
        parent_resolved = str(expand_path(parent_dir)) if parent_dir else str(Path(als_resolved).parent)
        with self.transaction():  # type: ignore[attr-defined]
            existing = self._conn.execute(
                "SELECT * FROM discovery_inbox WHERE als_path = ?;", (als_resolved,)
            ).fetchone()
            if existing is not None and existing["state"] in ("tracked", "ignored") and norm_state == "pending":
                return None
            self._conn.execute(
                "INSERT INTO discovery_inbox (als_path, parent_dir, detected_via, state, detected_at) "
                "VALUES (?, ?, ?, ?, ?) ON CONFLICT(als_path) DO UPDATE SET "
                "parent_dir = excluded.parent_dir, detected_via = excluded.detected_via, "
                "state = excluded.state, detected_at = excluded.detected_at;",
                (als_resolved, parent_resolved, str(detected_via), norm_state, utc_now_iso()),
            )
            row = self._conn.execute("SELECT * FROM discovery_inbox WHERE als_path = ?;", (als_resolved,)).fetchone()
        return _row_to_discovery_dto(row) if row is not None else None

    def list_discovery_items(self, state: str | None = "pending") -> list[DiscoveryItemDTO]:
        with self._lock:
            if state is None:
                rows = self._conn.execute("SELECT * FROM discovery_inbox ORDER BY detected_at DESC;").fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM discovery_inbox WHERE state = ? ORDER BY detected_at DESC;", (str(state),),
                ).fetchall()
        return [_row_to_discovery_dto(r) for r in rows]

    def update_discovery_state(self, als_path: str, state: str) -> bool:
        if state not in _DISCOVERY_STATES:
            raise ValueError(f"Unsupported discovery state: {state}")
        als_resolved = str(expand_path(als_path))
        with self.transaction():  # type: ignore[attr-defined]
            cur = self._conn.execute(
                "UPDATE discovery_inbox SET state = ? WHERE als_path = ? OR als_path = ?;",
                (state, als_resolved, str(als_path)),
            )
            return bool(cur.rowcount and cur.rowcount > 0)

    def prune_discovery_inbox(
        self, allowed_roots: list[Path] | None = None, ignored_fragments: tuple[str, ...] = (),
    ) -> int:
        roots = [expand_path(r) for r in (allowed_roots or [])]
        frags = tuple(f.lower() for f in ignored_fragments if f)
        with self._lock:
            rows = self._conn.execute(
                "SELECT als_path, parent_dir FROM discovery_inbox WHERE state = 'pending' ORDER BY detected_at ASC;"
            ).fetchall()
        to_delete: list[str] = []
        seen_parents: set[str] = set()
        for row in rows:
            als_raw, parent_raw = str(row["als_path"]), str(row["parent_dir"])
            als_file = expand_path(als_raw)
            parent_key = str(expand_path(parent_raw)) if parent_raw else str(als_file.parent)
            outside = bool(roots) and not any(als_file == r or r in als_file.parents for r in roots)
            frag_hit = bool(frags) and any(f in als_file.as_posix().lower() for f in frags)
            if outside or frag_hit or not als_file.is_file() or parent_key in seen_parents:
                to_delete.append(als_raw)
            else:
                seen_parents.add(parent_key)
        if not to_delete:
            return 0
        deleted = 0
        with self.transaction():  # type: ignore[attr-defined]
            for als_raw in to_delete:
                cur = self._conn.execute(
                    "DELETE FROM discovery_inbox WHERE als_path = ? AND state = 'pending';", (als_raw,),
                )
                deleted += int(cur.rowcount or 0)
        return deleted

    def dismiss_pending_discovery(self, parent_prefix: str | None = None) -> int:
        with self.transaction():  # type: ignore[attr-defined]
            if not parent_prefix or not str(parent_prefix).strip():
                cur = self._conn.execute("UPDATE discovery_inbox SET state = 'ignored' WHERE state = 'pending';")
            else:
                base = str(expand_path(parent_prefix)).rstrip("/")
                slash = base + "/"
                plen = len(slash)
                cur = self._conn.execute(
                    "UPDATE discovery_inbox SET state = 'ignored' WHERE state = 'pending' "
                    "AND (parent_dir = ? OR SUBSTR(parent_dir, 1, ?) = ? OR SUBSTR(als_path, 1, ?) = ?);",
                    (base, plen, slash, plen, slash),
                )
            return int(cur.rowcount if cur.rowcount is not None and cur.rowcount >= 0 else 0)
