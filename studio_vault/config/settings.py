"""Config-driven application settings backed by defaults.json and SQLite kv_store."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

from studio_vault.config.paths import bundle_dir, expand_path, sanitize_tilde
from studio_vault.config.statuses import normalize_status_lifecycle

logger = logging.getLogger("studio_vault.config")

_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_VALID_THEME_PRESETS = frozenset(
    {"high_contrast_dark", "daylight_light", "warm_console", "midnight_oled", "custom"}
)
_CUSTOM_COLOR_KEYS = frozenset(
    {
        "--bg",
        "--panel",
        "--raised",
        "--line",
        "--line-strong",
        "--ink",
        "--soft",
        "--muted",
        "--accent",
        "--ok",
        "--warn",
        "--danger",
    }
)


@lru_cache(maxsize=1)
def load_static_defaults() -> dict[str, Any]:
    """Load bundled static defaults.json once per process."""
    defaults_path = bundle_dir() / "config" / "defaults.json"
    with open(defaults_path, encoding="utf-8") as handle:
        return json.load(handle)


def camelot_for_scale(scale_str: str | None) -> str | None:
    """Convert a musical key/scale string (e.g. 'A Minor') to Camelot notation ('8A')."""
    if not scale_str:
        return None
    norm = " ".join(str(scale_str).strip().lower().split())
    cmap: dict[str, str] = load_static_defaults().get("camelot_map", {})
    if norm in cmap:
        return cmap[norm]
    if norm.endswith(" min"):
        return cmap.get(norm[:-4] + " minor")
    if norm.endswith(" maj"):
        return cmap.get(norm[:-4] + " major")
    return None


_CAMELOT_TO_SCALE: dict[str, str] = {
    "1A": "Ab Minor", "1B": "B Major", "2A": "Eb Minor", "2B": "F# Major",
    "3A": "Bb Minor", "3B": "Db Major", "4A": "F Minor", "4B": "Ab Major",
    "5A": "C Minor", "5B": "Eb Major", "6A": "G Minor", "6B": "Bb Major",
    "7A": "D Minor", "7B": "F Major", "8A": "A Minor", "8B": "C Major",
    "9A": "E Minor", "9B": "G Major", "10A": "B Minor", "10B": "D Major",
    "11A": "F# Minor", "11B": "A Major", "12A": "Db Minor", "12B": "E Major",
}


def scale_for_camelot(camelot_str: str | None) -> str | None:
    """Convert a Camelot key (e.g. '8A') to its canonical musical scale ('A Minor')."""
    if not camelot_str:
        return None
    return _CAMELOT_TO_SCALE.get(str(camelot_str).strip().upper())


def _clean_hex_map(raw: Any, allowed_keys: set[str] | frozenset[str] | None = None) -> dict[str, str]:
    if not isinstance(raw, dict):
        return {}
    cleaned: dict[str, str] = {}
    for k, v in raw.items():
        key = str(k).strip()
        val = str(v or "").strip()
        if allowed_keys is not None and key not in allowed_keys:
            continue
        if _HEX_COLOR_RE.match(val):
            cleaned[key] = val.lower()
    return cleaned


def _clean_http_url(val: Any) -> str:
    txt = str(val or "").strip()
    return txt if txt.startswith(("https://", "http://")) else ""


def _clean_http_url_list(raw: Any) -> list[str]:
    items = raw.split(",") if isinstance(raw, str) else (list(raw) if isinstance(raw, (list, tuple)) else [])
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        clean = _clean_http_url(item)
        if clean and clean not in seen:
            seen.add(clean)
            out.append(clean)
    return out


def _clean_api_port(raw: Any, default: int = 48770) -> int:
    try:
        port = int(raw)
    except (TypeError, ValueError):
        return default
    if port == 0 or (1024 <= port <= 65535):
        return port
    return default


@dataclass
class AppSettings:
    """User-configurable settings stored portably with ~-sanitized paths."""

    ableton_skill_dir: str = "~/.gemini/config/skills/ableton-manager"
    ableton_app_path: str = "/Applications/Ableton Live 12 Suite.app"
    primary_artist: str = ""
    primary_artist_aliases: list[str] = field(default_factory=list)
    soundcloud_profile_url: str = ""
    bandcamp_profile_urls: list[str] = field(default_factory=list)
    watched_library_dirs: list[str] = field(default_factory=list)
    external_bounce_dirs: list[str] = field(default_factory=list)
    external_excluded_subdirs: list[str] = field(default_factory=lambda: ["OLD", "Archive"])
    title_aliases: dict[str, str] = field(default_factory=dict)
    demo_export_dir: str = "~/Downloads/Studio Vault Demos"
    promo_export_dir: str = "~/Downloads/Studio Vault Promos"
    demo_excluded_statuses: list[str] = field(default_factory=list)
    git_note_debounce_sec: float = 15.0
    watcher_debounce_sec: float = 2.5
    scaffold_debounce_sec: float = 5.0
    watcher_enabled: bool = True
    spotlight_discovery_enabled: bool = True
    spotlight_default_policy: str = "prompt"
    discovery_folder_rules: dict[str, str] = field(default_factory=dict)
    pause_on_marker_hotkey: bool = False
    default_view_mode: str = "board"
    base_font_px: int = 16
    theme_preset: str = "high_contrast_dark"
    alternating_rows: bool = True
    local_api_enabled: bool = True
    local_api_port: int = 48770
    local_api_require_token: bool = False
    check_for_updates: bool = False
    custom_colors: dict[str, str] = field(default_factory=dict)
    status_colors: dict[str, str] = field(default_factory=dict)
    status_lifecycle: list[dict[str, str]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        raw = asdict(self)
        raw["soundcloud_profile_url"] = _clean_http_url(raw.get("soundcloud_profile_url"))
        raw["bandcamp_profile_urls"] = _clean_http_url_list(raw.get("bandcamp_profile_urls"))
        raw["ableton_skill_dir"] = sanitize_tilde(raw["ableton_skill_dir"])
        raw["demo_export_dir"] = sanitize_tilde(raw["demo_export_dir"])
        raw["promo_export_dir"] = sanitize_tilde(raw["promo_export_dir"])
        raw["watched_library_dirs"] = [sanitize_tilde(p) for p in raw["watched_library_dirs"] if p]
        raw["external_bounce_dirs"] = [sanitize_tilde(p) for p in raw["external_bounce_dirs"] if p]
        raw["discovery_folder_rules"] = {
            sanitize_tilde(k): v for k, v in raw["discovery_folder_rules"].items()
        }
        return raw

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> AppSettings:
        seeded = build_seeded_settings()
        merged = seeded.to_dict()
        for key in merged:
            if key in payload and payload[key] is not None:
                merged[key] = payload[key]
        default_lifecycle = load_static_defaults().get("status_lifecycle", [])
        custom_lifecycle = normalize_status_lifecycle(merged.get("status_lifecycle"), default_lifecycle)
        active_lifecycle = custom_lifecycle or default_lifecycle
        status_keys = {
            str(item.get("key"))
            for item in active_lifecycle
            if isinstance(item, dict) and item.get("key")
        }
        status_keys_lower = status_keys | {k.lower() for k in status_keys}
        try:
            font_px = max(12, min(22, int(round(float(merged.get("base_font_px", 16))))))
        except (TypeError, ValueError):
            font_px = 16
        preset = str(merged.get("theme_preset", "high_contrast_dark")).strip()
        if preset not in _VALID_THEME_PRESETS:
            preset = "high_contrast_dark"

        raw_aliases = merged.get("primary_artist_aliases")
        if isinstance(raw_aliases, str):
            alias_list = [x.strip() for x in raw_aliases.split(",") if x.strip()]
        elif isinstance(raw_aliases, (list, tuple)):
            alias_list = [str(x).strip() for x in raw_aliases if str(x).strip()]
        else:
            alias_list = []

        return cls(
            ableton_skill_dir=sanitize_tilde(str(merged["ableton_skill_dir"])),
            ableton_app_path=str(merged["ableton_app_path"]),
            primary_artist=str(merged.get("primary_artist") or "").strip(),
            primary_artist_aliases=alias_list,
            soundcloud_profile_url=_clean_http_url(merged.get("soundcloud_profile_url")),
            bandcamp_profile_urls=_clean_http_url_list(merged.get("bandcamp_profile_urls")),
            watched_library_dirs=[sanitize_tilde(str(p)) for p in merged["watched_library_dirs"] if p],
            external_bounce_dirs=[sanitize_tilde(str(p)) for p in merged["external_bounce_dirs"] if p],
            external_excluded_subdirs=[str(x) for x in merged["external_excluded_subdirs"]],
            title_aliases={str(k): str(v) for k, v in dict(merged["title_aliases"]).items()},
            demo_export_dir=sanitize_tilde(str(merged["demo_export_dir"])),
            promo_export_dir=sanitize_tilde(str(merged.get("promo_export_dir") or "~/Downloads/Studio Vault Promos")),
            demo_excluded_statuses=[str(s) for s in merged["demo_excluded_statuses"]],
            git_note_debounce_sec=max(1.0, float(merged["git_note_debounce_sec"])),
            watcher_debounce_sec=max(0.5, float(merged["watcher_debounce_sec"])),
            scaffold_debounce_sec=max(1.0, float(merged["scaffold_debounce_sec"])),
            watcher_enabled=bool(merged["watcher_enabled"]),
            spotlight_discovery_enabled=bool(merged["spotlight_discovery_enabled"]),
            spotlight_default_policy=(
                str(merged["spotlight_default_policy"])
                if str(merged["spotlight_default_policy"]) in ("prompt", "auto_track")
                else "prompt"
            ),
            discovery_folder_rules={
                sanitize_tilde(str(k)): str(v)
                for k, v in dict(merged["discovery_folder_rules"]).items()
                if str(v) in ("prompt", "auto_track", "ignore")
            },
            pause_on_marker_hotkey=bool(merged["pause_on_marker_hotkey"]),
            default_view_mode=(
                str(merged["default_view_mode"])
                if str(merged["default_view_mode"]) in ("board", "table", "feedback")
                else "board"
            ),
            base_font_px=font_px,
            theme_preset=preset,
            alternating_rows=bool(merged.get("alternating_rows", True)),
            local_api_enabled=bool(merged.get("local_api_enabled", True)),
            local_api_port=_clean_api_port(merged.get("local_api_port", seeded.local_api_port), default=seeded.local_api_port),
            local_api_require_token=bool(merged.get("local_api_require_token", False)),
            check_for_updates=bool(merged.get("check_for_updates", False)),
            custom_colors=_clean_hex_map(merged.get("custom_colors"), _CUSTOM_COLOR_KEYS),
            status_colors=_clean_hex_map(merged.get("status_colors"), status_keys_lower or None),
            status_lifecycle=custom_lifecycle,
        )


def _read_json_if_exists(raw_path: str) -> dict[str, Any]:
    try:
        path = Path(expand_path(raw_path))
        if path.is_file():
            with open(path, encoding="utf-8") as handle:
                data = json.load(handle)
                if isinstance(data, dict):
                    return data
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        logger.debug("Skipping optional external config %s: %s", sanitize_tilde(raw_path), exc)
    return {}


def build_seeded_settings() -> AppSettings:
    """Seed initial settings dynamically from defaults.json + existing skill configs."""
    defs = load_static_defaults()
    skill_dir = str(defs.get("ableton_skill_dir", "~/.gemini/config/skills/ableton-manager"))
    skill_cfg = _read_json_if_exists(f"{skill_dir}/config.json")
    demo_cfg = _read_json_if_exists(str(defs.get("legacy_demo_config_path", "")))

    watched: list[str] = []
    lib_path = skill_cfg.get("paths", {}).get("default_library_path")
    if isinstance(lib_path, str) and lib_path.strip():
        watched.append(sanitize_tilde(lib_path.strip()))

    ext_bounces: list[str] = []
    src_dir = demo_cfg.get("source_dir")
    if isinstance(src_dir, str) and src_dir.strip():
        ext_bounces.append(sanitize_tilde(src_dir.strip()))

    excl_subdirs = demo_cfg.get("excluded_subdirs")
    if not isinstance(excl_subdirs, list) or not excl_subdirs:
        excl_subdirs = ["OLD", "Archive"]

    aliases = demo_cfg.get("title_aliases")
    if not isinstance(aliases, dict):
        aliases = {}

    dest_dir = demo_cfg.get("destination_dir")
    demo_export = (
        sanitize_tilde(dest_dir.strip())
        if isinstance(dest_dir, str) and dest_dir.strip()
        else str(defs.get("demo_export_dir", "~/Downloads/Studio Vault Demos"))
    )

    return AppSettings(
        ableton_skill_dir=sanitize_tilde(skill_dir),
        ableton_app_path=str(defs.get("ableton_app_path", "/Applications/Ableton Live 12 Suite.app")),
        primary_artist=str(defs.get("primary_artist", "")).strip(),
        primary_artist_aliases=[str(x).strip() for x in defs.get("primary_artist_aliases", []) if str(x).strip()],
        soundcloud_profile_url=_clean_http_url(defs.get("soundcloud_profile_url")),
        bandcamp_profile_urls=_clean_http_url_list(defs.get("bandcamp_profile_urls")),
        watched_library_dirs=watched,
        external_bounce_dirs=ext_bounces,
        external_excluded_subdirs=[str(x) for x in excl_subdirs],
        title_aliases={str(k): str(v) for k, v in aliases.items()},
        demo_export_dir=demo_export,
        promo_export_dir=sanitize_tilde(str(defs.get("promo_export_dir", "~/Downloads/Studio Vault Promos"))),
        demo_excluded_statuses=list(defs.get("demo_excluded_statuses", [])),
        git_note_debounce_sec=float(defs.get("git_note_debounce_sec", 15.0)),
        watcher_debounce_sec=float(defs.get("watcher_debounce_sec", 2.5)),
        scaffold_debounce_sec=float(defs.get("scaffold_debounce_sec", 5.0)),
        spotlight_discovery_enabled=bool(defs.get("spotlight_discovery_enabled", True)),
        spotlight_default_policy=str(defs.get("spotlight_default_policy", "prompt")),
        pause_on_marker_hotkey=bool(defs.get("pause_on_marker_hotkey", False)),
        base_font_px=int(defs.get("base_font_px", 16)),
        theme_preset=str(defs.get("theme_preset", "high_contrast_dark")),
        alternating_rows=bool(defs.get("alternating_rows", True)),
        local_api_enabled=bool(defs.get("local_api_enabled", True)),
        local_api_port=_clean_api_port(defs.get("local_api_port", 48770)),
        local_api_require_token=bool(defs.get("local_api_require_token", False)),
        check_for_updates=bool(defs.get("check_for_updates", False)),
    )
