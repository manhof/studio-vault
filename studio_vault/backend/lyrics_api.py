"""RPC mixin for offline lyrics extraction, manual lyrics editing, and batch lyrics jobs."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from studio_vault.config.paths import sanitize_tilde
from studio_vault.core.batch_lyrics_jobs import BatchLyricsJobManager, plan_batch_lyrics_candidates
from studio_vault.core.lyrics_extractor import (
    check_lyrics_tools,
    extract_lyrics_from_audio,
    lyrics_config,
    select_best_bounce,
)
from studio_vault.storage.connection import utc_now_iso
from studio_vault.storage.json_sync import ProjectJsonSync
from studio_vault.storage.lyrics_sync import normalize_lyrics_payload, sidecar_filename

if TYPE_CHECKING:
    from studio_vault.storage import GitSyncQueue, StudioStorage


class LyricsApiMixin:
    """RPC endpoints for per-track and library-wide offline lyrics extraction."""

    storage: StudioStorage
    git_queue: GitSyncQueue
    batch_lyrics_jobs: BatchLyricsJobManager

    def api_lyrics_tools_status(self) -> dict[str, Any]:
        """Return availability of local MIT-licensed offline transcription binaries."""
        return check_lyrics_tools()

    def api_update_project_lyrics(
        self,
        project_id: str,
        text: str = "",
        is_instrumental: bool = False,
    ) -> dict[str, Any]:
        """Save manually edited lyrics to <project_dir>/lyrics.txt, project.json, and SQLite."""
        row = self.storage.get_project_row(project_id)
        if row is None:
            raise KeyError(f"Project not found: {project_id}")

        clean_text = str(text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
        inst_flag = bool(is_instrumental)
        if inst_flag:
            clean_text = ""

        def _mutate(data: dict[str, Any]) -> None:
            existing = data.get("lyrics") if isinstance(data.get("lyrics"), dict) else {}
            merged = dict(existing)
            merged["file"] = str(merged.get("file") or sidecar_filename())
            merged["text"] = clean_text
            merged["is_instrumental"] = inst_flag
            merged["edited_manually"] = True
            merged["updated_at"] = utc_now_iso()
            data["lyrics"] = normalize_lyrics_payload(merged)

        updated = ProjectJsonSync.write_project_json(self.storage, project_id, mutator_fn=_mutate)
        self.git_queue.schedule(project_id, "Updated lyrics")
        sidecar = Path(str(row["project_dir"])) / sidecar_filename()
        return {
            "ok": True,
            "project_id": project_id,
            "lyrics": updated.get("lyrics") or {},
            "lyrics_file_tilde": sanitize_tilde(sidecar) if sidecar.is_file() else None,
        }

    def api_extract_project_lyrics(
        self,
        project_id: str,
        force: bool = False,
        use_vocal_isolation: bool | None = None,
    ) -> dict[str, Any]:
        """Run offline lyrics extraction for a single project's best audio bounce."""
        row = self.storage.get_project_row(project_id)
        if row is None:
            raise KeyError(f"Project not found: {project_id}")

        existing = row.get("lyrics") if isinstance(row.get("lyrics"), dict) else {}
        if not force and existing.get("edited_manually"):
            return {
                "ok": True,
                "skipped": True,
                "reason": "edited_manually",
                "lyrics": existing,
            }

        bounces = []
        for b in self.storage.list_bounces(project_id):
            b_row = self.storage.get_bounce_row(b.bounce_id)
            bounces.append({
                "bounce_id": b.bounce_id,
                "source_kind": b.source_kind,
                "mix_version": b.mix_version,
                "master_type": b.master_type,
                "display_name": b.display_name,
                "file_path": str((b_row or {}).get("file_path") or b.file_path_tilde),
                "content_key": str((b_row or {}).get("content_key") or f"{b.bounce_id}:{b.mtime_ns}"),
                "mtime_ns": b.mtime_ns,
            })
        cfg = lyrics_config()
        best = select_best_bounce(bounces, cfg)
        if best is None:
            raise FileNotFoundError("No audio bounce found for this project to transcribe.")

        lyrics = extract_lyrics_from_audio(
            best["file_path"],
            config=cfg,
            use_vocal_isolation=use_vocal_isolation,
            source_content_key=str(best.get("content_key") or ""),
        )
        updated = ProjectJsonSync.write_project_json(
            self.storage,
            project_id,
            mutator_fn=lambda data: data.__setitem__("lyrics", lyrics),
        )
        self.git_queue.schedule(project_id, "Extracted offline lyrics")
        sidecar = Path(str(row["project_dir"])) / sidecar_filename()
        return {
            "ok": True,
            "skipped": False,
            "project_id": project_id,
            "lyrics": updated.get("lyrics") or {},
            "lyrics_file_tilde": sanitize_tilde(sidecar) if sidecar.is_file() else None,
        }

    def api_plan_batch_lyrics(
        self,
        force: bool = False,
        project_ids: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        """Preview which projects will be extracted vs. skipped in a batch run."""
        return plan_batch_lyrics_candidates(self.storage, force=bool(force), project_ids=project_ids)

    def api_start_batch_lyrics_job(
        self,
        force: bool = False,
        use_vocal_isolation: bool | None = None,
        project_ids: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        """Start an asynchronous offline batch lyrics extraction job."""
        return self.batch_lyrics_jobs.start_job(
            self.storage,
            self.git_queue,
            force=bool(force),
            use_vocal_isolation=use_vocal_isolation,
            project_ids=project_ids,
        )

    def api_get_batch_lyrics_job(self, job_id: str) -> dict[str, Any]:
        """Return live progress snapshot for a batch lyrics extraction job."""
        return self.batch_lyrics_jobs.get_job(job_id)

    def api_cancel_batch_lyrics_job(self, job_id: str) -> dict[str, Any]:
        """Request cancellation of a running batch lyrics extraction job."""
        return self.batch_lyrics_jobs.cancel_job(job_id)
