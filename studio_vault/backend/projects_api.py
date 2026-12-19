"""Projects, metadata, artwork, drag-and-drop, .als launch, and demo export RPC mixin."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

from studio_vault import APP_NAME, __version__
from studio_vault.backend.mix_api import merge_mix_meta_patch
from studio_vault.config.paths import expand_path, sanitize_tilde
from studio_vault.config.settings import camelot_for_scale, load_static_defaults, scale_for_camelot
from studio_vault.core.activity_summary import build_latest_change
from studio_vault.core.bounce_indexer import AUDIO_EXTENSIONS
from studio_vault.core.credit_normalizer import repair_library_credits, resolve_project_als_path
from studio_vault.core.duplicate_merger import find_duplicate_project_groups
from studio_vault.core.release_and_mixes import clean_library_release_dates, clear_project_date_field, discover_project_als_files, get_merged_project_dirs, is_signed_status, resolve_als_disk_map, sanitize_release_date_for_status
from studio_vault.core.rename_sync import append_previous_title, can_rename_project_folder, extract_previous_titles, has_folder_title_mismatch, reconcile_als_versions_and_title
from studio_vault.core.store_connectors import extract_soundcloud_links, normalize_links_dict, normalize_soundcloud_links
from studio_vault.platform import open_in_ableton_live
from studio_vault.storage.json_sync import ProjectJsonSync
from studio_vault.storage.lyrics_sync import sidecar_filename
from studio_vault.types import DemoCandidateDTO, ProjectCardSummary

if TYPE_CHECKING:
    from studio_vault.config.settings import AppSettings
    from studio_vault.core import BounceIndexer, DemoExporter, DoctorService, GitTimelineService, LibraryScanner, LookupService, SkillBridge
    from studio_vault.storage import GitSyncQueue, StudioStorage

logger = logging.getLogger("studio_vault.backend")
_IMAGE_EXTENSIONS: frozenset[str] = frozenset({".jpg", ".jpeg", ".png", ".webp", ".tiff"})


def _sanitize_nested(value: Any) -> Any:
    """Recursively tilde-sanitize filesystem strings while preserving HTTP(S) URLs."""
    if isinstance(value, str):
        return value if value.startswith(("http://", "https://")) else sanitize_tilde(value)
    if isinstance(value, dict):
        return {str(k): _sanitize_nested(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_sanitize_nested(item) for item in value]
    return value


def _coerce_str_list(raw: Any) -> list[str]:
    if isinstance(raw, str):
        return [item.strip() for item in raw.split(",") if item.strip()]
    return [str(item).strip() for item in raw if str(item).strip()] if isinstance(raw, (list, tuple)) else []


def _clean_opt_str(val: Any) -> str | None:
    return (str(val).strip() or None) if val is not None else None


class ProjectsApiMixin:
    """RPC endpoints for library bootstrap, project cards/details, metadata, drops, and demos."""

    storage: StudioStorage
    _settings: AppSettings
    _scanning: bool
    _active_project_id: str | None
    skill_bridge: SkillBridge
    bounce_indexer: BounceIndexer
    scanner: LibraryScanner
    git_timeline: GitTimelineService
    doctor_service: DoctorService
    lookup_service: LookupService
    demo_exporter: DemoExporter
    git_queue: GitSyncQueue
    watcher_hub: Any | None

    def api_bootstrap_state(self) -> dict[str, Any]:
        projects = self.storage.list_project_cards()
        self._settings = self.storage.get_settings()
        return {
            "version": __version__, "app_name": APP_NAME,
            "settings": self._settings.to_dict(), "static_defaults": load_static_defaults(),
            "projects": projects, "watcher": self.api_watcher_status(),  # type: ignore[attr-defined]
            "discovery_items": self.api_discovery_list("pending"),  # type: ignore[attr-defined]
            "scanning": self._scanning,
            "duplicate_count": find_duplicate_project_groups(self.storage)["duplicate_count"],
        }

    def api_scan_library(self, force: bool = False, roots: list[str] | None = None) -> dict[str, Any]:
        target_roots = roots if roots is not None else self._settings.watched_library_dirs
        self._scanning = True
        try:
            summary = self.scanner.scan_roots(target_roots, force=bool(force))
        finally:
            self._scanning = False
        projects = self.storage.list_project_cards()
        self._settings = self.storage.get_settings()
        self.push_notice("info", "Library Scan Complete", f"Indexed {summary['scanned']} project(s).")  # type: ignore[attr-defined]
        return {"scan": summary, "projects": projects, "duplicate_count": find_duplicate_project_groups(self.storage)["duplicate_count"]}

    def api_list_projects(
        self, status: str | None = None, project_type: str | None = None,
        search: str | None = None, only_open_feedback: bool = False,
        statuses: list[str] | None = None, project_types: list[str] | None = None,
        collaborators: list[str] | None = None, collab_mode: str = "any",
    ) -> list[ProjectCardSummary]:
        return self.storage.list_project_cards(
            status=status, project_type=project_type, search=search,
            only_open_feedback=bool(only_open_feedback), statuses=statuses,
            project_types=project_types, collaborators=collaborators, collab_mode=collab_mode,
        )

    def _card_for_project(self, project_id: str) -> ProjectCardSummary:
        for card in self.storage.list_project_cards():
            if card.project_id == project_id:
                return card
        raise KeyError(f"Project card not found: {project_id}")

    def api_get_project_detail(self, project_id: str) -> dict[str, Any]:
        if self._active_project_id and self._active_project_id != project_id:
            self.git_queue.flush_project(self._active_project_id)
        if (row := self.storage.get_project_row(project_id)) is None:
            raise KeyError(f"Project not found: {project_id}")
        self._active_project_id = project_id

        card = self._card_for_project(project_id)
        versions = discover_project_als_files(row, self.storage.list_als_versions(project_id))
        try:
            resolved_als = resolve_project_als_path(self.storage, project_id)
            als_name, active_als_tilde = resolved_als.name, sanitize_tilde(resolved_als)
        except (FileNotFoundError, KeyError, OSError):
            als_name = str(row.get("als_file") or "").strip() or (versions[0].filename if versions else "")
            active_als_tilde = sanitize_tilde(Path(str(row["project_dir"])) / os.path.basename(als_name)) if als_name else ""
        rel_clean = _sanitize_nested(dict(row["release"]))
        rel_clean["release_date"] = sanitize_release_date_for_status(row.get("status"), rel_clean.get("release_date"), self._settings)
        rel_clean["links"] = normalize_links_dict(rel_clean.get("links"))
        rel_clean["soundcloud_links"] = extract_soundcloud_links(rel_clean)

        watched_roots = {expand_path(r) for r in getattr(self._settings, "watched_library_dirs", ()) if r}
        folder_rename_ok, _ = can_rename_project_folder(self.storage, row, watched_roots)
        project_meta: dict[str, Any] = {
            "project_id": str(row["project_id"]), "title": card.title, "previous_titles": extract_previous_titles(row),
            "folder_rename_available": folder_rename_ok, "folder_mismatch": bool(folder_rename_ok and has_folder_title_mismatch(row)), "artist": card.artist, "featured_artists": list(card.featured_artists),
            "collaborators": list(card.collaborators), "additional_collaborators": list(card.collaborators),
            "remixer": card.remixer, "user_role": card.user_role, "collaborator_pool": list(card.collaborator_pool),
            "project_type": str(row.get("project_type") or "original"), "is_bootleg": bool(card.is_bootleg), "status": str(row.get("status") or "spark"),
            "bpm": card.bpm, "scale": card.scale, "camelot": card.camelot,
            "genre": row.get("genre") or rel_clean.get("genre"), "bounce_date": row.get("bounce_date"),
            "als_file": row.get("als_file") or (als_name or None), "iteration": row.get("iteration"), "engine": row.get("engine"),
            "pinned_files": list(row["pinned_files"]), "pinned_mixes": list(card.pinned_mixes), "release": rel_clean,
            "mastering": _sanitize_nested(dict(row["mastering"])), "artwork": _sanitize_nested(dict(row["artwork"])), "history": _sanitize_nested(list(row["history"])),
            "demo_submissions": _sanitize_nested(list(row.get("demo_submissions") or [])), "promo_reports": _sanitize_nested(list(row.get("promo_reports") or [])), "mix_meta": _sanitize_nested(dict(row.get("mix_meta") or {})), "lyrics": _sanitize_nested(dict(row.get("lyrics") or {})), "lyrics_file_tilde": sanitize_tilde(Path(str(row["project_dir"])) / sidecar_filename()) if (Path(str(row["project_dir"])) / sidecar_filename()).is_file() else None,
            "health_status": str(row.get("health_status") or "unknown"),
            "dirty_git": bool(row["dirty_git"]), "project_dir_tilde": sanitize_tilde(row["project_dir"]),
            "song_folder_tilde": sanitize_tilde(row["song_folder"]), "git_dir_tilde": sanitize_tilde(row["git_dir"]) if row.get("git_dir") else None,
            "merged_project_dirs": [sanitize_tilde(p) for p in get_merged_project_dirs(row)],
            "als_paths_map": {fn: sanitize_tilde(p) for fn, p in resolve_als_disk_map(row).items()},
            "active_als_path_tilde": active_als_tilde, "created_at": row.get("created_at"), "updated_at": row.get("updated_at"),
        }
        bounces, notes = self.storage.list_bounces(project_id), self.storage.list_notes(project_id)
        markers, commits = self.storage.list_markers(project_id), self.git_timeline.list_commits(project_id, limit=30)
        return {
            **project_meta, "project": project_meta, "card": card, "versions": versions,
            "bounces": bounces, "notes": notes, "markers": markers, "commits": commits,
            "latest_change": build_latest_change(row, commits, notes, markers, bounces),
            "health": self.doctor_service.get_cached_health(project_id),
        }

    def api_open_project_als(self, project_id: str, filename: str | None = None) -> dict[str, Any]:
        target = resolve_project_als_path(self.storage, project_id, filename)
        if hasattr(self, "_native_callbacks") and "open_in_ableton" in self._native_callbacks:  # type: ignore[attr-defined]
            cb = self._native_callbacks["open_in_ableton"]  # type: ignore[attr-defined]
            try:
                launched = bool(cb(str(target), self._settings.ableton_app_path))
            except TypeError:
                launched = bool(cb(str(target)))
        else:
            launched = open_in_ableton_live(target, self._settings.ableton_app_path)
        if not launched:
            raise RuntimeError(f"macOS could not launch Ableton Live for {target.name}")
        return {"ok": True, "project_id": project_id, "als_file": target.name, "als_path_tilde": sanitize_tilde(target)}

    def api_repair_library_credits(self, dry_run: bool = False) -> dict[str, Any]:
        res = repair_library_credits(
            self.storage, self.git_queue, self._settings.primary_artist,
            self._settings.primary_artist_aliases, dry_run=bool(dry_run),
        )
        if not self._settings.primary_artist and res.get("primary_artist"):
            self._settings.primary_artist = str(res["primary_artist"])
            self._settings = self.storage.save_settings(self._settings)
        if not dry_run and res["updated_count"]:
            self.push_notice("ok", "Credits Synced", f"Normalized credits in {res['updated_count']} project.json file(s).")  # type: ignore[attr-defined]
        return res

    def api_clean_release_dates(self, dry_run: bool = False, clear_bootleg_dates: bool = True) -> dict[str, Any]:
        res = clean_library_release_dates(self.storage, self.git_queue, dry_run=bool(dry_run), clear_bootleg_dates=bool(clear_bootleg_dates), settings=self._settings)
        if not dry_run and res["updated_count"]:
            self.push_notice("ok", "Release Dates Cleaned", f"Cleared {res['updated_count']} invalid release date(s).")  # type: ignore[attr-defined]
        return res

    def api_clear_release_date(self, project_id: str, field: str = "release_date", restore_value: str | None = None) -> dict[str, Any]:
        res = clear_project_date_field(self.storage, self.git_queue, project_id, field=field, restore_value=restore_value, settings=self._settings)
        return {**res, "card": self._card_for_project(project_id), "detail": self.api_get_project_detail(project_id)}

    def api_update_project_status(self, project_id: str, status: str, note: str | None = None) -> ProjectCardSummary:
        if (row := self.storage.get_project_row(project_id)) is None:
            raise KeyError(f"Project not found: {project_id}")
        norm_status = self.skill_bridge.normalize_status(status)
        had_rel = bool(not is_signed_status(norm_status, self._settings) and isinstance(row.get("release"), dict) and row["release"].get("release_date"))

        def _set_status(d: dict[str, Any]) -> None:
            d["status"] = norm_status
            if not is_signed_status(norm_status, self._settings) and isinstance(d.get("release"), dict) and d["release"].get("release_date"):
                d["release"] = {**d["release"], "release_date": None}

        status_note = f"{note or f'Status -> {norm_status}'} (cleared unsigned release date)" if had_rel else (note or f"Status -> {norm_status}")
        ProjectJsonSync.write_project_json(self.storage, project_id, mutator_fn=_set_status, status_note=status_note)
        self.skill_bridge.set_finder_tags(row["song_folder"], row["project_dir"], norm_status)
        self.git_queue.schedule(project_id, f"status -> {norm_status}")
        return self._card_for_project(project_id)

    def api_update_project_metadata(self, project_id: str, fields: dict[str, Any] | None = None, **extra: Any) -> dict[str, Any]:
        patch = {**extra, **(fields or {})}
        if (row := self.storage.get_project_row(project_id)) is None:
            raise KeyError(f"Project not found: {project_id}")
        old_title = str(row.get("title") or "").strip()

        def _mutate(data: dict[str, Any]) -> None:
            if "title" in patch and patch["title"] is not None and str(patch["title"]).strip():
                prev_t = str(data.get("title") or old_title).strip()
                data["title"] = str(patch["title"]).strip()
                append_previous_title(data, prev_t, data["title"])
            for k in ("artist", "remixer", "bounce_date"):
                if k in patch:
                    data[k] = _clean_opt_str(patch[k])
            if "project_type" in patch and patch["project_type"]: data["project_type"] = str(patch["project_type"]).strip().lower()
            if "is_bootleg" in patch: data["is_bootleg"] = bool(patch["is_bootleg"]) or str(data.get("project_type") or "").strip().lower() == "bootleg"
            if "status" in patch and patch["status"]:
                data["status"] = self.skill_bridge.normalize_status(str(patch["status"]))
            if "bpm" in patch:
                data["bpm"] = str(patch["bpm"]).strip() if patch["bpm"] not in (None, "") else None
            if "scale" in patch or "camelot" in patch:
                raw_cam = str(patch.get("camelot") or "").strip().upper() if "camelot" in patch else ""
                clean_scale = (str(patch.get("scale") or "").strip() if "scale" in patch else str(data.get("scale") or "").strip()) or (scale_for_camelot(raw_cam) or "")
                data["scale"], data["camelot"] = clean_scale, (raw_cam or camelot_for_scale(clean_scale))
            if "featured_artists" in patch:
                data["featured_artists"] = _coerce_str_list(patch["featured_artists"])
            if "additional_collaborators" in patch or "collaborators" in patch:
                data["additional_collaborators"] = _coerce_str_list(patch.get("additional_collaborators", patch.get("collaborators"))); data.pop("collaborators", None)

            eff_status = str(data.get("status") or row.get("status") or "spark")
            rel = dict(data["release"]) if isinstance(data.get("release"), dict) else {}
            if "genre" in patch:
                rel["genre"] = data["genre"] = _clean_opt_str(patch["genre"])
            rel_in = {**{k: patch[k] for k in ("album", "label", "release_date") if k in patch}, **(patch["release"] if isinstance(patch.get("release"), dict) else {})}
            if rel_in:
                if "label" in rel_in:
                    rel["label"] = self.skill_bridge.normalize_label(rel_in["label"])
                for rk in ("album", "release_date", "catalog_number", "isrc", "upc", "genre"):
                    if rk in rel_in:
                        rel[rk] = _clean_opt_str(rel_in[rk])
                if isinstance(rel_in.get("links"), dict):
                    merged_links = {**normalize_links_dict(rel.get("links")), **rel_in["links"]}
                    if "smart_link" in rel_in["links"]:
                        merged_links.pop("hypeddit", None)
                    rel["links"] = normalize_links_dict(merged_links)
                elif "links" in rel:
                    rel["links"] = normalize_links_dict(rel.get("links"))
                sc_p, sc_all = normalize_soundcloud_links((rel.get("links") or {}).get("soundcloud"), rel_in.get("soundcloud_links", rel.get("soundcloud_links")))
                if sc_p or isinstance(rel.get("links"), dict):
                    rel.setdefault("links", normalize_links_dict(None))["soundcloud"] = sc_p
                if len(sc_all) >= 2:
                    rel["soundcloud_links"] = sc_all
                else:
                    rel.pop("soundcloud_links", None)
            rel["release_date"] = sanitize_release_date_for_status(eff_status, rel.get("release_date"), self._settings)
            data["release"] = rel

            if isinstance(patch.get("mastering"), dict):
                mast = dict(data["mastering"]) if isinstance(data.get("mastering"), dict) else {}; mast.setdefault("files", [])
                mast.update({mk: patch["mastering"][mk] for mk in ("type", "engineer", "target_lufs", "notes") if mk in patch["mastering"]})
                data["mastering"] = mast
            merge_mix_meta_patch(data, patch)
            reconcile_als_versions_and_title(Path(str(row["project_dir"])), data)

        ProjectJsonSync.write_project_json(self.storage, project_id, mutator_fn=_mutate)
        if str(patch.get("title") or "").strip() and str(patch["title"]).strip().lower() != old_title.lower():
            self.bounce_indexer.index_project_bounces(project_id)
        self.git_queue.schedule(project_id, "metadata update")
        return self.api_get_project_detail(project_id)

    def api_set_project_artwork(self, project_id: str, source: str) -> dict[str, Any]:
        self.lookup_service.set_project_artwork(project_id, source)
        if (row := self.storage.get_project_row(project_id)) is not None:
            ProjectJsonSync.ingest_project_json(self.storage, row["song_folder"], row["project_dir"], row.get("git_dir"), force=True)
        self.git_queue.schedule(project_id, "artwork update")
        return self.api_get_project_detail(project_id)

    def _track_dropped_project_path(self, target: Path) -> str | None:
        hier = self.skill_bridge.find_hierarchy(target)
        if not hier or not hier.get("project_dir"):
            return None
        proj_dir = Path(str(hier["project_dir"])).resolve()
        song_folder = Path(str(hier.get("parent_folder") or proj_dir)).resolve()
        git_dir, als_files = hier.get("git_dir"), list(hier.get("als_files") or [])
        if not git_dir and als_files and self.skill_bridge.scaffold_new_project(song_folder, proj_dir, als_files):
            git_dir = str(song_folder)
        self.skill_bridge.sync_project_metadata(proj_dir)
        pid = ProjectJsonSync.ingest_project_json(self.storage, str(song_folder), str(proj_dir), git_dir, force=True)
        self.bounce_indexer.index_project_bounces(pid)
        if self.watcher_hub is not None and hasattr(self.watcher_hub, "add_extra_project_dir"):
            self.watcher_hub.add_extra_project_dir(str(proj_dir))
        return pid

    def api_handle_dropped_paths(self, paths: list[str], active_project_id: str | None = None) -> dict[str, Any]:
        target_pid = active_project_id or self._active_project_id
        imported_bounces, updated_artwork, tracked_projects, skipped = [], [], [], []
        for raw in paths or []:
            if not raw or not str(raw).strip():
                continue
            p = expand_path(raw)
            tilde_p, ext = sanitize_tilde(p), p.suffix.lower()
            if not p.exists():
                skipped.append({"path": tilde_p, "reason": "Path does not exist"})
                continue
            try:
                if p.is_file() and ext in AUDIO_EXTENSIONS:
                    if not target_pid:
                        skipped.append({"path": tilde_p, "reason": "Open a project first to import audio"}); continue
                    imported_bounces.append(self.bounce_indexer.import_bounce_apfs(target_pid, str(p)))
                    self.git_queue.schedule(target_pid, f"imported bounce {p.name}")
                elif p.is_file() and ext in _IMAGE_EXTENSIONS:
                    if not target_pid:
                        skipped.append({"path": tilde_p, "reason": "Open a project first to set artwork"}); continue
                    self.lookup_service.set_project_artwork(target_pid, str(p))
                    self.git_queue.schedule(target_pid, "artwork update"); updated_artwork.append(tilde_p)
                elif (p.is_file() and ext == ".als") or p.is_dir():
                    if pid := self._track_dropped_project_path(p): tracked_projects.append(pid)
                    elif p.is_dir(): self.scanner.scan_roots([str(p)], force=True)
                else:
                    skipped.append({"path": tilde_p, "reason": "Unsupported file type"})
            except (OSError, ValueError, KeyError, RuntimeError) as exc:
                logger.warning("Drop handling failed for %s: %s", tilde_p, exc)
                skipped.append({"path": tilde_p, "reason": sanitize_tilde(str(exc))})
        return {"imported_bounces": imported_bounces, "updated_artwork": updated_artwork, "tracked_projects": tracked_projects, "skipped": skipped, "projects": self.storage.list_project_cards()}

    def api_export_demos_preview(self, excluded_statuses: list[str] | None = None, mode: str = "unsigned", include_bootlegs: bool = False) -> list[DemoCandidateDTO]:
        return self.demo_exporter.preview_candidates(excluded_statuses=excluded_statuses, mode=mode, include_bootlegs=bool(include_bootlegs))

    def api_export_demos_run(self, project_ids: list[str] | None = None, dest_dir: str | None = None, mode: str = "unsigned", selections: list[dict[str, Any]] | None = None, include_bootlegs: bool = False) -> dict[str, Any]:
        result = self.demo_exporter.export_demos(dest_dir=dest_dir, project_ids=project_ids, mode=mode, selections=selections, include_bootlegs=bool(include_bootlegs))
        label = "Promos" if str(mode or "").strip().lower() in ("signed_unreleased", "promo", "promos") else "Demos"
        self.push_notice("ok", f"{label} Exported", f"Exported {result['exported_count']} track(s) to {result['dest_dir_tilde']}.")  # type: ignore[attr-defined]
        return result
