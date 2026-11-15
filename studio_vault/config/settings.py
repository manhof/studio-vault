"""Config-driven application settings backed by defaults.json and SQLite kv_store."""

from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

from studio_vault.config.paths import bundle_dir, expand_path, sanitize_tilde

logger = logging.getLogger("studio_vault.config")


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


@dataclass
class AppSettings:
    """User-configurable settings stored portably with ~-sanitized paths."""

    ableton_skill_dir: str = "~/.gemini/config/skills/ableton-manager"
    ableton_app_path: str = "/Applications/Ableton Live 12 Suite.app"
    watched_library_dirs: list[str] = field(default_factory=list)
    external_bounce_dirs: list[str] = field(default_factory=list)
    external_excluded_subdirs: list[str] = field(default_factory=lambda: ["OLD", "Archive"])
    title_aliases: dict[str, str] = field(default_factory=dict)
    demo_export_dir: str = "~/Downloads/Studio Vault Demos"
    demo_excluded_statuses: list[str] = field(default_factory=list)
    git_note_debounce_sec: float = 15.0
    watcher_debounce_sec: float = 2.5
    scaffold_debounce_sec: float = 5.0
    watcher_enabled: bool = True
    spotlight_discovery_enabled: bool = True
    spotlight_default_policy: str = "prompt"  # prompt | auto_track
    discovery_folder_rules: dict[str, str] = field(default_factory=dict)
    pause_on_marker_hotkey: bool = False
    default_view_mode: str = "board"  # board | table | feedback

    def to_dict(self) -> dict[str, Any]:
        raw = asdict(self)
        raw["ableton_skill_dir"] = sanitize_tilde(raw["ableton_skill_dir"])
        raw["demo_export_dir"] = sanitize_tilde(raw["demo_export_dir"])
        raw["watched_library_dirs"] = [sanitize_tilde(p) for p in raw["watched_library_dirs"] if p]
        raw["external_bounce_dirs"] = [sanitize_tilde(p) for p in raw["external_bounce_dirs"] if p]
        raw["discovery_folder_rules"] = {sanitize_tilde(k): v for k, v in raw["discovery_folder_rules"].items()}
        return raw

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> AppSettings:
        seeded = build_seeded_settings()
        merged = seeded.to_dict()
        for key in merged:
            if key in payload and payload[key] is not None:
                merged[key] = payload[key]
        return cls(
            ableton_skill_dir=sanitize_tilde(str(merged["ableton_skill_dir"])),
            ableton_app_path=str(merged["ableton_app_path"]),
            watched_library_dirs=[sanitize_tilde(str(p)) for p in merged["watched_library_dirs"] if p],
            external_bounce_dirs=[sanitize_tilde(str(p)) for p in merged["external_bounce_dirs"] if p],
            external_excluded_subdirs=[str(x) for x in merged["external_excluded_subdirs"]],
            title_aliases={str(k): str(v) for k, v in dict(merged["title_aliases"]).items()},
            demo_export_dir=sanitize_tilde(str(merged["demo_export_dir"])),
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
        watched_library_dirs=watched,
        external_bounce_dirs=ext_bounces,
        external_excluded_subdirs=[str(x) for x in excl_subdirs],
        title_aliases={str(k): str(v) for k, v in aliases.items()},
        demo_export_dir=demo_export,
        demo_excluded_statuses=list(defs.get("demo_excluded_statuses", [])),
        git_note_debounce_sec=float(defs.get("git_note_debounce_sec", 15.0)),
        watcher_debounce_sec=float(defs.get("watcher_debounce_sec", 2.5)),
        scaffold_debounce_sec=float(defs.get("scaffold_debounce_sec", 5.0)),
        spotlight_discovery_enabled=bool(defs.get("spotlight_discovery_enabled", True)),
        spotlight_default_policy=str(defs.get("spotlight_default_policy", "prompt")),
        pause_on_marker_hotkey=bool(defs.get("pause_on_marker_hotkey", False)),
    )
