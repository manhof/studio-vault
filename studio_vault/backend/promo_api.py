"""Demo submission log and promo feedback report attachment RPC mixin."""

from __future__ import annotations

import logging
import shutil
import subprocess
import uuid
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any

from studio_vault.config.paths import expand_path, sanitize_tilde
from studio_vault.core.safe_fs import move_to_trash
from studio_vault.storage.connection import utc_now_iso
from studio_vault.storage.json_sync import ProjectJsonSync

if TYPE_CHECKING:
    from studio_vault.storage import GitSyncQueue, StudioStorage

logger = logging.getLogger("studio_vault.backend.promo")

DEMO_OUTCOMES: tuple[str, ...] = (
    "sent",
    "heard",
    "interested",
    "feedback_received",
    "signed",
    "declined",
    "no_response",
)
_PROMO_DIR_NAME = "Promo Feedback"


def _copy_apfs_or_standard(src: Path, dest: Path) -> None:
    """Copy a local file using APFS CoW clone on macOS with shutil.copy2 fallback."""
    proc = subprocess.run(
        ["cp", "-c", str(src), str(dest)],
        capture_output=True,
        text=True,
        check=False,
        timeout=15.0,
    )
    if proc.returncode != 0:
        shutil.copy2(src, dest)


def _unique_dest_path(target_dir: Path, filename: str) -> Path:
    safe_name = Path(filename).name.strip() or "promo_report"
    cand = target_dir / safe_name
    if not cand.exists():
        return cand
    stem, suffix = cand.stem, cand.suffix
    idx = 2
    while (alt := target_dir / f"{stem} ({idx}){suffix}").exists():
        idx += 1
    return alt


def _validate_outcome(outcome: str | None) -> str:
    clean = str(outcome or "sent").strip().lower()
    if clean not in DEMO_OUTCOMES:
        raise ValueError(f"Unsupported demo outcome '{outcome}'. Allowed: {', '.join(DEMO_OUTCOMES)}")
    return clean


class PromoApiMixin:
    """RPC endpoints for multi-send demo submissions and promo feedback report attachments."""

    storage: StudioStorage
    git_queue: GitSyncQueue

    def api_add_demo_submission(
        self,
        project_id: str,
        recipient: str,
        sent_date: str = "",
        outcome: str = "sent",
        feedback: str = "",
    ) -> dict[str, Any]:
        """Append a demo submission record to project.json + SQLite."""
        clean_recipient = str(recipient or "").strip()
        if not clean_recipient:
            raise ValueError("Recipient cannot be empty.")
        clean_date = str(sent_date or "").strip() or date.today().isoformat()
        clean_outcome = _validate_outcome(outcome)
        clean_feedback = str(feedback or "").strip()
        entry = {
            "id": f"sub_{uuid.uuid4().hex[:8]}",
            "recipient": clean_recipient,
            "sent_date": clean_date,
            "outcome": clean_outcome,
            "feedback": clean_feedback,
            "created_at": utc_now_iso(),
        }

        def _mutate(data: dict[str, Any]) -> None:
            subs = data.setdefault("demo_submissions", [])
            if not isinstance(subs, list):
                subs = []
                data["demo_submissions"] = subs
            subs.append(entry)

        ProjectJsonSync.write_project_json(self.storage, project_id, mutator_fn=_mutate)
        self.git_queue.schedule(project_id, f"Logged demo submission to {clean_recipient}")
        return self.api_get_project_detail(project_id)  # type: ignore[attr-defined]

    def api_update_demo_submission(
        self,
        project_id: str,
        submission_id: str,
        recipient: str | None = None,
        sent_date: str | None = None,
        outcome: str | None = None,
        feedback: str | None = None,
    ) -> dict[str, Any]:
        """Update an existing demo submission entry in place."""
        clean_id = str(submission_id or "").strip()
        if not clean_id:
            raise ValueError("submission_id is required.")

        def _mutate(data: dict[str, Any]) -> None:
            subs = data.get("demo_submissions")
            if not isinstance(subs, list):
                raise KeyError(f"Demo submission not found: {clean_id}")
            for item in subs:
                if isinstance(item, dict) and str(item.get("id")) == clean_id:
                    if recipient is not None:
                        val = str(recipient).strip()
                        if not val:
                            raise ValueError("Recipient cannot be empty.")
                        item["recipient"] = val
                    if sent_date is not None:
                        item["sent_date"] = str(sent_date).strip() or date.today().isoformat()
                    if outcome is not None:
                        item["outcome"] = _validate_outcome(outcome)
                    if feedback is not None:
                        item["feedback"] = str(feedback).strip()
                    item["updated_at"] = utc_now_iso()
                    return
            raise KeyError(f"Demo submission not found: {clean_id}")

        ProjectJsonSync.write_project_json(self.storage, project_id, mutator_fn=_mutate)
        self.git_queue.schedule(project_id, "Updated demo submission")
        return self.api_get_project_detail(project_id)  # type: ignore[attr-defined]

    def api_delete_demo_submission(self, project_id: str, submission_id: str) -> dict[str, Any]:
        """Remove a demo submission entry from project.json + SQLite."""
        clean_id = str(submission_id or "").strip()

        def _mutate(data: dict[str, Any]) -> None:
            subs = data.get("demo_submissions")
            if not isinstance(subs, list):
                return
            data["demo_submissions"] = [
                item for item in subs if not (isinstance(item, dict) and str(item.get("id")) == clean_id)
            ]

        ProjectJsonSync.write_project_json(self.storage, project_id, mutator_fn=_mutate)
        self.git_queue.schedule(project_id, "Removed demo submission")
        return self.api_get_project_detail(project_id)  # type: ignore[attr-defined]

    def api_attach_promo_report(
        self,
        project_id: str,
        source_path: str,
        notes: str = "",
    ) -> dict[str, Any]:
        """Copy a promo feedback report file into <Song_Folder>/Promo Feedback/ and record it."""
        row = self.storage.get_project_row(project_id)
        if row is None:
            raise KeyError(f"Project not found: {project_id}")
        src = expand_path(source_path)
        if not src.is_file():
            raise FileNotFoundError(f"Promo report file not found: {sanitize_tilde(src)}")

        song_folder = expand_path(str(row["song_folder"]))
        promo_dir = song_folder / _PROMO_DIR_NAME
        promo_dir.mkdir(parents=True, exist_ok=True)
        dest = _unique_dest_path(promo_dir, src.name)
        _copy_apfs_or_standard(src, dest)

        entry = {
            "id": f"prm_{uuid.uuid4().hex[:8]}",
            "filename": dest.name,
            "rel_path": f"{_PROMO_DIR_NAME}/{dest.name}",
            "uploaded_at": utc_now_iso(),
            "notes": str(notes or "").strip(),
        }

        def _mutate(data: dict[str, Any]) -> None:
            reports = data.setdefault("promo_reports", [])
            if not isinstance(reports, list):
                reports = []
                data["promo_reports"] = reports
            reports.append(entry)

        ProjectJsonSync.write_project_json(self.storage, project_id, mutator_fn=_mutate)
        self.git_queue.schedule(project_id, f"Attached promo report {dest.name}")
        return self.api_get_project_detail(project_id)  # type: ignore[attr-defined]

    def api_delete_promo_report(
        self,
        project_id: str,
        report_id: str,
        delete_file: bool = False,
    ) -> dict[str, Any]:
        """Detach a promo feedback report record and optionally remove the bundled file."""
        clean_id = str(report_id or "").strip()
        row = self.storage.get_project_row(project_id)
        if row is None:
            raise KeyError(f"Project not found: {project_id}")
        removed_rel: list[str] = []

        def _mutate(data: dict[str, Any]) -> None:
            reports = data.get("promo_reports")
            if not isinstance(reports, list):
                return
            kept = []
            for item in reports:
                if isinstance(item, dict) and str(item.get("id")) == clean_id:
                    if item.get("rel_path"):
                        removed_rel.append(str(item["rel_path"]))
                else:
                    kept.append(item)
            data["promo_reports"] = kept

        ProjectJsonSync.write_project_json(self.storage, project_id, mutator_fn=_mutate)
        if delete_file and removed_rel:
            song_folder = expand_path(str(row["song_folder"])).resolve()
            for rel in removed_rel:
                candidate = (song_folder / rel).resolve()
                if song_folder in candidate.parents and candidate.is_file():
                    move_to_trash(candidate)
        self.git_queue.schedule(project_id, "Removed promo report")
        return self.api_get_project_detail(project_id)  # type: ignore[attr-defined]

    def api_batch_add_demo_submissions(
        self, project_ids: list[str], recipient: str, sent_date: str = "", outcome: str = "sent", feedback: str = "",
    ) -> dict[str, Any]:
        """Log a demo submission across multiple selected projects in one batch."""
        clean_recipient = str(recipient or "").strip()
        if not clean_recipient:
            raise ValueError("Recipient cannot be empty.")
        clean_ids = [str(p).strip() for p in (project_ids or []) if str(p).strip()]
        if not clean_ids:
            raise ValueError("Select at least one track.")
        clean_date, clean_outcome, clean_feedback = str(sent_date or "").strip() or date.today().isoformat(), _validate_outcome(outcome), str(feedback or "").strip()
        now_iso, updated_ids = utc_now_iso(), []

        for pid in dict.fromkeys(clean_ids):
            if self.storage.get_project_row(pid) is None:
                continue
            entry = {
                "id": f"sub_{uuid.uuid4().hex[:8]}", "recipient": clean_recipient, "sent_date": clean_date,
                "outcome": clean_outcome, "feedback": clean_feedback, "created_at": now_iso,
            }
            ProjectJsonSync.write_project_json(
                self.storage, pid,
                mutator_fn=lambda data, e=entry: data.setdefault("demo_submissions", []).append(e)
                if isinstance(data.get("demo_submissions"), list) else data.__setitem__("demo_submissions", [e]),
            )
            self.git_queue.schedule(pid, f"Logged demo submission to {clean_recipient}")
            updated_ids.append(pid)
        return {"ok": True, "updated_count": len(updated_ids), "project_ids": updated_ids}

    def api_list_all_demo_submissions(self) -> list[dict[str, Any]]:
        """Return all logged demo submissions across the library, newest first."""
        out: list[dict[str, Any]] = []
        for row in self.storage.list_raw_project_rows():
            for sub in (row.get("demo_submissions") or []):
                if not isinstance(sub, dict) or not sub.get("id"):
                    continue
                out.append({
                    "project_id": str(row["project_id"]), "title": str(row.get("title") or "Untitled"),
                    "artist": row.get("artist"), "status": str(row.get("status") or "spark"),
                    "submission_id": str(sub["id"]), "recipient": str(sub.get("recipient") or ""),
                    "sent_date": str(sub.get("sent_date") or ""), "outcome": str(sub.get("outcome") or "sent"),
                    "feedback": str(sub.get("feedback") or ""), "created_at": str(sub.get("created_at") or ""),
                })
        out.sort(key=lambda x: (x["sent_date"], x["created_at"], x["title"].lower()), reverse=True)
        return out

    def api_batch_update_demo_submissions(
        self, items: list[dict[str, str]], recipient: str | None = None,
        sent_date: str | None = None, outcome: str | None = None, feedback: str | None = None,
        feedback_mode: str = "replace",
    ) -> dict[str, Any]:
        """Group-edit multiple existing demo submissions across tracks (only provided fields)."""
        if not items:
            raise ValueError("Select at least one sent demo to update.")
        mode = str(feedback_mode or "replace").strip().lower()
        if mode not in ("replace", "append", "clear"):
            raise ValueError(f"Unsupported feedback_mode '{feedback_mode}'. Allowed: replace, append, clear")
        clean_recipient = str(recipient).strip() if recipient is not None and str(recipient).strip() else None
        clean_date = str(sent_date).strip() if sent_date is not None and str(sent_date).strip() else None
        clean_outcome = _validate_outcome(outcome) if outcome is not None and str(outcome).strip() else None
        clean_feedback = "" if mode == "clear" else (str(feedback).strip() if feedback is not None and str(feedback).strip() else None)
        if clean_recipient is None and clean_date is None and clean_outcome is None and clean_feedback is None and mode != "clear":
            raise ValueError("Provide at least one field to update.")

        by_pid: dict[str, set[str]] = {}
        for it in items:
            if isinstance(it, dict) and (pid := str(it.get("project_id") or "").strip()) and (sid := str(it.get("submission_id") or "").strip()):
                by_pid.setdefault(pid, set()).add(sid)

        updated_count, now_iso = 0, utc_now_iso()
        for pid, sids in by_pid.items():
            if self.storage.get_project_row(pid) is None:
                continue
            touched = [0]

            def _mutate(data: dict[str, Any], target_ids: set[str] = sids, counter: list[int] = touched) -> None:
                for entry in (data.get("demo_submissions") or []):
                    if isinstance(entry, dict) and str(entry.get("id") or "") in target_ids:
                        if clean_recipient is not None:
                            entry["recipient"] = clean_recipient
                        if clean_date is not None:
                            entry["sent_date"] = clean_date
                        if clean_outcome is not None:
                            entry["outcome"] = clean_outcome
                        if mode == "clear":
                            entry["feedback"] = ""
                        elif clean_feedback is not None:
                            prev = str(entry.get("feedback") or "").strip()
                            entry["feedback"] = f"{prev}\n{clean_feedback}" if (mode == "append" and prev) else clean_feedback
                        entry["updated_at"] = now_iso
                        counter[0] += 1

            ProjectJsonSync.write_project_json(self.storage, pid, mutator_fn=_mutate)
            if touched[0]:
                self.git_queue.schedule(pid, "Group-updated demo submissions")
                updated_count += touched[0]
        return {"ok": True, "updated_count": updated_count}
