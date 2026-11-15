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
    "build_sibling_credit_map",
    "ensure_git_identity",
    "filter_cards_by_collaborators",
    "infer_primary_artist_from_rows",
    "normalize_iso_timestamp",
    "normalize_musical_key",
    "normalize_project_credits",
    "normalize_track_key",
    "repair_library_credits",
    "resolve_project_als_path",
    "summarize_row_last_change",
]
