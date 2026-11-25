"""Side-effect-free read-only domain service for Studio Vault /v1 REST endpoints."""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from studio_vault import APP_NAME, __version__
from studio_vault.config.paths import expand_path, sanitize_tilde
from studio_vault.config.settings import AppSettings, load_static_defaults
from studio_vault.config.statuses import effective_status_lifecycle
from studio_vault.core.activity_summary import build_latest_change
from studio_vault.core.credit_normalizer import resolve_project_als_path
from studio_vault.core.doctor_service import DoctorService
from studio_vault.core.git_timeline import GitTimelineService
from studio_vault.core.readonly_helpers import (
    build_bounces_page,
    build_feedback_payload,
    build_projects_page,
    build_releases_page,
    build_stats_payload,
    open_readonly_storage,
    qbool,
    qint,
    qstr,
    sanitize_wire,
)
from studio_vault.core.release_and_mixes import discover_project_als_files, get_merged_project_dirs, resolve_als_disk_map, sanitize_release_date_for_status
from studio_vault.core.rename_sync import extract_previous_titles
from studio_vault.core.skill_bridge import SkillBridge
from studio_vault.core.store_connectors import extract_soundcloud_links, normalize_links_dict
from studio_vault.types import ProjectCardSummary
from studio_vault.waveform import extract_pcm_peaks

_COVER_MIME = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}


class ReadOnlyVaultService:
    """Read-only domain service querying SQLite, artwork, Git history, .als diffs, and PCM peaks."""

    def __init__(
        self,
        ro_storage: Any,
        settings_getter: Callable[[], AppSettings] | None = None,
        mode: str = "gui",
    ) -> None:
        self.storage = ro_storage
        self.mode = mode
        self._settings_getter = settings_getter or ro_storage.get_settings
        self.skill_bridge = SkillBridge(self._settings_getter)
        self.git_timeline = GitTimelineService(ro_storage, self.skill_bridge)
        self.doctor_service = DoctorService(ro_storage, self.skill_bridge)

    def _require_project_row(self, project_id: str) -> dict[str, Any]:
        row = self.storage.get_project_row(str(project_id or "").strip())
        if row is None:
            raise KeyError(f"Project not found: {project_id}")
        return row

    def _card_for(self, project_id: str) -> ProjectCardSummary:
        for card in self.storage.list_project_cards():
            if card.project_id == project_id:
                return card
        raise KeyError(f"Project not found: {project_id}")

    def get_health(self, auth_required: bool, base_url: str) -> dict[str, Any]:
        clean = base_url.rstrip("/")
        with self.storage._lock:
            p_cnt = int(self.storage._conn.execute("SELECT COUNT(*) FROM projects;").fetchone()[0])
            b_cnt = int(self.storage._conn.execute("SELECT COUNT(*) FROM bounces;").fetchone()[0])
            fb_cnt = int(self.storage._conn.execute("SELECT COUNT(*) FROM feedback_markers WHERE resolved = 0;").fetchone()[0])
        return {
            "app_name": APP_NAME, "version": __version__, "api_version": "v1",
            "mode": self.mode, "read_only": True, "auth_required": bool(auth_required),
            "project_count": p_cnt, "bounce_count": b_cnt, "open_feedback_count": fb_cnt,
            "endpoints": {
                "health": f"{clean}/health", "openapi": f"{clean}/openapi.json", "stats": f"{clean}/stats",
                "taxonomy": f"{clean}/taxonomy", "projects": f"{clean}/projects",
                "bounces": f"{clean}/bounces", "feedback": f"{clean}/feedback", "releases": f"{clean}/releases",
            },
        }

    def get_stats(self) -> dict[str, Any]:
        return build_stats_payload(self.storage, self._settings_getter)

    def get_taxonomy(self) -> dict[str, Any]:
        defs, cfg = load_static_defaults(), self._settings_getter()
        statuses = effective_status_lifecycle(cfg)
        return {
            "status_lifecycle": statuses, "project_types": list(defs.get("project_types", [])),
            "master_types": list(defs.get("master_types", [])), "mix_cut_options": list(defs.get("mix_cut_options", [])),
            "note_categories": list(defs.get("note_categories", [])), "marker_categories": list(defs.get("marker_categories", [])),
            "supported_links": list(defs.get("supported_links", [])), "link_labels": dict(defs.get("link_labels", {})),
            "camelot_map": dict(defs.get("camelot_map", {})),
        }

    def list_projects(self, q: dict[str, list[str]]) -> dict[str, Any]:
        return build_projects_page(self.storage, q, self._settings_getter())

    def get_project_detail(self, project_id: str) -> dict[str, Any]:
        row, card = self._require_project_row(project_id), self._card_for(project_id)
        versions = discover_project_als_files(row, self.storage.list_als_versions(project_id))
        try:
            res_als = resolve_project_als_path(self.storage, project_id)
            als_name, als_tilde = res_als.name, sanitize_tilde(res_als)
        except (FileNotFoundError, KeyError, OSError):
            als_name = str(row.get("als_file") or "").strip() or (versions[0].filename if versions else "")
            als_tilde = sanitize_tilde(Path(str(row["project_dir"])) / os.path.basename(als_name)) if als_name else ""
        cfg = self._settings_getter()
        rel = dict(row["release"])
        rel["release_date"] = sanitize_release_date_for_status(row.get("status"), rel.get("release_date"), cfg)
        rel["links"] = normalize_links_dict(rel.get("links"))
        rel["soundcloud_links"] = extract_soundcloud_links(rel)
        meta = {
            "project_id": project_id, "title": card.title, "previous_titles": extract_previous_titles(row),
            "artist": card.artist, "featured_artists": list(card.featured_artists), "collaborators": list(card.collaborators),
            "remixer": card.remixer, "user_role": card.user_role, "collaborator_pool": list(card.collaborator_pool),
            "project_type": str(row.get("project_type") or "original"), "status": str(row.get("status") or "spark"),
            "bpm": card.bpm, "scale": card.scale, "camelot": card.camelot, "genre": row.get("genre") or rel.get("genre"),
            "bounce_date": row.get("bounce_date"), "als_file": row.get("als_file") or (als_name or None),
            "iteration": row.get("iteration"), "engine": row.get("engine"), "pinned_files": list(row["pinned_files"]),
            "pinned_mixes": list(card.pinned_mixes), "release": rel, "mastering": dict(row["mastering"]),
            "mastering": dict(row["mastering"]),
            "artwork": dict(row["artwork"]), "history": list(row["history"]),
            "demo_submissions": list(row.get("demo_submissions") or []),
            "promo_reports": list(row.get("promo_reports") or []),
            "mix_meta": dict(row.get("mix_meta") or {}),
            "health_status": str(row.get("health_status") or "unknown"), "dirty_git": bool(row["dirty_git"]),
            "project_dir_tilde": row["project_dir_tilde"], "song_folder_tilde": row["song_folder_tilde"],
            "git_dir_tilde": sanitize_tilde(row["git_dir"]) if row.get("git_dir") else None,
            "merged_project_dirs": [sanitize_tilde(p) for p in get_merged_project_dirs(row)],
            "als_paths_map": {fn: sanitize_tilde(p) for fn, p in resolve_als_disk_map(row).items()},
            "active_als_path_tilde": als_tilde, "created_at": row.get("created_at"), "updated_at": row.get("updated_at"),
        }
        bounces, notes = self.storage.list_bounces(project_id), self.storage.list_notes(project_id)
        markers = self.storage.list_markers(project_id)
        commits = self.git_timeline.list_commits(project_id, limit=30, persist_cache=False)
        health = self.doctor_service.get_cached_health(project_id, allow_refresh=False)
        return sanitize_wire({
            **meta, "project": meta, "card": card, "versions": versions, "bounces": bounces, "notes": notes,
            "markers": markers, "commits": commits, "latest_change": build_latest_change(row, commits, notes, markers, bounces),
            "health": health,
        })

    def list_project_bounces(self, project_id: str, q: dict[str, list[str]]) -> dict[str, Any]:
        self._require_project_row(project_id)
        sk, mt, fmt = qstr(q, "source_kind").lower(), qstr(q, "master_type").lower(), qstr(q, "format").upper()
        items = [
            b for b in self.storage.list_bounces(project_id)
            if (not sk or b.source_kind.lower() == sk) and (not mt or b.master_type.lower() == mt) and (not fmt or b.format.upper() == fmt)
        ]
        return sanitize_wire({"project_id": project_id, "items": items, "total": len(items)})

    def list_project_versions(self, project_id: str) -> dict[str, Any]:
        row = self._require_project_row(project_id)
        items = discover_project_als_files(row, self.storage.list_als_versions(project_id))
        return sanitize_wire({
            "project_id": project_id, "active_als": row.get("als_file"),
            "als_paths_map": {fn: sanitize_tilde(p) for fn, p in resolve_als_disk_map(row).items()},
            "items": items, "total": len(items),
        })

    def list_project_notes(self, project_id: str, q: dict[str, list[str]]) -> dict[str, Any]:
        self._require_project_row(project_id)
        cat, pinned_only, unres_only = qstr(q, "category").lower(), qbool(q, "pinned_only", False), qbool(q, "unresolved_only", False)
        items = [
            n for n in self.storage.list_notes(project_id)
            if (not cat or n.category.lower() == cat) and (not pinned_only or n.pinned) and (not unres_only or not n.resolved)
        ]
        return sanitize_wire({"project_id": project_id, "items": items, "total": len(items)})

    def list_project_markers(self, project_id: str, q: dict[str, list[str]]) -> dict[str, Any]:
        self._require_project_row(project_id)
        cat, bid, unres_only = qstr(q, "category").lower(), qstr(q, "bounce_id"), bool(qbool(q, "unresolved_only", False))
        items = [
            m for m in self.storage.list_markers(project_id, only_open=unres_only)
            if (not cat or m.category.lower() == cat) and (not bid or m.bounce_id == bid)
        ]
        return sanitize_wire({"project_id": project_id, "items": items, "total": len(items)})

    def list_project_commits(self, project_id: str, q: dict[str, list[str]]) -> dict[str, Any]:
        items = self.git_timeline.list_commits(project_id, limit=qint(q, "limit", 40, 1, 250), persist_cache=False)
        return sanitize_wire({"project_id": project_id, "items": items, "total": len(items)})

    def diff_project_als(self, project_id: str, q: dict[str, list[str]]) -> dict[str, Any]:
        return sanitize_wire(self.git_timeline.diff_als(
            project_id, als_filename=qstr(q, "als") or None, rev_old=qstr(q, "old") or "HEAD~1", rev_new=qstr(q, "new") or "WORKTREE",
        ))

    def get_project_health(self, project_id: str, q: dict[str, list[str]]) -> dict[str, Any]:
        if qbool(q, "live", False):
            return sanitize_wire(self.doctor_service.check_project(project_id, als_filename=qstr(q, "als") or None, persist=False))
        return sanitize_wire(self.doctor_service.get_cached_health(project_id, allow_refresh=False))

    def get_artwork_asset(self, project_id: str) -> tuple[str, bytes] | None:
        row = self._require_project_row(project_id)
        proj_dir, song_folder = Path(str(row["project_dir"])).resolve(), Path(str(row["song_folder"])).resolve()
        cands: list[Path] = []
        if isinstance(art := row.get("artwork"), dict) and art.get("file"):
            raw = str(art["file"]).strip()
            cands.extend(expand_path(raw) if raw.startswith(("~", "/")) else (b / raw).resolve() for b in (proj_dir, song_folder))
        cands.extend((base / "Artwork" / f"cover{ext}") for base in (song_folder, proj_dir) for ext in _COVER_MIME)
        for path in cands:
            if path.is_file() and (mime := _COVER_MIME.get(path.suffix.lower())):
                try:
                    return mime, path.read_bytes()
                except OSError:
                    continue
        with self.storage._lock:
            thumb = self.storage._conn.execute("SELECT mime_type, thumb_blob FROM artwork_thumbs WHERE project_id = ?;", (project_id,)).fetchone()
        if thumb is not None and thumb["thumb_blob"]:
            return str(thumb["mime_type"] or "image/jpeg"), bytes(thumb["thumb_blob"])
        return None

    def list_all_bounces(self, q: dict[str, list[str]]) -> dict[str, Any]:
        return build_bounces_page(self.storage, q)

    def get_bounce_peaks(self, bounce_id: str, q: dict[str, list[str]]) -> dict[str, Any]:
        safe_bins = qint(q, "bins", 800, 16, 4096)
        row = self.storage.get_bounce_row(str(bounce_id or "").strip())
        if row is None:
            raise KeyError(f"Bounce not found: {bounce_id}")
        is_pcm, ckey = bool(row["pcm"]), str(row["content_key"])
        if (cached := self.storage.get_peaks(ckey)) is not None and (len(cached) == safe_bins or not is_pcm):
            peaks_list, hit = list(cached), True
        elif is_pcm and (apath := expand_path(str(row["file_path"]))).is_file():
            try:
                peaks_list, hit = list(extract_pcm_peaks(apath, bins=safe_bins)), True
            except (OSError, ValueError):
                peaks_list, hit = [], False
        else:
            peaks_list, hit = [], False
        return {"bounce_id": bounce_id, "project_id": str(row["project_id"]), "hit": hit, "pcm": is_pcm, "bins": len(peaks_list), "peaks": peaks_list}

    def list_all_feedback(self, q: dict[str, list[str]]) -> dict[str, Any]:
        return build_feedback_payload(self.storage, q)

    def list_releases(self, q: dict[str, list[str]]) -> dict[str, Any]:
        return build_releases_page(self.storage, q, self._settings_getter())


__all__ = ["ReadOnlyVaultService", "open_readonly_storage", "sanitize_wire"]
