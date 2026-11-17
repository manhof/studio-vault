"""Portable path utilities, atomic JSON writers, and tilde sanitization."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

from studio_vault import APP_NAME


def bundle_dir() -> Path:
    """Return package root on disk or inside a frozen PyInstaller bundle."""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(meipass) / "studio_vault"
    return Path(__file__).resolve().parent.parent


def web_root_dir() -> Path:
    """Return directory containing static web assets."""
    return bundle_dir() / "web"


def config_dir() -> Path:
    """Return user application support directory, honoring STUDIO_VAULT_CONFIG_DIR."""
    override = os.environ.get("STUDIO_VAULT_CONFIG_DIR", "").strip()
    if override:
        target = Path(os.path.expanduser(override)).resolve()
    else:
        target = Path(os.path.expanduser("~")) / "Library" / "Application Support" / APP_NAME
    target.mkdir(parents=True, exist_ok=True)
    return target


def default_db_path() -> Path:
    """Return SQLite WAL database path inside Application Support."""
    return config_dir() / "studio_vault.db"


def expand_path(raw_path: str | Path) -> Path:
    """Expand ~ and environment variables into an absolute resolved Path."""
    return Path(os.path.expanduser(os.path.expandvars(str(raw_path)))).resolve()


def sanitize_tilde(raw_path: str | Path | None) -> str:
    """Replace user home prefix with ~ so explicit <user_home> never leaks."""
    if raw_path is None:
        return ""
    text = str(raw_path)
    if not text:
        return ""
    home = str(Path.home())
    if text == home:
        return "~"
    if home and (home + os.sep) in text:
        return text.replace(home + os.sep, "~" + os.sep)
    return text


def stable_id(*parts: str, length: int = 16) -> str:
    """Return deterministic hex identifier from normalized string components."""
    joined = "::".join(p.strip() for p in parts if p is not None)
    return hashlib.sha1(joined.encode("utf-8")).hexdigest()[:length]


def file_sha256(filepath: str | Path) -> str:
    """Compute SHA-256 digest of a file in 64 KiB chunks."""
    digest = hashlib.sha256()
    with open(filepath, "rb") as handle:
        while True:
            chunk = handle.read(65536)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def write_json_atomic(filepath: str | Path, payload: Any) -> None:
    """Atomically write formatted UTF-8 JSON via temp file + os.replace."""
    dest = Path(filepath)
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{dest.name}.",
        suffix=".tmp",
        dir=str(dest.parent),
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, dest)
    except OSError:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
        raise
