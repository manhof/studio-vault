"""Ableton project health, sample collection, and AU/VST/VST3 dependency inspector."""

from __future__ import annotations

import gzip
import logging
import os
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from studio_vault.config.paths import sanitize_tilde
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


def _fallback_check_dependencies(als_path: Path, project_dir: Path) -> dict[str, Any]:
    """Pure-Python fallback .als SampleRef inspector when skill dir is absent."""
    with gzip.open(als_path, "rb") as handle:
        root = ET.parse(handle).getroot()
    seen: set[str] = set()
    local_count = 0
    external_list: list[dict[str, str]] = []
    missing_list: list[dict[str, str]] = []

    for s_elem in root.findall(".//SampleRef"):
        fref = s_elem.find("./FileRef")
        if fref is None:
            continue
        rel_el = fref.find("./RelativePath")
        abs_el = fref.find("./Path")
        name_el = fref.find("./Name")
        rel_v = rel_el.attrib.get("Value", "").strip() if rel_el is not None else ""
        abs_v = abs_el.attrib.get("Value", "").strip() if abs_el is not None else ""
        name_v = name_el.attrib.get("Value", "").strip() if name_el is not None else ""
        disp = name_v or os.path.basename(rel_v or abs_v)
        if not disp or disp in seen:
            continue
        seen.add(disp)
        cand_local = (project_dir / rel_v).resolve() if rel_v else None
        if cand_local and cand_local.is_file():
            local_count += 1
        elif abs_v and os.path.isfile(abs_v):
            try:
                inside = os.path.commonpath([str(project_dir), os.path.abspath(abs_v)]) == str(project_dir)
            except ValueError:
                inside = False
            if inside:
                local_count += 1
            else:
                external_list.append({"name": disp, "external_path": sanitize_tilde(abs_v)})
        else:
            missing_list.append({"name": disp, "expected_path": sanitize_tilde(abs_v or rel_v or disp)})

    status = "critical" if missing_list else ("warning" if external_list else "healthy")
    return {
        "als_file": als_path.name,
        "status": status,
        "samples": {
            "total": len(seen),
            "local_collected": local_count,
            "external_uncollected": len(external_list),
            "missing": len(missing_list),
            "missing_list": missing_list,
            "external_list": external_list,
        },
        "plugins": {"total": 0, "installed": 0, "missing": 0, "installed_list": [], "missing_list": []},
    }


class DoctorService:
    """Runs Ableton sample & plugin dependency diagnostics and caches health in SQLite."""

    def __init__(self, storage: Any, skill_bridge: SkillBridge) -> None:
        self._storage = storage
        self._skill_bridge = skill_bridge

    def check_project(self, project_id: str, als_filename: str | None = None) -> dict[str, Any]:
        """Inspect active or specified .als file and persist sanitized health report."""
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
                raw_report = doc_mod.check_project_dependencies(str(target_als), str(als_root))
            else:
                raw_report = _fallback_check_dependencies(target_als, als_root)
        except (OSError, gzip.BadGzipFile, ET.ParseError, ValueError) as exc:
            logger.warning("Doctor scan failed on %s: %s", sanitize_tilde(target_als), exc)
            raise ValueError(f"Unable to parse .als file {target_als.name}: {exc}") from exc

        report = _sanitize_doctor_report(raw_report)
        report["project_id"] = project_id
        report["checked_at"] = datetime.now(tz=timezone.utc).isoformat()
        health_status = str(report.get("status") or "unknown")
        self._storage.update_project_health(project_id, health_status, report)
        return report

    def get_cached_health(self, project_id: str) -> dict[str, Any]:
        """Return cached SQLite health payload without re-parsing .als XML."""
        row = self._storage.get_project_row(project_id)
        if row is None:
            raise KeyError(f"Project not found: {project_id}")
        cached = dict(row.get("health") or {})
        cached.setdefault("status", row.get("health_status") or "unknown")
        cached["project_id"] = project_id
        return _sanitize_doctor_report(cached) if "samples" in cached else cached

    run_check = check_project
