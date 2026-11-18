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
from studio_vault.config.statuses import effective_signed_statuses
from studio_vault.types import AlsVersionDTO, PinnedMixDTO

_DEFAULT_SIGNED: tuple[str, ...] = ("signed/unreleased", "signed/released")
_DEFAULT_NO_CATALOG_TYPES: tuple[str, ...] = ("bootleg", "edit")
_MAIN_MIX_LABEL = "Main / Original Mix"
_VALID_CLEAR_FIELDS: frozenset[str] = frozenset({"release_date", "bounce_date", "both"})
_MERGED_DIRS_CACHE: dict[tuple[str, int], list[str]] = {}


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

def is_signed_status(status: str | None, settings: Any = None) -> bool:
    """Return True only when status belongs to active signed statuses."""
    if not (norm := str(status or "").strip().lower()):
        return False
    return norm in effective_signed_statuses(settings)

def sanitize_release_date_for_status(status: str | None, release_date: Any, settings: Any = None) -> str | None:
    """Return trimmed release_date for signed tracks, or None when unsigned/empty."""
    return (str(release_date).strip() or None) if (is_signed_status(status, settings) and release_date is not None) else None

def should_allow_lookup_release_date(status: str | None, project_type: str | None, settings: Any = None) -> tuple[bool, str | None]:
    """Check whether online catalog lookup may populate release_date for a project."""
    if not is_signed_status(status, settings):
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

def _safe_stat(path_obj: Path) -> os.stat_result | None:
    try:
        return path_obj.stat()
    except OSError:
        return None

def _read_merged_dirs_raw(row: Mapping[str, Any], proj_dir: Path | None) -> Any:
    if (direct := _mget(row, "merged_project_dirs")) is not None:
        return direct
    meta_raw = _mget(row, "meta_path")
    meta_file = expand_path(str(meta_raw)) if meta_raw else ((proj_dir / "project.json") if proj_dir else None)
    if meta_file is None or not meta_file.is_file() or (st := _safe_stat(meta_file)) is None:
        return ()
    key = (str(meta_file), st.st_mtime_ns)
    if key in _MERGED_DIRS_CACHE:
        return _MERGED_DIRS_CACHE[key]
    try:
        parsed = json.loads(meta_file.read_text(encoding="utf-8"))
        raw = parsed.get("merged_project_dirs") if isinstance(parsed, dict) else ()
        clean = [str(x).strip() for x in raw if x and str(x).strip()] if isinstance(raw, (list, tuple)) else []
        if len(_MERGED_DIRS_CACHE) > 2048:
            _MERGED_DIRS_CACHE.clear()
        return _MERGED_DIRS_CACHE.setdefault(key, clean)
    except (OSError, json.JSONDecodeError, ValueError):
        return ()

def get_merged_project_dirs(row: Mapping[str, Any]) -> list[Path]:
    """Return distinct existing merged project directories for row (excluding primary project_dir)."""
    proj_raw = str(_mget(row, "project_dir") or "").strip()
    proj_dir = expand_path(proj_raw) if proj_raw else None
    raw_dirs = _read_merged_dirs_raw(row, proj_dir)
    if isinstance(raw_dirs, str):
        raw_dirs = [p.strip() for p in raw_dirs.split(",") if p.strip()]
    if not isinstance(raw_dirs, (list, tuple, set, frozenset)):
        return []
    out, seen = [], ({proj_dir} if proj_dir is not None else set())
    for item in raw_dirs:
        if not (s := str(item or "").strip()):
            continue
        cand = expand_path(s) if (s.startswith(("~", "/")) or os.path.isabs(s) or proj_dir is None) else (proj_dir / s).resolve()
        if cand not in seen and cand.is_dir():
            seen.add(cand)
            out.append(cand)
    return out

def _iter_top_als(folder: Path) -> list[Path]:
    if not folder.is_dir():
        return []
    try:
        entries = sorted(folder.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return []
    return [e for e in entries if not e.name.startswith(".") and ".bak" not in e.name.lower() and e.suffix.lower() == ".als" and _safe_stat(e) is not None and e.is_file()]

def resolve_als_disk_map(row: Mapping[str, Any]) -> dict[str, Path]:
    """Map unique display keys to on-disk .als Paths across primary project_dir and merged_project_dirs."""
    disk_map, used_low = {}, set()
    if proj_raw := str(_mget(row, "project_dir") or "").strip():
        for e in _iter_top_als(expand_path(proj_raw)):
            disk_map[e.name] = e
            used_low.add(e.name.lower())
    for mdir in get_merged_project_dirs(row):
        for e in _iter_top_als(mdir):
            key = e.name if e.name.lower() not in used_low else f"{mdir.name}/{e.name}"
            if key.lower() in used_low and mdir.parent.name:
                key = f"{mdir.parent.name}/{mdir.name}/{e.name}"
            if key.lower() not in used_low:
                disk_map[key] = e
                used_low.add(key.lower())
    return disk_map

def discover_project_als_files(row: Mapping[str, Any], db_versions: Sequence[AlsVersionDTO] = ()) -> list[AlsVersionDTO]:
    """Discover top-level .als files across project_dir and merged_project_dirs merged with SQLite metadata."""
    proj_raw = str(_mget(row, "project_dir") or "").strip()
    proj_dir = expand_path(proj_raw) if proj_raw else None
    disk_stats = {fn: st for fn, p in resolve_als_disk_map(row).items() if (st := _safe_stat(p)) is not None}
    pinned_set = _extract_str_set(row, ("pinned_files", "pinned_files_json"))
    ver_by_name = {v.filename: v for v in db_versions if v.filename}
    active_als = str(_mget(row, "als_file") or "").strip() or next((v.filename for v in db_versions if v.is_active and v.filename), None)
    active_base = Path(active_als).name if active_als else None
    names = set(disk_stats.keys()) if disk_stats else set(ver_by_name.keys())
    if disk_stats and proj_dir is not None:
        names.update(fn for fn in ver_by_name if fn not in names and (proj_dir / fn).is_file())
    fb_bpm = str(b) if (b := _mget(row, "bpm")) not in (None, "") else None
    fb_scale = str(s).strip() or None if (s := _mget(row, "scale")) else None
    items: list[tuple[tuple[bool, bool, int, str], AlsVersionDTO]] = []
    for fname in names:
        ver, st = ver_by_name.get(fname), disk_stats.get(fname)
        is_active = bool(active_als and (fname == active_als or (active_als not in names and fname == active_base)))
        is_pinned = bool(fname in pinned_set or (ver.is_pinned if ver else False))
        cls_mt = classify_als_mix_type(fname)
        mix_type = ver.mix_type if (ver and ver.mix_type and ver.mix_type != _MAIN_MIX_LABEL) else (cls_mt if cls_mt != _MAIN_MIX_LABEL else (ver.mix_type if (ver and ver.mix_type) else _MAIN_MIX_LABEL))
        last_mod = ver.last_modified if (ver and ver.last_modified) else (datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat() if st else None)
        dto = AlsVersionDTO(filename=fname, mix_type=mix_type, iteration=ver.iteration if ver else None, bpm=ver.bpm if ver else fb_bpm, scale=ver.scale if ver else fb_scale, is_active=is_active, is_pinned=is_pinned, previous_iterations=ver.previous_iterations if ver else (), last_modified=last_mod)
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
    raw_in = str(filename or "").strip()
    raw_in = raw_in[2:] if raw_in.startswith("./") else raw_in
    if not raw_in:
        raise ValueError("ALS filename is required.")
    disk_map = resolve_als_disk_map(row)
    candidates = list(disk_map.keys())
    for extra in (*(v.filename for v in storage.list_als_versions(project_id)), str(row.get("als_file") or "").strip(), *(str(x).strip() for x in (row.get("pinned_files") or []))):
        if extra and extra not in candidates:
            candidates.append(extra)
    matched_fn = raw_in if raw_in in candidates else next((c for c in candidates if c.lower() == raw_in.lower()), None)
    if matched_fn is None and ("/" in raw_in or raw_in.startswith("~")):
        try:
            cand_res = expand_path(raw_in)
            matched_fn = next((k for k, p in disk_map.items() if p.resolve() == cand_res), None)
        except OSError:
            matched_fn = None
    if matched_fn is None and raw_in.startswith(("~", "/")) and (raw_base := Path(raw_in).name):
        matched_fn = raw_base if raw_base in candidates else next((c for c in candidates if c.lower() == raw_base.lower()), None)
    if not matched_fn:
        raise ValueError(f"ALS file not found in project: {sanitize_tilde(raw_in)}")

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
    storage: Any, git_queue: Any | None, project_id: str, field: str = "release_date", restore_value: str | None = None, settings: Any = None,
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
            rel["release_date"] = sanitize_release_date_for_status(eff_status, restored, settings) if restored else None
            data["release"] = rel
        if clean_field in ("bounce_date", "both"):
            data["bounce_date"] = restored

    note = f"Restored {clean_field} -> {restored}" if restored else f"Cleared {clean_field}"
    ProjectJsonSync.write_project_json(storage, project_id, mutator_fn=_mutate, status_note=note)
    if git_queue is not None:
        git_queue.schedule(project_id, note.lower())
    return {"ok": True, "project_id": project_id, "field": clean_field, "previous_release_date": prev_rel, "previous_bounce_date": prev_bounce}


def clean_library_release_dates(
    storage: Any, git_queue: Any | None = None, dry_run: bool = False, clear_bootleg_dates: bool = True, settings: Any = None,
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
        reason = "unsigned_status" if not is_signed_status(status, settings) else ("bootleg_catalog_date" if (clear_bootleg_dates and ptype.lower() in no_cat) else None)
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
