"""Audio bounces metadata and binary uint8 waveform_peaks storage."""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from typing import Any

from studio_vault.config.paths import expand_path, sanitize_tilde, stable_id
from studio_vault.storage.connection import utc_now_iso
from studio_vault.types import BounceTrackDTO


def _row_to_bounce_dto(row: sqlite3.Row) -> BounceTrackDTO:
    file_path = str(row["file_path"])
    display_name = str(row["display_name"] or Path(file_path).stem)
    bounce_key = str(row["bounce_file_key"] or Path(file_path).name)
    return BounceTrackDTO(
        bounce_id=str(row["bounce_id"]),
        project_id=str(row["project_id"]),
        source_kind=str(row["source_kind"]),
        mix_version=str(row["mix_version"] or "Original Mix"),
        master_type=str(row["master_type"] or "demo"),
        display_name=display_name,
        file_path_tilde=sanitize_tilde(file_path),
        bounce_file_key=sanitize_tilde(bounce_key),
        format=str(row["format"] or ""),
        specs=str(row["specs"] or ""),
        duration_sec=float(row["duration_sec"] or 0.0),
        file_size_bytes=int(row["file_size_bytes"] or 0),
        pcm=bool(row["pcm"]),
        mtime_ns=int(row["mtime_ns"] or 0),
        added_at=str(row["added_at"] or ""),
    )


class MediaStorageMixin:
    """Mixin managing audio bounces and binary waveform peaks."""

    _conn: sqlite3.Connection
    _lock: threading.RLock

    def replace_project_bounces(self, project_id: str, bounces: list[dict[str, Any]]) -> None:
        now_iso = utc_now_iso()
        with self.transaction():  # type: ignore[attr-defined]
            self._conn.execute("DELETE FROM bounces WHERE project_id = ?;", (project_id,))
            for item in bounces:
                raw_path = str(item.get("file_path") or item.get("path") or "").strip()
                if not raw_path:
                    continue
                resolved = str(expand_path(raw_path))
                p_obj = Path(resolved)
                mtime_ns = int(item.get("mtime_ns") or 0)
                size_bytes = int(item.get("file_size_bytes") or 0)
                bounce_id = str(item.get("bounce_id") or stable_id(project_id, resolved))
                content_key = str(
                    item.get("content_key")
                    or stable_id(resolved, str(size_bytes), str(mtime_ns), length=24)
                )
                fmt = str(item.get("format") or p_obj.suffix.lstrip(".").upper())
                pcm = int(bool(item.get("pcm", fmt in ("WAV", "AIFF", "AIF"))))
                display_name = str(item.get("display_name") or p_obj.stem)
                bounce_key = sanitize_tilde(str(item.get("bounce_file_key") or p_obj.name))

                self._conn.execute(
                    """
                    INSERT OR REPLACE INTO bounces (
                        bounce_id, project_id, source_kind, mix_version, master_type,
                        display_name, file_path, bounce_file_key, content_key, format,
                        specs, duration_sec, file_size_bytes, pcm, mtime_ns, added_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                    """,
                    (
                        bounce_id,
                        project_id,
                        str(item.get("source_kind") or "project_demo"),
                        str(item.get("mix_version") or "Original Mix"),
                        str(item.get("master_type") or "demo"),
                        display_name,
                        resolved,
                        bounce_key,
                        content_key,
                        fmt,
                        str(item.get("specs") or ""),
                        float(item.get("duration_sec") or 0.0),
                        size_bytes,
                        pcm,
                        mtime_ns,
                        str(item.get("added_at") or now_iso),
                    ),
                )
                self._conn.execute(
                    """
                    UPDATE feedback_markers
                    SET bounce_id = ?
                    WHERE project_id = ? AND (bounce_file = ? OR bounce_file = ?);
                    """,
                    (bounce_id, project_id, bounce_key, p_obj.name),
                )

    def list_bounces(self, project_id: str) -> list[BounceTrackDTO]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM bounces
                WHERE project_id = ?
                ORDER BY CASE source_kind
                    WHEN 'managed_master' THEN 0
                    WHEN 'project_demo' THEN 1
                    ELSE 2
                END ASC, pcm DESC, mtime_ns DESC;
                """,
                (project_id,),
            ).fetchall()
        return [_row_to_bounce_dto(r) for r in rows]

    def get_bounce_row(self, bounce_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM bounces WHERE bounce_id = ?;",
                (bounce_id,),
            ).fetchone()
        if row is None:
            return None
        result = dict(row)
        result["pcm"] = bool(row["pcm"])
        result["file_path_tilde"] = sanitize_tilde(str(row["file_path"]))
        return result

    def get_peaks(self, content_key: str) -> bytes | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT peaks_blob FROM waveform_peaks WHERE content_key = ?;",
                (content_key,),
            ).fetchone()
        if row is None or row["peaks_blob"] is None:
            return None
        return bytes(row["peaks_blob"])

    def put_peaks(self, content_key: str, peaks: bytes, bin_count: int = 800) -> None:
        with self.transaction():  # type: ignore[attr-defined]
            self._conn.execute(
                """
                INSERT INTO waveform_peaks (content_key, peaks_blob, bin_count, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(content_key) DO UPDATE SET
                    peaks_blob = excluded.peaks_blob,
                    bin_count = excluded.bin_count,
                    updated_at = excluded.updated_at;
                """,
                (content_key, sqlite3.Binary(bytes(peaks)), int(bin_count), utc_now_iso()),
            )
