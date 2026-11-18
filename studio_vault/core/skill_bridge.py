"""Safe library adapter for ableton-manager/scripts/lib/* with isolated test fallbacks."""

from __future__ import annotations

import gzip
import importlib
import json
import logging
import os
import subprocess
import sys
import threading
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from studio_vault.config.paths import expand_path, sanitize_tilde, write_json_atomic
from studio_vault.config.settings import AppSettings
from studio_vault.config.statuses import effective_status_lifecycle, resolve_status_key
from studio_vault.core.als_standalone import commit_saved_als_standalone, set_finder_color_tag

logger = logging.getLogger("studio_vault.core")

_STATUS_ALIASES: dict[str, tuple[str, ...]] = {
    "spark": ("idea", "demo", "seed"), "wip": ("working", "progress", "arranging", "in-progress"),
    "needing vocals": ("needs vocals", "need vocals", "vocals", "topline", "needing_vocals", "needs_vocals"),
    "feedback required": ("feedback", "review", "notes", "collab"), "ready to send": ("ready", "promo", "mastered", "done"),
    "signed/unreleased": ("signed", "contracted", "unreleased"), "signed/released": ("released", "published"),
    "archived": ("archive", "shelved", "parts", "for parts", "vault"), "dj_mix_hoe": ("dj mix - hoe", "dj mix hoe", "dj_mix_hoe"),
    "dj_mix_other": ("dj mix - other", "dj mix other", "other mix", "guest mix", "dj_mix_other"),
}
_LABEL_ALIASES = ("prds-direct", "prds direct", "prds_direct", "prds", "self-release", "self-released")


def ensure_git_identity(git_dir: str | Path) -> None:
    """Configure repo-local neutral Git author only when user.name/email are unset."""
    cwd = str(git_dir)
    try:
        for key, val in (("user.name", "Studio Vault"), ("user.email", "vault@local")):
            res = subprocess.run(["git", "config", key], cwd=cwd, capture_output=True, text=True)
            if res.returncode != 0 or not res.stdout.strip():
                subprocess.run(["git", "config", key, val], cwd=cwd, capture_output=True, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        logger.debug("Unable to verify git identity in %s: %s", sanitize_tilde(cwd), sanitize_tilde(str(exc)))


class SkillBridge:
    """Thread-safe bridge to ableton-manager pure library modules (never commands/*)."""

    def __init__(self, settings_fn: Callable[[], AppSettings]) -> None:
        self._settings_fn = settings_fn
        self._lock = threading.RLock()
        self._loaded_scripts_dir: str | None = None
        self._mods: dict[str, Any] = {}

    def settings(self) -> AppSettings:
        return self._settings_fn()

    def get_lib(self, name: str) -> Any | None:
        """Lazily import `lib.<name>` from configured `<ableton_skill_dir>/scripts`."""
        with self._lock:
            scripts_str = str(expand_path(self._settings_fn().ableton_skill_dir) / "scripts")
            if self._loaded_scripts_dir != scripts_str:
                self._mods.clear()
                self._loaded_scripts_dir = scripts_str
            if name in self._mods:
                return self._mods[name]
            if not os.path.isdir(os.path.join(scripts_str, "lib")):
                self._mods[name] = None
                return None
            if scripts_str not in sys.path:
                sys.path.insert(0, scripts_str)
            try:
                self._mods[name] = importlib.import_module(f"lib.{name}")
            except (ImportError, OSError, SyntaxError, ValueError) as exc:
                logger.warning("Failed to import lib.%s from %s: %s", name, sanitize_tilde(scripts_str), sanitize_tilde(str(exc)))
                self._mods[name] = None
            return self._mods[name]

    def find_hierarchy(self, start_path: str | Path) -> dict[str, Any] | None:
        target = expand_path(start_path)
        if not target.exists():
            return None
        curr = target.parent if target.is_file() else target
        pm = self.get_lib("project_meta")
        if pm is not None:
            try:
                hier = pm.find_project_hierarchy(str(curr))
                if hier and hier.get("project_dir"):
                    return hier
            except OSError as exc:
                logger.warning("find_project_hierarchy error on %s: %s", sanitize_tilde(curr), sanitize_tilde(str(exc)))
        return self._fallback_hierarchy(curr)

    def _fallback_hierarchy(self, curr: Path) -> dict[str, Any] | None:
        try:
            direct = sorted(str(p) for p in curr.iterdir() if p.is_file() and p.suffix == ".als" and not p.name.startswith("."))
        except OSError:
            return None
        project_dir, parent_folder, als_files = (curr, (curr.parent if curr.parent != curr and str(curr.parent) != "/" else None), direct) if (direct or (curr / "project.json").is_file()) else (None, None, [])
        if project_dir is None:
            for sub in sorted(p for p in curr.iterdir() if p.is_dir() and not p.name.startswith(".") and p.name != "Backup"):
                try:
                    sub_als = sorted(str(p) for p in sub.iterdir() if p.is_file() and p.suffix == ".als" and not p.name.startswith("."))
                except OSError:
                    continue
                if sub_als or (sub / "project.json").is_file():
                    project_dir, als_files, parent_folder = sub, sub_als, curr
                    break
        if project_dir is None:
            return None
        git_dir = next((str(p) for p in (project_dir, *project_dir.parents) if str(p) != "/" and (p / ".git").exists()), None)
        return {"project_dir": str(project_dir), "parent_folder": str(parent_folder) if parent_folder else None, "als_files": als_files, "git_dir": git_dir}

    def sync_project_metadata(self, project_dir: str | Path) -> tuple[str, dict[str, Any]]:
        pdir = expand_path(project_dir)
        hier = self.find_hierarchy(pdir) or {
            "project_dir": str(pdir), "parent_folder": str(pdir.parent),
            "als_files": sorted(str(p) for p in pdir.glob("*.als") if not p.name.startswith(".")),
            "git_dir": str(pdir) if (pdir / ".git").exists() else None,
        }
        pm = self.get_lib("project_meta")
        if pm is not None:
            data, meta_path = pm.load_or_create_metadata(hier)
            if data is not None and meta_path:
                pm.sync_multi_versions(data, hier)
                write_json_atomic(meta_path, data)
                return str(meta_path), data
        meta_file = Path(hier["project_dir"]) / "project.json"
        data = self._fallback_load_or_init(meta_file, hier)
        write_json_atomic(meta_file, data)
        return str(meta_file), data

    def _fallback_load_or_init(self, meta_file: Path, hier: dict[str, Any]) -> dict[str, Any]:
        now_iso = datetime.now().isoformat()
        if meta_file.is_file():
            try:
                with open(meta_file, encoding="utf-8") as handle:
                    loaded = json.load(handle)
                if isinstance(loaded, dict):
                    loaded.setdefault("versions", {})
                    loaded.setdefault("mastering", {"type": "unmastered", "files": []})
                    return loaded
            except (OSError, json.JSONDecodeError, ValueError) as exc:
                logger.warning("Corrupt project.json at %s: %s", sanitize_tilde(meta_file), sanitize_tilde(str(exc)))
        als_files = hier.get("als_files", [])
        title = Path(hier.get("parent_folder") or hier["project_dir"]).name
        title = title[:-8].strip() if title.lower().endswith(" project") else title
        versions = {os.path.basename(p): {"mix_type": "Main / Original Mix", "iteration": None, "previous_iterations": [], "bpm": "120", "scale": "", "last_modified": now_iso, "pinned": False} for p in als_files}
        return {
            "title": title or "Untitled", "artist": None, "featured_artists": [], "additional_collaborators": [],
            "remixer": None, "project_type": "original", "status": "spark", "bpm": "120", "scale": "",
            "engine": "Ableton Live", "als_file": os.path.basename(als_files[0]) if als_files else "",
            "versions": versions, "pinned_files": [], "unpinned_files": [], "release": {"label": None, "release_date": None, "links": {}},
            "mastering": {"type": "unmastered", "files": []}, "artwork": {"file": None, "original_source": None, "copied_at": None},
            "created_at": now_iso, "updated_at": now_iso, "history": [{"status": "spark", "timestamp": now_iso, "note": "Project initialized"}],
        }

    def _require_hierarchy(self, project_dir: str | Path) -> dict[str, Any]:
        hier = self.find_hierarchy(project_dir)
        if not hier or not hier.get("project_dir"):
            raise FileNotFoundError(f"Ableton project not found: {sanitize_tilde(project_dir)}")
        if hier.get("git_dir"):
            ensure_git_identity(hier["git_dir"])
        return hier

    def set_finder_tags(self, song_folder: str | Path, project_dir: str | Path, status_key: str) -> None:
        cfg = self._settings_fn()
        norm_status = self.normalize_status(status_key)
        lifecycle = effective_status_lifecycle(cfg)
        entry = next((s for s in lifecycle if s["key"].lower() == norm_status.lower()), None)
        tag_label = str((entry or {}).get("label") or norm_status)
        finder_tag = str((entry or {}).get("finder_tag") or "Gray")
        s_path, p_path = expand_path(song_folder), expand_path(project_dir)
        try:
            if p_path.exists():
                set_finder_color_tag(p_path, tag_label, finder_tag)
            if s_path.exists() and s_path != p_path:
                set_finder_color_tag(s_path, tag_label, finder_tag)
        except (OSError, subprocess.SubprocessError) as exc:
            logger.debug("Finder tag update skipped for %s: %s", sanitize_tilde(p_path), sanitize_tilde(str(exc)))

    def activate_als(self, project_dir: str | Path, filename: str) -> dict[str, Any]:
        tc = str(filename or "").strip()
        if not tc:
            raise ValueError("ALS filename is required.")
        hier, ge, pm = self._require_hierarchy(project_dir), self.get_lib("git_engine"), self.get_lib("project_meta")
        if ge is not None and pm is not None:
            data, meta_path = pm.load_or_create_metadata(hier)
            matched, err = ge.activate_version(hier, data, meta_path, tc)
            if err or not matched:
                raise ValueError(err or f"Could not activate {tc}")
            return {"ok": True, "active_als": matched, "meta_path": str(meta_path)}
        meta_path_str, data = self.sync_project_metadata(hier["project_dir"])
        pdir = Path(hier["project_dir"])
        from studio_vault.core.release_and_mixes import resolve_als_disk_map
        als_map = resolve_als_disk_map({"project_dir": str(pdir), "merged_project_dirs": data.get("merged_project_dirs")})
        cands = sorted(als_map.keys(), key=str.lower)
        tl = tc.lower()
        matched_fn = (
            next((c for c in cands if c == tc), None)
            or next((c for c in cands if c.lower() == tl), None)
            or next((c for c in cands if Path(c).stem.lower() == Path(tl).stem.lower()), None)
            or next((c for c in cands if tl in c.lower()), None)
        )
        if not matched_fn:
            raise ValueError(f"Could not find '{tc}' among project .als files.")
        data["als_file"], data["active_als_locked"], data["updated_at"] = matched_fn, True, datetime.now().isoformat()
        from studio_vault.core.rename_sync import reconcile_als_versions_and_title
        reconcile_als_versions_and_title(pdir, data)
        write_json_atomic(meta_path_str, data)
        return {"ok": True, "active_als": matched_fn, "meta_path": meta_path_str}

    def pin_als(self, project_dir: str | Path, filename: str, pinned: bool) -> dict[str, Any]:
        hier, ge, pm = self._require_hierarchy(project_dir), self.get_lib("git_engine"), self.get_lib("project_meta")
        if ge is not None and pm is not None:
            data, meta_path = pm.load_or_create_metadata(hier)
            matched, err = (ge.pin_mix_cut if pinned else ge.unpin_mix_cut)(hier, data, meta_path, filename)
            if err or not matched:
                raise ValueError(err or f"Could not update pin state for {filename}")
            return {"ok": True, "filename": matched, "pinned": bool(pinned), "pinned_files": data.get("pinned_files", [])}
        meta_path_str, data = self.sync_project_metadata(hier["project_dir"])
        pin_set, unpin_set, clean = set(data.get("pinned_files", [])), set(data.get("unpinned_files", [])), filename.strip()
        (pin_set.add if pinned else pin_set.discard)(clean)
        (unpin_set.discard if pinned else unpin_set.add)(clean)
        data["pinned_files"], data["unpinned_files"] = sorted(pin_set), sorted(unpin_set)
        write_json_atomic(meta_path_str, data)
        return {"ok": True, "filename": clean, "pinned": bool(pinned), "pinned_files": data["pinned_files"]}

    def commit_checkpoint(self, project_dir: str | Path, message: str) -> dict[str, Any]:
        hier = self._require_hierarchy(project_dir)
        if not hier.get("git_dir"):
            raise RuntimeError("No Git repository found for this project.")
        git_dir, clean_msg = hier["git_dir"], (message or "").strip() or "Session checkpoint"
        ge, pm = self.get_lib("git_engine"), self.get_lib("project_meta")
        if ge is not None and pm is not None:
            data, meta_path = pm.load_or_create_metadata(hier)
            subject, body_parts = ge.commit_checkpoint(hier, data, meta_path, note_message=clean_msg)
            return {"ok": True, "subject": subject, "details": body_parts}
        meta_path_str, data = self.sync_project_metadata(hier["project_dir"])
        now_iso = datetime.now().isoformat()
        data.setdefault("history", []).append({"status": data.get("status", "wip"), "timestamp": now_iso, "note": clean_msg})
        data["updated_at"] = now_iso
        write_json_atomic(meta_path_str, data)
        subject = f"checkpoint({data.get('title', 'Project')}): {clean_msg}"
        subprocess.run(["git", "add", "."], cwd=git_dir, capture_output=True, check=True)
        subprocess.run(["git", "commit", "-m", subject], cwd=git_dir, capture_output=True, check=True)
        return {"ok": True, "subject": subject, "details": []}

    def scaffold_new_project(self, parent_folder: str | Path, proj_dir: str | Path, als_files: list[str]) -> bool:
        p_parent, p_proj, norm_als = str(expand_path(parent_folder)), str(expand_path(proj_dir)), [str(expand_path(f)) for f in als_files]
        ac = self.get_lib("als_autocommit")
        if ac is not None:
            try:
                return bool(ac.auto_scaffold_project(p_parent, p_proj, norm_als, author_name="Studio Vault", author_email="vault@local"))
            except (OSError, subprocess.SubprocessError, ValueError, gzip.BadGzipFile, ET.ParseError) as exc:
                logger.warning("auto_scaffold_project failed on %s: %s", sanitize_tilde(p_parent), sanitize_tilde(str(exc)))
                return False
        if os.path.exists(os.path.join(p_parent, ".git")):
            return False
        try:
            subprocess.run(["git", "init", "-b", "main"], cwd=p_parent, capture_output=True, check=True)
            ensure_git_identity(p_parent)
            _, data = self.sync_project_metadata(p_proj)
            self.set_finder_tags(p_parent, p_proj, str(data.get("status") or "spark"))
            subprocess.run(["git", "add", "."], cwd=p_parent, capture_output=True, check=True)
            subprocess.run(["git", "commit", "-m", f"checkpoint({data.get('title', 'Project')}): Initial track repository setup"], cwd=p_parent, capture_output=True, check=True)
            return True
        except (OSError, subprocess.SubprocessError) as exc:
            logger.warning("Fallback scaffold failed on %s: %s", sanitize_tilde(p_parent), sanitize_tilde(str(exc)))
            return False

    def commit_saved_als(self, als_path: str | Path) -> bool:
        target, ac = str(expand_path(als_path)), self.get_lib("als_autocommit")
        try:
            if ac is not None:
                return bool(ac.commit_saved_als(target, author_name="Studio Vault", author_email="vault@local"))
            return bool(commit_saved_als_standalone(target, self))
        except (OSError, subprocess.SubprocessError, ValueError, gzip.BadGzipFile, ET.ParseError) as exc:
            logger.warning("commit_saved_als failed on %s: %s", sanitize_tilde(target), sanitize_tilde(str(exc)))
            return False

    def normalize_label(self, label: str | None) -> str | None:
        if not label or not str(label).strip():
            return None
        pm = self.get_lib("project_meta")
        if pm is not None:
            return pm.normalize_label(label)
        raw, low = str(label).strip(), str(label).strip().lower().replace("_", "-").replace(" ", "-")
        return "Self-Released" if any(low == a or a in low for a in _LABEL_ALIASES) else raw

    def normalize_status(self, status: str) -> str:
        raw, cfg = (status or "").strip().lower(), self._settings_fn()
        lifecycle = effective_status_lifecycle(cfg)
        fallback = lifecycle[0]["key"] if lifecycle else "spark"
        if not raw:
            return fallback
        if resolved := resolve_status_key(raw, cfg, _STATUS_ALIASES):
            return resolved
        if not getattr(cfg, "status_lifecycle", None):
            pm = self.get_lib("project_meta")
            if pm is not None and pm.normalize_status(raw):
                return str(pm.normalize_status(raw))
        return fallback

    def launchd_status(self) -> dict[str, Any]:
        dm = self.get_lib("daemon_manager")
        default = {"label": "com.antigravity.ableton-manager.watcher", "installed": False, "loaded": False, "running": False, "pid": None, "plist_path": "~/Library/LaunchAgents/com.antigravity.ableton-manager.watcher.plist", "log_path": sanitize_tilde(expand_path(self._settings_fn().ableton_skill_dir) / "watcher.log"), "log_size_kb": 0}
        if dm is None:
            return default
        try:
            st = dict(dm.get_service_status())
            st["plist_path"], st["log_path"] = sanitize_tilde(st.get("plist_path")), sanitize_tilde(st.get("log_path"))
            return st
        except (OSError, subprocess.SubprocessError) as exc:
            logger.warning("launchd_status check failed: %s", sanitize_tilde(str(exc)))
            return default

    def _call_daemon(self, method: str) -> bool:
        dm = self.get_lib("daemon_manager")
        try:
            return bool(getattr(dm, method)()) if dm is not None else False
        except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
            logger.warning("daemon_manager.%s failed: %s", method, sanitize_tilde(str(exc)))
            return False

    def launchd_stop(self) -> bool:
        return self._call_daemon("stop_service")

    def launchd_start(self) -> bool:
        return self._call_daemon("start_service")

    commit_manual_checkpoint = commit_checkpoint
    set_dual_finder_tags = set_finder_tags
    find_project_hierarchy = find_hierarchy
