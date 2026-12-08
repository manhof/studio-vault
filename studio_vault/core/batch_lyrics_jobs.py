"""Thread-safe background job manager for batch offline lyrics extraction."""

from __future__ import annotations

import logging
import subprocess
import threading
import time
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from studio_vault.config.paths import sanitize_tilde
from studio_vault.core.lyrics_extractor import (
    check_lyrics_tools,
    extract_lyrics_from_audio,
    lyrics_config,
    select_best_bounce,
)
from studio_vault.storage.json_sync import ProjectJsonSync

logger = logging.getLogger("studio_vault.core.batch_lyrics")
_JOB_ERRORS = (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError, RuntimeError)


def _bounce_to_dict(storage: Any, bounce: Any) -> dict[str, Any]:
    if isinstance(bounce, dict):
        return bounce
    bid = str(getattr(bounce, "bounce_id", "") or "")
    row = storage.get_bounce_row(bid) if bid and hasattr(storage, "get_bounce_row") else None
    file_path = str((row or {}).get("file_path") or getattr(bounce, "file_path", "") or getattr(bounce, "file_path_tilde", ""))
    content_key = str((row or {}).get("content_key") or getattr(bounce, "content_key", "") or f"{bid}:{getattr(bounce, 'mtime_ns', 0)}")
    return {
        "bounce_id": bid,
        "source_kind": getattr(bounce, "source_kind", ""),
        "mix_version": getattr(bounce, "mix_version", ""),
        "master_type": getattr(bounce, "master_type", ""),
        "display_name": getattr(bounce, "display_name", ""),
        "file_path": file_path,
        "content_key": content_key,
        "mtime_ns": getattr(bounce, "mtime_ns", 0),
    }


def plan_batch_lyrics_candidates(
    storage: Any,
    *,
    force: bool = False,
    project_ids: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Classify all library projects into extractable vs. skipped buckets (dry-run safe)."""
    id_filter = set(project_ids) if project_ids is not None else None
    cfg = lyrics_config()
    candidates: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []

    for row in storage.list_raw_project_rows():
        pid = str(row["project_id"])
        if id_filter is not None and pid not in id_filter:
            continue
        title = str(row.get("title") or "Untitled")
        raw_bounces = [_bounce_to_dict(storage, b) for b in storage.list_bounces(pid)]
        best = select_best_bounce(raw_bounces, cfg)
        if best is None:
            skipped.append({"project_id": pid, "title": title, "reason": "no_bounce"})
            continue

        existing = row.get("lyrics") if isinstance(row.get("lyrics"), dict) else {}
        if not force and existing.get("edited_manually"):
            skipped.append({"project_id": pid, "title": title, "reason": "edited_manually"})
            continue
        if (
            not force
            and existing.get("source_content_key")
            and existing.get("source_content_key") == str(best.get("content_key") or "")
        ):
            skipped.append({"project_id": pid, "title": title, "reason": "up_to_date"})
            continue

        candidates.append({
            "project_id": pid,
            "title": title,
            "bounce_name": str(best.get("display_name") or Path(str(best["file_path"])).name),
            "file_path": sanitize_tilde(str(best["file_path"])),
            "content_key": str(best.get("content_key") or ""),
        })

    return {
        "ok": True,
        "tools": check_lyrics_tools(),
        "total_projects": len(candidates) + len(skipped),
        "extract_count": len(candidates),
        "skipped_count": len(skipped),
        "candidates": candidates,
        "skipped": skipped,
    }


class BatchLyricsJobManager:
    """Manages background offline lyrics extraction jobs with progress snapshots and cancellation."""

    def __init__(self, max_jobs: int = 12) -> None:
        self._max_jobs = max(1, int(max_jobs))
        self._lock = threading.Lock()
        self._jobs: dict[str, dict[str, Any]] = {}

    def _evict_if_needed(self) -> None:
        while len(self._jobs) > self._max_jobs:
            victim = next((jid for jid, jb in self._jobs.items() if jb["state"] != "running"), next(iter(self._jobs)))
            self._jobs.pop(victim, None)

    def _snapshot_locked(self, jb: dict[str, Any]) -> dict[str, Any]:
        end = jb["ended_at"] if jb["ended_at"] is not None else time.monotonic()
        return {
            "job_id": jb["job_id"],
            "state": jb["state"],
            "phase": jb["phase"],
            "completed": jb["completed"],
            "total": jb["total"],
            "extracted_count": jb["extracted_count"],
            "instrumental_count": jb["instrumental_count"],
            "error_count": jb["error_count"],
            "skipped_count": jb["skipped_count"],
            "current_title": jb["current_title"],
            "current_step": jb["current_step"],
            "elapsed_sec": round(max(0.0, end - jb["started_at"]), 2),
            "recent_events": [dict(ev) for ev in jb["recent_events"][-12:]],
            "error": jb["error"],
            "result": jb["result"],
        }

    def start_job(
        self,
        storage: Any,
        git_queue: Any,
        *,
        force: bool = False,
        use_vocal_isolation: bool | None = None,
        project_ids: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        """Start an asynchronous offline batch lyrics extraction job."""
        plan = plan_batch_lyrics_candidates(storage, force=force, project_ids=project_ids)
        candidates = plan["candidates"]
        job_id = uuid.uuid4().hex[:12]
        cancel_ev = threading.Event()
        job: dict[str, Any] = {
            "job_id": job_id,
            "state": "running",
            "phase": "starting",
            "completed": 0,
            "total": len(candidates),
            "extracted_count": 0,
            "instrumental_count": 0,
            "error_count": 0,
            "skipped_count": plan["skipped_count"],
            "current_title": "",
            "current_step": "Preparing offline lyrics extraction...",
            "started_at": time.monotonic(),
            "ended_at": None,
            "recent_events": [],
            "results": [],
            "error": None,
            "result": None,
            "cancel_event": cancel_ev,
            "thread": None,
        }

        def _worker() -> None:
            cfg = lyrics_config()
            try:
                for cand in candidates:
                    if cancel_ev.is_set():
                        break
                    pid, title = cand["project_id"], cand["title"]
                    with self._lock:
                        job["phase"] = "extracting"
                        job["current_title"] = title
                        job["current_step"] = f"Transcribing {cand['bounce_name']}..."

                    try:
                        lyrics = extract_lyrics_from_audio(
                            cand["file_path"],
                            config=cfg,
                            use_vocal_isolation=use_vocal_isolation,
                            source_content_key=cand["content_key"],
                        )
                        ProjectJsonSync.write_project_json(
                            storage,
                            pid,
                            mutator_fn=lambda data, lyr=lyrics: data.__setitem__("lyrics", lyr),
                        )
                        if git_queue is not None:
                            git_queue.schedule(pid, "Extracted offline lyrics")
                        ev = {
                            "project_id": pid,
                            "title": title,
                            "ok": True,
                            "is_instrumental": bool(lyrics.get("is_instrumental")),
                            "vocal_isolation": bool(lyrics.get("vocal_isolation")),
                        }
                        with self._lock:
                            job["completed"] += 1
                            if lyrics.get("is_instrumental"):
                                job["instrumental_count"] += 1
                            else:
                                job["extracted_count"] += 1
                            job["results"].append(ev)
                            job["recent_events"].append(ev)
                    except _JOB_ERRORS as exc:
                        logger.warning("Lyrics extraction failed for %s: %s", title, exc)
                        ev = {"project_id": pid, "title": title, "ok": False, "error": str(exc)}
                        with self._lock:
                            job["completed"] += 1
                            job["error_count"] += 1
                            job["results"].append(ev)
                            job["recent_events"].append(ev)

                with self._lock:
                    cancelled = cancel_ev.is_set()
                    job["state"] = "cancelled" if cancelled else "completed"
                    job["phase"] = "cancelled" if cancelled else "done"
                    job["current_step"] = "Cancelled." if cancelled else "Batch lyrics extraction complete."
                    job["ended_at"] = time.monotonic()
                    job["result"] = {
                        "ok": True,
                        "cancelled": cancelled,
                        "completed": job["completed"],
                        "total": job["total"],
                        "extracted_count": job["extracted_count"],
                        "instrumental_count": job["instrumental_count"],
                        "error_count": job["error_count"],
                        "skipped_count": job["skipped_count"],
                        "results": list(job["results"]),
                    }
            except _JOB_ERRORS as exc:
                with self._lock:
                    job["state"] = "failed"
                    job["phase"] = "failed"
                    job["error"] = str(exc)
                    job["current_step"] = f"Failed: {exc}"
                    job["ended_at"] = time.monotonic()

        thread = threading.Thread(target=_worker, name=f"sv-batch-lyrics-{job_id}", daemon=True)
        job["thread"] = thread
        with self._lock:
            self._jobs[job_id] = job
            self._evict_if_needed()
            snap = self._snapshot_locked(job)
        thread.start()
        return snap

    def get_job(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            if (jb := self._jobs.get(str(job_id))) is None:
                raise KeyError(f"Batch lyrics job not found: {job_id}")
            return self._snapshot_locked(jb)

    def cancel_job(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            if (jb := self._jobs.get(str(job_id))) is None:
                raise KeyError(f"Batch lyrics job not found: {job_id}")
            jb["cancel_event"].set()
            if jb["state"] == "running":
                jb["current_step"] = "Cancelling after current track..."
            return self._snapshot_locked(jb)
