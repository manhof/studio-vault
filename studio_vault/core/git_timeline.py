"""Git commit history, semantic in-memory .als XML diffing, version restore, and branches."""

from __future__ import annotations

import gzip
import json
import logging
import os
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from typing import Any

from studio_vault.config.paths import sanitize_tilde, write_json_atomic
from studio_vault.core.als_standalone import compare_snapshots as _standalone_compare, parse_als_snapshot as _standalone_parse_snapshot
from studio_vault.core.release_and_mixes import resolve_als_disk_map
from studio_vault.core.skill_bridge import SkillBridge, ensure_git_identity
from studio_vault.storage.json_sync import ProjectJsonSync
from studio_vault.types import GitCommitDTO

logger = logging.getLogger("studio_vault.core")

_COMMIT_REF_RE = re.compile(r"^[0-9a-fA-F]{4,40}$|^HEAD(?:~\d+|\^\d*)?$")
_CONVENTIONAL_RE = re.compile(r"^([a-zA-Z_]+)(?:\([^)]*\))?:\s*")
_KIND_MAP: dict[str, str] = {
    "auto": "auto", "checkpoint": "checkpoint", "status": "status", "notes": "notes",
    "audio": "audio", "chore": "meta", "meta": "meta", "asset": "asset",
}


def _classify_commit_kind(subject: str) -> str:
    m = _CONVENTIONAL_RE.match(subject.strip())
    return _KIND_MAP.get(m.group(1).lower(), "other") if m else "other"


def _extract_bullets(body: str) -> tuple[str, ...]:
    out: list[str] = []
    for raw_line in body.splitlines():
        line = raw_line.strip()
        if line.startswith(("•", "-", "*")):
            clean = line.lstrip("•-*").strip()
            if clean:
                out.append(sanitize_tilde(clean))
    return tuple(out)


def _load_named_versions(proj_dir: Path | None) -> dict[str, str]:
    if proj_dir is None:
        return {}
    meta_path = proj_dir / "project.json"
    if not meta_path.is_file():
        return {}
    try:
        raw = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    nv = raw.get("named_versions") if isinstance(raw, dict) else None
    if not isinstance(nv, dict):
        return {}
    out: dict[str, str] = {}
    for key, val in nv.items():
        k = str(key or "").strip()
        label = str(val.get("name") if isinstance(val, dict) else val or "").strip()
        if k and label:
            out[k] = label
    return out


class GitTimelineService:
    """Provides commit timelines, in-memory semantic .als diffs, rollbacks, and branches."""

    def __init__(self, storage: Any, skill_bridge: SkillBridge) -> None:
        self._storage = storage
        self._skill_bridge = skill_bridge

    def _resolve_repo_and_als(self, project_id: str, als_filename: str | None = None) -> tuple[dict[str, Any], Path, Path | None, Path | None]:
        row = self._storage.get_project_row(project_id)
        if row is None:
            raise KeyError(f"Project not found: {project_id}")
        proj_dir = Path(str(row["project_dir"])).resolve()
        song_dir = Path(str(row["song_folder"])).resolve()
        git_raw = row.get("git_dir")
        git_dir: Path | None = Path(str(git_raw)).resolve() if git_raw else None
        if git_dir is None or not (git_dir / ".git").exists():
            git_dir = next((c for c in (proj_dir, song_dir) if (c / ".git").exists()), None)
        target_name = (als_filename or row.get("als_file") or "").strip()
        als_map = resolve_als_disk_map(row)
        als_path: Path | None = None
        if target_name:
            t_low = target_name.lower()
            b_low = os.path.basename(target_name).lower()
            als_path = (
                als_map.get(target_name)
                or next((p for k, p in als_map.items() if k.lower() == t_low or p.name.lower() == b_low), None)
                or ((proj_dir / os.path.basename(target_name)) if (proj_dir / os.path.basename(target_name)).is_file() else None)
            )
        if als_path is None:
            als_path = next(iter(als_map.values()), None)
        return row, proj_dir, git_dir, als_path

    def _cached_commits_fallback(self, project_id: str, limit: int, named: dict[str, str] | None = None) -> list[GitCommitDTO]:
        getter = getattr(self._storage, "get_cached_git_commits", None)
        if not callable(getter):
            return []
        cached = getter(project_id) or []
        nv = named or {}
        return [
            GitCommitDTO(
                commit_hash=str(c.get("commit_hash") or ""),
                short_hash=str(c.get("short_hash") or str(c.get("commit_hash") or "")[:7]),
                committed_at=str(c.get("committed_at") or ""),
                author=str(c.get("author") or ""),
                subject=sanitize_tilde(str(c.get("subject") or "")),
                body=sanitize_tilde(str(c.get("body") or "")),
                commit_kind=str(c.get("commit_kind") or "other"),
                bullets=tuple(sanitize_tilde(str(b)) for b in (c.get("bullets") or ())),
                version_name=nv.get(str(c.get("commit_hash") or "")) or nv.get(str(c.get("short_hash") or "")),
            )
            for c in cached[: max(1, min(250, int(limit)))]
        ]

    def list_commits(
        self, project_id: str, limit: int = 40, persist_cache: bool = True
    ) -> list[GitCommitDTO]:
        """List recent Git commits for a project, optionally caching parsed bullets in SQLite."""
        _, proj_dir, git_dir, _ = self._resolve_repo_and_als(project_id)
        safe_limit = max(1, min(250, int(limit)))
        named = _load_named_versions(proj_dir)
        if git_dir is None:
            return [] if persist_cache else self._cached_commits_fallback(project_id, safe_limit, named)
        fmt = "%H%x1f%h%x1f%aI%x1f%an%x1f%s%x1f%b%x1e"
        try:
            res = subprocess.run(
                ["git", "-C", str(git_dir), "log", f"-n{safe_limit}", f"--format={fmt}"],
                capture_output=True, text=True, check=False, timeout=10.0,
            )
            if res.returncode != 0 or not res.stdout.strip():
                return [] if persist_cache else self._cached_commits_fallback(project_id, safe_limit, named)
        except (OSError, subprocess.SubprocessError) as exc:
            logger.warning("git log failed in %s: %s", sanitize_tilde(git_dir), exc)
            return [] if persist_cache else self._cached_commits_fallback(project_id, safe_limit, named)

        commits: list[GitCommitDTO] = []
        for chunk in res.stdout.split("\x1e"):
            parts = chunk.lstrip("\n").split("\x1f", 5) if chunk.strip() else []
            if len(parts) < 6:
                continue
            chash, shorthash, committed_at, author, subject, body = parts
            ch, sh = chash.strip(), shorthash.strip()
            clean_subj, clean_body = sanitize_tilde(subject.strip()), sanitize_tilde(body.strip())
            commits.append(GitCommitDTO(
                commit_hash=ch, short_hash=sh, committed_at=committed_at.strip(),
                author=author.strip(), subject=clean_subj, body=clean_body,
                commit_kind=_classify_commit_kind(clean_subj), bullets=_extract_bullets(clean_body),
                version_name=named.get(ch) or named.get(sh),
            ))
        if (
            persist_cache
            and not getattr(self._storage, "read_only", False)
            and hasattr(self._storage, "cache_git_commits")
        ):
            self._storage.cache_git_commits(project_id, commits)
        return commits

    def set_version_name(self, project_id: str, commit_hash: str, name: str | None) -> dict[str, Any]:
        """Attach, rename, or clear a human-friendly name for a Git commit in project.json."""
        clean_ref = (commit_hash or "HEAD").strip() or "HEAD"
        if not _COMMIT_REF_RE.match(clean_ref):
            raise ValueError(f"Invalid commit reference: {commit_hash}")
        _, proj_dir, git_dir, _ = self._resolve_repo_and_als(project_id)
        if git_dir is None:
            raise RuntimeError("No Git repository found for this project.")
        rev = subprocess.run(
            ["git", "-C", str(git_dir), "rev-parse", "--verify", f"{clean_ref}^{{commit}}"],
            capture_output=True, text=True, check=False, timeout=5.0,
        )
        if rev.returncode != 0 or not rev.stdout.strip():
            raise ValueError(f"Commit not found: {clean_ref}")
        full_hash = rev.stdout.strip()
        short_hash = full_hash[:7]
        clean_name = re.sub(r"\s+", " ", (name or "").strip())[:80]

        meta_path = proj_dir / "project.json"
        data: dict[str, Any] = {}
        if meta_path.is_file():
            try:
                loaded = json.loads(meta_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data = loaded
            except (OSError, ValueError):
                data = {}
        nv = data.get("named_versions")
        if not isinstance(nv, dict):
            nv = {}
        nv.pop(short_hash, None)
        if clean_name:
            nv[full_hash] = {"name": clean_name, "updated_at": datetime.now().isoformat()}
        else:
            nv.pop(full_hash, None)
        if nv:
            data["named_versions"] = nv
        else:
            data.pop("named_versions", None)
        write_json_atomic(meta_path, data)
        return {
            "ok": True,
            "commit_hash": full_hash,
            "short_hash": short_hash,
            "version_name": clean_name or None,
            "commits": self.list_commits(project_id, limit=40),
        }

    def _rev_exists(self, git_dir: Path, rev: str) -> bool:
        res = subprocess.run(
            ["git", "-C", str(git_dir), "rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}"],
            capture_output=True, text=True, check=False, timeout=5.0,
        )
        return res.returncode == 0

    def _read_snapshot(self, git_dir: Path | None, als_path: Path, rev: str) -> dict[str, Any] | None:
        als_core = self._skill_bridge.get_lib("als_core")
        parse_fn = als_core.parse_als_snapshot if als_core is not None else _standalone_parse_snapshot
        try:
            if rev.upper() in ("WORKTREE", "DISK", ""):
                if not als_path.is_file():
                    return None
                if als_core is not None:
                    return dict(parse_fn(als_core.read_als_xml(str(als_path))))
                with gzip.open(als_path, "rb") as handle:
                    return dict(parse_fn(ET.parse(handle).getroot()))
            if git_dir is None:
                return None
            rel_posix = Path(os.path.relpath(str(als_path), str(git_dir))).as_posix()
            show = subprocess.run(["git", "-C", str(git_dir), "show", f"{rev}:{rel_posix}"], capture_output=True, check=False, timeout=10.0)
            if show.returncode != 0 or not show.stdout:
                return None
            return dict(parse_fn(ET.fromstring(gzip.decompress(show.stdout))))
        except (OSError, subprocess.SubprocessError, gzip.BadGzipFile, ET.ParseError, ValueError) as exc:
            logger.warning("Failed reading .als snapshot (%s @ %s): %s", als_path.name, rev, exc)
            return None

    def diff_als(self, project_id: str, als_filename: str | None = None, rev_old: str = "HEAD~1", rev_new: str = "WORKTREE") -> dict[str, Any]:
        """Compute semantic musical .als diff between two Git revisions or WORKTREE."""
        _, _, git_dir, als_path = self._resolve_repo_and_als(project_id, als_filename)
        if als_path is None:
            return {"als_file": None, "rev_old": rev_old, "rev_new": rev_new, "status": "missing", "summary": "No .als file found", "bullets": []}

        eff_old, initial_repo = rev_old, False
        if git_dir is not None and rev_old == "HEAD~1" and not self._rev_exists(git_dir, "HEAD~1"):
            if rev_new.upper() in ("WORKTREE", "DISK", "") and self._rev_exists(git_dir, "HEAD"):
                eff_old = "HEAD"
            else:
                initial_repo = True

        snap_new = self._read_snapshot(git_dir, als_path, rev_new)
        if snap_new is None:
            return {"als_file": als_path.name, "rev_old": eff_old, "rev_new": rev_new, "status": "unreadable", "summary": "Unable to read target .als snapshot", "bullets": []}

        empty_snap: dict[str, Any] = {"tempo": None, "scale": "", "engine": "", "master_devices": [], "tracks": {}}
        loaded_old = None if initial_repo else self._read_snapshot(git_dir, als_path, eff_old)
        snap_old = loaded_old if loaded_old is not None else empty_snap
        status = "initial_commit" if loaded_old is None else "modified"

        als_core = self._skill_bridge.get_lib("als_core")
        bullets = list((als_core.compare_snapshots if als_core is not None else _standalone_compare)(snap_old, snap_new))
        if status == "modified" and not bullets:
            status = "unchanged"

        old_tracks, new_tracks = snap_old.get("tracks", {}), snap_new.get("tracks", {})
        old_m, new_m = snap_old.get("master_devices", []), snap_new.get("master_devices", [])
        return {
            "als_file": als_path.name, "rev_old": eff_old, "rev_new": rev_new, "status": status,
            "summary": f"{len(bullets)} musical change(s)" if bullets else "No musical parameter changes",
            "tempo": {"old": snap_old.get("tempo"), "new": snap_new.get("tempo"), "changed": snap_old.get("tempo") != snap_new.get("tempo")},
            "scale": {"old": snap_old.get("scale"), "new": snap_new.get("scale"), "changed": snap_old.get("scale") != snap_new.get("scale")},
            "master_devices": {"added": [d for d in new_m if d not in old_m], "removed": [d for d in old_m if d not in new_m], "current": new_m},
            "tracks_added": [t for t in new_tracks if t not in old_tracks],
            "tracks_removed": [t for t in old_tracks if t not in new_tracks],
            "mixer_deltas": [b for b in bullets if b.startswith(("Volume ", "Pan ", "Muted ", "Unmuted ", "Soloed "))],
            "plugin_deltas": [b for b in bullets if ("Plugin" in b or b.startswith(("Added ", "Removed ", "Modified ", "Master:"))) and not b.startswith("Added track")],
            "automation_deltas": [b for b in bullets if "automation curve" in b],
            "bullets": bullets,
        }

    def restore_version(self, project_id: str, commit_hash: str, als_filename: str | None = None) -> dict[str, Any]:
        """Restore an .als file from a past Git commit after saving an APFS CoW .bak backup."""
        clean_hash = (commit_hash or "").strip()
        if not _COMMIT_REF_RE.match(clean_hash):
            raise ValueError(f"Invalid commit reference: {commit_hash}")
        row, proj_dir, git_dir, als_path = self._resolve_repo_and_als(project_id, als_filename)
        if git_dir is None or als_path is None:
            raise FileNotFoundError("Git repository or .als file not found for project.")
        rel_path = Path(os.path.relpath(str(als_path), str(git_dir))).as_posix()

        ge = self._skill_bridge.get_lib("git_engine")
        backup_path: str | None = None
        if ge is not None:
            backup_path = ge.restore_file_from_commit(str(git_dir), clean_hash, rel_path)
        else:
            if als_path.is_file():
                backup_path = f"{als_path}.bak-{datetime.now().strftime('%Y%m%d%H%M%S')}"
                if subprocess.run(["cp", "-c", "-f", str(als_path), backup_path], capture_output=True, check=False).returncode != 0:
                    shutil.copy2(als_path, backup_path)
            res = subprocess.run(["git", "-C", str(git_dir), "restore", f"--source={clean_hash}", "--", rel_path], capture_output=True, text=True, check=False)
            if res.returncode != 0:
                raise RuntimeError(f"Git restore failed: {res.stderr.strip()}")

        self._skill_bridge.sync_project_metadata(proj_dir)
        ProjectJsonSync.ingest_project_json(self._storage, str(row["song_folder"]), str(proj_dir), str(git_dir), force=True)
        named = _load_named_versions(proj_dir)
        rev = subprocess.run(["git", "-C", str(git_dir), "rev-parse", "--verify", f"{clean_hash}^{{commit}}"], capture_output=True, text=True, check=False, timeout=5.0)
        resolved = rev.stdout.strip() if rev.returncode == 0 and rev.stdout.strip() else clean_hash
        v_name = named.get(resolved) or named.get(resolved[:7]) or named.get(clean_hash)
        return {"ok": True, "als_file": als_path.name, "commit_hash": clean_hash, "version_name": v_name, "backup_tilde": sanitize_tilde(backup_path)}

    def create_experiment_branch(self, project_id: str, branch_name: str, commit_hash: str | None = None) -> dict[str, Any]:
        """Create and switch to an experiment Git branch, optionally anchored at commit_hash."""
        clean_branch = re.sub(r"[^a-zA-Z0-9._/-]+", "-", (branch_name or "").strip()).strip("-./")
        if not clean_branch or ".." in clean_branch:
            raise ValueError(f"Invalid branch name: {branch_name}")
        clean_hash = (commit_hash or "").strip() or None
        if clean_hash and not _COMMIT_REF_RE.match(clean_hash):
            raise ValueError(f"Invalid commit reference: {commit_hash}")
        _, _, git_dir, _ = self._resolve_repo_and_als(project_id)
        if git_dir is None:
            raise RuntimeError("No Git repository found for this project.")
        ensure_git_identity(git_dir)
        ge = self._skill_bridge.get_lib("git_engine")
        if ge is not None:
            ge.switch_experiment_branch(str(git_dir), clean_branch, clean_hash)
        else:
            cmd = ["git", "-C", str(git_dir), "switch", "-c", clean_branch] + ([clean_hash] if clean_hash else [])
            res = subprocess.run(cmd, capture_output=True, text=True, check=False)
            if res.returncode != 0:
                raise RuntimeError(f"Git branch creation failed: {res.stderr.strip()}")
        return {"ok": True, "branch": clean_branch, "commit_hash": clean_hash or "HEAD"}
