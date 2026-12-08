"""Bidirectional project.json <-> SQLite mapper and debounced GitSyncQueue."""

from __future__ import annotations

import json
import logging
import os
import subprocess
import threading
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from studio_vault.config.paths import expand_path, file_sha256, sanitize_tilde, stable_id, write_json_atomic
from studio_vault.config.settings import camelot_for_scale
from studio_vault.storage.connection import utc_now_iso
from studio_vault.storage.lyrics_sync import reconcile_sidecar_on_ingest, sidecar_git_stage_path, sidecar_is_newer, sync_sidecar_to_disk

if TYPE_CHECKING:
    from studio_vault.storage import StudioStorage

logger = logging.getLogger("studio_vault.storage.sync")


def _extract_versions_list(data: dict[str, Any], active_als: str | None) -> list[dict[str, Any]]:
    raw_versions = data.get("versions")
    pinned_set = {str(x).strip() for x in (data.get("pinned_files") or []) if x and str(x).strip()}
    versions: list[dict[str, Any]] = []
    if isinstance(raw_versions, dict):
        for fname, info in raw_versions.items():
            meta = info if isinstance(info, dict) else {}
            versions.append({
                "filename": str(fname),
                "mix_type": meta.get("mix_type") or "Main / Original Mix",
                "iteration": meta.get("iteration"),
                "bpm": meta.get("bpm", data.get("bpm")),
                "scale": meta.get("scale", data.get("scale")),
                "is_active": str(fname) == str(active_als or ""),
                "is_pinned": bool(str(fname) in pinned_set or meta.get("pinned", meta.get("is_pinned", False))),
                "previous_iterations": list(meta.get("previous_iterations") or []),
                "last_modified": meta.get("last_modified"),
            })
    elif isinstance(raw_versions, list):
        for it in raw_versions:
            if isinstance(it, dict) and it.get("filename"):
                item = dict(it)
                item["is_pinned"] = bool(str(item["filename"]) in pinned_set or item.get("is_pinned", item.get("pinned", False)))
                versions.append(item)

    if not versions and active_als:
        versions.append({
            "filename": str(active_als), "mix_type": "Main / Original Mix",
            "iteration": data.get("iteration"), "bpm": data.get("bpm"), "scale": data.get("scale"),
            "is_active": True, "is_pinned": str(active_als) in pinned_set, "previous_iterations": [],
            "last_modified": data.get("updated_at"),
        })
    return versions


def _build_record_from_payload(
    *, project_id: str, song_path: Path, proj_path: Path, git_dir: str | None,
    meta_file: Path, data: dict[str, Any], mtime_ns: int | None, sha256: str | None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    active_als = data.get("als_file") or data.get("active_version") or None
    scale = data.get("scale") or None
    release = dict(data["release"]) if isinstance(data.get("release"), dict) else {}
    record: dict[str, Any] = {
        "project_id": project_id, "song_folder": str(song_path), "project_dir": str(proj_path),
        "git_dir": git_dir, "meta_path": str(meta_file),
        "title": str(data.get("title") or song_path.name),
        "artist": data.get("artist"), "remixer": data.get("remixer"),
        "project_type": str(data.get("project_type") or "original"),
        "status": str(data.get("status") or "spark"),
        "bpm": data.get("bpm"), "scale": scale,
        "camelot": data.get("camelot") or camelot_for_scale(scale),
        "genre": data.get("genre") or release.get("genre") or None,
        "bounce_date": data.get("bounce_date"), "als_file": active_als,
        "iteration": data.get("iteration"), "engine": data.get("engine"),
        "featured_artists": list(data.get("featured_artists") or []),
        "collaborators": list(data.get("additional_collaborators") or data.get("collaborators") or []),
        "pinned_files": list(data.get("pinned_files") or []), "release": release,
        "mastering": dict(data["mastering"]) if isinstance(data.get("mastering"), dict) else {},
        "artwork": dict(data["artwork"]) if isinstance(data.get("artwork"), dict) else {},
        "merged_project_dirs": list(data["merged_project_dirs"]) if isinstance(data.get("merged_project_dirs"), list) else [],
        "history": list(data.get("history") or []),
        "demo_submissions": list(data.get("demo_submissions") or []),
        "promo_reports": list(data.get("promo_reports") or []),
        "mix_meta": dict(data["mix_meta"]) if isinstance(data.get("mix_meta"), dict) else {},
        "lyrics": dict(data["lyrics"]) if isinstance(data.get("lyrics"), dict) else {},
        "is_bootleg": bool(data.get("is_bootleg")) or str(data.get("project_type") or "").strip().lower() == "bootleg",
        "meta_mtime_ns": mtime_ns, "meta_sha256": sha256,
        "created_at": data.get("created_at"), "updated_at": data.get("updated_at") or utc_now_iso(),
    }
    return record, _extract_versions_list(data, active_als)


class ProjectJsonSync:
    """Bidirectional synchronizer between on-disk project.json and SQLite."""

    @staticmethod
    def ingest_project_json(
        storage: StudioStorage, song_folder: str, project_dir: str, git_dir: str | None, force: bool = False,
    ) -> str:
        proj_path = expand_path(project_dir)
        song_path = expand_path(song_folder) if song_folder else proj_path
        git_resolved = str(expand_path(git_dir)) if git_dir else None
        project_id = stable_id(str(proj_path))
        meta_file = proj_path / "project.json"

        existing = storage.get_project_row(project_id)
        mtime_ns: int | None = None
        sha256: str | None = None
        data: dict[str, Any] = {}

        if meta_file.is_file():
            try:
                mtime_ns = meta_file.stat().st_mtime_ns
            except OSError:
                mtime_ns = None
            sidecar_newer = sidecar_is_newer(proj_path, mtime_ns)
            if not force and not sidecar_newer and existing is not None and mtime_ns is not None and existing.get("meta_mtime_ns") == mtime_ns:
                return project_id
            try:
                sha256 = file_sha256(meta_file)
                if not force and not sidecar_newer and existing is not None and sha256 and existing.get("meta_sha256") == sha256:
                    with storage.transaction():
                        storage._conn.execute("UPDATE projects SET meta_mtime_ns = ? WHERE project_id = ?;", (mtime_ns, project_id))
                    return project_id
                parsed = json.loads(meta_file.read_text(encoding="utf-8"))
                if isinstance(parsed, dict):
                    data = parsed
            except (OSError, json.JSONDecodeError, ValueError) as exc:
                logger.warning("Failed reading %s: %s", sanitize_tilde(meta_file), exc)

        merged_lyrics, lyrics_changed = reconcile_sidecar_on_ingest(proj_path, meta_file, data)
        if lyrics_changed:
            data["lyrics"] = merged_lyrics
            if meta_file.is_file():
                data["updated_at"] = utc_now_iso()
                write_json_atomic(meta_file, data)
                mtime_ns, sha256 = meta_file.stat().st_mtime_ns, file_sha256(meta_file)

        merged_into = str(data.get("merged_into") or "").strip() if data else ""
        if merged_into and merged_into != project_id and storage.get_project_row(merged_into) is not None:
            with storage.transaction():
                for tbl in ("als_versions", "bounces", "artwork_thumbs", "git_commits_cache", "projects"):
                    storage._conn.execute(f"DELETE FROM {tbl} WHERE project_id = ?;", (project_id,))
            return merged_into

        record, versions = _build_record_from_payload(
            project_id=project_id, song_path=song_path, proj_path=proj_path,
            git_dir=git_resolved, meta_file=meta_file, data=data, mtime_ns=mtime_ns, sha256=sha256,
        )
        raw_notes = data.get("notes") if isinstance(data.get("notes"), list) else []
        raw_markers = data.get("feedback_markers") if isinstance(data.get("feedback_markers"), list) else []
        with storage.transaction():
            storage.upsert_project_record(record, versions)
            storage.replace_project_notes_from_json(project_id, raw_notes)
            storage.replace_project_markers_from_json(project_id, raw_markers)
        return project_id

    @staticmethod
    def write_project_json(
        storage: StudioStorage, project_id: str,
        mutator_fn: Callable[[dict[str, Any]], None] | None = None,
        status_note: str | None = None,
    ) -> dict[str, Any]:
        with storage.transaction():
            row = storage.get_project_row(project_id)
            if row is None:
                raise KeyError(f"Project not found: {project_id}")

            meta_file = Path(str(row["meta_path"]))
            data: dict[str, Any] = {}
            if meta_file.is_file():
                try:
                    loaded = json.loads(meta_file.read_text(encoding="utf-8"))
                    data = loaded if isinstance(loaded, dict) else {}
                except (OSError, json.JSONDecodeError, ValueError):
                    data = {}

            if not data:
                data = {
                    "title": row["title"], "artist": row["artist"], "remixer": row["remixer"],
                    "previous_titles": list(row.get("previous_titles") or []),
                    "featured_artists": list(row["featured_artists"]),
                    "additional_collaborators": list(row["collaborators"]),
                    "project_type": row["project_type"], "status": row["status"],
                    "bpm": str(row["bpm"]) if row["bpm"] is not None else "120",
                    "scale": row["scale"] or "", "engine": row["engine"] or "Ableton Live",
                    "als_file": row["als_file"] or "", "bounce_date": row["bounce_date"],
                    "versions": {}, "pinned_files": list(row["pinned_files"]),
                    "release": dict(row["release"]), "mastering": dict(row["mastering"]),
                    "artwork": dict(row["artwork"]), "created_at": row["created_at"] or utc_now_iso(),
                    "history": list(row["history"]),
                    "demo_submissions": list(row.get("demo_submissions") or []),
                    "promo_reports": list(row.get("promo_reports") or []),
                    "mix_meta": dict(row.get("mix_meta") or {}), "lyrics": dict(row.get("lyrics") or {}), "is_bootleg": bool(row.get("is_bootleg")),
                }

            prev_status = str(data.get("status") or row.get("status") or "spark")
            if mutator_fn is not None:
                mutator_fn(data)

            data["notes"] = [
                {"id": n.note_id, "content": n.content, "category": n.category, "pinned": n.pinned,
                 "resolved": n.resolved, "created_at": n.created_at, "updated_at": n.updated_at}
                for n in storage.list_notes(project_id)
            ]
            data["feedback_markers"] = [
                {"id": m.marker_id, "bounce_file": m.bounce_file, "mix_version": m.mix_version,
                 "timestamp_sec": m.timestamp_sec, "timestamp_fmt": m.timestamp_fmt, "content": m.content,
                 "category": m.category, "resolved": m.resolved, "created_at": m.created_at, "updated_at": m.updated_at}
                for m in storage.list_markers(project_id)
            ]

            now_iso = utc_now_iso()
            new_status = str(data.get("status") or prev_status)
            if status_note or new_status != prev_status:
                hist = data.setdefault("history", [])
                if not isinstance(hist, list):
                    hist = []
                    data["history"] = hist
                hist.append({"status": new_status, "timestamp": now_iso, "note": status_note or f"Status changed to {new_status}"})

            data["updated_at"] = now_iso
            if isinstance(data.get("lyrics"), dict) and data["lyrics"]:
                sync_sidecar_to_disk(Path(str(row["project_dir"])), data["lyrics"])
            write_json_atomic(meta_file, data)
            mtime_ns, sha256 = meta_file.stat().st_mtime_ns, file_sha256(meta_file)
            record, versions = _build_record_from_payload(
                project_id=project_id, song_path=Path(str(row["song_folder"])),
                proj_path=Path(str(row["project_dir"])), git_dir=row.get("git_dir"),
                meta_file=meta_file, data=data, mtime_ns=mtime_ns, sha256=sha256,
            )
            storage.upsert_project_record(record, versions)
            return data


class GitSyncQueue:
    """Debounced per-project Git commit queue for project.json updates."""

    def __init__(
        self, storage: StudioStorage, debounce_sec: float = 15.0,
        on_committed: Callable[[str, str], None] | None = None,
    ) -> None:
        self._storage = storage
        self._debounce_sec = max(0.05, float(debounce_sec))
        self._on_committed = on_committed
        self._lock = threading.RLock()
        self._timers: dict[str, threading.Timer] = {}
        self._reasons: dict[str, list[str]] = {}
        self._closed = False

    def schedule(self, project_id: str, reason: str = "Updated notes/metadata") -> None:
        with self._lock:
            if self._closed:
                return
            old_timer = self._timers.pop(project_id, None)
            if old_timer is not None:
                old_timer.cancel()
            reasons = self._reasons.setdefault(project_id, [])
            clean_reason = str(reason or "Updated notes/metadata").strip()
            if clean_reason and clean_reason not in reasons:
                reasons.append(clean_reason)
            self._storage.set_project_dirty_git(project_id, True)
            timer = threading.Timer(self._debounce_sec, self._fire_timer, args=(project_id,))
            timer.daemon = True
            self._timers[project_id] = timer
            timer.start()

    def _fire_timer(self, project_id: str) -> None:
        try:
            self.flush_project(project_id)
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            logger.warning("Auto-commit timer failed for %s: %s", project_id, exc)

    @staticmethod
    def _has_git_identity(git_dir: str) -> bool:
        for key in ("user.name", "user.email"):
            proc = subprocess.run(["git", "-C", git_dir, "config", "--get", key], capture_output=True, text=True, check=False, timeout=5.0)
            if proc.returncode != 0 or not proc.stdout.strip():
                return False
        return True

    def flush_project(self, project_id: str) -> str | None:
        with self._lock:
            if (timer := self._timers.pop(project_id, None)) is not None:
                timer.cancel()
            reasons = self._reasons.pop(project_id, [])

        row = self._storage.get_project_row(project_id)
        if row is None:
            return None
        git_dir, meta_path = row.get("git_dir"), row.get("meta_path")
        if not git_dir or not meta_path or not (Path(git_dir) / ".git").exists() or not Path(meta_path).is_file():
            self._storage.set_project_dirty_git(project_id, False)
            return None

        rel_meta = os.path.relpath(meta_path, git_dir)
        if rel_meta.startswith(".."):
            self._storage.set_project_dirty_git(project_id, False)
            return None

        stage_paths = [rel_meta]
        if rel_sidecar := sidecar_git_stage_path(Path(str(row["project_dir"])), git_dir):
            stage_paths.append(rel_sidecar)

        try:
            subprocess.run(["git", "-C", git_dir, "add", "-A", "--", *stage_paths], capture_output=True, text=True, check=True, timeout=10.0)
            diff_res = subprocess.run(["git", "-C", git_dir, "diff", "--cached", "--quiet", "--", *stage_paths], capture_output=True, text=True, check=False, timeout=10.0)
            if diff_res.returncode == 0:
                self._storage.set_project_dirty_git(project_id, False)
                return None

            title, summary = str(row.get("title") or "Untitled").strip(), "; ".join(reasons) if reasons else "Updated notes/metadata"
            cmd = ["git", "-C", git_dir] + ([] if self._has_git_identity(git_dir) else ["-c", "user.name=Studio Vault", "-c", "user.email=vault@local"])
            cmd.extend(["commit", "-m", f"notes({title}): {summary}", "--", *stage_paths])
            subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=15.0)
            commit_hash = subprocess.run(["git", "-C", git_dir, "rev-parse", "HEAD"], capture_output=True, text=True, check=True, timeout=5.0).stdout.strip()
            self._storage.set_project_dirty_git(project_id, False)
            if self._on_committed is not None and commit_hash:
                self._on_committed(project_id, commit_hash)
            return commit_hash or None
        except (OSError, subprocess.SubprocessError) as exc:
            logger.warning("Git commit failed for %s: %s", sanitize_tilde(git_dir), exc)
            return None

    def set_debounce_sec(self, debounce_sec: float) -> None:
        with self._lock:
            self._debounce_sec = max(0.05, float(debounce_sec))

    def flush_all(self) -> list[str]:
        with self._lock:
            pending_ids = set(self._timers.keys()) | set(self._reasons.keys())
        with self._storage._lock:
            rows = self._storage._conn.execute("SELECT project_id FROM projects WHERE dirty_git = 1;").fetchall()
            pending_ids.update(str(r["project_id"]) for r in rows)
        return [h for pid in sorted(pending_ids) if (h := self.flush_project(pid))]

    def shutdown(self) -> None:
        with self._lock:
            self._closed = True
            for timer in self._timers.values():
                timer.cancel()
        self.flush_all()
