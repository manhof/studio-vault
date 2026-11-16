"""Core Ableton Live skill bridge, bounce indexer, scanner, watcher, and Git/Doctor/Lookup services."""

from __future__ import annotations

from studio_vault.core.activity_summary import (
    DIRTY_GIT_NOTICE,
    build_latest_change,
    normalize_iso_timestamp,
    summarize_row_last_change,
)
from studio_vault.core.bounce_indexer import AUDIO_EXTENSIONS, PCM_EXTENSIONS, BounceIndexer, normalize_track_key
from studio_vault.core.credit_normalizer import (
    NormalizedCredits,
    build_sibling_credit_map,
    filter_cards_by_collaborators,
    infer_primary_artist_from_rows,
    normalize_musical_key,
    normalize_project_credits,
    repair_library_credits,
    resolve_project_als_path,
)
from studio_vault.core.demo_exporter import DemoExporter
from studio_vault.core.doctor_service import DoctorService
from studio_vault.core.git_timeline import GitTimelineService
from studio_vault.core.lookup_service import LookupService
from studio_vault.core.release_and_mixes import (
    build_pinned_mixes_for_row,
    build_pinned_mixes_summary,
    classify_als_mix_type,
    clean_library_release_dates,
    clear_project_date_field,
    discover_project_als_files,
    is_signed_status,
    sanitize_release_date_for_status,
    should_allow_lookup_release_date,
    summarize_row_mixes,
    toggle_project_als_pin,
)
from studio_vault.core.scanner import LibraryScanner
from studio_vault.core.skill_bridge import SkillBridge, ensure_git_identity
from studio_vault.core.spotlight_discovery import SpotlightDiscoveryService
from studio_vault.core.watcher_hub import WatcherHub

__all__ = [
    "AUDIO_EXTENSIONS",
    "BounceIndexer",
    "DIRTY_GIT_NOTICE",
    "DemoExporter",
    "DoctorService",
    "GitTimelineService",
    "LibraryScanner",
    "LookupService",
    "NormalizedCredits",
    "PCM_EXTENSIONS",
    "SkillBridge",
    "SpotlightDiscoveryService",
    "WatcherHub",
    "build_latest_change",
    "build_pinned_mixes_for_row",
    "build_pinned_mixes_summary",
    "build_sibling_credit_map",
    "classify_als_mix_type",
    "clean_library_release_dates",
    "clear_project_date_field",
    "discover_project_als_files",
    "ensure_git_identity",
    "filter_cards_by_collaborators",
    "infer_primary_artist_from_rows",
    "is_signed_status",
    "normalize_iso_timestamp",
    "normalize_musical_key",
    "normalize_project_credits",
    "normalize_track_key",
    "repair_library_credits",
    "resolve_project_als_path",
    "sanitize_release_date_for_status",
    "should_allow_lookup_release_date",
    "summarize_row_last_change",
    "summarize_row_mixes",
    "toggle_project_als_pin",
]
