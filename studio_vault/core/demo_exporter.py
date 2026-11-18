"""GUI Demo Exporter cloning top-ranked unsigned bounces via APFS Copy-on-Write."""

from __future__ import annotations

import logging
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Callable

from studio_vault.config.paths import expand_path, sanitize_tilde
from studio_vault.config.settings import AppSettings
from studio_vault.config.statuses import effective_demo_excluded_statuses, effective_promo_statuses
from studio_vault.types import BounceTrackDTO, DemoCandidateDTO

logger = logging.getLogger("studio_vault.core")

_FORMAT_RANK: dict[str, int] = {"WAV": 0, "AIFF": 1, "AIF": 1, "FLAC": 2, "MP3": 3, "M4A": 4}
_GENERIC_STEMS: frozenset[str] = frozenset({"master", "demo", "bounce", "export", "mix", "track", "untitled"})


def _safe_filename(text: str) -> str:
    return re.sub(r"[/\x00:]", "-", text).strip()


def _pick_best_bounce(bounces: list[BounceTrackDTO]) -> tuple[BounceTrackDTO, Path] | None:
    """Select the highest-priority existing audio file on disk for demo export."""
    ranked: list[tuple[tuple[int, int, int], BounceTrackDTO, Path]] = []
    for b in bounces:
        disk_path = expand_path(b.file_path_tilde)
        if not disk_path.is_file():
            continue
        src_prio = {"managed_master": 0, "project_demo": 1, "external_bounce": 2}.get(b.source_kind, 3)
        fmt_prio = _FORMAT_RANK.get(b.format.upper(), 9)
        ranked.append(((src_prio, fmt_prio, -int(b.mtime_ns)), b, disk_path))
    if not ranked:
        return None
    ranked.sort(key=lambda item: item[0])
    _, best_dto, best_path = ranked[0]
    return best_dto, best_path


class DemoExporter:
    """Collects latest bounces of unsigned/unarchived tracks and clones via APFS CoW."""

    def __init__(self, storage: Any, settings_fn: Callable[[], AppSettings]) -> None:
        self._storage = storage
        self._settings_fn = settings_fn

    def preview_candidates(
        self, excluded_statuses: list[str] | None = None, mode: str = "unsigned"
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
            if norm_mode == "signed_unreleased":
                if st_norm not in promo_keys or card.project_type == "dj_mix":
                    continue
            else:
                if st_norm in excluded:
                    continue
                if card.project_type == "dj_mix" and ("dj_mix_hoe" in excluded or "dj_mix_other" in excluded):
                    continue

            bounces = self._storage.list_bounces(card.project_id)
            picked = _pick_best_bounce(bounces)
            if picked is None:
                continue
            best_bounce, src_path = picked

            ext = src_path.suffix
            stem = src_path.stem
            if stem.strip().lower() in _GENERIC_STEMS:
                dest_name = f"{_safe_filename(card.title)} - {stem}{ext}"
            else:
                dest_name = src_path.name

            if dest_name.lower() in used_filenames:
                dest_name = f"{_safe_filename(card.title)} - {src_path.name}"
            used_filenames.add(dest_name.lower())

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
                )
            )
        return candidates

    def export_demos(
        self,
        dest_dir: str | Path | None = None,
        project_ids: list[str] | None = None,
        excluded_statuses: list[str] | None = None,
        mode: str = "unsigned",
    ) -> dict[str, Any]:
        """Clone selected demo/promo bounces to destination folder via APFS cp -c (fallback copy2)."""
        cfg = self._settings_fn()
        norm_mode = "signed_unreleased" if str(mode or "").strip().lower() in ("signed_unreleased", "promo", "promos") else "unsigned"
        default_dir = cfg.promo_export_dir if norm_mode == "signed_unreleased" else cfg.demo_export_dir
        target_root = expand_path(dest_dir or default_dir)
        candidates = self.preview_candidates(excluded_statuses=excluded_statuses, mode=norm_mode)
        if project_ids is not None:
            allowed = set(project_ids)
            candidates = [c for c in candidates if c.project_id in allowed]

        target_root.mkdir(parents=True, exist_ok=True)
        exported_files: list[dict[str, Any]] = []
        total_bytes = 0

        for cand in candidates:
            src_path = expand_path(cand.source_tilde)
            if not src_path.is_file():
                continue
            dst_path = target_root / cand.dest_filename
            method = "apfs-cow"
            if src_path.resolve() != dst_path.resolve():
                cp = subprocess.run(
                    ["cp", "-c", "-f", str(src_path), str(dst_path)],
                    capture_output=True,
                    check=False,
                )
                if cp.returncode != 0:
                    shutil.copy2(src_path, dst_path)
                    method = "copy2"
            total_bytes += cand.file_size_bytes
            exported_files.append({
                "project_id": cand.project_id,
                "title": cand.title,
                "dest_tilde": sanitize_tilde(dst_path),
                "dest_filename": cand.dest_filename,
                "method": method,
                "file_size_bytes": cand.file_size_bytes,
            })

        return {
            "ok": True,
            "dest_dir_tilde": sanitize_tilde(target_root),
            "exported_count": len(exported_files),
            "total_bytes": total_bytes,
            "files": exported_files,
        }

    run_export = export_demos
