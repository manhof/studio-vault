"""Thread-safe background job manager for streaming batch release lookups with live progress & cancellation."""

from __future__ import annotations

import http.client, json, logging, subprocess, threading, time, uuid
from collections.abc import Sequence
from typing import Any
from urllib import error as url_err

from studio_vault.config.paths import sanitize_tilde
from studio_vault.config.statuses import effective_released_statuses, effective_signed_statuses
from studio_vault.core.release_enricher import batch_enrich_released_projects
from studio_vault.core.store_connectors import KeychainSecrets

logger = logging.getLogger("studio_vault.core.batch_jobs")
_JOB_ERRORS = (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError, subprocess.SubprocessError, url_err.URLError, http.client.HTTPException, RuntimeError)


def _is_actionable(item: dict[str, Any]) -> bool:
    return bool(
        item.get("new_fields") or item.get("repaired_fields") or item.get("cleared_fields")
        or item.get("new_links") or item.get("repaired_links") or item.get("cleared_links")
        or item.get("new_soundcloud_links")
        or item.get("new_artwork_available") or item.get("repaired_artwork") or item.get("cleared_artwork")
    )


def _build_partial_result(items: list[dict[str, Any]], *, dry_run: bool, include_unreleased: bool, total_scanned: int, credentials: dict[str, bool], cancelled: bool) -> dict[str, Any]:
    buckets: dict[str, list[dict[str, Any]]] = {"original": [], "remix": [], "bootleg": []}
    for it in items:
        buckets.setdefault(str(it.get("bucket") or "original"), []).append(it)
    for b_list in buckets.values():
        b_list.sort(key=lambda it: (not (_is_actionable(it) or it.get("suggested_smart_link")), str(it.get("title") or "").lower()))
    return {
        "ok": True, "dry_run": bool(dry_run), "include_unreleased": bool(include_unreleased),
        "cancelled": bool(cancelled), "credentials": dict(credentials), "total_scanned": total_scanned,
        "matched_count": sum(1 for r in items if r.get("found")),
        "actionable_count": sum(1 for r in items if _is_actionable(r)),
        "updated_count": sum(1 for r in items if not dry_run and r.get("applied")),
        "buckets": buckets, "bucket_counts": {k: len(v) for k, v in buckets.items()}, "results": list(items),
    }


class BatchLookupJobManager:
    """Manages up to `max_jobs` background batch lookup runs with progress snapshots and cancellation."""

    def __init__(self, max_jobs: int = 20) -> None:
        self._max_jobs = max(1, int(max_jobs))
        self._lock = threading.Lock()
        self._jobs: dict[str, dict[str, Any]] = {}

    def _evict_if_needed(self) -> None:
        while len(self._jobs) > self._max_jobs:
            victim = next((jid for jid, jb in self._jobs.items() if jb["state"] != "running"), next(iter(self._jobs)))
            self._jobs.pop(victim, None)

    def _snapshot_locked(self, jb: dict[str, Any]) -> dict[str, Any]:
        end = jb["ended_at"] if jb["ended_at"] is not None else time.monotonic()
        recent = [dict(ev) for ev in jb["recent_events"][-10:]]
        return {
            "job_id": jb["job_id"], "state": jb["state"], "dry_run": jb["dry_run"], "phase": jb["phase"],
            "completed": jb["completed"], "total": jb["total"], "matched_count": jb["matched_count"],
            "actionable_count": jb["actionable_count"], "current_title": jb["current_title"],
            "current_step": jb["current_step"], "elapsed_sec": round(max(0.0, end - jb["started_at"]), 2),
            "recent_events": recent, "events": recent, "credentials": dict(jb["credentials"]),
            "error": jb["error"], "result": jb["result"],
        }

    def start_job(
        self, storage: Any, skill_bridge: Any, git_queue: Any, lookup_service: Any, *,
        dry_run: bool = True, include_unreleased: bool = False, project_ids: Sequence[str] | None = None,
        download_artwork: bool = True, fill_smart_link: bool = False, overwrite_existing: bool = False,
        repair_polluted: bool = True,
    ) -> dict[str, Any]:
        """Start an asynchronous batch lookup job and return its initial job metadata immediately."""
        cfg = skill_bridge.settings() if skill_bridge is not None and callable(getattr(skill_bridge, "settings", None)) else (
            storage.get_settings() if hasattr(storage, "get_settings") else None
        )
        signed_all = effective_signed_statuses(cfg)
        allowed = signed_all if include_unreleased else (effective_released_statuses(cfg) or signed_all)
        id_filter = set(project_ids) if project_ids is not None else None
        total = sum(1 for r in storage.list_raw_project_rows() if str(r.get("status") or "").strip().lower() in allowed and (id_filter is None or r["project_id"] in id_filter))
        job_id, cancel_ev, creds = uuid.uuid4().hex[:12], threading.Event(), KeychainSecrets.credentials_status()
        job: dict[str, Any] = {
            "job_id": job_id, "state": "running", "dry_run": bool(dry_run), "include_unreleased": bool(include_unreleased),
            "phase": "starting", "completed": 0, "total": total, "matched_count": 0, "actionable_count": 0,
            "current_title": "", "current_step": "Starting catalog scan...", "started_at": time.monotonic(),
            "ended_at": None, "recent_events": [], "completed_items": [], "credentials": creds,
            "error": None, "result": None, "cancel_event": cancel_ev, "thread": None,
        }

        def _on_progress(evt: dict[str, Any]) -> None:
            with self._lock:
                if not (jb := self._jobs.get(job_id)):
                    return
                jb["phase"] = str(evt.get("phase") or jb["phase"])
                if "completed" in evt:
                    jb["completed"] = int(evt["completed"])
                if "total" in evt:
                    jb["total"] = int(evt["total"])
                if evt.get("current_title"):
                    jb["current_title"] = str(evt["current_title"])
                if evt.get("current_step"):
                    jb["current_step"] = str(evt["current_step"])
                if isinstance(item := evt.get("item"), dict):
                    jb["completed_items"].append(item)
                    jb["matched_count"] += 1 if item.get("found") else 0
                    jb["actionable_count"] += 1 if _is_actionable(item) else 0
                    jb["recent_events"].append({
                        "project_id": item.get("project_id"), "title": item.get("title"), "found": bool(item.get("found")),
                        "new_fields": dict(item.get("new_fields") or {}),
                        "repaired_fields": dict(item.get("repaired_fields") or {}),
                        "cleared_fields": list(item.get("cleared_fields") or ()),
                        "new_links": dict(item.get("new_links") or {}),
                        "repaired_links": list(item.get("repaired_links") or ()),
                        "cleared_links": list(item.get("cleared_links") or ()),
                        "new_soundcloud_links": list(item.get("new_soundcloud_links") or ()),
                        "new_artwork_available": bool(item.get("new_artwork_available")),
                        "repaired_artwork": bool(item.get("repaired_artwork")),
                        "cleared_artwork": bool(item.get("cleared_artwork")),
                        "missing_smart_link": bool(item.get("missing_smart_link")),
                        "sources": list(item.get("sources") or ()),
                    })
                    jb["recent_events"] = jb["recent_events"][-10:]

        def _worker() -> None:
            try:
                res = batch_enrich_released_projects(
                    storage, skill_bridge, git_queue, lookup_service, dry_run=dry_run, include_unreleased=include_unreleased,
                    project_ids=project_ids, download_artwork=download_artwork, fill_smart_link=fill_smart_link,
                    overwrite_existing=overwrite_existing, repair_polluted=repair_polluted, progress_cb=_on_progress, cancel_event=cancel_ev,
                )
                with self._lock:
                    if jb := self._jobs.get(job_id):
                        was_cancelled = bool(cancel_ev.is_set() or res.get("cancelled"))
                        jb["result"], jb["ended_at"] = res, time.monotonic()
                        jb["credentials"] = dict(res.get("credentials") or jb["credentials"])
                        jb["matched_count"] = int(res.get("matched_count", jb["matched_count"]))
                        jb["actionable_count"] = int(res.get("actionable_count", jb["actionable_count"]))
                        jb["completed"] = len(res.get("results") or ()) if was_cancelled else jb["total"]
                        jb["state"] = "cancelled" if was_cancelled else "completed"
                        jb["phase"] = "cancelled" if was_cancelled else "done"
                        jb["current_step"] = "Stopped — partial results ready" if was_cancelled else "Catalog scan complete"
            except _JOB_ERRORS as exc:
                msg = sanitize_tilde(str(exc))
                with self._lock:
                    if jb := self._jobs.get(job_id):
                        jb.update(ended_at=time.monotonic(), state="error", phase="error", error=msg, current_step=f"Failed: {msg}")
            except Exception as exc:  # noqa: BLE001 — thread boundary must always transition job out of running
                logger.exception("Unexpected batch lookup failure for job %s", job_id)
                msg = sanitize_tilde(str(exc))
                with self._lock:
                    if jb := self._jobs.get(job_id):
                        jb.update(ended_at=time.monotonic(), state="error", phase="error", error=msg, current_step=f"Failed: {msg}")

        worker = threading.Thread(target=_worker, name=f"batch-lookup-{job_id}", daemon=True)
        job["thread"] = worker
        with self._lock:
            self._jobs[job_id] = job
            self._evict_if_needed()
        worker.start()
        return {"job_id": job_id, "state": "running", "total": total}

    def get_status(self, job_id: str) -> dict[str, Any]:
        """Return thread-safe status snapshot and last 10 progress events for `job_id`."""
        with self._lock:
            if (jb := self._jobs.get(job_id)) is None:
                raise KeyError(f"Batch lookup job not found: {job_id}")
            return self._snapshot_locked(jb)

    def cancel_job(self, job_id: str) -> dict[str, Any]:
        """Request cancellation, wait up to 1.0s for worker finalization, and return partial results."""
        with self._lock:
            if (jb := self._jobs.get(job_id)) is None:
                raise KeyError(f"Batch lookup job not found: {job_id}")
            jb["cancel_event"].set()
            if jb["state"] == "running":
                jb["current_step"] = "Stopping..."
            worker: threading.Thread | None = jb.get("thread")
        if worker is not None and worker.is_alive():
            worker.join(timeout=1.0)
        with self._lock:
            if (jb := self._jobs.get(job_id)) is None:
                return {"ok": True, "job_id": job_id, "state": "cancelled", "result": None}
            if jb["result"] is None:
                jb["result"] = _build_partial_result(
                    jb["completed_items"], dry_run=jb["dry_run"], include_unreleased=jb["include_unreleased"],
                    total_scanned=jb["total"], credentials=jb["credentials"], cancelled=True,
                )
            if jb["state"] == "running":
                jb["state"], jb["phase"], jb["ended_at"] = "cancelled", "cancelled", jb["ended_at"] or time.monotonic()
            st = self._snapshot_locked(jb)
        return {"ok": True, "job_id": job_id, "state": st["state"], "result": st["result"]}
