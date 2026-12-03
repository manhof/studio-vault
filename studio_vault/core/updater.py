"""SHA-256-verified macOS .app updater with ditto unpack, bundle ID check, and atomic swap."""

from __future__ import annotations

import hashlib
import logging
import os
import plistlib
import re
import shlex
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from studio_vault import APP_NAME, BUNDLE_ID, __version__
from studio_vault.config.paths import config_dir, sanitize_tilde
from studio_vault.core.updates import check_latest_release

logger = logging.getLogger("studio_vault.updater")

_SHA256_RE = re.compile(r"^sha256:([0-9a-fA-F]{64})$")
_ASSET_NAME_RE = re.compile(r"^Studio-Vault-[0-9]+\.[0-9]+\.[0-9]+-macOS\.zip$")


def extract_expected_sha256(asset: dict[str, Any]) -> str | None:
    """Extract lowercase 64-char hex SHA-256 digest from a GitHub release asset."""
    raw = str(asset.get("digest") or "").strip()
    match = _SHA256_RE.match(raw)
    return match.group(1).lower() if match else None


def find_macos_zip_asset(release: dict[str, Any], version: str | None = None) -> dict[str, Any] | None:
    """Locate the ``Studio-Vault-<version>-macOS.zip`` asset inside a GitHub release dict."""
    assets = release.get("assets")
    if not isinstance(assets, list):
        return None
    expected_name = f"Studio-Vault-{version.lstrip('vV')}-macOS.zip" if version else None
    for item in assets:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if expected_name and name == expected_name:
            return item
    for item in assets:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if _ASSET_NAME_RE.match(name):
            return item
    return None


def verify_bundle_id(app_bundle: Path, expected_id: str = BUNDLE_ID) -> bool:
    """Verify that ``app_bundle/Contents/Info.plist`` has the expected CFBundleIdentifier."""
    plist_path = Path(app_bundle) / "Contents" / "Info.plist"
    if not plist_path.is_file():
        return False
    try:
        with open(plist_path, "rb") as handle:
            info = plistlib.load(handle)
        return isinstance(info, dict) and str(info.get("CFBundleIdentifier") or "") == expected_id
    except (OSError, ValueError, plistlib.InvalidFileException):
        return False


def detect_installed_app_bundle() -> Path | None:
    """Locate the currently installed ``Studio Vault.app`` bundle path if available."""
    env_override = os.environ.get("STUDIO_VAULT_APP_BUNDLE", "").strip()
    if env_override:
        cand = Path(os.path.expanduser(env_override)).resolve()
        return cand if cand.suffix == ".app" else None
    if getattr(sys, "frozen", False):
        exe = Path(sys.executable).resolve()
        for parent in exe.parents:
            if parent.suffix == ".app":
                return parent
    default_app = Path("/Applications") / f"{APP_NAME}.app"
    return default_app if default_app.is_dir() else None


def download_and_stage_update(
    release: dict[str, Any],
    stage_root: Path | None = None,
    progress_cb: Callable[[str, int], None] | None = None,
    timeout: float = 60.0,
) -> dict[str, Any]:
    """Download, SHA-256 verify, ditto-unpack, and bundle-ID validate a macOS release zip."""
    tag = str(release.get("tag_name") or "").strip().lstrip("vV")
    asset = find_macos_zip_asset(release, version=tag or None)
    if asset is None:
        raise ValueError("Release does not contain a Studio-Vault-<version>-macOS.zip asset.")
    download_url = str(asset.get("browser_download_url") or "").strip()
    if not download_url.startswith("https://"):
        raise ValueError("Release asset download URL must use HTTPS.")
    expected_sha = extract_expected_sha256(asset)
    if not expected_sha:
        raise ValueError("Release asset is missing a verified sha256 digest.")

    base_stage = Path(stage_root) if stage_root is not None else (config_dir() / "updates")
    base_stage.mkdir(parents=True, exist_ok=True)
    work_dir = Path(tempfile.mkdtemp(prefix="stage_", dir=str(base_stage)))
    zip_path = work_dir / str(asset.get("name") or f"Studio-Vault-{tag or 'latest'}-macOS.zip")
    unpack_dir = work_dir / "unpacked"
    unpack_dir.mkdir(parents=True, exist_ok=True)

    if progress_cb:
        progress_cb("downloading", 10)

    req = urllib.request.Request(download_url, headers={"User-Agent": f"StudioVault/{__version__}"})
    ctx = ssl.create_default_context()
    digest = hashlib.sha256()
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            total = int(resp.headers.get("Content-Length") or 0)
            read_bytes = 0
            with open(zip_path, "wb") as out_handle:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    out_handle.write(chunk)
                    digest.update(chunk)
                    read_bytes += len(chunk)
                    if progress_cb and total > 0:
                        pct = 10 + int(min(1.0, read_bytes / total) * 60)
                        progress_cb("downloading", pct)
    except Exception:
        shutil.rmtree(work_dir, ignore_errors=True)
        raise

    if progress_cb:
        progress_cb("verifying", 75)
    actual_sha = digest.hexdigest().lower()
    if actual_sha != expected_sha:
        shutil.rmtree(work_dir, ignore_errors=True)
        raise ValueError(f"SHA-256 verification failed (expected {expected_sha[:12]}..., got {actual_sha[:12]}...).")

    if progress_cb:
        progress_cb("unpacking", 85)
    proc = subprocess.run(
        ["/usr/bin/ditto", "-x", "-k", str(zip_path), str(unpack_dir)],
        capture_output=True,
        text=True,
        check=False,
        timeout=120.0,
    )
    if proc.returncode != 0:
        shutil.rmtree(work_dir, ignore_errors=True)
        raise RuntimeError(f"ditto extraction failed: {proc.stderr.strip()}")

    candidates = [p for p in unpack_dir.rglob("*.app") if p.is_dir() and p.name == f"{APP_NAME}.app"]
    if not candidates:
        candidates = [p for p in unpack_dir.glob("*.app") if p.is_dir()]
    if not candidates:
        shutil.rmtree(work_dir, ignore_errors=True)
        raise ValueError(f"Archive did not contain {APP_NAME}.app.")
    staged_app = candidates[0].resolve()
    if not verify_bundle_id(staged_app, BUNDLE_ID):
        shutil.rmtree(work_dir, ignore_errors=True)
        raise ValueError(f"Bundle identifier mismatch; expected {BUNDLE_ID}.")

    if progress_cb:
        progress_cb("ready_to_restart", 100)
    return {
        "ok": True,
        "version": tag,
        "staged_app": str(staged_app),
        "stage_dir": str(work_dir),
        "sha256": actual_sha,
    }


def swap_app_bundle_atomic(staged_app: Path, target_app: Path) -> None:
    """Atomically replace ``target_app`` with ``staged_app``, rolling back on failure."""
    staged = Path(staged_app).resolve()
    target = Path(target_app).resolve()
    if not staged.is_dir() or not verify_bundle_id(staged, BUNDLE_ID):
        raise ValueError("Staged app bundle is missing or invalid.")
    target.parent.mkdir(parents=True, exist_ok=True)
    backup = target.parent / f".{target.name}.rollback.{os.getpid()}"
    had_target = target.exists()
    if backup.exists():
        shutil.rmtree(backup, ignore_errors=True)

    try:
        if had_target:
            os.rename(target, backup)
        shutil.move(str(staged), str(target))
    except Exception:
        if target.exists() and had_target:
            shutil.rmtree(target, ignore_errors=True)
        if had_target and backup.exists() and not target.exists():
            try:
                os.rename(backup, target)
            except OSError:
                logger.exception("Rollback rename failed for %s", sanitize_tilde(target))
        raise
    else:
        if backup.exists():
            shutil.rmtree(backup, ignore_errors=True)


def schedule_restart_and_swap(
    staged_app: Path, target_app: Path, current_pid: int | None = None
) -> bool:
    """Spawn a detached helper shell that waits for exit, swaps the app with rollback, and relaunches."""
    pid = int(current_pid if current_pid is not None else os.getpid())
    staged_q = shlex.quote(str(Path(staged_app).resolve()))
    target_q = shlex.quote(str(Path(target_app).resolve()))
    backup_q = shlex.quote(str(Path(target_app).resolve().parent / f".{Path(target_app).name}.rollback.{pid}"))
    script = (
        f"while kill -0 {pid} 2>/dev/null; do sleep 0.2; done; "
        f"if [ -d {target_q} ]; then mv {target_q} {backup_q} || exit 1; fi; "
        f"if mv {staged_q} {target_q}; then "
        f"  rm -rf {backup_q}; "
        f"  /usr/bin/open -n {target_q}; "
        f"else "
        f"  if [ -d {backup_q} ]; then mv {backup_q} {target_q}; fi; "
        f"  exit 1; "
        f"fi"
    )
    subprocess.Popen(
        ["/bin/sh", "-c", script],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    return True


class UpdateManager:
    """Coordinates opt-in release checks, background staging, and restart swap."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._state: str = "idle"
        self._progress: int = 0
        self._error: str | None = None
        self._last_check: dict[str, Any] | None = None
        self._staged_app: Path | None = None
        self._staged_version: str | None = None

    def check(self, force: bool = False) -> dict[str, Any]:
        with self._lock:
            if not force and self._last_check is not None:
                return dict(self._last_check)
            self._state = "checking"
            self._error = None
        res = check_latest_release(current_version=__version__)
        with self._lock:
            self._last_check = res
            self._state = "idle" if self._staged_app is None else "ready_to_restart"
            self._error = res.get("error")
        return dict(res)

    def start_install(self) -> dict[str, Any]:
        with self._lock:
            if self._state in ("downloading", "verifying", "unpacking"):
                return self.status()
            check_res = self._last_check
        if check_res is None or not check_res.get("release"):
            check_res = self.check(force=True)
        if not check_res.get("ok") or not check_res.get("newer") or not check_res.get("release"):
            return {
                "ok": False,
                "error": check_res.get("error") or "No newer release is available to install.",
                **self.status(),
            }
        release = dict(check_res["release"])

        def _on_prog(stage: str, pct: int) -> None:
            with self._lock:
                self._state = stage
                self._progress = pct

        def _worker() -> None:
            try:
                staged = download_and_stage_update(release, progress_cb=_on_prog)
                with self._lock:
                    self._staged_app = Path(staged["staged_app"])
                    self._staged_version = str(staged.get("version") or "")
                    self._state = "ready_to_restart"
                    self._progress = 100
                    self._error = None
            except Exception as exc:  # noqa: BLE001
                logger.warning("Update staging failed: %s", exc)
                with self._lock:
                    self._state = "error"
                    self._error = str(exc)

        with self._lock:
            self._state = "downloading"
            self._progress = 5
            self._error = None
        threading.Thread(target=_worker, name="studio-vault-updater", daemon=True).start()
        return {"ok": True, **self.status()}

    def status(self) -> dict[str, Any]:
        with self._lock:
            target = detect_installed_app_bundle()
            last = self._last_check or {}
            return {
                "state": self._state,
                "progress": self._progress,
                "error": self._error,
                "current_version": __version__,
                "latest_version": last.get("latest"),
                "newer": bool(last.get("newer")),
                "release_url": last.get("url"),
                "staged_version": self._staged_version,
                "ready_to_restart": self._state == "ready_to_restart" and self._staged_app is not None,
                "can_self_update": target is not None,
            }

    def restart_now(self, quit_cb: Callable[[], Any] | None = None) -> dict[str, Any]:
        with self._lock:
            staged = self._staged_app
            target = detect_installed_app_bundle()
        if staged is None or not staged.is_dir():
            raise ValueError("No staged update is ready to install.")
        if target is None:
            raise ValueError("Studio Vault.app bundle not found in /Applications; download from GitHub Releases.")
        schedule_restart_and_swap(staged, target)
        if callable(quit_cb):
            quit_cb()
        return {"ok": True, "restarting": True, "target_app": sanitize_tilde(target)}


__all__ = [
    "UpdateManager",
    "detect_installed_app_bundle",
    "download_and_stage_update",
    "extract_expected_sha256",
    "find_macos_zip_asset",
    "schedule_restart_and_swap",
    "swap_app_bundle_atomic",
    "verify_bundle_id",
]
