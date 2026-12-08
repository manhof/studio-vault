"""Idempotent SQLite schema migrations for Studio Vault."""

from __future__ import annotations

import sqlite3
import threading

from studio_vault.storage.connection import utc_now_iso

LATEST_SCHEMA_VERSION = 5

_MIGRATION_V1_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS schema_versions (
        version INTEGER PRIMARY KEY,
        applied_at TEXT NOT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS kv_store (
        key TEXT PRIMARY KEY,
        value_json TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS projects (
        project_id TEXT PRIMARY KEY,
        song_folder TEXT NOT NULL,
        project_dir TEXT NOT NULL UNIQUE,
        git_dir TEXT,
        meta_path TEXT NOT NULL,
        title TEXT,
        artist TEXT,
        remixer TEXT,
        project_type TEXT,
        status TEXT,
        bpm REAL,
        scale TEXT,
        camelot TEXT,
        genre TEXT,
        bounce_date TEXT,
        als_file TEXT,
        iteration TEXT,
        engine TEXT,
        featured_artists_json TEXT,
        collaborators_json TEXT,
        pinned_files_json TEXT,
        release_json TEXT,
        mastering_meta_json TEXT,
        artwork_json TEXT,
        history_json TEXT,
        meta_mtime_ns INTEGER,
        meta_sha256 TEXT,
        health_status TEXT DEFAULT 'unknown',
        health_json TEXT,
        dirty_git INTEGER DEFAULT 0,
        created_at TEXT,
        updated_at TEXT
    );
    """,
    "CREATE INDEX IF NOT EXISTS idx_projects_status ON projects(status);",
    "CREATE INDEX IF NOT EXISTS idx_projects_updated ON projects(updated_at DESC);",
    "CREATE INDEX IF NOT EXISTS idx_projects_type ON projects(project_type);",
    """
    CREATE TABLE IF NOT EXISTS als_versions (
        project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
        filename TEXT NOT NULL,
        mix_type TEXT,
        iteration TEXT,
        bpm TEXT,
        scale TEXT,
        is_active INTEGER DEFAULT 0,
        is_pinned INTEGER DEFAULT 0,
        prev_iterations_json TEXT,
        last_modified TEXT,
        PRIMARY KEY (project_id, filename)
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS bounces (
        bounce_id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
        source_kind TEXT NOT NULL,
        mix_version TEXT,
        master_type TEXT,
        display_name TEXT,
        file_path TEXT NOT NULL UNIQUE,
        bounce_file_key TEXT,
        content_key TEXT NOT NULL,
        format TEXT,
        specs TEXT,
        duration_sec REAL,
        file_size_bytes INTEGER,
        pcm INTEGER DEFAULT 0,
        mtime_ns INTEGER,
        added_at TEXT
    );
    """,
    "CREATE INDEX IF NOT EXISTS idx_bounces_project ON bounces(project_id, mtime_ns DESC);",
    """
    CREATE TABLE IF NOT EXISTS waveform_peaks (
        content_key TEXT PRIMARY KEY,
        peaks_blob BLOB NOT NULL,
        bin_count INTEGER NOT NULL,
        updated_at TEXT
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS artwork_thumbs (
        project_id TEXT PRIMARY KEY REFERENCES projects(project_id) ON DELETE CASCADE,
        mime_type TEXT NOT NULL,
        thumb_blob BLOB NOT NULL,
        source_mtime_ns INTEGER,
        updated_at TEXT NOT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS track_notes (
        note_id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
        content TEXT NOT NULL,
        category TEXT NOT NULL,
        pinned INTEGER DEFAULT 0,
        resolved INTEGER DEFAULT 0,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    """,
    "CREATE INDEX IF NOT EXISTS idx_notes_project ON track_notes(project_id, pinned DESC, updated_at DESC);",
    """
    CREATE TABLE IF NOT EXISTS feedback_markers (
        marker_id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
        bounce_id TEXT,
        bounce_file TEXT NOT NULL,
        mix_version TEXT,
        timestamp_sec REAL NOT NULL,
        content TEXT NOT NULL,
        category TEXT NOT NULL,
        resolved INTEGER DEFAULT 0,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    """,
    "CREATE INDEX IF NOT EXISTS idx_markers_project_open ON feedback_markers(project_id, resolved, timestamp_sec ASC);",
    """
    CREATE TABLE IF NOT EXISTS git_commits_cache (
        project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
        commit_hash TEXT NOT NULL,
        committed_at TEXT,
        author TEXT,
        subject TEXT,
        body TEXT,
        commit_kind TEXT,
        semantic_diff_json TEXT,
        seq_order INTEGER DEFAULT 0,
        PRIMARY KEY (project_id, commit_hash)
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS discovery_inbox (
        als_path TEXT PRIMARY KEY,
        parent_dir TEXT NOT NULL,
        detected_via TEXT NOT NULL,
        state TEXT NOT NULL CHECK (state IN ('pending', 'tracked', 'ignored')),
        detected_at TEXT NOT NULL
    );
    """,
    "CREATE INDEX IF NOT EXISTS idx_discovery_state ON discovery_inbox(state, detected_at DESC);",
    """
    CREATE TABLE IF NOT EXISTS app_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        created_at TEXT NOT NULL,
        level TEXT NOT NULL,
        module TEXT NOT NULL,
        message TEXT NOT NULL,
        exception_type TEXT,
        traceback TEXT,
        context_json TEXT
    );
    """,
    "CREATE INDEX IF NOT EXISTS idx_app_logs_created ON app_logs(id DESC);",
)

_MIGRATION_V2_STATEMENTS: tuple[str, ...] = (
    "ALTER TABLE projects ADD COLUMN demo_submissions_json TEXT;",
    "ALTER TABLE projects ADD COLUMN promo_reports_json TEXT;",
)

_MIGRATION_V3_STATEMENTS: tuple[str, ...] = (
    "ALTER TABLE projects ADD COLUMN mix_meta_json TEXT;",
)

_MIGRATION_V4_STATEMENTS: tuple[str, ...] = (
    "ALTER TABLE projects ADD COLUMN lyrics_json TEXT;",
)

_MIGRATION_V5_STATEMENTS: tuple[str, ...] = (
    "ALTER TABLE projects ADD COLUMN is_bootleg INTEGER DEFAULT 0;",
)

_MIGRATIONS: dict[int, tuple[str, ...]] = {
    1: _MIGRATION_V1_STATEMENTS,
    2: _MIGRATION_V2_STATEMENTS,
    3: _MIGRATION_V3_STATEMENTS,
    4: _MIGRATION_V4_STATEMENTS,
    5: _MIGRATION_V5_STATEMENTS,
}


def _run_migrations_locked(conn: sqlite3.Connection) -> int:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_versions (
            version INTEGER PRIMARY KEY,
            applied_at TEXT NOT NULL
        );
        """
    )
    row = conn.execute("SELECT COALESCE(MAX(version), 0) AS ver FROM schema_versions;").fetchone()
    current_ver = int(row["ver"]) if row is not None else 0

    for version in sorted(_MIGRATIONS):
        if version <= current_ver:
            continue
        conn.execute("BEGIN IMMEDIATE;")
        try:
            for stmt in _MIGRATIONS[version]:
                conn.execute(stmt)
            conn.execute(
                "INSERT INTO schema_versions (version, applied_at) VALUES (?, ?);",
                (version, utc_now_iso()),
            )
            conn.execute("COMMIT;")
            current_ver = version
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
            raise
    return current_ver


def apply_migrations(conn: sqlite3.Connection, lock: threading.RLock | None = None) -> int:
    """Apply pending SQLite schema migrations idempotently and return active schema version."""
    if lock is not None:
        with lock:
            return _run_migrations_locked(conn)
    return _run_migrations_locked(conn)
