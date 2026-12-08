"""Unit tests for offline lyrics extraction, bounce ranking, and hallucination filtering."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from studio_vault.core.lyrics_extractor import (
    extract_lyrics_from_audio,
    format_transcript_segments,
    select_best_bounce,
)


def test_select_best_bounce_prefers_vocal_master_over_instrumental_and_demo(tmp_path: Path) -> None:
    inst = tmp_path / "Track (Instrumental Master).wav"
    demo = tmp_path / "Track Demo.mp3"
    self_master = tmp_path / "Track (Self Master).wav"
    comm_master = tmp_path / "Track (Commercial Master).wav"
    for p in (inst, demo, self_master, comm_master):
        p.write_bytes(b"RIFF")

    bounces = [
        {"file_path": str(inst), "master_type": "instrumental-master", "display_name": inst.name, "mtime_ns": 900},
        {"file_path": str(demo), "master_type": "demo", "display_name": demo.name, "mtime_ns": 800},
        {"file_path": str(self_master), "master_type": "self-master", "display_name": self_master.name, "mtime_ns": 700},
        {"file_path": str(comm_master), "master_type": "commercial-master", "display_name": comm_master.name, "mtime_ns": 600},
    ]
    picked = select_best_bounce(bounces)
    assert picked is not None
    assert picked["file_path"] == str(comm_master)


def test_select_best_bounce_falls_back_to_instrumental_if_only_option(tmp_path: Path) -> None:
    inst = tmp_path / "Track (Instrumental).wav"
    inst.write_bytes(b"RIFF")
    picked = select_best_bounce([{"file_path": str(inst), "master_type": "instrumental-master", "mtime_ns": 1}])
    assert picked is not None
    assert picked["file_path"] == str(inst)


def test_format_transcript_segments_filters_hallucinations_and_adds_stanza_breaks() -> None:
    segments = [
        {"start": 10.0, "end": 12.0, "text": "Welcome in, everyone.", "no_speech_prob": 0.1},
        {"start": 12.2, "end": 15.0, "text": "For the love of house.", "no_speech_prob": 0.15},
        {"start": 30.0, "end": 32.0, "text": "Thank you for watching!", "no_speech_prob": 0.2},
        {"start": 40.0, "end": 43.0, "text": "Hands up on the dance floor.", "no_speech_prob": 0.1},
        {"start": 45.0, "end": 47.0, "text": "Silent noise", "no_speech_prob": 0.9},
    ]
    text, is_inst = format_transcript_segments(
        segments,
        no_speech_threshold=0.6,
        min_word_count=4,
        hallucination_phrases=["thank you for watching"],
    )
    assert is_inst is False
    assert "Thank you for watching" not in text
    assert "Silent noise" not in text
    assert "Welcome in, everyone.\nFor the love of house.\n\nHands up on the dance floor." == text


def test_format_transcript_segments_flags_instrumental_when_below_min_words() -> None:
    text, is_inst = format_transcript_segments(
        [{"start": 1.0, "end": 2.0, "text": "Yeah.", "no_speech_prob": 0.1}],
        min_word_count=4,
    )
    assert is_inst is True
    assert text == ""


def test_extract_lyrics_from_audio_with_mocked_mlx_whisper_fallback(tmp_path: Path, monkeypatch) -> None:
    audio = tmp_path / "song.wav"
    audio.write_bytes(b"RIFF")

    monkeypatch.setattr(
        "studio_vault.core.lyrics_extractor.resolve_binary",
        lambda name: "/opt/homebrew/bin/mlx_whisper" if name == "mlx_whisper" else None,
    )

    def _fake_run(cmd, **kwargs):
        out_dir = Path(cmd[cmd.index("--output-dir") + 1])
        out_name = cmd[cmd.index("--output-name") + 1]
        (out_dir / f"{out_name}.json").write_text(
            json.dumps({
                "language": "en",
                "segments": [
                    {"start": 0.0, "end": 3.0, "text": "For the love of house music tonight.", "no_speech_prob": 0.05}
                ],
            }),
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr("studio_vault.core.lyrics_extractor.subprocess.run", _fake_run)

    res = extract_lyrics_from_audio(audio, use_vocal_isolation=True, source_content_key="abc123")
    assert res["file"] == "lyrics.txt"
    assert res["is_instrumental"] is False
    assert res["vocal_isolation"] is False  # demucs unavailable -> clean fallback
    assert res["source_content_key"] == "abc123"
    assert "For the love of house music tonight." in res["text"]
