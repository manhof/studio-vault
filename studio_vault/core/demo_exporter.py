"""GUI Demo Exporter cloning top-ranked unsigned bounces via APFS Copy-on-Write."""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any, Callable

from studio_vault.config.paths import expand_path, sanitize_tilde
from studio_vault.config.settings import AppSettings
from studio_vault.config.statuses import effective_demo_excluded_statuses, effective_promo_statuses
from studio_vault.core.safe_fs import safe_copy_no_clobber
from studio_vault.types import BounceTrackDTO, DemoCandidateDTO

logger = logging.getLogger("studio_vault.core")

_FORMAT_RANK: dict[str, int] = {"WAV": 0, "AIFF": 1, "AIF": 1, "FLAC": 2, "MP3": 3, "M4A": 4}
_GENERIC_STEMS: frozenset[str] = frozenset({"master", "demo", "bounce", "export", "mix", "track", "untitled"})


def _safe_filename(text: str) -> str:
    return re.sub(r"[/\x00:]", "-", text).strip()


def _rank_bounces(bounces: list[BounceTrackDTO]) -> list[tuple[BounceTrackDTO, Path]]:
    """Return all existing audio files on disk sorted best-first for demo/promo export."""
    ranked: list[tuple[tuple[int, int, int], BounceTrackDTO, Path]] = []
    for b in bounces:
        disk_path = expand_path(b.file_path_tilde)
        if not disk_path.is_file():
            continue
        src_prio = {"managed_master": 0, "project_demo": 1, "external_bounce": 2}.get(b.source_kind, 3)
        fmt_prio = _FORMAT_RANK.get(b.format.upper(), 9)
        ranked.append(((src_prio, fmt_prio, -int(b.mtime_ns)), b, disk_path))
    ranked.sort(key=lambda item: item[0])
    return [(b, p) for _, b, p in ranked]


def _dest_filename_for(title: str, src_path: Path, used_filenames: set[str] | None = None) -> str:
    ext, stem = src_path.suffix, src_path.stem
    dest_name = f"{_safe_filename(title)} - {stem}{ext}" if stem.strip().lower() in _GENERIC_STEMS else src_path.name
    if used_filenames is not None:
        if dest_name.lower() in used_filenames:
            dest_name = f"{_safe_filename(title)} - {src_path.name}"
        used_filenames.add(dest_name.lower())
    return dest_name


class DemoExporter:
    """Collects latest bounces of unsigned/unarchived tracks and clones via APFS CoW."""

    def __init__(self, storage: Any, settings_fn: Callable[[], AppSettings]) -> None:
        self._storage = storage
        self._settings_fn = settings_fn

    def preview_candidates(
        self, excluded_statuses: list[str] | None = None, mode: str = "unsigned", include_bootlegs: bool = False
    ) -> list[DemoCandidateDTO]:
        """Return preview list of eligible unsigned demos or signed unreleased promos."""
        cfg = self._settings_fn()
        norm_mode = "signed_unreleased" if str(mode or "").strip().lower() in ("signed_unreleased", "promo", "promos") else "unsigned"
        promo_keys = effective_promo_statuses(cfg) if norm_mode == "signed_unreleased" else set()
        excl_raw = excluded_statuses if excluded_statuses is not None else effective_demo_excluded_statuses(cfg)
        excluded = {s.strip().lower() for s in excl_raw if s}

        cards = self._storage.list_project_cards()
        candidates: list[DemoCandidateDTO] = []
        used_filenames: set[str] = set()

        for card in cards:
            st_norm = card.status.strip().lower()
            if not include_bootlegs and (card.is_bootleg or str(card.project_type or "").strip().lower() == "bootleg"):
                continue
            if norm_mode == "signed_unreleased":
                if st_norm not in promo_keys or card.project_type == "dj_mix":
                    continue
            else:
                if st_norm in excluded:
                    continue
                if card.project_type == "dj_mix" and ("dj_mix_hoe" in excluded or "dj_mix_other" in excluded):
                    continue

            bounces = self._storage.list_bounces(card.project_id)
            ranked = _rank_bounces(bounces)
            if not ranked:
                continue
            best_bounce, src_path = ranked[0]
            dest_name = _dest_filename_for(card.title, src_path, used_filenames)
            avail = tuple(
                {
                    "bounce_id": b.bounce_id,
                    "bounce_name": b.display_name,
                    "mix_version": b.mix_version,
                    "master_type": b.master_type,
                    "format": b.format,
                    "file_size_bytes": b.file_size_bytes,
                    "source_tilde": sanitize_tilde(p),
                    "dest_filename": _dest_filename_for(card.title, p),
                }
                for b, p in ranked
            )

            candidates.append(
                DemoCandidateDTO(
                    project_id=card.project_id,
                    title=card.title,
                    artist=card.artist,
                    status=card.status,
                    bounce_id=best_bounce.bounce_id,
                    bounce_name=best_bounce.display_name,
                    format=best_bounce.format,
                    file_size_bytes=best_bounce.file_size_bytes,
                    source_tilde=sanitize_tilde(src_path),
                    dest_filename=dest_name,
                    available_bounces=avail,
                )
            )
        return candidates

    def export_demos(
        self,
        dest_dir: str | Path | None = None,
        project_ids: list[str] | None = None,
        excluded_statuses: list[str] | None = None,
        mode: str = "unsigned",
        selections: list[dict[str, Any]] | None = None,
        include_bootlegs: bool = False,
    ) -> dict[str, Any]:
        """Clone selected demo/promo bounces to destination folder via APFS cp -c (fallback copy2)."""
        cfg = self._settings_fn()
        norm_mode = "signed_unreleased" if str(mode or "").strip().lower() in ("signed_unreleased", "promo", "promos") else "unsigned"
        default_dir = cfg.promo_export_dir if norm_mode == "signed_unreleased" else cfg.demo_export_dir
        target_root = expand_path(dest_dir or default_dir)
        candidates = self.preview_candidates(excluded_statuses=excluded_statuses, mode=norm_mode, include_bootlegs=include_bootlegs)
        cand_by_pid = {c.project_id: c for c in candidates}

        export_queue: list[tuple[str, str, str, str, int]] = []
        if selections is not None:
            used_names: set[str] = set()
            for item in selections:
                if not isinstance(item, dict):
                    continue
                pid = str(item.get("project_id") or "").strip()
                bid = str(item.get("bounce_id") or "").strip()
                cand = cand_by_pid.get(pid)
                if cand is None:
                    continue
                chosen = next((b for b in cand.available_bounces if b["bounce_id"] == bid), None) if bid else None
                src_tilde = chosen["source_tilde"] if chosen else cand.source_tilde
                size_bytes = int(chosen["file_size_bytes"]) if chosen else cand.file_size_bytes
                dst_name = _dest_filename_for(cand.title, expand_path(src_tilde), used_names)
                export_queue.append((pid, cand.title, src_tilde, dst_name, size_bytes))
        else:
            if project_ids is not None:
                allowed = set(project_ids)
                candidates = [c for c in candidates if c.project_id in allowed]
            export_queue = [
                (c.project_id, c.title, c.source_tilde, c.dest_filename, c.file_size_bytes)
                for c in candidates
            ]

        target_root.mkdir(parents=True, exist_ok=True)
        exported_files: list[dict[str, Any]] = []
        total_bytes = 0

        for pid, title, src_tilde, dst_name, size_bytes in export_queue:
            src_path = expand_path(src_tilde)
            if not src_path.is_file():
                continue
            dst_path = target_root / dst_name
            method = "apfs-cow"
            if src_path.resolve() != dst_path.resolve():
                dst_path = safe_copy_no_clobber(src_path, dst_path)
            total_bytes += size_bytes
            exported_files.append({
                "project_id": pid,
                "title": title,
                "dest_tilde": sanitize_tilde(dst_path),
                "dest_filename": dst_path.name,
                "method": method,
                "file_size_bytes": size_bytes,
            })

        return {
            "ok": True,
            "dest_dir_tilde": sanitize_tilde(target_root),
            "exported_count": len(exported_files),
            "total_bytes": total_bytes,
            "files": exported_files,
        }

    run_export = export_demos
