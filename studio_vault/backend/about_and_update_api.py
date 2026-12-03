"""About & Local Access info and opt-in GitHub Releases updater RPC mixin."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

from studio_vault import APP_NAME, BUNDLE_ID, __version__
from studio_vault.config.paths import bundle_dir
from studio_vault.core.updates import ISSUES_URL, RELEASES_PAGE_URL, REPO_URL

if TYPE_CHECKING:
    from studio_vault.config.settings import AppSettings
    from studio_vault.core.updater import UpdateManager

_COPYRIGHT_NOTICE = "Copyright © 2026 Studio Vault Contributors. Licensed under the MIT License."


def _read_bundled_doc(filename: str) -> str:
    """Read a bundled root document (LICENSE, THIRD_PARTY_LICENSES.txt) in frozen or source mode."""
    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / filename)
    pkg_root = bundle_dir()
    candidates.extend([pkg_root.parent / filename, pkg_root / filename])
    for path in candidates:
        try:
            if path.is_file():
                return path.read_text(encoding="utf-8")
        except OSError:
            continue
    return ""


class AboutAndUpdateApiMixin:
    """RPC endpoints for About & Local Access modal and opt-in GitHub Releases updates."""

    _settings: AppSettings
    update_manager: UpdateManager

    def api_about_info(self) -> dict[str, Any]:
        """Return app metadata, license texts, privacy/access summary, and updater state."""
        return {
            "app_name": APP_NAME,
            "version": __version__,
            "bundle_id": BUNDLE_ID,
            "license_name": "MIT",
            "copyright": _COPYRIGHT_NOTICE,
            "warranty_summary": (
                "Provided AS IS, without warranty of any kind, express or implied."
            ),
            "repo_url": REPO_URL,
            "issues_url": ISSUES_URL,
            "releases_url": RELEASES_PAGE_URL,
            "license_text": _read_bundled_doc("LICENSE"),
            "third_party_licenses_text": _read_bundled_doc("THIRD_PARTY_LICENSES.txt"),
            "check_for_updates": bool(getattr(self._settings, "check_for_updates", False)),
            "update_status": self.update_manager.status(),
        }

    def api_check_update(self, force: bool = False) -> dict[str, Any]:
        """Check GitHub Releases for a newer Studio Vault version."""
        result = self.update_manager.check(force=bool(force))
        # Strip large raw release JSON payload from RPC wire response
        safe_result = {k: v for k, v in result.items() if k != "release"}
        safe_result["update_status"] = self.update_manager.status()
        return safe_result

    def api_install_update(self) -> dict[str, Any]:
        """Begin downloading, verifying (SHA-256), and staging the latest macOS release."""
        return self.update_manager.start_install()

    def api_update_status(self) -> dict[str, Any]:
        """Return current update download/verification/staging status."""
        return self.update_manager.status()

    def api_restart_for_update(self) -> dict[str, Any]:
        """Schedule atomic .app swap and trigger graceful app quit for restart."""
        quit_cb = getattr(self, "_native_callbacks", {}).get("quit_app")
        return self.update_manager.restart_now(quit_cb=quit_cb)


__all__ = ["AboutAndUpdateApiMixin"]
