"""100% offline, MIT-licensed lyrics extraction via external mlx_whisper + optional demucs CLIs."""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from studio_vault.config.paths import expand_path, sanitize_tilde
from studio_vault.config.settings import load_static_defaults
from studio_vault.storage.connection import utc_now_iso
from studio_vault.storage.lyrics_sync import sidecar_filename

logger = logging.getLogger("studio_vault.core.lyrics_extractor")

_EXTRA_BIN_DIRS: tuple[str, ...] = ("/opt/homebrew/bin", "/usr/local/bin")
_WORD_RE = re.compile(r"[A-Za-z0-9']+")
_WHITESPACE_RE = re.compile(r"\s+")


def lyrics_config() -> dict[str, Any]:
    """Return the lyrics configuration block from defaults.json."""
    return dict(load_static_defaults().get("lyrics") or {})


def _subprocess_env() -> dict[str, str]:
    """Build subprocess environment with Homebrew bin paths for macOS .app launches."""
    env = dict(os.environ)
    parts = [p for p in env.get("PATH", "").split(os.pathsep) if p]
    for extra in _EXTRA_BIN_DIRS:
        if extra not in parts and os.path.isdir(extra):
            parts.insert(0, extra)
    env["PATH"] = os.pathsep.join(parts)
    return env


def resolve_binary(name: str) -> str | None:
    """Locate an external CLI binary on PATH or standard Homebrew paths."""
    env_path = _subprocess_env().get("PATH", "")
    return shutil.which(name, path=env_path)


def check_lyrics_tools() -> dict[str, Any]:
    """Report availability of local offline transcription tools without importing ML packages."""
    cfg = lyrics_config()
    mlx_bin = resolve_binary("mlx_whisper")
    demucs_bin = resolve_binary("demucs")
    ffmpeg_bin = resolve_binary("ffmpeg")
    return {
        "mlx_whisper_available": bool(mlx_bin),
        "mlx_whisper_path": sanitize_tilde(mlx_bin) if mlx_bin else None,
        "demucs_available": bool(demucs_bin),
        "demucs_path": sanitize_tilde(demucs_bin) if demucs_bin else None,
        "ffmpeg_available": bool(ffmpeg_bin),
        "default_model": str(cfg.get("model") or "mlx-community/whisper-large-v3-turbo"),
        "default_vocal_isolation": bool(cfg.get("vocal_isolation", True) and demucs_bin),
    }


def _bounce_rank(bounce: dict[str, Any], priority: list[str], excluded_kw: list[str]) -> tuple[int, int, int, int]:
    """Sort key (lower is better) for choosing the best vocal bounce for a project."""
    master_type = str(bounce.get("master_type") or "").strip().lower()
    mix_ver = str(bounce.get("mix_version") or "").strip().lower()
    display = str(bounce.get("display_name") or "").strip().lower()
    fname = Path(str(bounce.get("file_path") or "")).name.lower()
    haystack = f"{master_type} {mix_ver} {display} {fname}"

    is_excluded_mix = 1 if any(kw in haystack for kw in excluded_kw) else 0
    try:
        prio_idx = priority.index(master_type)
    except ValueError:
        prio_idx = len(priority)
        for idx, token in enumerate(priority):
            if token in haystack:
                prio_idx = idx
                break
    source_rank = {"managed_master": 0, "project_demo": 1}.get(str(bounce.get("source_kind") or ""), 2)
    mtime_neg = -int(bounce.get("mtime_ns") or 0)
    return (is_excluded_mix, prio_idx, source_rank, mtime_neg)


def select_best_bounce(bounces: list[dict[str, Any]], config: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """Pick the highest-priority existing audio bounce for lyrics extraction."""
    cfg = config if config is not None else lyrics_config()
    priority = [str(p).strip().lower() for p in (cfg.get("bounce_priority") or ())]
    excluded_kw = [str(k).strip().lower() for k in (cfg.get("excluded_mix_keywords") or ())]

    existing = [
        b for b in bounces
        if b.get("file_path") and expand_path(str(b["file_path"])).is_file()
    ]
    if not existing:
        return None
    return min(existing, key=lambda b: _bounce_rank(b, priority, excluded_kw))


def _is_hallucination_line(line: str, blocked_phrases: set[str]) -> bool:
    norm = _WHITESPACE_RE.sub(" ", re.sub(r"[^a-z0-9\s']", " ", line.lower())).strip()
    if not norm:
        return True
    if norm in blocked_phrases:
        return True
    for phrase in blocked_phrases:
        if len(phrase) >= 8 and phrase in norm:
            return True
    return False


def format_transcript_segments(
    segments: list[dict[str, Any]],
    *,
    no_speech_threshold: float = 0.6,
    min_word_count: int = 4,
    hallucination_phrases: list[str] | None = None,
) -> tuple[str, bool]:
    """Filter Whisper segments for hallucinations/silence and format clean stanza breaks.

    Returns (formatted_text, is_instrumental).
    """
    blocked = {str(p).strip().lower() for p in (hallucination_phrases or ()) if str(p).strip()}
    lines: list[str] = []
    prev_end: float | None = None
    prev_norm = ""
    repeat_streak = 0

    for seg in segments:
        if not isinstance(seg, dict):
            continue
        no_speech = seg.get("no_speech_prob")
        if no_speech is not None and float(no_speech) >= float(no_speech_threshold):
            continue
        comp = seg.get("compression_ratio")
        if comp is not None and float(comp) >= 2.2:
            continue
        raw_text = _WHITESPACE_RE.sub(" ", str(seg.get("text") or "").strip())
        if not raw_text or _is_hallucination_line(raw_text, blocked):
            continue
        seg_words = _WORD_RE.findall(raw_text.lower())
        if len(seg_words) >= 12 and (len(set(seg_words)) / len(seg_words)) < 0.35:
            continue

        norm = raw_text.lower()
        if norm == prev_norm:
            repeat_streak += 1
            if repeat_streak >= 3:
                continue
        else:
            prev_norm = norm
            repeat_streak = 0

        start = seg.get("start")
        if prev_end is not None and start is not None and (float(start) - prev_end) >= 8.0 and lines:
            lines.append("")
        lines.append(raw_text)
        if seg.get("end") is not None:
            prev_end = float(seg["end"])

    formatted = "\n".join(lines).strip()
    words = _WORD_RE.findall(formatted)
    if len(words) < max(1, int(min_word_count)):
        return "", True
    return formatted, False


def _run_demucs_vocals(audio_path: Path, work_dir: Path, model: str, timeout_sec: float) -> Path | None:
    """Run demucs --two-stems=vocals into work_dir and return path to vocals.wav."""
    demucs_bin = resolve_binary("demucs")
    if not demucs_bin:
        return None
    out_dir = work_dir / "demucs_out"
    cmd = [demucs_bin, "--two-stems=vocals", "-n", model, "-o", str(out_dir), str(audio_path)]
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, check=False, timeout=timeout_sec, env=_subprocess_env()
        )
    except subprocess.TimeoutExpired:
        logger.warning("demucs vocal isolation timed out after %ss; falling back to full mix", timeout_sec)
        return None
    if proc.returncode != 0:
        logger.warning("demucs vocal isolation failed (exit %s); falling back to full mix", proc.returncode)
        return None
    vocals = out_dir / model / audio_path.stem / "vocals.wav"
    if vocals.is_file():
        return vocals
    matches = list(out_dir.rglob("vocals.wav"))
    return matches[0] if matches else None


def extract_lyrics_from_audio(
    audio_path: str | Path,
    *,
    config: dict[str, Any] | None = None,
    use_vocal_isolation: bool | None = None,
    source_content_key: str | None = None,
) -> dict[str, Any]:
    """Run 100% offline lyrics extraction on one audio file and return canonical lyrics dict."""
    resolved = expand_path(str(audio_path))
    if not resolved.is_file():
        raise FileNotFoundError(f"Audio file not found: {sanitize_tilde(resolved)}")

    mlx_bin = resolve_binary("mlx_whisper")
    if not mlx_bin:
        raise RuntimeError(
            "mlx_whisper CLI not found. Install MIT-licensed mlx-whisper (e.g. `pip install mlx-whisper`) to enable offline lyrics extraction."
        )

    cfg = config if config is not None else lyrics_config()
    model = str(cfg.get("model") or "mlx-community/whisper-large-v3-turbo")
    demucs_model = str(cfg.get("demucs_model") or "htdemucs")
    want_isolation = bool(cfg.get("vocal_isolation", True)) if use_vocal_isolation is None else bool(use_vocal_isolation)
    timeout_sec = float(cfg["subprocess_timeout_sec"]) if cfg.get("subprocess_timeout_sec") is not None else 600.0
    no_speech = float(cfg["no_speech_threshold"]) if cfg.get("no_speech_threshold") is not None else 0.6
    comp_ratio = float(cfg["compression_ratio_threshold"]) if cfg.get("compression_ratio_threshold") is not None else 2.2
    min_words = int(cfg["min_word_count"]) if cfg.get("min_word_count") is not None else 4
    blocked = list(cfg.get("hallucination_phrases") or ())

    with tempfile.TemporaryDirectory(prefix="sv_lyrics_") as tmp_dir:
        tmp_path = Path(tmp_dir)
        target_audio = resolved
        used_isolation = False
        if want_isolation:
            vocals_path = _run_demucs_vocals(resolved, tmp_path, demucs_model, timeout_sec)
            if vocals_path is not None:
                target_audio = vocals_path
                used_isolation = True

        out_name = "transcript"
        cmd = [
            mlx_bin,
            "--model", model,
            "--output-dir", str(tmp_path),
            "--output-name", out_name,
            "--output-format", "json",
            "--verbose", "False",
            "--condition-on-previous-text", "False",
            "--no-speech-threshold", str(no_speech),
            "--compression-ratio-threshold", str(comp_ratio),
            str(target_audio),
        ]
        proc = subprocess.run(
            cmd, capture_output=True, text=True, check=False, timeout=timeout_sec, env=_subprocess_env()
        )
        if proc.returncode != 0:
            err_tail = (proc.stderr or proc.stdout or "").strip()[-400:]
            raise RuntimeError(f"mlx_whisper failed (exit {proc.returncode}): {err_tail}")

        json_out = tmp_path / f"{out_name}.json"
        if not json_out.is_file():
            matches = list(tmp_path.glob("*.json"))
            if not matches:
                raise RuntimeError("mlx_whisper completed without producing a JSON transcript.")
            json_out = matches[0]

        payload = json.loads(json_out.read_text(encoding="utf-8"))
        segments = payload.get("segments") if isinstance(payload, dict) else []
        if not isinstance(segments, list):
            segments = []
        text, is_instrumental = format_transcript_segments(
            segments,
            no_speech_threshold=no_speech,
            min_word_count=min_words,
            hallucination_phrases=blocked,
        )
        if not segments and isinstance(payload, dict) and payload.get("text"):
            text, is_instrumental = format_transcript_segments(
                [{"text": payload["text"], "no_speech_prob": 0.0}],
                no_speech_threshold=no_speech,
                min_word_count=min_words,
                hallucination_phrases=blocked,
            )

        language = str(payload.get("language") or "en") if isinstance(payload, dict) else "en"
        now_iso = utc_now_iso()
        return {
            "file": sidecar_filename(),
            "text": text,
            "is_instrumental": is_instrumental,
            "language": language,
            "source_bounce": resolved.name,
            "source_content_key": str(source_content_key or ""),
            "model": model,
            "vocal_isolation": used_isolation,
            "extracted_at": now_iso,
            "updated_at": now_iso,
            "edited_manually": False,
        }
