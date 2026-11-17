"""Ableton project health, sample collection, and AU/VST/VST3 dependency inspector."""

from __future__ import annotations

import gzip
import logging
import os
import xml.etree.ElementTree as ET
import zlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from studio_vault.config.paths import sanitize_tilde
from studio_vault.core.plugin_registry import check_als_samples_and_plugins
from studio_vault.core.release_and_mixes import resolve_als_disk_map
from studio_vault.core.skill_bridge import SkillBridge

logger = logging.getLogger("studio_vault.core")


def _sanitize_doctor_report(report: dict[str, Any]) -> dict[str, Any]:
    """Ensure sample lists only contain tilde-sanitized paths before DB cache/UI."""
    clean = dict(report)
    samples = dict(clean.get("samples") or {})
    missing_list = []
    for item in samples.get("missing_list", []):
        if isinstance(item, dict):
            missing_list.append({
                "name": str(item.get("name") or ""),
                "expected_path": sanitize_tilde(item.get("expected_path")),
            })
    external_list = []
    for item in samples.get("external_list", []):
        if isinstance(item, dict):
            external_list.append({
                "name": str(item.get("name") or ""),
                "external_path": sanitize_tilde(item.get("external_path")),
            })
    samples["missing_list"] = missing_list
    samples["external_list"] = external_list
    clean["samples"] = samples
    return clean


class DoctorService:
    """Runs Ableton sample & plugin dependency diagnostics and caches health in SQLite."""

    def __init__(self, storage: Any, skill_bridge: SkillBridge) -> None:
        self._storage = storage
        self._skill_bridge = skill_bridge

    def check_project(
        self, project_id: str, als_filename: str | None = None, persist: bool = True
    ) -> dict[str, Any]:
        """Inspect active or specified .als file and optionally persist sanitized health report."""
        row = self._storage.get_project_row(project_id)
        if row is None:
            raise KeyError(f"Project not found: {project_id}")
        proj_dir = Path(str(row["project_dir"])).resolve()
        target_name = (als_filename or row.get("als_file") or "").strip()
        als_map = resolve_als_disk_map(row)
        target_als: Path | None = None
        if target_name:
            t_low, b_low = target_name.lower(), os.path.basename(target_name).lower()
            target_als = (
                als_map.get(target_name)
                or next((p for k, p in als_map.items() if k.lower() == t_low or p.name.lower() == b_low), None)
                or ((proj_dir / os.path.basename(target_name)) if (proj_dir / os.path.basename(target_name)).is_file() else None)
            )
        if target_als is None:
            target_als = next(iter(als_map.values()), None)
        if target_als is None:
            raise FileNotFoundError(f"No .als file found in {sanitize_tilde(proj_dir)}")

        als_root = target_als.parent
        doc_mod = self._skill_bridge.get_lib("als_doctor")
        try:
            if doc_mod is not None:
                raw_report = dict(doc_mod.check_project_dependencies(str(target_als), str(als_root)))
                raw_report["schema_version"] = 2 if int(raw_report.get("schema_version") or 0) >= 2 else 1
            else:
                raw_report = check_als_samples_and_plugins(target_als, als_root)
        except (OSError, gzip.BadGzipFile, EOFError, zlib.error, ET.ParseError, ValueError) as exc:
            err_txt = sanitize_tilde(str(exc))
            logger.warning("Doctor scan failed on %s: %s", sanitize_tilde(target_als), err_txt)
            raise ValueError(f"Unable to parse .als file {target_als.name}: {err_txt}") from exc

        report = _sanitize_doctor_report(raw_report)
        report["project_id"] = project_id
        report["checked_at"] = datetime.now(tz=timezone.utc).isoformat()
        health_status = str(report.get("status") or "unknown")
        if persist and not getattr(self._storage, "read_only", False):
            self._storage.update_project_health(project_id, health_status, report)
        return report

    def get_cached_health(self, project_id: str, allow_refresh: bool = True) -> dict[str, Any]:
        """Return cached SQLite health payload, auto-healing stale pre-v2 critical plugin caches."""
        row = self._storage.get_project_row(project_id)
        if row is None:
            raise KeyError(f"Project not found: {project_id}")
        cached = dict(row.get("health") or {})
        cached.setdefault("status", row.get("health_status") or "unknown")
        cached["project_id"] = project_id
        try:
            schema_ver = int(cached.get("schema_version") or 0)
        except (TypeError, ValueError):
            schema_ver = 0
        plug_info = cached.get("plugins") if isinstance(cached.get("plugins"), dict) else {}
        if (
            allow_refresh
            and not getattr(self._storage, "read_only", False)
            and cached.get("status") == "critical"
            and schema_ver < 2
            and bool(plug_info.get("missing_list"))
        ):
            try:
                return self.check_project(project_id)
            except (FileNotFoundError, ValueError, KeyError, OSError) as exc:
                logger.debug("Skipping stale doctor re-scan for %s: %s", project_id, exc)
        return _sanitize_doctor_report(cached) if "samples" in cached else cached

    run_check = check_project
