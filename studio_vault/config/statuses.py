"""Dynamic, config-driven workflow status lifecycle, color mapping, and safe track reassignment."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from functools import lru_cache
from typing import Any

from studio_vault.config.paths import bundle_dir

VALID_STATUS_ROLES: frozenset[str] = frozenset({"unsigned", "signed_unreleased", "signed", "archived"})
FINDER_TAGS: tuple[str, ...] = ("Blue", "Yellow", "Orange", "Green", "Purple", "Gray", "Red")
FINDER_TAG_COLORS: dict[str, str] = {
    "Blue": "#38bdf8", "Yellow": "#facc15", "Orange": "#fb923c", "Green": "#34d399",
    "Purple": "#a78bfa", "Gray": "#94a3b8", "Red": "#f87171",
}
FINDER_TAG_IDS: dict[str, int] = {
    "None": 0, "Gray": 1, "Green": 2, "Purple": 3, "Blue": 4, "Yellow": 5, "Red": 6, "Orange": 7,
}
_FINDER_ANCHORS: dict[str, tuple[int, int, int]] = {
    "Blue": (45, 136, 255),
    "Yellow": (255, 204, 0),
    "Orange": (255, 149, 0),
    "Green": (40, 205, 65),
    "Purple": (175, 82, 222),
    "Gray": (142, 142, 147),
    "Red": (255, 59, 48),
}
_HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_MAX_STATUSES = 30
_FALLBACK_SIGNED = frozenset({"signed/unreleased", "signed/released"})
_FALLBACK_ARCHIVED = frozenset({"archived", "dj_mix_planned", "dj_mix_hoe", "dj_mix_other"})


@lru_cache(maxsize=1)
def _static_defaults() -> dict[str, Any]:
    path = bundle_dir() / "config" / "defaults.json"
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def default_status_role(key: str, raw_role: Any = None) -> str:
    """Return validated role ('unsigned' | 'signed_unreleased' | 'signed' | 'archived') for a status entry."""
    clean = str(raw_role or "").strip().lower()
    if clean in VALID_STATUS_ROLES:
        return clean
    low_key = str(key or "").strip().lower()
    if low_key == "signed/unreleased":
        return "signed_unreleased"
    if low_key in _FALLBACK_SIGNED:
        return "signed"
    if low_key in _FALLBACK_ARCHIVED:
        return "archived"
    return "unsigned"


def nearest_finder_tag(hex_color: str | None) -> str:
    """Map an arbitrary #RRGGBB hex color to the closest macOS Finder color tag name."""
    raw = str(hex_color or "").strip()
    if not _HEX_RE.match(raw):
        return "Gray"
    r, g, b = int(raw[1:3], 16), int(raw[3:5], 16), int(raw[5:7], 16)
    best_tag = "Gray"
    best_dist = 10**9
    for tag, (tr, tg, tb) in _FINDER_ANCHORS.items():
        dist = (r - tr) ** 2 + (g - tg) ** 2 + (b - tb) ** 2
        if dist < best_dist:
            best_dist = dist
            best_tag = tag
    return best_tag


def slugify_status_key(label: str, existing_keys: set[str] | None = None) -> str:
    """Build a unique, filesystem-safe lowercase key slug from a human status label."""
    base = re.sub(r"\s+", " ", re.sub(r"[^a-z0-9/_ -]+", "", str(label or "").strip().lower())).strip(" /_-")
    if not base:
        base = "stage"
    taken = {k.lower() for k in (existing_keys or set())}
    if base not in taken:
        return base
    idx = 2
    while f"{base} {idx}" in taken:
        idx += 1
    return f"{base} {idx}"


def normalize_status_lifecycle(
    raw_list: Any,
    default_list: Sequence[Mapping[str, Any]] | None = None,
) -> list[dict[str, str]]:
    """Normalize a user-edited status list; returns [] when empty or invalid so defaults apply."""
    if not isinstance(raw_list, list) or not raw_list:
        return []
    defaults_by_key: dict[str, Mapping[str, Any]] = {}
    for item in (default_list if default_list is not None else _static_defaults().get("status_lifecycle", [])):
        if isinstance(item, dict) and item.get("key"):
            defaults_by_key[str(item["key"]).strip().lower()] = item

    cleaned: list[dict[str, str]] = []
    seen_lower: set[str] = set()
    for raw in raw_list[:_MAX_STATUSES]:
        if not isinstance(raw, Mapping):
            continue
        label = str(raw.get("label") or raw.get("key") or "").strip()[:48]
        if not label:
            continue
        raw_key = str(raw.get("key") or "").strip().lower()
        key = raw_key if (raw_key and raw_key not in seen_lower) else slugify_status_key(label, seen_lower)
        seen_lower.add(key)

        base = defaults_by_key.get(key, {})
        tag_colors = {**FINDER_TAG_COLORS, **{str(k).title(): str(v).lower() for k, v in (_static_defaults().get("finder_tag_colors") or {}).items()}}
        color_in = str(raw.get("color") or "").strip().lower()
        if color_in == "#000000":
            color_in = ""
        raw_tag = str(raw.get("finder_tag") or "").strip().title()
        base_tag = str(base.get("finder_tag") or "").strip().title()
        base_color = str(base.get("color") or "").strip().lower()
        if raw_tag in FINDER_TAGS and (not color_in or color_in == base_color or color_in == tag_colors.get(raw_tag)):
            finder_tag = raw_tag
        elif color_in and _HEX_RE.match(color_in):
            finder_tag = nearest_finder_tag(color_in)
        elif base_tag in FINDER_TAGS:
            finder_tag = base_tag
        else:
            finder_tag = nearest_finder_tag(base_color or "#94a3b8")
        role = default_status_role(key, raw.get("role") or base.get("role"))
        cleaned.append({"key": key, "label": label, "color": tag_colors[finder_tag], "role": role, "finder_tag": finder_tag})
    return cleaned


def effective_status_lifecycle(settings: Any = None) -> list[dict[str, str]]:
    """Return active ordered status definitions snapped to the 7 macOS Finder tag colors."""
    custom_raw = getattr(settings, "status_lifecycle", None) if settings is not None else None
    colors_map = getattr(settings, "status_colors", None) if settings is not None else None
    tag_colors = {**FINDER_TAG_COLORS, **{str(k).title(): str(v).lower() for k, v in (_static_defaults().get("finder_tag_colors") or {}).items()}}
    base_list = custom_raw if (isinstance(custom_raw, list) and len(custom_raw) > 0) else _static_defaults().get("status_lifecycle", [])
    out: list[dict[str, str]] = []
    for raw in base_list:
        if not isinstance(raw, Mapping) or not raw.get("key"):
            continue
        key = str(raw["key"]).strip()
        base_col = str(raw.get("color") or "").strip().lower()
        if base_col == "#000000":
            base_col = ""
        override = str((colors_map or {}).get(key) or (colors_map or {}).get(key.lower()) or "").strip().lower()
        if override == "#000000":
            override = ""
        raw_tag = str(raw.get("finder_tag") or "").strip().title()
        if override and _HEX_RE.match(override):
            finder_tag = nearest_finder_tag(override)
        elif raw_tag in FINDER_TAGS and (not base_col or base_col == tag_colors.get(raw_tag)):
            finder_tag = raw_tag
        elif base_col and _HEX_RE.match(base_col):
            finder_tag = nearest_finder_tag(base_col)
        else:
            finder_tag = raw_tag if raw_tag in FINDER_TAGS else "Gray"
        out.append({
            "key": key,
            "label": str(raw.get("label") or key).strip(),
            "color": tag_colors[finder_tag],
            "role": default_status_role(key, raw.get("role")),
            "finder_tag": finder_tag,
        })
    return out


def effective_signed_statuses(settings: Any = None) -> set[str]:
    """Return lowercase status keys treated as Signed (released or unreleased) for dates & enrichment."""
    custom_raw = getattr(settings, "status_lifecycle", None) if settings is not None else None
    if isinstance(custom_raw, list) and len(custom_raw) > 0:
        return {s["key"].lower() for s in effective_status_lifecycle(settings) if s.get("role") in ("signed", "signed_unreleased")}
    raw = _static_defaults().get("signed_statuses") or list(_FALLBACK_SIGNED)
    return {str(s).strip().lower() for s in raw if s and str(s).strip()}


def effective_released_statuses(settings: Any = None) -> set[str]:
    """Return lowercase status keys treated as Signed / Released."""
    return {s["key"].lower() for s in effective_status_lifecycle(settings) if s.get("role") == "signed"}


def effective_promo_statuses(settings: Any = None) -> set[str]:
    """Return lowercase status keys treated as Signed / Unreleased (for Promo Sharing)."""
    return {s["key"].lower() for s in effective_status_lifecycle(settings) if s.get("role") == "signed_unreleased"}


def effective_demo_excluded_statuses(settings: Any = None) -> list[str]:
    """Return status keys excluded from Unsigned Demo Sharing."""
    custom_raw = getattr(settings, "status_lifecycle", None) if settings is not None else None
    if isinstance(custom_raw, list) and len(custom_raw) > 0:
        return [s["key"] for s in effective_status_lifecycle(settings) if s.get("role") in ("signed", "signed_unreleased", "archived")]
    configured = getattr(settings, "demo_excluded_statuses", None) if settings is not None else None
    if isinstance(configured, list) and configured:
        return [str(s) for s in configured if str(s).strip()]
    return [str(s) for s in _static_defaults().get("demo_excluded_statuses", [])]


def resolve_status_key(
    raw_status: str | None,
    settings: Any = None,
    aliases: Mapping[str, Sequence[str]] | None = None,
) -> str:
    """Resolve user/file status key or label against active lifecycle before aliases."""
    lifecycle = effective_status_lifecycle(settings)
    fallback = lifecycle[0]["key"] if lifecycle else "spark"
    raw = str(raw_status or "").strip().lower()
    if not raw:
        return fallback
    by_key = {item["key"].lower(): item["key"] for item in lifecycle}
    if raw in by_key:
        return by_key[raw]
    by_label = {item["label"].lower(): item["key"] for item in lifecycle}
    if raw in by_label:
        return by_label[raw]
    for canon, alist in (aliases or {}).items():
        c_low = canon.lower()
        if c_low in by_key and (raw == c_low or raw in {str(a).lower() for a in alist}):
            return by_key[c_low]
    return ""


def reassign_deleted_status(
    storage: Any,
    git_queue: Any | None,
    skill_bridge: Any | None,
    deleted_key: str,
    target_key: str,
    settings: Any = None,
) -> int:
    """Move all tracks currently assigned deleted_key into target_key cleanly."""
    from studio_vault.storage.json_sync import ProjectJsonSync

    del_low = str(deleted_key or "").strip().lower()
    clean_target = str(target_key or "").strip()
    if not del_low or not clean_target or del_low == clean_target.lower():
        return 0
    signed_after = clean_target.lower() in effective_signed_statuses(settings)
    moved = 0
    for row in storage.list_raw_project_rows():
        if str(row.get("status") or "").strip().lower() != del_low:
            continue
        pid = str(row["project_id"])

        def _mutate(data: dict[str, Any]) -> None:
            data["status"] = clean_target
            if not signed_after and isinstance(data.get("release"), dict) and data["release"].get("release_date"):
                data["release"] = {**data["release"], "release_date": None}

        ProjectJsonSync.write_project_json(
            storage, pid, mutator_fn=_mutate, status_note=f"Status -> {clean_target} (status removed)",
        )
        if skill_bridge is not None:
            skill_bridge.set_finder_tags(row["song_folder"], row["project_dir"], clean_target)
        if git_queue is not None:
            git_queue.schedule(pid, f"status -> {clean_target}")
        moved += 1
    return moved
