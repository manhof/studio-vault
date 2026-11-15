"""Track notes and timestamped audio feedback markers CRUD."""

from __future__ import annotations

import sqlite3
import threading
import uuid
from typing import Any

from studio_vault.config.paths import sanitize_tilde, stable_id
from studio_vault.storage.connection import utc_now_iso
from studio_vault.types import FeedbackMarkerDTO, TrackNoteDTO, format_timestamp


def _row_to_note_dto(row: sqlite3.Row) -> TrackNoteDTO:
    return TrackNoteDTO(
        note_id=str(row["note_id"]),
        project_id=str(row["project_id"]),
        content=str(row["content"]),
        category=str(row["category"] or "general"),
        pinned=bool(row["pinned"]),
        resolved=bool(row["resolved"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def _row_to_marker_dto(row: sqlite3.Row) -> FeedbackMarkerDTO:
    ts = float(row["timestamp_sec"] or 0.0)
    return FeedbackMarkerDTO(
        marker_id=str(row["marker_id"]),
        project_id=str(row["project_id"]),
        bounce_id=row["bounce_id"],
        bounce_file=sanitize_tilde(str(row["bounce_file"])),
        mix_version=str(row["mix_version"] or "Original Mix"),
        timestamp_sec=ts,
        timestamp_fmt=format_timestamp(ts),
        content=str(row["content"]),
        category=str(row["category"] or "mix"),
        resolved=bool(row["resolved"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


class FeedbackStorageMixin:
    """Mixin for track_notes and feedback_markers tables."""

    _conn: sqlite3.Connection
    _lock: threading.RLock

    def list_notes(self, project_id: str) -> list[TrackNoteDTO]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM track_notes WHERE project_id = ? "
                "ORDER BY pinned DESC, resolved ASC, created_at DESC;",
                (project_id,),
            ).fetchall()
        return [_row_to_note_dto(r) for r in rows]

    def upsert_note(
        self,
        project_id: str,
        content: str,
        category: str = "general",
        pinned: bool = False,
        resolved: bool = False,
        note_id: str | None = None,
    ) -> TrackNoteDTO:
        nid = str(note_id).strip() if note_id else uuid.uuid4().hex[:12]
        now_iso = utc_now_iso()
        norm_cat = str(category or "general").strip() or "general"
        clean_content = str(content).strip()
        with self.transaction():  # type: ignore[attr-defined]
            existing = self._conn.execute(
                "SELECT created_at FROM track_notes WHERE note_id = ? AND project_id = ?;",
                (nid, project_id),
            ).fetchone()
            created_at = str(existing["created_at"]) if existing is not None else now_iso
            self._conn.execute(
                "INSERT INTO track_notes (note_id, project_id, content, category, pinned, resolved, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(note_id) DO UPDATE SET "
                "project_id = excluded.project_id, content = excluded.content, category = excluded.category, "
                "pinned = excluded.pinned, resolved = excluded.resolved, updated_at = excluded.updated_at;",
                (nid, project_id, clean_content, norm_cat, int(bool(pinned)), int(bool(resolved)), created_at, now_iso),
            )
            self._conn.execute("UPDATE projects SET updated_at = ? WHERE project_id = ?;", (now_iso, project_id))
            row = self._conn.execute("SELECT * FROM track_notes WHERE note_id = ?;", (nid,)).fetchone()
        return _row_to_note_dto(row)

    def delete_note(self, project_id: str, note_id: str) -> bool:
        with self.transaction():  # type: ignore[attr-defined]
            cur = self._conn.execute(
                "DELETE FROM track_notes WHERE project_id = ? AND note_id = ?;", (project_id, note_id)
            )
            deleted = bool(cur.rowcount and cur.rowcount > 0)
            if deleted:
                self._conn.execute(
                    "UPDATE projects SET updated_at = ? WHERE project_id = ?;", (utc_now_iso(), project_id)
                )
            return deleted

    def replace_project_notes_from_json(self, project_id: str, raw_notes: list[dict[str, Any]]) -> None:
        now_iso = utc_now_iso()
        with self.transaction():  # type: ignore[attr-defined]
            self._conn.execute("DELETE FROM track_notes WHERE project_id = ?;", (project_id,))
            for idx, item in enumerate(raw_notes):
                if not isinstance(item, dict):
                    continue
                content = str(item.get("content") or "").strip()
                if not content:
                    continue
                nid = str(
                    item.get("id")
                    or item.get("note_id")
                    or stable_id(project_id, "note", str(idx), content, length=12)
                )
                created_at = str(item.get("created_at") or now_iso)
                updated_at = str(item.get("updated_at") or created_at)
                self._conn.execute(
                    "INSERT OR REPLACE INTO track_notes "
                    "(note_id, project_id, content, category, pinned, resolved, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?);",
                    (
                        nid, project_id, content, str(item.get("category") or "general"),
                        int(bool(item.get("pinned", False))), int(bool(item.get("resolved", False))),
                        created_at, updated_at,
                    ),
                )

    def list_markers(
        self,
        project_id: str,
        bounce_file: str | None = None,
        only_open: bool = False,
    ) -> list[FeedbackMarkerDTO]:
        clauses, params = ["project_id = ?"], [project_id]
        if bounce_file:
            clauses.append("bounce_file = ?")
            params.append(sanitize_tilde(bounce_file))
        if only_open:
            clauses.append("resolved = 0")
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM feedback_markers WHERE {' AND '.join(clauses)} "
                "ORDER BY timestamp_sec ASC, created_at ASC;",
                tuple(params),
            ).fetchall()
        return [_row_to_marker_dto(r) for r in rows]

    def _lookup_bounce_id(self, project_id: str, bounce_key: str) -> str | None:
        if not bounce_key:
            return None
        b_row = self._conn.execute(
            "SELECT bounce_id FROM bounces WHERE project_id = ? AND bounce_file_key = ? LIMIT 1;",
            (project_id, bounce_key),
        ).fetchone()
        return str(b_row["bounce_id"]) if b_row is not None else None

    def upsert_marker(
        self,
        project_id: str,
        bounce_file: str,
        timestamp_sec: float,
        content: str,
        mix_version: str = "Original Mix",
        category: str = "mix",
        bounce_id: str | None = None,
        resolved: bool = False,
        marker_id: str | None = None,
    ) -> FeedbackMarkerDTO:
        mid = str(marker_id).strip() if marker_id else uuid.uuid4().hex[:12]
        now_iso = utc_now_iso()
        clean_bounce = sanitize_tilde(str(bounce_file).strip())
        ts = max(0.0, round(float(timestamp_sec), 3))
        norm_cat = str(category or "mix").strip() or "mix"
        clean_content = str(content).strip()

        with self.transaction():  # type: ignore[attr-defined]
            existing = self._conn.execute(
                "SELECT created_at, bounce_id FROM feedback_markers WHERE marker_id = ? AND project_id = ?;",
                (mid, project_id),
            ).fetchone()
            created_at = str(existing["created_at"]) if existing is not None else now_iso
            resolved_bid = (
                bounce_id
                or (existing["bounce_id"] if existing is not None else None)
                or self._lookup_bounce_id(project_id, clean_bounce)
            )
            self._conn.execute(
                "INSERT INTO feedback_markers "
                "(marker_id, project_id, bounce_id, bounce_file, mix_version, timestamp_sec, content, category, resolved, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(marker_id) DO UPDATE SET "
                "project_id = excluded.project_id, bounce_id = excluded.bounce_id, bounce_file = excluded.bounce_file, "
                "mix_version = excluded.mix_version, timestamp_sec = excluded.timestamp_sec, content = excluded.content, "
                "category = excluded.category, resolved = excluded.resolved, updated_at = excluded.updated_at;",
                (
                    mid, project_id, resolved_bid, clean_bounce, str(mix_version or "Original Mix"),
                    ts, clean_content, norm_cat, int(bool(resolved)), created_at, now_iso,
                ),
            )
            self._conn.execute("UPDATE projects SET updated_at = ? WHERE project_id = ?;", (now_iso, project_id))
            row = self._conn.execute("SELECT * FROM feedback_markers WHERE marker_id = ?;", (mid,)).fetchone()
        return _row_to_marker_dto(row)

    def toggle_marker_resolved(
        self, project_id: str, marker_id: str, resolved: bool | None = None
    ) -> FeedbackMarkerDTO | None:
        now_iso = utc_now_iso()
        with self.transaction():  # type: ignore[attr-defined]
            row = self._conn.execute(
                "SELECT * FROM feedback_markers WHERE project_id = ? AND marker_id = ?;",
                (project_id, marker_id),
            ).fetchone()
            if row is None:
                return None
            target = (not bool(row["resolved"])) if resolved is None else bool(resolved)
            self._conn.execute(
                "UPDATE feedback_markers SET resolved = ?, updated_at = ? WHERE project_id = ? AND marker_id = ?;",
                (int(target), now_iso, project_id, marker_id),
            )
            self._conn.execute("UPDATE projects SET updated_at = ? WHERE project_id = ?;", (now_iso, project_id))
            updated = self._conn.execute(
                "SELECT * FROM feedback_markers WHERE marker_id = ?;", (marker_id,)
            ).fetchone()
        return _row_to_marker_dto(updated) if updated is not None else None

    def delete_marker(self, project_id: str, marker_id: str) -> bool:
        with self.transaction():  # type: ignore[attr-defined]
            cur = self._conn.execute(
                "DELETE FROM feedback_markers WHERE project_id = ? AND marker_id = ?;",
                (project_id, marker_id),
            )
            deleted = bool(cur.rowcount and cur.rowcount > 0)
            if deleted:
                self._conn.execute(
                    "UPDATE projects SET updated_at = ? WHERE project_id = ?;", (utc_now_iso(), project_id)
                )
            return deleted

    def replace_project_markers_from_json(
        self, project_id: str, raw_markers: list[dict[str, Any]]
    ) -> None:
        now_iso = utc_now_iso()
        with self.transaction():  # type: ignore[attr-defined]
            self._conn.execute("DELETE FROM feedback_markers WHERE project_id = ?;", (project_id,))
            for idx, item in enumerate(raw_markers):
                if not isinstance(item, dict):
                    continue
                content = str(item.get("content") or "").strip()
                if not content:
                    continue
                try:
                    ts = max(0.0, round(float(item.get("timestamp_sec") or 0.0), 3))
                except (TypeError, ValueError):
                    ts = 0.0
                mid = str(
                    item.get("id")
                    or item.get("marker_id")
                    or stable_id(project_id, "marker", str(idx), str(ts), content, length=12)
                )
                bounce_key = sanitize_tilde(str(item.get("bounce_file") or ""))
                bid = item.get("bounce_id") or self._lookup_bounce_id(project_id, bounce_key)
                created_at = str(item.get("created_at") or now_iso)
                updated_at = str(item.get("updated_at") or created_at)
                self._conn.execute(
                    "INSERT OR REPLACE INTO feedback_markers "
                    "(marker_id, project_id, bounce_id, bounce_file, mix_version, timestamp_sec, content, category, resolved, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);",
                    (
                        mid, project_id, bid, bounce_key, str(item.get("mix_version") or "Original Mix"),
                        ts, content, str(item.get("category") or "mix"),
                        int(bool(item.get("resolved", False))), created_at, updated_at,
                    ),
                )
