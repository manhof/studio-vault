"""Git timeline, semantic .als diffing, checkpoints, rollbacks, Doctor, and Lookup RPC mixin."""

from __future__ import annotations

import logging
import subprocess
from typing import TYPE_CHECKING, Any

from studio_vault.config.paths import sanitize_tilde
from studio_vault.core.release_and_mixes import (
    build_pinned_mixes_for_row,
    discover_project_als_files,
    toggle_project_als_pin,
)
from studio_vault.core.release_enricher import (
    batch_enrich_released_projects,
    expand_and_apply_smart_link,
)
from studio_vault.storage.json_sync import ProjectJsonSync
from studio_vault.types import GitCommitDTO

if TYPE_CHECKING:
    from studio_vault.core import (
        DoctorService,
        GitTimelineService,
        LookupService,
        SkillBridge,
    )
    from studio_vault.storage import GitSyncQueue, StudioStorage

logger = logging.getLogger("studio_vault.backend")


class GitApiMixin:
    """RPC endpoints for Git commits, .als diffs/pins/rollbacks, Doctor checks, and catalog lookup."""

    storage: StudioStorage
    skill_bridge: SkillBridge
    git_timeline: GitTimelineService
    doctor_service: DoctorService
    lookup_service: LookupService
    git_queue: GitSyncQueue

    def _require_project_row(self, project_id: str) -> dict[str, Any]:
        row = self.storage.get_project_row(project_id)
        if row is None:
            raise KeyError(f"Project not found: {project_id}")
        return row

    def api_git_timeline(self, project_id: str, limit: int = 40) -> list[GitCommitDTO]:
        return self.git_timeline.list_commits(project_id, limit=int(limit))

    def api_git_diff_als(
        self,
        project_id: str,
        als_filename: str | None = None,
        rev_old: str = "HEAD~1",
        rev_new: str = "WORKTREE",
    ) -> dict[str, Any]:
        return self.git_timeline.diff_als(
            project_id,
            als_filename=als_filename,
            rev_old=rev_old,
            rev_new=rev_new,
        )

    def api_git_commit_now(
        self,
        project_id: str,
        message: str | None = None,
        version_name: str | None = None,
    ) -> dict[str, Any]:
        row = self._require_project_row(project_id)
        clean_vname = (version_name or "").strip()
        clean_msg = (message or "").strip() or clean_vname or "Session checkpoint"
        git_dir = row.get("git_dir") or row["project_dir"]
        if clean_vname and git_dir:
            st = subprocess.run(
                ["git", "-C", str(git_dir), "status", "--porcelain"],
                capture_output=True, text=True, check=False, timeout=5.0,
            )
            if st.returncode == 0 and not st.stdout.strip():
                self.storage.set_project_dirty_git(project_id, False)
                named_res = self.git_timeline.set_version_name(project_id, "HEAD", clean_vname)
                return {
                    "ok": True,
                    "noop": False,
                    "named_existing": True,
                    "version_name": named_res.get("version_name"),
                    "subject": f'Named latest version "{named_res.get("version_name")}"',
                    "details": [],
                    "commits": named_res.get("commits") or [],
                }
        try:
            res = self.skill_bridge.commit_checkpoint(row["project_dir"], clean_msg)
        except subprocess.CalledProcessError as exc:
            out_txt = f"{exc.stdout or ''} {exc.stderr or ''}".lower()
            if "nothing to commit" in out_txt or "working tree clean" in out_txt:
                self.storage.set_project_dirty_git(project_id, False)
                if clean_vname:
                    named_res = self.git_timeline.set_version_name(project_id, "HEAD", clean_vname)
                    return {
                        "ok": True,
                        "noop": False,
                        "named_existing": True,
                        "version_name": named_res.get("version_name"),
                        "subject": f'Named latest version "{named_res.get("version_name")}"',
                        "details": [],
                        "commits": named_res.get("commits") or [],
                    }
                return {
                    "ok": True,
                    "noop": True,
                    "subject": "Working tree clean",
                    "details": [],
                    "commits": self.git_timeline.list_commits(project_id, limit=40),
                }
            logger.warning(
                "Git checkpoint failed for %s: %s", sanitize_tilde(row["project_dir"]), exc
            )
            raise RuntimeError(f"Git commit failed: {sanitize_tilde(str(exc))}") from exc

        ProjectJsonSync.ingest_project_json(
            self.storage, row["song_folder"], row["project_dir"], row.get("git_dir"), force=True
        )
        self.storage.set_project_dirty_git(project_id, False)
        saved_vname: str | None = None
        if clean_vname:
            named_res = self.git_timeline.set_version_name(project_id, "HEAD", clean_vname)
            saved_vname = named_res.get("version_name")
            commits = named_res.get("commits") or []
        else:
            commits = self.git_timeline.list_commits(project_id, limit=40)
        return {
            "ok": True,
            "version_name": saved_vname,
            "subject": sanitize_tilde(str(res.get("subject") or clean_msg)),
            "details": [sanitize_tilde(str(d)) for d in (res.get("details") or [])],
            "commits": commits,
        }

    def api_git_name_version(
        self,
        project_id: str,
        commit_hash: str,
        name: str | None = None,
    ) -> dict[str, Any]:
        return self.git_timeline.set_version_name(project_id, commit_hash, name)

    def api_git_activate_als(self, project_id: str, filename: str) -> dict[str, Any]:
        row = self._require_project_row(project_id)
        res = self.skill_bridge.activate_als(row["project_dir"], filename)
        ProjectJsonSync.ingest_project_json(
            self.storage, row["song_folder"], row["project_dir"], row.get("git_dir"), force=True
        )
        active = str(res.get("active_als") or filename)
        self.git_queue.schedule(project_id, f"active .als -> {active}")
        updated_row = self._require_project_row(project_id)
        db_vers = self.storage.list_als_versions(project_id)
        return {
            "ok": True,
            "active_als": active,
            "meta_path_tilde": sanitize_tilde(res.get("meta_path")),
            "versions": discover_project_als_files(updated_row, db_vers),
            "pinned_mixes": build_pinned_mixes_for_row(updated_row, db_vers),
        }

    def api_git_pin_als(
        self,
        project_id: str,
        filename: str,
        pinned: bool = True,
        mix_type: str | None = None,
    ) -> dict[str, Any]:
        res = toggle_project_als_pin(
            self.storage, self.git_queue, project_id, filename, pinned=bool(pinned), mix_type=mix_type
        )
        updated_row = self._require_project_row(project_id)
        db_vers = self.storage.list_als_versions(project_id)
        return {
            **res,
            "versions": discover_project_als_files(updated_row, db_vers),
            "pinned_mixes": build_pinned_mixes_for_row(updated_row, db_vers),
        }

    def api_git_restore_version(
        self,
        project_id: str,
        commit_hash: str,
        als_filename: str | None = None,
    ) -> dict[str, Any]:
        res = self.git_timeline.restore_version(
            project_id, commit_hash, als_filename=als_filename
        )
        v_label = f'"{res["version_name"]}" ({commit_hash[:7]})' if res.get("version_name") else commit_hash[:7]
        self.push_notice(  # type: ignore[attr-defined]
            "info",
            "Version Restored",
            f"Restored {res.get('als_file')} from {v_label}.",
            project_id=project_id,
        )
        updated_row = self._require_project_row(project_id)
        return {
            **res,
            "versions": discover_project_als_files(updated_row, self.storage.list_als_versions(project_id)),
            "commits": self.git_timeline.list_commits(project_id, limit=30),
        }

    def api_git_experiment_branch(
        self,
        project_id: str,
        branch_name: str,
        commit_hash: str | None = None,
    ) -> dict[str, Any]:
        res = self.git_timeline.create_experiment_branch(
            project_id, branch_name, commit_hash=commit_hash
        )
        self.push_notice(  # type: ignore[attr-defined]
            "info",
            "Experiment Branch Active",
            f"Switched to branch '{res.get('branch')}'.",
            project_id=project_id,
        )
        return res

    def api_doctor_check(
        self, project_id: str, als_filename: str | None = None
    ) -> dict[str, Any]:
        return self.doctor_service.check_project(project_id, als_filename=als_filename)

    def api_pull_als_scale(
        self, project_id: str, als_filename: str | None = None
    ) -> dict[str, Any]:
        """Read musical scale & Camelot key directly from the project's Ableton .als file."""
        from studio_vault.config.settings import camelot_for_scale
        from studio_vault.core.als_standalone import parse_als_snapshot, read_als_xml

        _, _, _, als_path = self.git_timeline._resolve_repo_and_als(project_id, als_filename)
        if als_path is None or not als_path.is_file():
            return {"ok": False, "als_file": None, "scale": "", "camelot": None, "message": "No Ableton .als file found for this track."}
        try:
            snap = parse_als_snapshot(read_als_xml(als_path))
        except Exception as exc:
            return {"ok": False, "als_file": als_path.name, "scale": "", "camelot": None, "message": f"Could not read .als file: {sanitize_tilde(str(exc))}"}
        scale = str(snap.get("scale") or "").strip()
        cam = camelot_for_scale(scale) if scale else None
        return {
            "ok": bool(scale),
            "als_file": als_path.name,
            "scale": scale,
            "camelot": cam,
            "message": "" if scale else f"No musical scale set inside {als_path.name}.",
        }

    def api_online_lookup(
        self,
        project_id: str,
        title: str | None = None,
        artist: str | None = None,
        apply_result: bool = False,
        download_cover: bool = False,
        fill_smart_link: bool = False,
        overwrite_existing: bool = False,
        repair_polluted: bool = True,
    ) -> dict[str, Any]:
        res = self.lookup_service.lookup_project(
            project_id,
            title=title,
            artist=artist,
            apply=bool(apply_result),
            download_cover=bool(download_cover),
            fill_smart_link=bool(fill_smart_link),
            overwrite_existing=bool(overwrite_existing),
            repair_polluted=bool(repair_polluted),
        )
        if apply_result and res.get("applied"):
            self.git_queue.schedule(project_id, "applied online catalog metadata")
        return res

    def api_expand_smart_link(
        self, project_id: str, smart_url: str, apply: bool = False
    ) -> dict[str, Any]:
        return expand_and_apply_smart_link(
            self.storage, self.git_queue, project_id, smart_url, apply=bool(apply)
        )

    def api_batch_release_lookup(
        self,
        dry_run: bool = True,
        include_unreleased: bool = False,
        project_ids: list[str] | None = None,
        download_artwork: bool = True,
        fill_smart_link: bool = False,
        overwrite_existing: bool = False,
        repair_polluted: bool = True,
    ) -> dict[str, Any]:
        res = batch_enrich_released_projects(
            self.storage,
            self.skill_bridge,
            self.git_queue,
            self.lookup_service,
            dry_run=bool(dry_run),
            include_unreleased=bool(include_unreleased),
            project_ids=project_ids,
            download_artwork=bool(download_artwork),
            fill_smart_link=bool(fill_smart_link),
            overwrite_existing=bool(overwrite_existing),
            repair_polluted=bool(repair_polluted),
        )
        if not dry_run and res.get("updated_count"):
            self.push_notice(  # type: ignore[attr-defined]
                "ok",
                "Catalog Enriched",
                f"Applied release metadata to {res['updated_count']} project(s).",
            )
        return res
