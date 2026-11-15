"""Track notes, timestamped waveform feedback markers, and clipboard formatter RPC mixin."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from studio_vault.config.paths import sanitize_tilde
from studio_vault.storage.json_sync import ProjectJsonSync
from studio_vault.types import FeedbackMarkerDTO, TrackNoteDTO

if TYPE_CHECKING:
    from studio_vault.storage import GitSyncQueue, StudioStorage


class FeedbackApiMixin:
    """RPC endpoints for track notes, timestamped audio feedback markers, and checklist export."""

    storage: StudioStorage
    git_queue: GitSyncQueue

    def _require_project(self, project_id: str) -> dict[str, Any]:
        row = self.storage.get_project_row(project_id)
        if row is None:
            raise KeyError(f"Project not found: {project_id}")
        return row

    def api_note_save(
        self,
        project_id: str,
        content: str,
        category: str = "general",
        pinned: bool = False,
        resolved: bool = False,
        note_id: str | None = None,
    ) -> TrackNoteDTO:
        self._require_project(project_id)
        clean_content = sanitize_tilde(str(content or "").strip())
        if not clean_content:
            raise ValueError("Note content cannot be empty.")
        dto = self.storage.upsert_note(
            project_id=project_id,
            content=clean_content,
            category=category,
            pinned=bool(pinned),
            resolved=bool(resolved),
            note_id=note_id,
        )
        ProjectJsonSync.write_project_json(self.storage, project_id)
        self.git_queue.schedule(project_id, "saved track note")
        return dto

    def api_note_delete(self, project_id: str, note_id: str) -> dict[str, Any]:
        self._require_project(project_id)
        deleted = self.storage.delete_note(project_id, note_id)
        if deleted:
            ProjectJsonSync.write_project_json(self.storage, project_id)
            self.git_queue.schedule(project_id, "deleted track note")
        return {"ok": True, "deleted": deleted, "note_id": note_id}

    def api_marker_save(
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
        self._require_project(project_id)
        clean_content = sanitize_tilde(str(content or "").strip())
        if not clean_content:
            raise ValueError("Marker content cannot be empty.")

        resolved_bounce_file = str(bounce_file or "").strip()
        if not resolved_bounce_file and bounce_id:
            b_row = self.storage.get_bounce_row(bounce_id)
            if b_row is not None:
                resolved_bounce_file = str(b_row.get("bounce_file_key") or "")
        if not resolved_bounce_file:
            resolved_bounce_file = "bounce"

        dto = self.storage.upsert_marker(
            project_id=project_id,
            bounce_file=resolved_bounce_file,
            timestamp_sec=float(timestamp_sec),
            content=clean_content,
            mix_version=mix_version,
            category=category,
            bounce_id=bounce_id,
            resolved=bool(resolved),
            marker_id=marker_id,
        )
        ProjectJsonSync.write_project_json(self.storage, project_id)
        self.git_queue.schedule(project_id, f"marker @ {dto.timestamp_fmt}")
        return dto

    def api_marker_toggle_resolved(
        self,
        project_id: str,
        marker_id: str,
        resolved: bool | None = None,
    ) -> FeedbackMarkerDTO:
        self._require_project(project_id)
        dto = self.storage.toggle_marker_resolved(project_id, marker_id, resolved=resolved)
        if dto is None:
            raise KeyError(f"Feedback marker not found: {marker_id}")
        ProjectJsonSync.write_project_json(self.storage, project_id)
        state_label = "resolved" if dto.resolved else "reopened"
        self.git_queue.schedule(project_id, f"marker {state_label} @ {dto.timestamp_fmt}")
        return dto

    def api_marker_delete(self, project_id: str, marker_id: str) -> dict[str, Any]:
        self._require_project(project_id)
        deleted = self.storage.delete_marker(project_id, marker_id)
        if deleted:
            ProjectJsonSync.write_project_json(self.storage, project_id)
            self.git_queue.schedule(project_id, "deleted feedback marker")
        return {"ok": True, "deleted": deleted, "marker_id": marker_id}

    def api_format_feedback_clipboard(
        self,
        project_id: str,
        only_open: bool = True,
        bounce_file: str | None = None,
    ) -> str:
        row = self._require_project(project_id)
        title = str(row.get("title") or "Untitled").strip()
        artist = str(row.get("artist") or "").strip()
        heading = f"{artist} - {title}" if artist else title

        meta_bits: list[str] = [f"Status: {row.get('status') or 'spark'}"]
        if row.get("bpm") is not None:
            meta_bits.append(f"{float(row['bpm']):g} BPM")
        if row.get("scale"):
            scale_txt = str(row["scale"])
            if row.get("camelot"):
                scale_txt = f"{scale_txt} ({row['camelot']})"
            meta_bits.append(scale_txt)

        lines: list[str] = [f"# {heading}", " | ".join(meta_bits)]

        pinned_notes = [
            n
            for n in self.storage.list_notes(project_id)
            if n.pinned and (not only_open or not n.resolved)
        ]
        if pinned_notes:
            lines.append("")
            lines.append("## Pinned Notes")
            for note in pinned_notes:
                box = "x" if note.resolved else " "
                lines.append(f"- [{box}] [{note.category}] {sanitize_tilde(note.content)}")

        markers = self.storage.list_markers(
            project_id, bounce_file=bounce_file, only_open=bool(only_open)
        )
        lines.append("")
        lines.append("## Timestamped Feedback")
        if markers:
            multi_mix = len({m.mix_version for m in markers}) > 1
            for marker in markers:
                box = "x" if marker.resolved else " "
                mix_tag = f" ({marker.mix_version})" if multi_mix else ""
                lines.append(
                    f"- [{box}] @ {marker.timestamp_fmt} [{marker.category}]{mix_tag} "
                    f"{sanitize_tilde(marker.content)}"
                )
        else:
            lines.append("- (No open feedback markers)" if only_open else "- (No feedback markers)")

        return "\n".join(lines)
