"""Pure credit normalization, collaborator filtering, .als resolution, and library repair."""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from studio_vault.config.paths import expand_path, sanitize_tilde
from studio_vault.config.settings import camelot_for_scale
from studio_vault.types import ProjectCardSummary

_PROJECT_TYPE_LITERALS: frozenset[str] = frozenset(
    {"original", "remix", "bootleg", "edit", "radio_show", "dj_mix", "radio show", "dj mix"}
)
_REWORK_TYPES: frozenset[str] = frozenset({"remix", "bootleg", "edit"})
_BPM_PREFIX_RE = re.compile(r"^(?P<bpm>\d{2,3}(?:\.\d+)?)\s*(?:bpm)?(?:\s+(?P<key>[A-G][#b]?\s*(?:minor|min|major|maj|m)?(?:\s+blues)?))?$", re.I)
_LEADING_KEY_TITLE_RE = re.compile(r"^(?P<key>[A-G][#b]?\s*(?:minor|min|major|maj|m)(?:\s+blues)?)\s*-\s*(?P<rest>.+)$", re.I)
_KEY_PARSE_RE = re.compile(r"^(?P<note>[A-G])(?P<acc>[#b]?)\s*(?P<mode>minor|min|major|maj|m)?(?:\s+blues)?$", re.I)
_COMPOUND_SPLIT_RE = re.compile(r"(?:\s*[,&+]\s*|(?<=\w)\s+(?:x|vs\.?|with)\s+(?=\w)|(?<=\w)\s+w/\s*(?=\w))", re.I)


@dataclass(frozen=True)
class NormalizedCredits:
    """Normalized display and repair payload for a single Studio Vault project."""

    title: str
    artist: str | None
    remixer: str | None
    featured_artists: tuple[str, ...]
    collaborators: tuple[str, ...]
    bpm: float | None
    scale: str | None
    camelot: str | None
    user_role: str
    collaborator_pool: tuple[str, ...]
    changed: bool


def _mget(row: Any, key: str, default: Any = None) -> Any:
    try:
        return default if (val := row[key]) is None else val
    except (KeyError, IndexError, TypeError):
        return default

def _clean_str(val: Any) -> str | None:
    return (str(val).strip() or None) if val is not None else None

def _to_float(val: Any) -> float | None:
    try:
        return num if val not in (None, "") and (num := float(val)) > 0 else None
    except (TypeError, ValueError):
        return None

def _is_noise_credit(val: str | None) -> bool:
    clean = (val or "").strip()
    return not clean or clean.lower() in _PROJECT_TYPE_LITERALS or bool(_BPM_PREFIX_RE.match(clean))

def _extract_list(row: Any, keys: Sequence[str]) -> list[str]:
    for key in keys:
        if (val := _mget(row, key)) is None:
            continue
        if isinstance(val, (list, tuple)):
            return [str(x).strip() for x in val if x is not None and str(x).strip()]
        if isinstance(val, str):
            if not (text := val.strip()):
                return []
            if text.startswith("["):
                try:
                    if isinstance(parsed := json.loads(text), list):
                        return [str(x).strip() for x in parsed if x is not None and str(x).strip()]
                except (json.JSONDecodeError, TypeError, ValueError):
                    pass
            return [x.strip() for x in text.split(",") if x.strip()]
    return []

def _dedup_names(items: Iterable[str | None], skip_low: set[str]) -> list[str]:
    out, seen = [], set(skip_low)
    for raw in items:
        if (clean := _clean_str(raw)) and not _is_noise_credit(clean) and clean.lower() not in seen:
            seen.add(clean.lower())
            out.append(clean)
    return out

def _join_with_primary(primary: str, others: Sequence[str]) -> str:
    if not others:
        return primary
    return f"{primary} & {others[0]}" if len(others) == 1 else f"{primary}, {', '.join(others[:-1])} & {others[-1]}"


def normalize_musical_key(raw_key: str | None) -> str | None:
    """Convert shorthand keys like 'Fm', 'Abminor', 'Dminor Blues', or 'C#maj' to '<Note> Minor/Major'."""
    if not (clean := _clean_str(raw_key)):
        return None
    if not (match := _KEY_PARSE_RE.match(clean)):
        return " ".join(clean.split())
    root = match.group("note").upper() + (match.group("acc").lower() if match.group("acc") else "")
    quality = "Minor" if (match.group("mode") or "").lower() in ("m", "min", "minor") else "Major"
    return f"{root} {quality}"


def _pick_top_cased(tokens: Iterable[str], min_count: int) -> str:
    totals: Counter[str] = Counter()
    casings: dict[str, Counter[str]] = defaultdict(Counter)
    for tok in tokens:
        if not _is_noise_credit(clean := tok.strip()):
            totals[clean.lower()] += 1
            casings[clean.lower()][clean] += 1
    if not totals:
        return ""
    best_low, count = totals.most_common(1)[0]
    return casings[best_low].most_common(1)[0][0] if count >= min_count else ""


def infer_primary_artist_from_rows(rows: Sequence[Mapping[str, Any]]) -> str:
    """Infer primary studio artist from library credit frequencies without hardcoded PII."""
    if not rows:
        return ""
    rem_tokens = (
        p.strip() for r in rows if (rem := _clean_str(_mget(r, "remixer"))) and not _is_noise_credit(rem)
        for p in _COMPOUND_SPLIT_RE.split(rem) if p.strip()
    )
    if top_rem := _pick_top_cased(rem_tokens, min_count=2):
        return top_rem
    min_hits = 1 if len(rows) == 1 else 2
    exact_art = [art for r in rows if (art := _clean_str(_mget(r, "artist"))) and not _is_noise_credit(art)]
    return _pick_top_cased(exact_art, min_hits) or _pick_top_cased(
        (p.strip() for a in exact_art for p in _COMPOUND_SPLIT_RE.split(a) if p.strip()), min_hits
    )


def build_sibling_credit_map(rows: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """Index first valid credit tuple per <Song_Folder> for uncredited sibling subprojects."""
    sib_map: dict[str, dict[str, Any]] = {}
    for r in rows:
        if not (sf := str(_mget(r, "song_folder", "") or "").strip()) or sf in sib_map:
            continue
        art = None if _is_noise_credit(a := _clean_str(_mget(r, "artist"))) else a
        rem = None if _is_noise_credit(rm := _clean_str(_mget(r, "remixer"))) else rm
        feat = _dedup_names(_extract_list(r, ("featured_artists", "featured_artists_json")), set())
        collab = _dedup_names(_extract_list(r, ("collaborators", "additional_collaborators", "collaborators_json")), set())
        if art or rem or feat or collab:
            sib_map[sf] = {"artist": art, "remixer": rem, "featured_artists": feat, "collaborators": collab}
    return sib_map


def normalize_project_credits(
    raw: Mapping[str, Any], primary_artist: str = "",
    aliases: Sequence[str] = (), sibling_credits: Mapping[str, Any] | None = None,
) -> NormalizedCredits:
    """Deterministically normalize artist, remixer, collaborators, key/BPM prefixes, and user role."""
    raw_title = _clean_str(_mget(raw, "title")) or "Untitled"
    raw_artist, raw_remixer = _clean_str(_mget(raw, "artist")), _clean_str(_mget(raw, "remixer"))
    ptype = (_clean_str(_mget(raw, "project_type")) or "original").lower()
    raw_bpm, raw_scale, raw_camelot = _to_float(_mget(raw, "bpm")), _clean_str(_mget(raw, "scale")), _clean_str(_mget(raw, "camelot"))
    raw_feat = _extract_list(raw, ("featured_artists", "featured_artists_json"))
    raw_collab = _extract_list(raw, ("collaborators", "additional_collaborators", "collaborators_json"))

    title = raw_title
    artist = None if (raw_artist and raw_artist.lower() in _PROJECT_TYPE_LITERALS) else raw_artist
    remixer = None if (raw_remixer and raw_remixer.lower() in _PROJECT_TYPE_LITERALS) else raw_remixer
    bpm, scale = raw_bpm, (normalize_musical_key(raw_scale) if raw_scale else None)
    feat_clean = [x for x in raw_feat if not _is_noise_credit(x)]
    collab_clean = [x for x in raw_collab if not _is_noise_credit(x)]

    if artist and (m := _BPM_PREFIX_RE.match(artist)):
        bpm = float(m.group("bpm")) if bpm is None else bpm
        scale = scale or (normalize_musical_key(m.group("key")) if m.group("key") else None)
        artist = None
    if km := _LEADING_KEY_TITLE_RE.match(title):
        title = km.group("rest").strip() or title
        scale = scale or normalize_musical_key(km.group("key"))
    camelot = raw_camelot or camelot_for_scale(scale)

    if artist is None and remixer is None and not feat_clean and not collab_clean and sibling_credits:
        artist = None if _is_noise_credit(sa := _clean_str(_mget(sibling_credits, "artist"))) else sa
        remixer = None if _is_noise_credit(sr := _clean_str(_mget(sibling_credits, "remixer"))) else sr
        feat_clean = [x for x in _extract_list(sibling_credits, ("featured_artists",)) if not _is_noise_credit(x)]
        collab_clean = [x for x in _extract_list(sibling_credits, ("collaborators",)) if not _is_noise_credit(x)]

    primary = primary_artist.strip()
    primary_names = {primary.lower(), *(str(a).strip().lower() for a in aliases if a and str(a).strip())} - {""}
    feat_list = _dedup_names(feat_clean, primary_names)
    collab_list = _dedup_names(collab_clean, primary_names)

    def _add_collabs(items: Iterable[str | None]) -> None:
        nonlocal collab_list
        collab_list = _dedup_names([*collab_list, *items], primary_names)

    def _split_if_primary(val: str) -> tuple[bool, list[str]]:
        parts = [p.strip() for p in _COMPOUND_SPLIT_RE.split(val) if p and p.strip()]
        has_p = len(parts) > 1 and any(p.lower() in primary_names for p in parts)
        return (True, [p for p in parts if p.lower() not in primary_names and not _is_noise_credit(p)]) if has_p else (False, [])

    if primary:
        if ptype not in _REWORK_TYPES:
            if not artist or artist.lower() in primary_names:
                artist, user_role = primary, ("co_artist" if collab_list else "artist")
            else:
                has_prim, co_art = _split_if_primary(artist)
                if has_prim:
                    _add_collabs(co_art)
                    artist, user_role = _join_with_primary(primary, co_art), ("co_artist" if (co_art or collab_list) else "artist")
                else:
                    _add_collabs([artist])
                    artist, user_role = f"{artist} & {primary}", "collaborator"
        else:
            if not remixer:
                has_prim_art, co_rem = _split_if_primary(artist) if artist else (False, [])
                if artist and (artist.lower() in primary_names or has_prim_art):
                    _add_collabs(co_rem)
                    remixer = _join_with_primary(primary, co_rem)
                    sf_name = Path(str(_mget(raw, "song_folder") or _mget(raw, "song_folder_tilde") or "")).name
                    left = sf_name.split(" - ", 1)[0].strip() if " - " in sf_name else ""
                    artist = left if (left and left.lower() not in primary_names and not _is_noise_credit(left)) else None
                else:
                    remixer = primary
            else:
                has_prim_rem, co_rem = _split_if_primary(remixer)
                if remixer.lower() in primary_names:
                    remixer = primary
                elif has_prim_rem:
                    _add_collabs(co_rem)
                    remixer = _join_with_primary(primary, co_rem)
                else:
                    _add_collabs([remixer])
                    remixer = f"{remixer} & {primary}"
            user_role = "remixer"
    else:
        user_role = "remixer" if ptype in _REWORK_TYPES else ("co_artist" if collab_list else "artist")

    pool = _dedup_names([*collab_list, *(feat_list if ptype not in _REWORK_TYPES else ())], primary_names)
    feat_t, collab_t = tuple(feat_list), tuple(collab_list)
    changed = (
        title != raw_title or artist != raw_artist or remixer != raw_remixer or feat_t != tuple(raw_feat)
        or collab_t != tuple(raw_collab) or bpm != raw_bpm or scale != raw_scale or camelot != raw_camelot
    )
    return NormalizedCredits(
        title=title, artist=artist, remixer=remixer, featured_artists=feat_t, collaborators=collab_t,
        bpm=bpm, scale=scale, camelot=camelot, user_role=user_role, collaborator_pool=tuple(pool), changed=changed,
    )


def filter_cards_by_collaborators(cards: list[ProjectCardSummary], collaborators: Sequence[str] | None, collab_mode: str = "any") -> list[ProjectCardSummary]:
    """Filter project cards by collaborator tokens (case-insensitive) or '__solo__'."""
    if not (sel_low := [str(c).strip().lower() for c in (collaborators or ()) if c and str(c).strip()]):
        return cards
    comb = all if str(collab_mode or "any").strip().lower() == "all" else any
    return [c for c in cards if (pl := {p.lower() for p in c.collaborator_pool}) is not None and comb((not pl) if t == "__solo__" else (t in pl) for t in sel_low)]

def _safe_mtime_ns(path: Path) -> int:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return 0


def resolve_project_als_path(storage: Any, project_id: str, filename: str | None = None) -> Path:
    """Resolve an existing on-disk .als file for project_id using version and mtime fallbacks."""
    from studio_vault.core.release_and_mixes import resolve_als_disk_map

    if (row := storage.get_project_row(project_id)) is None:
        raise KeyError(f"Project not found: {project_id}")
    proj_dir, als_map = expand_path(str(row["project_dir"])), resolve_als_disk_map(row)
    als_ci, cands = {k.lower(): p for k, p in als_map.items()}, []
    if fn := _clean_str(filename):
        if m := (als_map.get(fn) or als_ci.get(fn.lower())):
            cands.append(m)
        cands.append(expand_path(fn) if fn.startswith(("~", "/")) else (proj_dir / Path(fn).name))
    if als_str := _clean_str(row.get("als_file")):
        if m := (als_map.get(als_str) or als_ci.get(als_str.lower())):
            cands.append(m)
        cands.append(proj_dir / Path(als_str).name)
        if als_str.startswith(("~", "/")):
            cands.append(expand_path(als_str))
    for v in storage.list_als_versions(project_id):
        if v.filename:
            if m := (als_map.get(v.filename) or als_ci.get(v.filename.lower())):
                cands.append(m)
            cands.append(proj_dir / Path(v.filename).name)
    if proj_dir.is_dir():
        disk = [p for p in proj_dir.iterdir() if p.is_file() and p.suffix.lower() == ".als" and not p.name.startswith(".")]
        cands.extend(sorted(disk, key=_safe_mtime_ns, reverse=True))
    cands.extend(sorted(als_map.values(), key=_safe_mtime_ns, reverse=True))
    for cand in cands:
        if cand.is_file() and cand.suffix.lower() == ".als":
            return cand
    raise FileNotFoundError(f"No Ableton .als file found in {sanitize_tilde(proj_dir)}")


def repair_library_credits(
    storage: Any, git_queue: Any | None = None, primary_artist: str = "",
    aliases: Sequence[str] = (), dry_run: bool = False,
) -> dict[str, Any]:
    """Normalize and optionally persist cleaned artist/collaborator credits across project.json files."""
    rows = (
        storage.list_raw_project_rows() if hasattr(storage, "list_raw_project_rows")
        else [r for c in storage.list_project_cards() if (r := storage.get_project_row(c.project_id)) is not None]
    )
    sib_map, prim, changes = build_sibling_credit_map(rows), (primary_artist.strip() or infer_primary_artist_from_rows(rows)), []
    for row in rows:
        pid, sf = str(_mget(row, "project_id", "")), str(_mget(row, "song_folder", "") or "")
        if not (norm := normalize_project_credits(row, prim, aliases, sib_map.get(sf))).changed:
            continue
        changes.append({
            "project_id": pid, "title_before": str(_mget(row, "title", "") or ""), "title_after": norm.title,
            "artist_before": _mget(row, "artist"), "artist_after": norm.artist,
            "remixer_after": norm.remixer, "collaborators_after": list(norm.collaborators),
        })
        if not dry_run:
            from studio_vault.storage.json_sync import ProjectJsonSync

            def _mutate(d: dict[str, Any], n: NormalizedCredits = norm) -> None:
                d.update(title=n.title, artist=n.artist, remixer=n.remixer, featured_artists=list(n.featured_artists), additional_collaborators=list(n.collaborators))
                d.pop("collaborators", None)
                if n.bpm is not None and d.get("bpm") in (None, "", 0, "0"):
                    d["bpm"] = int(n.bpm) if n.bpm.is_integer() else n.bpm
                d.update({k: v for k, v in (("scale", n.scale), ("camelot", n.camelot)) if v})

            ProjectJsonSync.write_project_json(storage, pid, mutator_fn=_mutate)
            if git_queue is not None:
                git_queue.schedule(pid, "normalized artist & collaborator credits")
    return {"ok": True, "dry_run": bool(dry_run), "primary_artist": prim, "total_projects": len(rows), "updated_count": len(changes), "sample_changes": changes[:25]}
