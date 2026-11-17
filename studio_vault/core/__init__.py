"""Core Ableton Live skill bridge, bounce indexer, scanner, watcher, and Git/Doctor/Lookup services."""

from __future__ import annotations

from studio_vault.core.activity_summary import (
    DIRTY_GIT_NOTICE, build_latest_change, normalize_iso_timestamp, summarize_row_last_change,
)
from studio_vault.core.batch_lookup_jobs import BatchLookupJobManager
from studio_vault.core.bounce_indexer import AUDIO_EXTENSIONS, PCM_EXTENSIONS, BounceIndexer, normalize_track_key
from studio_vault.core.catalog_audit import (
    audit_project_pollution, is_protected_artwork, prefetch_link_ownership_map,
)
from studio_vault.core.catalog_crawlers import (
    fetch_bandcamp_catalog_index, fetch_soundcloud_catalog_index, inspect_bandcamp_release_url,
    query_apple_and_deezer, query_discogs_mb_traxsource,
)
from studio_vault.core.credit_normalizer import (
    NormalizedCredits, build_sibling_credit_map, filter_cards_by_collaborators,
    infer_primary_artist_from_rows, normalize_musical_key, normalize_project_credits,
    repair_library_credits, resolve_project_als_path,
)
from studio_vault.core.demo_exporter import DemoExporter
from studio_vault.core.doctor_service import DoctorService
from studio_vault.core.duplicate_merger import (
    find_duplicate_project_groups, merge_duplicate_projects, unmerge_project_dir,
)
from studio_vault.core.git_timeline import GitTimelineService
from studio_vault.core.lookup_service import LookupService
from studio_vault.core.release_and_mixes import (
    build_pinned_mixes_for_row, build_pinned_mixes_summary, classify_als_mix_type,
    clean_library_release_dates, clear_project_date_field, discover_project_als_files,
    is_signed_status, sanitize_release_date_for_status, should_allow_lookup_release_date,
    summarize_row_mixes, toggle_project_als_pin,
)
from studio_vault.core.release_enricher import (
    batch_enrich_released_projects, classify_release_bucket, enrich_single_project, expand_and_apply_smart_link,
)
from studio_vault.core.rename_sync import (
    als_needs_resync, append_previous_title, can_rename_project_folder, clean_als_title,
    extract_previous_titles, is_dedicated_song_folder, norm_title_key,
    reconcile_als_versions_and_title, reconcile_moved_or_deleted_projects,
    refresh_all_external_bounces, rename_project_folders_on_disk,
)
from studio_vault.core.scanner import LibraryScanner
from studio_vault.core.skill_bridge import SkillBridge, ensure_git_identity
from studio_vault.core.songstats_mcp import (
    SONGSTATS_OAUTH, SongstatsMcpClient, is_songstats_configured, lookup_project_via_songstats,
)
from studio_vault.core.spotlight_discovery import SpotlightDiscoveryService
from studio_vault.core.store_connectors import (
    KeychainSecrets, artist_matches_studio, clean_sc_track_title, clean_search_title,
    clean_store_url, expand_smart_link_urls, extract_soundcloud_links, infer_profile_urls,
    is_download_gate_url, is_polluted_store_link, normalize_links_dict, normalize_soundcloud_links,
    query_spotify_track, test_catalog_credentials, titles_match_strict,
)
from studio_vault.core.watcher_hub import WatcherHub

__all__ = [
    "AUDIO_EXTENSIONS", "BatchLookupJobManager", "BounceIndexer", "DIRTY_GIT_NOTICE",
    "DemoExporter", "DoctorService", "GitTimelineService", "KeychainSecrets",
    "LibraryScanner", "LookupService", "NormalizedCredits", "PCM_EXTENSIONS",
    "SongstatsMcpClient", "SpotlightDiscoveryService", "WatcherHub", "als_needs_resync",
    "append_previous_title", "artist_matches_studio", "audit_project_pollution",
    "batch_enrich_released_projects", "build_latest_change", "build_pinned_mixes_for_row",
    "build_pinned_mixes_summary", "build_sibling_credit_map", "can_rename_project_folder",
    "classify_als_mix_type", "classify_release_bucket", "clean_als_title",
    "clean_library_release_dates", "clean_sc_track_title", "clean_search_title",
    "clean_store_url", "clear_project_date_field", "discover_project_als_files",
    "enrich_single_project", "ensure_git_identity", "expand_and_apply_smart_link",
    "expand_smart_link_urls", "extract_previous_titles", "extract_soundcloud_links",
    "fetch_bandcamp_catalog_index", "fetch_soundcloud_catalog_index",
    "filter_cards_by_collaborators", "find_duplicate_project_groups",
    "infer_primary_artist_from_rows", "infer_profile_urls",
    "inspect_bandcamp_release_url", "is_dedicated_song_folder", "is_download_gate_url",
    "is_polluted_store_link", "is_protected_artwork", "is_signed_status",
    "is_songstats_configured", "lookup_project_via_songstats", "merge_duplicate_projects",
    "norm_title_key", "normalize_iso_timestamp", "normalize_links_dict",
    "normalize_musical_key", "normalize_project_credits", "normalize_soundcloud_links",
    "normalize_track_key", "prefetch_link_ownership_map", "query_apple_and_deezer",
    "query_discogs_mb_traxsource", "query_spotify_track", "reconcile_als_versions_and_title",
    "reconcile_moved_or_deleted_projects", "refresh_all_external_bounces",
    "rename_project_folders_on_disk", "repair_library_credits", "resolve_project_als_path",
    "sanitize_release_date_for_status", "should_allow_lookup_release_date",
    "summarize_row_last_change", "summarize_row_mixes", "test_catalog_credentials",
    "titles_match_strict", "toggle_project_als_pin", "unmerge_project_dir",
]
