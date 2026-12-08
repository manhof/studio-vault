"""Portable lyrics.txt sidecar synchronization for Studio Vault projects."""

from __future__ import annotations

import logging
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from studio_vault.config.paths import sanitize_tilde
from studio_vault.config.settings import load_static_defaults
from studio_vault.storage.connection import utc_now_iso

logger = logging.getLogger("studio_vault.storage.lyrics_sync")


def sidecar_filename() -> str:
    """Return the configured lyrics sidecar filename (default: 'lyrics.txt')."""
    cfg = load_static_defaults().get("lyrics") or {}
    name = str(cfg.get("sidecar_filename") or "lyrics.txt").strip()
    return name or "lyrics.txt"


def normalize_lyrics_payload(raw: Any) -> dict[str, Any]:
    """Normalize a lyrics dict from project.json or SQLite into canonical shape."""
    if not isinstance(raw, dict):
        return {}
    text = str(raw.get("text") or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    is_inst = bool(raw.get("is_instrumental", False))
    out: dict[str, Any] = {
        "file": str(raw.get("file") or sidecar_filename()),
        "text": text,
        "is_instrumental": is_inst,
        "edited_manually": bool(raw.get("edited_manually", False)),
    }
    for key in ("language", "source_bounce", "source_content_key", "model", "extracted_at", "updated_at"):
        if raw.get(key) not in (None, ""):
            out[key] = str(raw[key])
    if "vocal_isolation" in raw and raw["vocal_isolation"] is not None:
        out["vocal_isolation"] = bool(raw["vocal_isolation"])
    return out


def write_text_atomic(path: Path, text: str) -> None:
    """Atomically write UTF-8 text to disk via temp file + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def sync_sidecar_to_disk(project_dir: Path, lyrics: dict[str, Any]) -> Path | None:
    """Write or remove <project_dir>/lyrics.txt to match the normalized lyrics dict."""
    norm = normalize_lyrics_payload(lyrics)
    fname = norm.get("file") or sidecar_filename()
    sidecar_path = project_dir / fname
    text = norm.get("text") or ""

    if text and not norm.get("is_instrumental"):
        existing = ""
        if sidecar_path.is_file():
            try:
                existing = sidecar_path.read_text(encoding="utf-8").replace("\r\n", "\n").strip()
            except OSError:
                existing = ""
        if existing != text:
            write_text_atomic(sidecar_path, text + "\n")
        return sidecar_path

    if sidecar_path.is_file():
        try:
            sidecar_path.unlink()
        except OSError as exc:
            logger.warning("Could not remove empty lyrics sidecar %s: %s", sanitize_tilde(sidecar_path), exc)
    return None


def sidecar_is_newer(project_dir: Path, meta_mtime_ns: int | None) -> bool:
    """Return True when <project_dir>/lyrics.txt exists and is newer than project.json."""
    sidecar = project_dir / sidecar_filename()
    if not sidecar.is_file():
        return False
    try:
        return sidecar.stat().st_mtime_ns > (meta_mtime_ns or 0)
    except OSError:
        return False


def sidecar_git_stage_path(project_dir: Path, git_dir: str) -> str | None:
    """Return git-relative lyrics.txt path to stage if present or previously tracked."""
    sidecar_path = project_dir / sidecar_filename()
    rel_sidecar = os.path.relpath(sidecar_path, git_dir)
    if rel_sidecar.startswith(".."):
        return None
    if sidecar_path.is_file():
        return rel_sidecar
    tracked = subprocess.run(
        ["git", "-C", git_dir, "ls-files", "--error-unmatch", "--", rel_sidecar],
        capture_output=True, text=True, check=False, timeout=5.0,
    )
    return rel_sidecar if tracked.returncode == 0 else None


def reconcile_sidecar_on_ingest(
    project_dir: Path,
    meta_file: Path,
    data: dict[str, Any],
) -> tuple[dict[str, Any], bool]:
    """Merge external <project_dir>/lyrics.txt edits into project.json data on ingest."""
    raw_lyrics = data.get("lyrics") if isinstance(data.get("lyrics"), dict) else {}
    norm = normalize_lyrics_payload(raw_lyrics) if raw_lyrics else {}
    fname = norm.get("file") or sidecar_filename()
    sidecar_path = project_dir / fname

    if not sidecar_path.is_file():
        return norm, False

    try:
        sidecar_text = sidecar_path.read_text(encoding="utf-8").replace("\r\n", "\n").replace("\r", "\n").strip()
        sidecar_mtime = sidecar_path.stat().st_mtime_ns
        meta_mtime = meta_file.stat().st_mtime_ns if meta_file.is_file() else 0
    except OSError as exc:
        logger.warning("Failed reading lyrics sidecar %s: %s", sanitize_tilde(sidecar_path), exc)
        return norm, False

    if not sidecar_text:
        return norm, False

    json_text = norm.get("text") or ""
    if sidecar_text != json_text and (not raw_lyrics or sidecar_mtime >= meta_mtime):
        updated = dict(norm)
        updated["file"] = fname
        updated["text"] = sidecar_text
        updated["is_instrumental"] = False
        updated["edited_manually"] = True
        updated["updated_at"] = utc_now_iso()
        return updated, True

    return norm, False
