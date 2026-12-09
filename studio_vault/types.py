"""Shared typed IPC and domain contracts for Studio Vault."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, is_dataclass
from typing import Any


@dataclass(frozen=True)
class WindowLayout:
    width: int = 1360
    height: int = 880
    x: int | None = None
    y: int | None = None
    is_fullscreen: bool = False


@dataclass(frozen=True)
class AppNotice:
    notice_id: str
    kind: str  # info | ok | warn | error | watcher | discovery | sync
    title: str
    message: str
    project_id: str | None = None
    created_at: str = ""


@dataclass(frozen=True)
class PinnedMixDTO:
    filename: str
    mix_type: str
    is_active: bool = False


@dataclass(frozen=True)
class ProjectCardSummary:
    project_id: str
    title: str
    artist: str | None
    featured_artists: tuple[str, ...]
    collaborators: tuple[str, ...]
    remixer: str | None
    project_type: str
    status: str
    bpm: float | None
    scale: str | None
    camelot: str | None
    genre: str | None
    album: str | None
    label: str | None
    release_date: str | None
    bounce_date: str | None
    active_als: str | None
    iteration: str | None
    engine: str | None
    mix_count: int
    bounce_count: int
    primary_bounce_id: str | None
    has_artwork: bool
    open_feedback_count: int
    total_feedback_count: int
    note_count: int
    health_status: str  # unknown | healthy | warning | critical
    dirty_git: bool
    project_dir_tilde: str
    song_folder_tilde: str
    updated_at: str
    last_change_summary: str = ""
    last_change_at: str = ""
    user_role: str = "artist"
    collaborator_pool: tuple[str, ...] = field(default_factory=tuple)
    pinned_mixes: tuple[PinnedMixDTO, ...] = field(default_factory=tuple)
    is_bootleg: bool = False


@dataclass(frozen=True)
class LatestChangeDTO:
    kind: str  # als_save | checkpoint | feedback | note | status | bounce | metadata
    headline: str
    summary: str
    timestamp: str
    bullets: tuple[str, ...] = field(default_factory=tuple)
    last_als_summary: str | None = None
    last_als_timestamp: str | None = None
    last_als_commit: str | None = None


@dataclass(frozen=True)
class AlsVersionDTO:
    filename: str
    mix_type: str
    iteration: str | None
    bpm: str | None
    scale: str | None
    is_active: bool
    is_pinned: bool
    previous_iterations: tuple[str, ...]
    last_modified: str | None


@dataclass(frozen=True)
class BounceTrackDTO:
    bounce_id: str
    project_id: str
    source_kind: str  # managed_master | project_demo | external_bounce
    mix_version: str
    master_type: str
    display_name: str
    file_path_tilde: str
    bounce_file_key: str  # Portable relative/basename key saved in project.json
    format: str
    specs: str
    duration_sec: float
    file_size_bytes: int
    pcm: bool
    mtime_ns: int
    added_at: str


@dataclass(frozen=True)
class TrackNoteDTO:
    note_id: str
    project_id: str
    content: str
    category: str  # session | arrangement | todo | collaborator | general
    pinned: bool
    resolved: bool
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class FeedbackMarkerDTO:
    marker_id: str
    project_id: str
    bounce_id: str | None
    bounce_file: str
    mix_version: str
    timestamp_sec: float
    timestamp_fmt: str
    content: str
    category: str  # mix | arrangement | sound_design | mastering | vocal | general
    resolved: bool
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class GitCommitDTO:
    commit_hash: str
    short_hash: str
    committed_at: str
    author: str
    subject: str
    body: str
    commit_kind: str  # auto | checkpoint | status | notes | audio | meta | asset | other
    bullets: tuple[str, ...] = field(default_factory=tuple)
    version_name: str | None = None


@dataclass(frozen=True)
class DiscoveryItemDTO:
    als_path_tilde: str
    als_path_raw: str
    parent_dir_tilde: str
    title_guess: str
    detected_via: str  # spotlight | manual_scan
    state: str  # pending | tracked | ignored
    detected_at: str


@dataclass(frozen=True)
class DemoCandidateDTO:
    project_id: str
    title: str
    artist: str | None
    status: str
    bounce_id: str
    bounce_name: str
    format: str
    file_size_bytes: int
    source_tilde: str
    dest_filename: str
    available_bounces: tuple[dict[str, Any], ...] = ()


def format_timestamp(seconds: float) -> str:
    """Format seconds into MM:SS (or HH:MM:SS when >= 3600)."""
    sec = max(0, int(round(float(seconds))))
    hours, rem = divmod(sec, 3600)
    mins, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours:02d}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


def to_wire(value: Any) -> Any:
    """Recursively convert frozen dataclasses and tuples to JSON-ready primitives."""
    if is_dataclass(value) and not isinstance(value, type):
        return {k: to_wire(v) for k, v in asdict(value).items()}
    if isinstance(value, (list, tuple)):
        return [to_wire(item) for item in value]
    if isinstance(value, dict):
        return {str(k): to_wire(v) for k, v in value.items()}
    return value
