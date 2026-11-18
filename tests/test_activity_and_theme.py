"""Unit and integration tests for v0.2.0 Appearance/Theme settings and Latest Change synthesis."""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from studio_vault import __version__  # noqa: E402
from studio_vault.backend import AppBackend  # noqa: E402
from studio_vault.config.settings import AppSettings, load_static_defaults  # noqa: E402
from studio_vault.core.activity_summary import (  # noqa: E402
    DIRTY_GIT_NOTICE,
    build_latest_change,
    normalize_iso_timestamp,
    summarize_row_last_change,
)
from studio_vault.storage import ProjectJsonSync, StudioStorage  # noqa: E402
from studio_vault.types import (  # noqa: E402
    BounceTrackDTO,
    FeedbackMarkerDTO,
    GitCommitDTO,
    TrackNoteDTO,
)

REQUIRED_THEME_TOKENS = {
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


def test_version_and_theme_presets_in_static_defaults() -> None:
    assert __version__ == "1.1.1"
    defs = load_static_defaults()
    assert defs["version"] == "1.1.1"
    assert defs["base_font_px"] == 16
    assert defs["theme_preset"] == "high_contrast_dark"
    assert defs["alternating_rows"] is True
    assert defs["local_api_enabled"] is True
    assert defs["local_api_port"] == 48770
    assert defs["local_api_require_token"] is False

    presets = defs["theme_presets"]
    for key in ("high_contrast_dark", "daylight_light", "warm_console", "midnight_oled"):
        assert key in presets
        tokens = presets[key]["tokens"]
        assert REQUIRED_THEME_TOKENS.issubset(tokens.keys())


def test_app_settings_font_scale_clamping_and_hex_color_validation() -> None:
    cfg_low = AppSettings.from_dict({"base_font_px": 7, "theme_preset": "unknown_theme"})
    assert cfg_low.base_font_px == 12
    assert cfg_low.theme_preset == "high_contrast_dark"

    cfg_high = AppSettings.from_dict({"base_font_px": 30, "theme_preset": "daylight_light"})
    assert cfg_high.base_font_px == 22
    assert cfg_high.theme_preset == "daylight_light"

    cfg_bad_font = AppSettings.from_dict({"base_font_px": "not-a-number"})
    assert cfg_bad_font.base_font_px == 16

    cfg_custom = AppSettings.from_dict(
        {
            "base_font_px": "18",
            "theme_preset": "custom",
            "custom_colors": {
                "--bg": "#112233",
                "--accent": "#AABBCC",
                "--unknown-var": "#123456",
                "--ink": "rgb(255,255,255)",
            },
            "status_colors": {
                "wip": "#FFAA00",
                "ready to send": "#22CC88",
                "nonexistent_status": "#112233",
                "spark": "bad-hex",
            },
        }
    )
    assert cfg_custom.base_font_px == 18
    assert cfg_custom.theme_preset == "custom"
    assert cfg_custom.custom_colors == {"--bg": "#112233", "--accent": "#aabbcc"}
    assert cfg_custom.status_colors == {"wip": "#ffaa00", "ready to send": "#22cc88"}
    assert AppSettings().alternating_rows is True
    assert AppSettings.from_dict({"alternating_rows": False}).alternating_rows is False


def test_normalize_iso_timestamp_handles_utc_offsets_and_fractional_seconds() -> None:
    ep_z, iso_z = normalize_iso_timestamp("2026-11-15T10:30:00Z")
    ep_frac, iso_frac = normalize_iso_timestamp("2026-11-15T10:30:00.123456789+00:00")
    ep_day, iso_day = normalize_iso_timestamp("2026-11-15")
    assert ep_z > 0
    assert iso_z == "2026-11-15T10:30:00+00:00"
    assert abs(ep_frac - ep_z) < 1.0
    assert iso_frac == "2026-11-15T10:30:00+00:00"
    assert ep_day > 0 and iso_day.startswith("2026-11-15T00:00:00")
    assert normalize_iso_timestamp("") == (0.0, "")

    undated_summary, undated_ts = summarize_row_last_change(
        history_json=json.dumps([{"timestamp": "", "status": "wip", "note": "Initial import"}]),
        note_info=None,
        marker_info=None,
        bounce_info=None,
        commit_info=None,
        updated_at="",
    )
    assert "Initial import" in undated_summary
    assert undated_ts == ""


def test_build_latest_change_als_save_and_dual_als_visibility_under_newer_feedback() -> None:
    row = {
        "als_file": "Midnight Drive v4.als",
        "status": "wip",
        "dirty_git": True,
        "updated_at": "2026-11-15T12:00:00Z",
        "history": [
            {
                "timestamp": "2026-11-15T11:00:00Z",
                "status": "wip",
                "note": "Auto-save: Tempo 124 -> 126 BPM; Added track 'Sub Bass'",
                "als_changes": [
                    "[Midnight Drive v4.als] Tempo 124 -> 126 BPM",
                    "[Midnight Drive v4.als] Added track 'Sub Bass'",
                ],
            }
        ],
    }
    commits = [
        GitCommitDTO(
            commit_hash="abcdef1234567890",
            short_hash="abcdef1",
            committed_at="2026-11-15T11:00:02Z",
            author="Producer",
            subject="auto: Tempo 124 -> 126 BPM; Added track 'Sub Bass'",
            body="",
            commit_kind="auto",
            bullets=("Tempo 124 -> 126 BPM", "Added track 'Sub Bass'"),
        )
    ]

    als_only = build_latest_change(row, commits, notes=[], markers=[], bounces=[])
    assert als_only.kind == "als_save"
    assert "Midnight Drive v4.als" in als_only.headline
    assert als_only.bullets[0] == DIRTY_GIT_NOTICE
    assert "Tempo 124 -> 126 BPM" in als_only.bullets
    assert als_only.last_als_commit == "abcdef1234567890"

    newer_marker = FeedbackMarkerDTO(
        marker_id="m1",
        project_id="p1",
        bounce_id="b1",
        bounce_file="Masters/Midnight Drive.wav",
        mix_version="Original Mix",
        timestamp_sec=102.0,
        timestamp_fmt="01:42",
        content="Tighten sub tail before drop",
        category="mix",
        resolved=False,
        created_at="2026-11-15T12:15:00Z",
        updated_at="2026-11-15T12:15:00Z",
    )
    older_note = TrackNoteDTO(
        note_id="n1",
        project_id="p1",
        content="Try vocal chop variation",
        category="arrangement",
        pinned=False,
        resolved=False,
        created_at="2026-11-15T11:30:00Z",
        updated_at="2026-11-15T11:30:00Z",
    )
    bounce = BounceTrackDTO(
        bounce_id="b1",
        project_id="p1",
        source_kind="managed_master",
        mix_version="Original Mix",
        master_type="pre-master",
        display_name="Midnight Drive v4.wav",
        file_path_tilde="~/Music/Midnight Drive/Masters/Midnight Drive v4.wav",
        bounce_file_key="Masters/Midnight Drive v4.wav",
        format="WAV",
        specs="24-bit / 48.0 kHz",
        duration_sec=240.0,
        file_size_bytes=40_000_000,
        pcm=True,
        mtime_ns=1,
        added_at="2026-11-15T11:10:00Z",
    )

    with_fb = build_latest_change(row, commits, [older_note], [newer_marker], [bounce])
    assert with_fb.kind == "feedback"
    assert "01:42" in with_fb.headline
    assert "Tighten sub tail before drop" in with_fb.bullets
    # Secondary musical .als change stays preserved even when feedback is newer
    assert with_fb.last_als_summary is not None
    assert "Tempo 124 -> 126 BPM" in with_fb.last_als_summary
    assert with_fb.last_als_commit == "abcdef1234567890"


def test_summarize_row_last_change_length_cap_and_backend_integration(tmp_path: Path) -> None:
    long_note = "A" * 120
    summary, ts = summarize_row_last_change(
        history_json=json.dumps([{"timestamp": "2026-11-15T08:00:00Z", "status": "wip", "note": "Init"}]),
        note_info=("2026-11-15T09:00:00Z", long_note),
        marker_info=None,
        bounce_info=None,
        commit_info=None,
        updated_at="2026-11-15T09:00:00Z",
    )
    assert len(summary) <= 72
    assert summary.startswith("Note: AAAA")
    assert ts == "2026-11-15T09:00:00+00:00"

    db_path = tmp_path / "vault_v02.db"
    song_dir = tmp_path / "Solar Echo"
    proj_dir = song_dir / "Solar Echo Project"
    proj_dir.mkdir(parents=True)
    pj_data = {
        "title": "Solar Echo",
        "artist": "Test Producer",
        "status": "wip",
        "als_file": "Solar Echo.als",
        "bpm": 128,
        "scale": "A Minor",
        "history": [
            {
                "timestamp": "2026-11-15T10:00:00Z",
                "status": "wip",
                "note": "Auto-save: Added Glue Compressor on Master",
                "als_changes": ["[Solar Echo.als] Added Glue Compressor on Master"],
            }
        ],
    }
    (proj_dir / "project.json").write_text(json.dumps(pj_data), encoding="utf-8")

    storage = StudioStorage(db_path)
    backend = AppBackend(storage, auto_start_background=False)
    try:
        pid = ProjectJsonSync.ingest_project_json(storage, str(song_dir), str(proj_dir), None)
        assert pid is not None
        cards = backend.dispatch_rpc("list_projects")
        assert len(cards) == 1
        assert "Added Glue Compressor" in cards[0].last_change_summary

        detail = backend.dispatch_rpc("get_project_detail", {"project_id": pid})
        lc = detail["latest_change"]
        assert lc.kind == "als_save"
        assert "Added Glue Compressor" in lc.summary

        updated_cfg = backend.dispatch_rpc(
            "settings_update",
            {
                "patch": {
                    "base_font_px": 19,
                    "theme_preset": "warm_console",
                    "alternating_rows": False,
                    "status_colors": {"wip": "#12ab34"},
                }
            },
        )
        assert updated_cfg["base_font_px"] == 19
        assert updated_cfg["theme_preset"] == "warm_console"
        assert updated_cfg["alternating_rows"] is False
        assert updated_cfg["status_colors"] == {"wip": "#12ab34"}
        assert storage.get_settings().alternating_rows is False
        assert backend.dispatch_rpc("settings_get")["alternating_rows"] is False
    finally:
        backend.shutdown()
        storage.close()
