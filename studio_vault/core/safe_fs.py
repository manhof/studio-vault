"""Safe filesystem primitives: macOS Trash, no-clobber copies, and atomic writes."""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

logger = logging.getLogger("studio_vault.safe_fs")


def move_to_trash(path: Path | str) -> bool:
    """Move a file or directory to macOS Trash (never permanent unlink).

    Uses PyObjC ``NSFileManager.trashItemAtURL_resultingItemURL_error_`` first,
    falling back to Finder AppleScript via ``osascript`` argv passing.
    Returns ``True`` if the item was moved to Trash, ``False`` otherwise.
    """
    target = Path(path)
    if not target.exists() and not target.is_symlink():
        return False
    resolved = target.resolve()

    try:
        from Foundation import NSFileManager, NSURL  # type: ignore[import-not-found]

        url = NSURL.fileURLWithPath_(str(resolved))
        ok, _resulting, err = NSFileManager.defaultManager().trashItemAtURL_resultingItemURL_error_(
            url, None, None
        )
        if ok:
            return True
        logger.debug("NSFileManager trash failed for %s: %s", target.name, err)
    except Exception as exc:  # noqa: BLE001
        logger.debug("NSFileManager unavailable, falling back to osascript: %s", exc)

    try:
        script = (
            "on run argv\n"
            "  set targetPath to item 1 of argv\n"
            "  tell application \"Finder\" to delete (POSIX file targetPath as alias)\n"
            "end run"
        )
        proc = subprocess.run(
            ["/usr/bin/osascript", "-e", script, str(resolved)],
            capture_output=True,
            text=True,
            check=False,
            timeout=15.0,
        )
        if proc.returncode == 0 and not resolved.exists():
            return True
        logger.warning("Finder Trash fallback failed for %s: %s", target.name, proc.stderr.strip())
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("Unable to move %s to Trash: %s", target.name, exc)
    return False


def unique_dest_path(dest: Path | str) -> Path:
    """Return a collision-safe Path by appending `` (2)``, `` (3)``, etc. if needed."""
    candidate = Path(dest)
    if not candidate.exists() and not candidate.is_symlink():
        return candidate
    parent = candidate.parent
    stem = candidate.stem
    suffix = candidate.suffix
    idx = 2
    while True:
        alt = parent / f"{stem} ({idx}){suffix}"
        if not alt.exists() and not alt.is_symlink():
            return alt
        idx += 1


def atomic_write_bytes(dest: Path | str, data: bytes) -> None:
    """Atomically write bytes via same-directory temp file + fsync + os.replace."""
    target = Path(dest)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target.name}.",
        suffix=".tmp",
        dir=str(target.parent),
    )
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, target)
    except OSError:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
        raise


def safe_copy_no_clobber(src: Path | str, dest: Path | str) -> Path:
    """Copy ``src`` to a non-clobbering path via APFS CoW ``cp -c`` (no ``-f``) or ``copy2``."""
    src_path = Path(src)
    target = unique_dest_path(dest)
    target.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        ["cp", "-c", str(src_path), str(target)],
        capture_output=True,
        check=False,
        timeout=30.0,
    )
    if proc.returncode != 0 or not target.is_file():
        if target.exists():
            # Ensure we never clobber if cp partially failed on an unexpected race
            target = unique_dest_path(dest)
        shutil.copy2(src_path, target)
    return target


__all__ = [
    "atomic_write_bytes",
    "move_to_trash",
    "safe_copy_no_clobber",
    "unique_dest_path",
]
