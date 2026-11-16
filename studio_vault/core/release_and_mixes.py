"""Config-driven release-date guardrails, .als folder discovery, and non-destructive mix pinning."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from studio_vault.config.paths import expand_path, sanitize_tilde
from studio_vault.config.settings import load_static_defaults
from studio_vault.types import AlsVersionDTO, PinnedMixDTO

_DEFAULT_SIGNED: tuple[str, ...] = ("signed/unreleased", "signed/released")
_DEFAULT_NO_CATALOG_TYPES: tuple[str, ...] = ("bootleg", "edit")
_MAIN_MIX_LABEL = "Main / Original Mix"
_VALID_CLEAR_FIELDS: frozenset[str] = frozenset({"release_date", "bounce_date", "both"})


def _mget(row: Any, key: str, default: Any = None) -> Any:
    try:
        return default if (val := row[key]) is None else val
    except (KeyError, IndexError, TypeError):
        return default

def _extract_str_set(row: Any, keys: Sequence[str]) -> set[str]:
    for key in keys:
        if (val := _mget(row, key)) is None:
            continue
        if isinstance(val, (list, tuple, set, frozenset)):
            return {str(x).strip() for x in val if x and str(x).strip()}
        if isinstance(val, str) and (txt := val.strip()):
            if txt.startswith("["):
                try:
                    if isinstance(parsed := json.loads(txt), list):
                        return {str(x).strip() for x in parsed if x and str(x).strip()}
                except (json.JSONDecodeError, TypeError, ValueError):
                    pass
            return {p.strip() for p in txt.split(",") if p.strip()}
    return set()

def _iso_to_ns(iso_str: str | None) -> int:
    try:
        return int(datetime.fromisoformat(str(iso_str).replace("Z", "+00:00")).timestamp() * 1_000_000_000) if iso_str else 0
    except (TypeError, ValueError, OSError):
        return 0

def is_signed_status(status: str | None) -> bool:
    """Return True only when status belongs to defaults.json['signed_statuses']."""
    if not (norm := str(status or "").strip().lower()):
        return False
    raw = load_static_defaults().get("signed_statuses") or _DEFAULT_SIGNED
    return norm in {str(s).strip().lower() for s in raw if s and str(s).strip()}

def sanitize_release_date_for_status(status: str | None, release_date: Any) -> str | None:
    """Return trimmed release_date for signed tracks, or None when unsigned/empty."""
    return (str(release_date).strip() or None) if (is_signed_status(status) and release_date is not None) else None

def should_allow_lookup_release_date(status: str | None, project_type: str | None) -> tuple[bool, str | None]:
    """Check whether online catalog lookup may populate release_date for a project."""
    if not is_signed_status(status):
        return False, "Unsigned status"
    raw_types = load_static_defaults().get("no_catalog_date_types") or _DEFAULT_NO_CATALOG_TYPES
    if str(project_type or "").strip().lower() in {str(t).strip().lower() for t in raw_types if t and str(t).strip()}:
        return False, "Bootleg/Edit catalog date ignored"
    return True, None

def classify_als_mix_type(filename: str) -> str:
    """Classify an .als filename using defaults.json['mix_classification'] in config order."""
    stem_low, full_low = Path(str(filename or "")).stem.lower(), str(filename or "").lower()
    if isinstance(cmap := load_static_defaults().get("mix_classification"), dict):
        for raw_tok, label in cmap.items():
            if not (tok := str(raw_tok or "").strip().lower()) or not label:
                continue
            if len(tok) <= 4 and tok.isalpha():
                if re.search(rf"(?<![a-z0-9]){re.escape(tok)}(?![a-z0-9])", stem_low):
                    return str(label)
            elif tok in stem_low or tok in full_low:
                return str(label)
    return _MAIN_MIX_LABEL

def _scan_top_als_stats(proj_dir_raw: str) -> tuple[Path | None, dict[str, os.stat_result]]:
    if not proj_dir_raw or not str(proj_dir_raw).strip():
        return None, {}
    proj_dir = expand_path(str(proj_dir_raw))
    if not proj_dir.is_dir():
        return proj_dir, {}
    try:
        entries = list(proj_dir.iterdir())
    except OSError:
        return proj_dir, {}
    stats: dict[str, os.stat_result] = {}
    for entry in entries:
        if entry.name.startswith(".") or ".bak" in entry.name.lower() or entry.suffix.lower() != ".als":
            continue
        try:
            if entry.is_file():
                stats[entry.name] = entry.stat()
        except OSError:
            continue
    return proj_dir, stats


def discover_project_als_files(row: Mapping[str, Any], db_versions: Sequence[AlsVersionDTO] = ()) -> list[AlsVersionDTO]:
    """Discover all top-level .als files in project_dir merged with SQLite version metadata."""
    proj_dir, disk_stats = _scan_top_als_stats(str(_mget(row, "project_dir") or ""))
    pinned_set = _extract_str_set(row, ("pinned_files", "pinned_files_json"))
    ver_by_name = {v.filename: v for v in db_versions if v.filename}
    active_als = str(_mget(row, "als_file") or "").strip() or next(
        (v.filename for v in db_versions if v.is_active and v.filename), None
    )
    active_base = Path(active_als).name if active_als else None
    if disk_stats:
        names = set(disk_stats.keys())
        if proj_dir is not None:
            names.update(fn for fn in ver_by_name if fn not in names and (proj_dir / fn).is_file())
    else:
        names = set(ver_by_name.keys())

    fb_bpm = str(b) if (b := _mget(row, "bpm")) not in (None, "") else None
    fb_scale = str(s).strip() or None if (s := _mget(row, "scale")) else None
    items: list[tuple[tuple[bool, bool, int, str], AlsVersionDTO]] = []
    for fname in names:
        ver, st = ver_by_name.get(fname), disk_stats.get(fname)
        is_active = bool(active_als and (fname == active_als or fname == active_base))
        is_pinned = bool(fname in pinned_set or (ver.is_pinned if ver else False))
        cls_mt = classify_als_mix_type(fname)
        mix_type = (
            ver.mix_type if (ver and ver.mix_type and ver.mix_type != _MAIN_MIX_LABEL)
            else cls_mt if cls_mt != _MAIN_MIX_LABEL
            else (ver.mix_type if (ver and ver.mix_type) else _MAIN_MIX_LABEL)
        )
        last_mod = (
            ver.last_modified if (ver and ver.last_modified)
            else (datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat() if st else None)
        )
        dto = AlsVersionDTO(
            filename=fname, mix_type=mix_type, iteration=ver.iteration if ver else None,
            bpm=ver.bpm if ver else fb_bpm, scale=ver.scale if ver else fb_scale,
            is_active=is_active, is_pinned=is_pinned,
            previous_iterations=ver.previous_iterations if ver else (), last_modified=last_mod,
        )
        items.append(((not is_active, not is_pinned, -(st.st_mtime_ns if st else _iso_to_ns(last_mod)), fname.lower()), dto))
    items.sort(key=lambda pair: pair[0])
    return [dto for _, dto in items]


def summarize_row_mixes(row: Mapping[str, Any], db_versions: Sequence[AlsVersionDTO] = ()) -> tuple[int, tuple[PinnedMixDTO, ...]]:
    """Return (mix_count, pinned_mixes) in a single folder discovery pass."""
    all_vers = discover_project_als_files(row, db_versions)
    if not (pinned_vers := [v for v in all_vers if v.is_pinned]):
        return len(all_vers), ()
    chosen = [*[v for v in all_vers if v.is_active and not v.is_pinned], *pinned_vers]
    return len(all_vers), tuple(PinnedMixDTO(filename=v.filename, mix_type=v.mix_type, is_active=v.is_active) for v in chosen)

def build_pinned_mixes_for_row(row: Mapping[str, Any], db_versions: Sequence[AlsVersionDTO] = ()) -> tuple[PinnedMixDTO, ...]:
    """Build ordered PinnedMixDTO tuple for a project row (empty tuple when 0 mixes are pinned)."""
    return summarize_row_mixes(row, db_versions)[1]

build_pinned_mixes_summary = build_pinned_mixes_for_row

def toggle_project_als_pin(
    storage: Any, git_queue: Any | None, project_id: str,
    filename: str, pinned: bool = True, mix_type: str | None = None,
) -> dict[str, Any]:
    """Pin or unpin an .als mix non-destructively without ever hiding unpinned files."""
    from studio_vault.storage.json_sync import ProjectJsonSync

    if (row := storage.get_project_row(project_id)) is None:
        raise KeyError(f"Project not found: {project_id}")
    if not (raw_fn := Path(str(filename or "").strip()).name):
        raise ValueError("ALS filename is required.")
    _, disk_stats = _scan_top_als_stats(str(row.get("project_dir") or ""))
    candidates = list(disk_stats.keys())
    for extra in (*(v.filename for v in storage.list_als_versions(project_id)), str(row.get("als_file") or "").strip(), *(str(x).strip() for x in (row.get("pinned_files") or []))):
        if extra and extra not in candidates:
            candidates.append(extra)
    if not (matched_fn := raw_fn if raw_fn in candidates else next((c for c in candidates if c.lower() == raw_fn.lower()), None)):
        raise ValueError(f"ALS file not found in project: {sanitize_tilde(raw_fn)}")

    resolved_mix, updated_pins = _MAIN_MIX_LABEL, []

    def _mutate(data: dict[str, Any]) -> None:
        nonlocal resolved_mix, updated_pins
        filtered = [str(x).strip() for x in (data.get("pinned_files") or []) if x and str(x).strip() and str(x).strip().lower() != matched_fn.lower()]
        data["pinned_files"] = updated_pins = [*filtered, matched_fn] if pinned else filtered
        if isinstance(data.get("unpinned_files"), list):
            data["unpinned_files"] = [x for x in data["unpinned_files"] if str(x).strip().lower() != matched_fn.lower()]
        raw_v = data.get("versions")
        vmap = dict(raw_v) if isinstance(raw_v, dict) else {str(it["filename"]): dict(it) for it in (raw_v or []) if isinstance(it, dict) and it.get("filename")}
        entry = dict(vmap.get(matched_fn)) if isinstance(vmap.get(matched_fn), dict) else {}
        exp_mt = str(mix_type).strip() if (mix_type is not None and str(mix_type).strip()) else None
        ex_mt, inf_mt = str(entry.get("mix_type") or "").strip(), classify_als_mix_type(matched_fn)
        resolved_mix = exp_mt or (ex_mt if ex_mt and ex_mt != _MAIN_MIX_LABEL else None) or (inf_mt if inf_mt != _MAIN_MIX_LABEL else None) or ex_mt or _MAIN_MIX_LABEL
        entry.pop("is_pinned", None)
        entry.update(pinned=bool(pinned), mix_type=resolved_mix)
        vmap[matched_fn] = entry
        data["versions"] = vmap

    verb = "Pinned" if pinned else "Unpinned"
    ProjectJsonSync.write_project_json(storage, project_id, mutator_fn=_mutate, status_note=f"{verb} {matched_fn}")
    if git_queue is not None:
        git_queue.schedule(project_id, f"{verb.lower()} {matched_fn}")
    return {"ok": True, "filename": matched_fn, "pinned": bool(pinned), "mix_type": resolved_mix, "pinned_files": updated_pins}


def clear_project_date_field(
    storage: Any, git_queue: Any | None, project_id: str, field: str = "release_date", restore_value: str | None = None,
) -> dict[str, Any]:
    """Clear or restore release_date, bounce_date, or both on a project."""
    from studio_vault.storage.json_sync import ProjectJsonSync

    if (clean_field := str(field or "release_date").strip().lower()) not in _VALID_CLEAR_FIELDS:
        raise ValueError(f"Unsupported date field: {field}")
    if (row := storage.get_project_row(project_id)) is None:
        raise KeyError(f"Project not found: {project_id}")
    prev_rel = (row.get("release") or {}).get("release_date") if isinstance(row.get("release"), dict) else None
    prev_bounce = row.get("bounce_date")
    restored = str(restore_value).strip() if (restore_value is not None and str(restore_value).strip()) else None

    def _mutate(data: dict[str, Any]) -> None:
        nonlocal prev_rel, prev_bounce
        eff_status = str(data.get("status") or row.get("status") or "spark")
        rel = dict(data["release"]) if isinstance(data.get("release"), dict) else {}
        prev_rel = rel.get("release_date") if rel.get("release_date") is not None else prev_rel
        prev_bounce = data.get("bounce_date") if data.get("bounce_date") is not None else prev_bounce
        if clean_field in ("release_date", "both"):
            rel["release_date"] = sanitize_release_date_for_status(eff_status, restored) if restored else None
            data["release"] = rel
        if clean_field in ("bounce_date", "both"):
            data["bounce_date"] = restored

    note = f"Restored {clean_field} -> {restored}" if restored else f"Cleared {clean_field}"
    ProjectJsonSync.write_project_json(storage, project_id, mutator_fn=_mutate, status_note=note)
    if git_queue is not None:
        git_queue.schedule(project_id, note.lower())
    return {"ok": True, "project_id": project_id, "field": clean_field, "previous_release_date": prev_rel, "previous_bounce_date": prev_bounce}


def clean_library_release_dates(
    storage: Any, git_queue: Any | None = None, dry_run: bool = False, clear_bootleg_dates: bool = True,
) -> dict[str, Any]:
    """Audit and optionally clear release dates on unsigned tracks and bootleg/edit projects."""
    from studio_vault.storage.json_sync import ProjectJsonSync

    rows = storage.list_raw_project_rows()
    no_cat = {str(t).strip().lower() for t in (load_static_defaults().get("no_catalog_date_types") or _DEFAULT_NO_CATALOG_TYPES) if t and str(t).strip()}
    changes: list[dict[str, Any]] = []
    for row in rows:
        rel = row.get("release") if isinstance(row.get("release"), dict) else {}
        if not (rd := str(rel.get("release_date") or "").strip()):
            continue
        status, ptype = str(row.get("status") or "spark").strip(), str(row.get("project_type") or "original").strip()
        reason = "unsigned_status" if not is_signed_status(status) else ("bootleg_catalog_date" if (clear_bootleg_dates and ptype.lower() in no_cat) else None)
        if reason is None:
            continue
        pid = str(row["project_id"])
        changes.append({"project_id": pid, "title": str(row.get("title") or ""), "status": status, "project_type": ptype, "label": rel.get("label"), "release_date_before": rd, "reason": reason})
        if not dry_run:
            ProjectJsonSync.write_project_json(
                storage, pid, status_note=f"Cleared release date ({reason})",
                mutator_fn=lambda d: d.__setitem__("release", {**(d["release"] if isinstance(d.get("release"), dict) else {}), "release_date": None}),
            )
            if git_queue is not None:
                git_queue.schedule(pid, f"cleared release_date ({reason})")
    return {"ok": True, "dry_run": bool(dry_run), "clear_bootleg_dates": bool(clear_bootleg_dates), "total_projects": len(rows), "updated_count": len(changes), "sample_changes": changes[:40]}
