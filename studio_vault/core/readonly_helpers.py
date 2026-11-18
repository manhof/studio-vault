"""Read-only storage guard proxy, query helpers, and cross-library collection formatters."""

from __future__ import annotations

import sqlite3
from collections import Counter
from collections.abc import Callable
from typing import Any

from studio_vault.config.paths import sanitize_tilde
from studio_vault.config.settings import AppSettings, build_seeded_settings
from studio_vault.core.release_and_mixes import is_signed_status, sanitize_release_date_for_status
from studio_vault.core.store_connectors import extract_soundcloud_links, normalize_links_dict
from studio_vault.storage import StudioStorage
from studio_vault.storage.projects import ProjectStorageMixin
from studio_vault.types import to_wire

_WRITE_PREFIXES = (
    "upsert_", "save_", "put_", "update_", "delete_", "cache_",
    "clear_", "vacuum_", "replace_", "set_", "prune_", "log_", "kv_set",
)


def sanitize_wire(value: Any) -> Any:
    """Convert dataclasses cleanly and sanitize all non-URL paths with ~."""
    wire = to_wire(value)
    if isinstance(wire, str):
        return wire if wire.startswith(("http://", "https://")) else sanitize_tilde(wire)
    if isinstance(wire, dict):
        return {str(k): sanitize_wire(v) for k, v in wire.items()}
    if isinstance(wire, (list, tuple)):
        return [sanitize_wire(item) for item in wire]
    return wire


def qstr(q: dict[str, list[str]], *keys: str) -> str:
    for k in keys:
        if vals := q.get(k):
            return str(vals[0]).strip()
    return ""


def qcsv(q: dict[str, list[str]], *keys: str) -> list[str]:
    out: list[str] = []
    for k in keys:
        for raw in q.get(k, ()):
            out.extend(p.strip() for p in str(raw).split(",") if p.strip())
    return out


def qbool(q: dict[str, list[str]], key: str, default: bool | None = None) -> bool | None:
    raw = qstr(q, key).lower()
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    return default


def qfloat(q: dict[str, list[str]], key: str) -> float | None:
    if not (raw := qstr(q, key)):
        return None
    try:
        return float(raw)
    except ValueError as exc:
        raise ValueError(f"Invalid numeric parameter '{key}': {raw}") from exc


def qint(q: dict[str, list[str]], key: str, default: int, lo: int, hi: int) -> int:
    if not (raw := qstr(q, key)):
        return default
    try:
        return max(lo, min(hi, int(raw)))
    except ValueError as exc:
        raise ValueError(f"Invalid integer parameter '{key}': {raw}") from exc


class _ReadOnlyStorageProxy:
    """In-memory read-only facade blocking all write/transaction calls cleanly."""

    read_only = True

    def __init__(self, inner: StudioStorage) -> None:
        self._inner = inner

    @property
    def _conn(self) -> sqlite3.Connection:
        return self._inner._conn

    @property
    def _lock(self) -> Any:
        return self._inner._lock

    def transaction(self) -> Any:
        raise sqlite3.OperationalError("attempt to write a readonly database")

    def get_settings(self) -> AppSettings:
        stored = self._inner.kv_get("settings")
        return AppSettings.from_dict(stored) if isinstance(stored, dict) else build_seeded_settings()

    def list_project_cards(self, *args: Any, **kwargs: Any) -> Any:
        return ProjectStorageMixin.list_project_cards(self, *args, **kwargs)  # type: ignore[arg-type]

    def close(self) -> None:
        return None

    def __getattr__(self, name: str) -> Any:
        if name.startswith(_WRITE_PREFIXES):
            def _deny(*_a: Any, **_kw: Any) -> Any:
                raise sqlite3.OperationalError(f"Read-only storage rejects mutator '{name}'")
            return _deny
        return getattr(self._inner, name)


def open_readonly_storage(storage: StudioStorage) -> tuple[Any, bool]:
    """Open an isolated PRAGMA query_only SQLite handle, or wrap :memory: storage safely."""
    if getattr(storage, "_is_memory", False) or str(getattr(storage, "_db_path_raw", "")) == ":memory:":
        return _ReadOnlyStorageProxy(storage), False
    return StudioStorage(getattr(storage, "_db_path_raw", None), read_only=True), True


def build_stats_payload(storage: Any, settings_getter: Callable[[], AppSettings]) -> dict[str, Any]:
    cards = storage.list_project_cards()
    by_status, by_type, by_health = Counter(), Counter(), Counter()
    collabs, genres, labels = Counter(), Counter(), Counter()
    for c in cards:
        by_status[c.status] += 1
        by_type[c.project_type] += 1
        by_health[c.health_status] += 1
        for col in c.collaborators:
            collabs[col] += 1
        if c.genre:
            genres[c.genre] += 1
        if c.label:
            labels[c.label] += 1
    cfg = settings_getter()
    return sanitize_wire({
        "total_projects": len(cards), "total_bounces": sum(c.bounce_count for c in cards),
        "open_feedback_count": sum(c.open_feedback_count for c in cards),
        "primary_artist": cfg.primary_artist, "by_status": dict(by_status),
        "by_project_type": dict(by_type), "by_health_status": dict(by_health),
        "collaborators": [{"name": k, "count": v} for k, v in collabs.most_common()],
        "genres": [{"name": k, "count": v} for k, v in genres.most_common()],
        "labels": [{"name": k, "count": v} for k, v in labels.most_common()],
    })


def build_projects_page(storage: Any, q: dict[str, list[str]], settings: Any = None) -> dict[str, Any]:
    eff_cfg = settings if settings is not None else (storage.get_settings() if hasattr(storage, "get_settings") else None)
    raw_mode = qstr(q, "collab_mode").lower()
    collabs = qcsv(q, "collaborator", "collaborators")
    if raw_mode == "solo" and not collabs:
        collabs = ["__solo__"]
    collab_mode = raw_mode if raw_mode in ("any", "all", "solo") else "any"
    cards = storage.list_project_cards(
        search=qstr(q, "q", "search") or None,
        only_open_feedback=bool(qbool(q, "has_open_feedback", False)),
        statuses=qcsv(q, "status", "statuses") or None,
        project_types=qcsv(q, "type", "project_type", "project_types") or None,
        collaborators=collabs or None,
        collab_mode=collab_mode,
    )
    label_q, genre_q = qstr(q, "label").lower(), qstr(q, "genre").lower()
    cam_q, health_set = qstr(q, "camelot").upper(), {h.lower() for h in qcsv(q, "health_status", "health")}
    signed_only, has_art = qbool(q, "signed_only"), qbool(q, "has_artwork")
    bpm_min, bpm_max = qfloat(q, "bpm_min"), qfloat(q, "bpm_max")

    filtered = [
        c for c in cards
        if (not label_q or label_q in (c.label or "").lower())
        and (not genre_q or genre_q in (c.genre or "").lower())
        and (not cam_q or (c.camelot or "").upper() == cam_q)
        and (not health_set or c.health_status.lower() in health_set)
        and (signed_only is None or is_signed_status(c.status, eff_cfg) == signed_only)
        and (has_art is None or c.has_artwork == has_art)
        and (bpm_min is None or (c.bpm is not None and c.bpm >= bpm_min))
        and (bpm_max is None or (c.bpm is not None and c.bpm <= bpm_max))
    ]
    sort_k, reverse = qstr(q, "sort") or "updated_at", (qstr(q, "order").lower() or "desc") != "asc"
    key_fn = {
        "title": lambda c: c.title.lower(), "bpm": lambda c: c.bpm if c.bpm is not None else -1.0,
        "release_date": lambda c: c.release_date or "", "bounce_date": lambda c: c.bounce_date or "",
        "status": lambda c: c.status.lower(), "camelot": lambda c: c.camelot or "",
    }.get(sort_k, lambda c: c.updated_at or "")
    filtered.sort(key=key_fn, reverse=reverse)
    limit, offset = qint(q, "limit", 200, 1, 1000), qint(q, "offset", 0, 0, 1000000)
    return sanitize_wire({"items": filtered[offset : offset + limit], "total": len(filtered), "limit": limit, "offset": offset})


def build_bounces_page(storage: Any, q: dict[str, list[str]]) -> dict[str, Any]:
    pid_f, sk, mt = qstr(q, "project_id"), qstr(q, "source_kind").lower(), qstr(q, "master_type").lower()
    fmt, text_q = qstr(q, "format").upper(), qstr(q, "q", "search").lower()
    cards = {c.project_id: c for c in storage.list_project_cards()}
    items: list[dict[str, Any]] = []
    for pid, card in cards.items():
        if pid_f and pid != pid_f:
            continue
        for b in storage.list_bounces(pid):
            if (sk and b.source_kind.lower() != sk) or (mt and b.master_type.lower() != mt) or (fmt and b.format.upper() != fmt):
                continue
            if text_q and text_q not in b.display_name.lower() and text_q not in card.title.lower():
                continue
            items.append({**to_wire(b), "project_title": card.title, "artist": card.artist, "status": card.status, "bpm": card.bpm, "camelot": card.camelot})
    limit, offset = qint(q, "limit", 200, 1, 1000), qint(q, "offset", 0, 0, 1000000)
    return sanitize_wire({"items": items[offset : offset + limit], "total": len(items), "limit": limit, "offset": offset})


def build_feedback_payload(storage: Any, q: dict[str, list[str]]) -> dict[str, Any]:
    pid_f, cat, unres = qstr(q, "project_id"), qstr(q, "category").lower(), bool(qbool(q, "unresolved_only", True))
    cards = {c.project_id: c for c in storage.list_project_cards()}
    markers, notes = [], []
    for pid, card in cards.items():
        if pid_f and pid != pid_f:
            continue
        for m in storage.list_markers(pid, only_open=unres):
            if not cat or m.category.lower() == cat:
                markers.append({**to_wire(m), "project_title": card.title, "status": card.status})
        for n in storage.list_notes(pid):
            if (not unres or not n.resolved) and (not cat or n.category.lower() == cat):
                notes.append({**to_wire(n), "project_title": card.title, "status": card.status})
    return sanitize_wire({"markers": markers, "notes": notes, "marker_count": len(markers), "note_count": len(notes)})


def build_releases_page(storage: Any, q: dict[str, list[str]], settings: Any = None) -> dict[str, Any]:
    eff_cfg = settings if settings is not None else (storage.get_settings() if hasattr(storage, "get_settings") else None)
    text_q, label_q, isrc_q, signed_only = qstr(q, "q", "search").lower(), qstr(q, "label").lower(), qstr(q, "isrc").lower(), qbool(q, "signed_only")
    cards = {c.project_id: c for c in storage.list_project_cards()}
    items: list[dict[str, Any]] = []
    for row in storage.list_raw_project_rows():
        pid = str(row["project_id"])
        if not (card := cards.get(pid)) or (signed_only is not None and is_signed_status(card.status, eff_cfg) != signed_only):
            continue
        rel = dict(row["release"])
        rel["release_date"] = sanitize_release_date_for_status(card.status, rel.get("release_date"), eff_cfg)
        rel["links"] = normalize_links_dict(rel.get("links"))
        rel["soundcloud_links"] = extract_soundcloud_links(rel)
        if label_q and label_q not in str(rel.get("label") or "").lower():
            continue
        if isrc_q and isrc_q != str(rel.get("isrc") or "").lower():
            continue
        blob = " ".join(str(x or "") for x in (card.title, card.artist, rel.get("album"), rel.get("label"), rel.get("catalog_number"), rel.get("isrc"))).lower()
        if text_q and text_q not in blob:
            continue
        items.append({
            "project_id": pid, "title": card.title, "artist": card.artist, "featured_artists": list(card.featured_artists),
            "remixer": card.remixer, "status": card.status, "bpm": card.bpm, "scale": card.scale,
            "camelot": card.camelot, "genre": card.genre, "has_artwork": card.has_artwork, "release": rel,
        })
    limit, offset = qint(q, "limit", 200, 1, 1000), qint(q, "offset", 0, 0, 1000000)
    return sanitize_wire({"items": items[offset : offset + limit], "total": len(items), "limit": limit, "offset": offset})
