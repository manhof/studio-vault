"""Core Ableton Live skill bridge, bounce indexer, scanner, watcher, and Git/Doctor/Lookup services."""

from __future__ import annotations

from studio_vault.core.bounce_indexer import AUDIO_EXTENSIONS, PCM_EXTENSIONS, BounceIndexer, normalize_track_key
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
    "DemoExporter",
    "DoctorService",
    "GitTimelineService",
    "LibraryScanner",
    "LookupService",
    "PCM_EXTENSIONS",
    "SkillBridge",
    "SpotlightDiscoveryService",
    "WatcherHub",
    "ensure_git_identity",
    "normalize_track_key",
]
