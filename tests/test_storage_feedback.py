"""Track notes, timestamped @MM:SS feedback markers, bounce linking, and open-filter queries."""

from __future__ import annotations

from pathlib import Path

import pytest

from studio_vault.storage import StudioStorage
from studio_vault.types import format_timestamp


def _seed_project(storage: StudioStorage, tmp_path: Path, slug: str = "neon_pulse") -> str:
    song_dir = tmp_path / "songs" / slug
    proj_dir = song_dir / f"{slug} Project"
    proj_dir.mkdir(parents=True, exist_ok=True)
    pid = f"pid_{slug}"
    storage.upsert_project_record(
        {
            "project_id": pid,
            "song_folder": str(song_dir),
            "project_dir": str(proj_dir),
            "meta_path": str(proj_dir / "project.json"),
            "title": slug.replace("_", " ").title(),
            "status": "feedback required",
            "updated_at": "2026-09-01T00:00:00+00:00",
        },
        [{"filename": f"{slug}.als", "is_active": True}],
    )
    return pid


@pytest.mark.storage
def test_format_timestamp_boundaries() -> None:
    assert format_timestamp(-5.2) == "00:00"
    assert format_timestamp(0.0) == "00:00"
    assert format_timestamp(85.4) == "01:25"
    assert format_timestamp(85.6) == "01:26"
    assert format_timestamp(3599.0) == "59:59"
    assert format_timestamp(3600.0) == "01:00:00"
    assert format_timestamp(3661.2) == "01:01:01"


@pytest.mark.storage
def test_track_notes_crud_ordering_and_json_replacement(
    memory_storage: StudioStorage, tmp_path: Path
) -> None:
    pid = _seed_project(memory_storage, tmp_path, "velvet_sub")

    n_todo = memory_storage.upsert_note(pid, "Automate reverb tail into drop", category="todo", pinned=False)
    n_resolved = memory_storage.upsert_note(pid, "Fix intro click", category="session", pinned=False, resolved=True)
    n_pinned = memory_storage.upsert_note(pid, "Key vocal hook in bridge", category="arrangement", pinned=True)

    ordered = memory_storage.list_notes(pid)
    assert [n.note_id for n in ordered] == [n_pinned.note_id, n_todo.note_id, n_resolved.note_id]
    assert ordered[0].pinned is True
    assert ordered[0].category == "arrangement"
    assert ordered[2].resolved is True

    # Upsert existing note preserves created_at and updates fields
    updated = memory_storage.upsert_note(
        pid,
        "Automate hall reverb tail into second drop",
        category="arrangement",
        pinned=True,
        resolved=False,
        note_id=n_todo.note_id,
    )
    assert updated.note_id == n_todo.note_id
    assert updated.created_at == n_todo.created_at
    assert updated.content == "Automate hall reverb tail into second drop"
    assert updated.pinned is True

    assert memory_storage.delete_note("wrong_project", n_resolved.note_id) is False
    assert memory_storage.delete_note(pid, n_resolved.note_id) is True
    assert memory_storage.delete_note(pid, n_resolved.note_id) is False
    assert len(memory_storage.list_notes(pid)) == 2

    # Replace from JSON skips blank entries and assigns deterministic IDs when missing
    memory_storage.replace_project_notes_from_json(
        pid,
        [
            {"id": "explicit_n1", "content": "Check mono sub below 90Hz", "category": "session", "pinned": True},
            {"content": "   "},
            {"content": "Ask collaborator for dry adlibs", "category": "collaborator", "resolved": True},
        ],
    )
    replaced = memory_storage.list_notes(pid)
    assert len(replaced) == 2
    assert replaced[0].note_id == "explicit_n1"
    assert replaced[0].pinned is True
    assert len(replaced[1].note_id) == 12
    assert replaced[1].resolved is True


@pytest.mark.storage
def test_feedback_markers_bounce_relinking_and_open_filters(
    memory_storage: StudioStorage, tmp_path: Path
) -> None:
    pid_open = _seed_project(memory_storage, tmp_path, "aurora_drive")
    pid_clean = _seed_project(memory_storage, tmp_path, "crystal_echo")

    # Create markers BEFORE bounces are indexed to verify automatic bounce_id relinking
    m_late = memory_storage.upsert_marker(
        pid_open,
        bounce_file="../Masters/Aurora Drive - Original Mix [PRE-MASTER].wav",
        timestamp_sec=142.3,
        content="Tighten snare transient in break",
        mix_version="Original Mix",
        category="mix",
    )
    m_early = memory_storage.upsert_marker(
        pid_open,
        bounce_file="../Masters/Aurora Drive - Original Mix [PRE-MASTER].wav",
        timestamp_sec=31.8,
        content="Sub bass slightly loud vs kick",
        mix_version="Original Mix",
        category="mastering",
    )
    m_radio = memory_storage.upsert_marker(
        pid_open,
        bounce_file="Demos/Aurora Drive (Radio Edit).wav",
        timestamp_sec=64.0,
        content="Shorten riser by 2 bars",
        mix_version="Radio Edit",
        category="arrangement",
    )
    assert m_late.bounce_id is None
    assert m_late.timestamp_fmt == "02:22"
    assert m_early.timestamp_fmt == "00:32"

    # Now index matching bounce and verify feedback_markers.bounce_id is linked automatically
    master_file = tmp_path / "Aurora Drive - Original Mix [PRE-MASTER].wav"
    master_file.write_bytes(b"RIFF\x00\x00\x00\x00WAVE")
    memory_storage.replace_project_bounces(
        pid_open,
        [
            {
                "bounce_id": "bid_master_01",
                "file_path": str(master_file),
                "bounce_file_key": "../Masters/Aurora Drive - Original Mix [PRE-MASTER].wav",
                "source_kind": "managed_master",
                "mix_version": "Original Mix",
                "master_type": "pre-master",
                "format": "WAV",
                "pcm": True,
                "mtime_ns": 1000,
            }
        ],
    )

    # New marker on already-indexed bounce resolves bounce_id immediately
    m_vocal = memory_storage.upsert_marker(
        pid_open,
        bounce_file="../Masters/Aurora Drive - Original Mix [PRE-MASTER].wav",
        timestamp_sec=95.0,
        content="De-ess vocal sibilance",
        category="vocal",
    )
    assert m_vocal.bounce_id == "bid_master_01"

    all_markers = memory_storage.list_markers(pid_open)
    assert [m.marker_id for m in all_markers] == [
        m_early.marker_id,
        m_radio.marker_id,
        m_vocal.marker_id,
        m_late.marker_id,
    ]
    assert all_markers[0].bounce_id == "bid_master_01"
    assert all_markers[3].bounce_id == "bid_master_01"

    radio_only = memory_storage.list_markers(pid_open, bounce_file="Demos/Aurora Drive (Radio Edit).wav")
    assert [m.marker_id for m in radio_only] == [m_radio.marker_id]

    # Verify card summary counts and only_open_feedback filter
    open_cards = memory_storage.list_project_cards(only_open_feedback=True)
    assert [c.project_id for c in open_cards] == [pid_open]
    assert open_cards[0].open_feedback_count == 4
    assert open_cards[0].total_feedback_count == 4

    toggled = memory_storage.toggle_marker_resolved(pid_open, m_early.marker_id)
    assert toggled is not None and toggled.resolved is True
    assert memory_storage.toggle_marker_resolved(pid_open, "nonexistent_id") is None

    still_open = memory_storage.list_markers(pid_open, only_open=True)
    assert len(still_open) == 3
    assert all(m.marker_id != m_early.marker_id for m in still_open)

    # Resolve remaining markers and delete one; project should leave open_feedback filter
    assert memory_storage.delete_marker(pid_open, m_radio.marker_id) is True
    assert memory_storage.delete_marker(pid_open, m_radio.marker_id) is False
    memory_storage.toggle_marker_resolved(pid_open, m_vocal.marker_id, resolved=True)
    memory_storage.toggle_marker_resolved(pid_open, m_late.marker_id, resolved=True)

    assert memory_storage.list_project_cards(only_open_feedback=True) == []
    card_after = next(c for c in memory_storage.list_project_cards() if c.project_id == pid_open)
    assert card_after.open_feedback_count == 0
    assert card_after.total_feedback_count == 3
    assert pid_clean in {c.project_id for c in memory_storage.list_project_cards()}


@pytest.mark.storage
def test_waveform_peaks_blob_roundtrip(memory_storage: StudioStorage) -> None:
    assert memory_storage.get_peaks("missing_key") is None
    peaks_800 = bytes(idx % 256 for idx in range(800))
    memory_storage.put_peaks("ck_test_01", peaks_800, bin_count=800)
    assert memory_storage.get_peaks("ck_test_01") == peaks_800

    updated_800 = bytes((255 - (idx % 256)) for idx in range(800))
    memory_storage.put_peaks("ck_test_01", updated_800, bin_count=800)
    assert memory_storage.get_peaks("ck_test_01") == updated_800
