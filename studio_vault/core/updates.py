"""Opt-in GitHub Releases update checker for Studio Vault."""

from __future__ import annotations

import http.client
import json
import logging
import os
import re
import ssl
import urllib.error
import urllib.request
from typing import Any

from studio_vault import __version__

logger = logging.getLogger("studio_vault.updates")

REPO_URL: str = "https://github.com/manhof/studio-vault"
ISSUES_URL: str = f"{REPO_URL}/issues"
RELEASES_PAGE_URL: str = f"{REPO_URL}/releases"
DEFAULT_RELEASES_API: str = "https://api.github.com/repos/manhof/studio-vault/releases/latest"

_SEMVER_RE = re.compile(r"^\s*v?(\d+)\.(\d+)\.(\d+)(?:[-+].*)?$")


def parse_semver(version_str: str | None) -> tuple[int, int, int] | None:
    """Parse a semantic version string (e.g. 'v1.1.3' or '1.2.0') into a 3-int tuple."""
    if not version_str:
        return None
    match = _SEMVER_RE.match(str(version_str).strip())
    if not match:
        return None
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)))


def is_newer_version(latest: str | None, current: str | None) -> bool:
    """Return True if ``latest`` is strictly greater than ``current``."""
    latest_t = parse_semver(latest)
    current_t = parse_semver(current)
    if latest_t is None or current_t is None:
        return False
    return latest_t > current_t


def resolve_update_api_url(api_url: str | None = None) -> str:
    """Resolve GitHub Releases API endpoint, honoring STUDIO_VAULT_UPDATE_API."""
    if api_url and str(api_url).strip():
        return str(api_url).strip()
    env_url = os.environ.get("STUDIO_VAULT_UPDATE_API", "").strip()
    return env_url or DEFAULT_RELEASES_API


def check_latest_release(
    current_version: str = __version__,
    timeout: float = 8.0,
    api_url: str | None = None,
) -> dict[str, Any]:
    """Query GitHub Releases latest endpoint and compare against ``current_version``.

    Never raises on network errors or private/unpublished repos; returns a structured
    status dict so the UI can report offline/unavailable states cleanly.
    """
    endpoint = resolve_update_api_url(api_url)
    req = urllib.request.Request(
        endpoint,
        headers={
            "User-Agent": f"StudioVault/{current_version}",
            "Accept": "application/vnd.github+json",
        },
    )
    ctx = ssl.create_default_context()
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
        data = json.loads(raw)
        if not isinstance(data, dict):
            return {
                "ok": False,
                "status": "unavailable",
                "current": current_version,
                "latest": None,
                "newer": False,
                "url": RELEASES_PAGE_URL,
                "release": None,
                "error": "Unexpected response from update server.",
            }
    except urllib.error.HTTPError as exc:
        status_label = "unavailable" if exc.code in (401, 403, 404) else "offline"
        msg = (
            "No public release is available yet."
            if exc.code in (401, 403, 404)
            else f"Update server returned HTTP {exc.code}."
        )
        logger.debug("Update check HTTP %s from %s", exc.code, endpoint)
        return {
            "ok": False,
            "status": status_label,
            "current": current_version,
            "latest": None,
            "newer": False,
            "url": RELEASES_PAGE_URL,
            "release": None,
            "error": msg,
        }
    except (OSError, urllib.error.URLError, http.client.HTTPException, ValueError) as exc:
        logger.debug("Update check offline/error from %s: %s", endpoint, exc)
        return {
            "ok": False,
            "status": "offline",
            "current": current_version,
            "latest": None,
            "newer": False,
            "url": RELEASES_PAGE_URL,
            "release": None,
            "error": "Unable to reach GitHub Releases (offline or network unavailable).",
        }

    tag = str(data.get("tag_name") or "").strip()
    latest_clean = tag.lstrip("vV") if tag else None
    html_url = str(data.get("html_url") or RELEASES_PAGE_URL).strip() or RELEASES_PAGE_URL
    newer = is_newer_version(latest_clean, current_version)
    return {
        "ok": True,
        "status": "update_available" if newer else "up_to_date",
        "current": current_version,
        "latest": latest_clean,
        "newer": newer,
        "url": html_url,
        "release": data,
        "error": None,
    }


__all__ = [
    "DEFAULT_RELEASES_API",
    "ISSUES_URL",
    "RELEASES_PAGE_URL",
    "REPO_URL",
    "check_latest_release",
    "is_newer_version",
    "parse_semver",
    "resolve_update_api_url",
]
