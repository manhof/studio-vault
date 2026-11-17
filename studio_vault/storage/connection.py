"""SQLite WAL connection lifecycle, re-entrant RLock, and savepoint transactions."""

from __future__ import annotations

import os
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from studio_vault.config.paths import default_db_path, expand_path, sanitize_tilde


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def sanitize_log_text(value: str | None) -> str | None:
    """Scrub user home directory prefixes from free-form log or error strings."""
    if value is None:
        return None
    home = str(Path.home())
    if home and home != "/" and home in value:
        return value.replace(home, "~")
    return value


def _is_memory_spec(raw_spec: str) -> bool:
    spec = raw_spec.strip()
    return spec == ":memory:" or spec.startswith("file::memory:") or "mode=memory" in spec


class StorageConnectionBase:
    """Thread-safe SQLite connection manager with WAL pragmas and savepoints."""

    def __init__(self, db_path: str | Path | None = None, read_only: bool = False) -> None:
        self._lock = threading.RLock()
        self._tx_depth = 0
        self._closed = False
        self.read_only = bool(read_only)

        if db_path is None:
            resolved = default_db_path()
            self._is_memory = False
            self._db_path_raw = str(resolved)
        elif _is_memory_spec(str(db_path)):
            self._is_memory = True
            self._db_path_raw = ":memory:"
        else:
            resolved = expand_path(db_path)
            self._is_memory = False
            self._db_path_raw = str(resolved)

        use_uri = str(db_path or "").startswith("file:")
        if not self._is_memory and not use_uri:
            db_file = Path(self._db_path_raw)
            if self.read_only:
                if not db_file.is_file():
                    raise FileNotFoundError(
                        f"Studio Vault database not found: {sanitize_tilde(self._db_path_raw)}"
                    )
            else:
                db_file.parent.mkdir(parents=True, exist_ok=True)

        self._conn = sqlite3.connect(
            str(db_path) if use_uri else self._db_path_raw,
            timeout=30.0,
            isolation_level=None,
            check_same_thread=False,
            uri=use_uri,
        )
        self._conn.row_factory = sqlite3.Row
        self._apply_pragmas()

        if not self._is_memory and not use_uri and not self.read_only:
            self._enforce_permissions(Path(self._db_path_raw))

    @property
    def db_path_tilde(self) -> str:
        """Return tilde-sanitized database path or ':memory:'."""
        if self._is_memory:
            return ":memory:"
        return sanitize_tilde(self._db_path_raw)

    def _apply_pragmas(self) -> None:
        with self._lock:
            if self.read_only:
                self._conn.execute("PRAGMA busy_timeout=5000;")
                self._conn.execute("PRAGMA query_only=ON;")
                return
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA foreign_keys=ON;")
            self._conn.execute("PRAGMA busy_timeout=5000;")
            self._conn.execute("PRAGMA synchronous=NORMAL;")

    @staticmethod
    def _enforce_permissions(db_file: Path) -> None:
        for suffix in ("", "-wal", "-shm"):
            candidate = Path(f"{db_file}{suffix}")
            if candidate.exists():
                try:
                    os.chmod(candidate, 0o600)
                except OSError:
                    pass

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Execute statements atomically under RLock with nested savepoint support."""
        if self.read_only:
            raise sqlite3.OperationalError("attempt to write a readonly database")
        with self._lock:
            depth = self._tx_depth
            sp_name = f"sv_sp_{depth}"
            if depth == 0:
                self._conn.execute("BEGIN IMMEDIATE;")
            else:
                self._conn.execute(f"SAVEPOINT {sp_name};")
            self._tx_depth = depth + 1
            try:
                yield self._conn
            except BaseException:
                self._tx_depth = depth
                if depth == 0:
                    if self._conn.in_transaction:
                        self._conn.execute("ROLLBACK;")
                else:
                    self._conn.execute(f"ROLLBACK TO SAVEPOINT {sp_name};")
                    self._conn.execute(f"RELEASE SAVEPOINT {sp_name};")
                raise
            else:
                self._tx_depth = depth
                if depth == 0:
                    if self._conn.in_transaction:
                        self._conn.execute("COMMIT;")
                else:
                    self._conn.execute(f"RELEASE SAVEPOINT {sp_name};")

    def close(self) -> None:
        """Close underlying SQLite connection safely."""
        with self._lock:
            if not self._closed:
                self._closed = True
                self._conn.close()
