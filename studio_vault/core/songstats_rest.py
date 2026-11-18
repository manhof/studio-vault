"""Songstats Enterprise REST API client and unified OAuth + REST lookup router."""

from __future__ import annotations

import http.client
import json
import logging
import re
import ssl
import sys
from collections.abc import Callable, Mapping, Sequence
from typing import Any
from urllib import error as url_err, parse as url_parse, request as url_req

from studio_vault import __version__
from studio_vault.config.settings import load_static_defaults
from studio_vault.core.songstats_mcp import (
    SONGSTATS_OAUTH,
    SongstatsMcpClient,
    extract_songstats_tracks,
    is_songstats_configured,
    lookup_project_via_songstats,
)

logger = logging.getLogger("studio_vault.core.songstats_rest")
_DEF_REST_BASE = "https://api.songstats.com/enterprise/v1"
_SPOTIFY_ID_RE = re.compile(r"open\.spotify\.com/track/([A-Za-z0-9]+)")
_HTTP_ERRS = (OSError, http.client.HTTPException, url_err.URLError, ValueError, json.JSONDecodeError)


def _sc() -> Any:
    return sys.modules.get("studio_vault.core.store_connectors") or __import__(
        "studio_vault.core.store_connectors", fromlist=["store_connectors"]
    )


def _has_oauth_tokens() -> bool:
    kc = _sc().KeychainSecrets
    return bool(kc.get_secret("songstats_access_token") or kc.get_secret("songstats_refresh_token"))


def _has_api_key() -> bool:
    return bool(_sc().KeychainSecrets.get_secret("songstats_api_key"))


def songstats_connection_info() -> dict[str, Any]:
    """Return non-secret Songstats connection mode and OAuth state for UI."""
    has_oauth, has_key = _has_oauth_tokens(), _has_api_key()
    mode = "both" if (has_oauth and has_key) else ("oauth" if has_oauth else ("api_key" if has_key else "none"))
    st = SONGSTATS_OAUTH.status()
    return {
        "songstats_configured": bool(has_oauth or has_key or is_songstats_configured()),
        "oauth_configured": has_oauth,
        "api_key_configured": has_key,
        "mode": mode,
        "state": st.get("state", "idle"),
        "error": st.get("error", ""),
    }


class SongstatsRestClient:
    """Native HTTPS client for Songstats Enterprise REST API (/enterprise/v1)."""

    def __init__(self, *, base_url: str | None = None, api_key: str | None = None, timeout: float = 10.0) -> None:
        self._base_override = base_url.rstrip("/") if base_url else None
        self._key_override = api_key
        self._timeout = float(timeout)

    @property
    def base_url(self) -> str:
        if self._base_override:
            return self._base_override
        return (str(load_static_defaults().get("songstats_rest_base_url") or _DEF_REST_BASE).strip() or _DEF_REST_BASE).rstrip("/")

    def _api_key(self) -> str:
        return str(self._key_override if self._key_override is not None else _sc().KeychainSecrets.get_secret("songstats_api_key")).strip()

    def _get_json(self, path: str, params: Mapping[str, str] | None = None) -> dict[str, Any]:
        if not (key := self._api_key()):
            raise RuntimeError("No Songstats API key saved.")
        qs = ("?" + url_parse.urlencode({k: v for k, v in params.items() if v})) if params else ""
        req = url_req.Request(
            f"{self.base_url}{path}{qs}",
            headers={"apikey": key, "Accept": "application/json", "User-Agent": f"StudioVault/{__version__}"},
            method="GET",
        )
        with url_req.urlopen(req, timeout=self._timeout, context=ssl.create_default_context()) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
        data = json.loads(raw) if raw.strip() else {}
        return data if isinstance(data, dict) else {}

    def test_connection(self) -> dict[str, Any]:
        """Verify saved Songstats Enterprise API key against GET /status without leaking the key."""
        if not self._api_key():
            return {"ok": False, "mode": "api_key", "message": "No Songstats API key saved."}
        try:
            data = self._get_json("/status")
            if data.get("result") == "success" or isinstance(data.get("status"), dict):
                return {"ok": True, "mode": "api_key", "message": "Songstats API key verified."}
            return {"ok": False, "mode": "api_key", "message": str(data.get("message") or "Songstats API key check failed.")}
        except url_err.HTTPError as exc:
            msg = "Songstats API key was rejected." if exc.code in (401, 403) else f"Songstats API check returned HTTP {exc.code}."
            return {"ok": False, "mode": "api_key", "message": msg}
        except _HTTP_ERRS as exc:
            return {"ok": False, "mode": "api_key", "message": f"Songstats API connection failed: {type(exc).__name__}"}

    def _try_info(self, clean_title: str, cleaner: Callable[[str, str], str | None], **params: str) -> dict[str, Any] | None:
        clean_p = {k: str(v).strip() for k, v in params.items() if v and str(v).strip()}
        if not clean_p:
            return None
        try:
            payload = self._get_json("/tracks/info", clean_p)
        except (url_err.HTTPError, *_HTTP_ERRS):
            return None
        sc_mod = _sc()
        for det in extract_songstats_tracks(payload, clean_store_fn=cleaner):
            if sc_mod.titles_match_strict(clean_title, det["title"]):
                return det
        return None

    def lookup_track(
        self,
        clean_title: str,
        primary_artist: str,
        aliases: Sequence[str] = (),
        *,
        orig_artist: str = "",
        isrc: str | None = None,
        spotify_url: str | None = None,
        clean_store_fn: Callable[[str, str], str | None] | None = None,
    ) -> dict[str, Any]:
        """Search Songstats Enterprise REST API and enrich with /tracks/info when unlocked."""
        if not self._api_key():
            return {}
        sc_mod = _sc()
        cleaner = clean_store_fn or sc_mod.clean_store_url
        sp_id = m.group(1) if (m := _SPOTIFY_ID_RE.search(str(spotify_url or ""))) else ""
        queries = [
            q for q in (
                f"{primary_artist} {clean_title}".strip(),
                f"{orig_artist} {clean_title}".strip() if orig_artist and orig_artist.strip().lower() != primary_artist.strip().lower() else "",
            ) if len(q) >= 4
        ]
        matched: dict[str, Any] | None = None
        for q in queries:
            try:
                payload = self._get_json("/tracks/search", {"q": q, "limit": "5"})
            except (url_err.HTTPError, *_HTTP_ERRS):
                continue
            for cand in extract_songstats_tracks(payload, clean_store_fn=cleaner):
                if sc_mod.titles_match_strict(clean_title, cand["title"]) and sc_mod._match_artist_or_remix(
                    cand["artist"], cand["title"], primary_artist, aliases
                ):
                    matched = cand
                    break
            if matched is not None:
                break

        if matched is None:
            for id_kw in (({"isrc": isrc} if isrc else {}), ({"spotify_track_id": sp_id} if sp_id else {})):
                if id_kw and (det := self._try_info(clean_title, cleaner, **id_kw)) is not None:
                    matched = det
                    break
        if matched is None:
            return {}

        if ss_id := matched.get("songstats_track_id"):
            if (det := self._try_info(clean_title, cleaner, songstats_track_id=ss_id)) is not None:
                sc_all = list(dict.fromkeys([*det.get("soundcloud_links", ()), *matched.get("soundcloud_links", ())]))
                matched = {
                    **matched,
                    **{k: v for k, v in det.items() if v},
                    "soundcloud_links": sc_all,
                    "soundcloud": sc_all[0] if sc_all else matched.get("soundcloud"),
                }

        return {
            "sources": ["Songstats"],
            **{k: matched.get(k) for k in ("isrc", "upc", "label", "album", "release_date", "artwork_url", "spotify", "apple_music", "beatport", "traxsource", "soundcloud")},
            "soundcloud_links": list(matched.get("soundcloud_links") or ()),
            "links": {k: matched[k] for k in ("spotify", "apple_music", "beatport", "traxsource", "soundcloud", "bandcamp") if matched.get(k)},
        }


def test_songstats_connection() -> dict[str, Any]:
    """Verify configured Songstats OAuth and/or Enterprise API key cleanly."""
    has_oauth, has_key = _has_oauth_tokens(), _has_api_key()
    if not has_oauth and not has_key:
        return {"ok": False, "message": "Songstats is not connected yet."}
    oauth_res = SongstatsMcpClient().test_connection() if has_oauth else None
    key_res = SongstatsRestClient().test_connection() if has_key else None
    if has_oauth and has_key:
        assert oauth_res is not None and key_res is not None
        ok = bool(oauth_res.get("ok") or key_res.get("ok"))
        return {
            "ok": ok,
            "oauth_ok": bool(oauth_res.get("ok")),
            "api_key_ok": bool(key_res.get("ok")),
            "message": f"Account Login: {oauth_res.get('message')} | API Key: {key_res.get('message')}",
        }
    res = oauth_res if oauth_res is not None else key_res
    assert res is not None
    return dict(res)


def _merge_songstats_hits(primary: Mapping[str, Any], secondary: Mapping[str, Any]) -> dict[str, Any]:
    if not primary:
        return dict(secondary)
    if not secondary:
        return dict(primary)
    merged = {**secondary, **{k: v for k, v in primary.items() if v}}
    links = {**dict(secondary.get("links") or {}), **{k: v for k, v in dict(primary.get("links") or {}).items() if v}}
    sc_all = list(dict.fromkeys([*(primary.get("soundcloud_links") or ()), *(secondary.get("soundcloud_links") or ())]))
    merged["links"], merged["soundcloud_links"], merged["sources"] = links, sc_all, ["Songstats"]
    return merged


def lookup_songstats_unified(
    mcp_client: Any,
    clean_title: str,
    primary_artist: str,
    aliases: Sequence[str] = (),
    *,
    orig_artist: str = "",
    isrc: str | None = None,
    spotify_url: str | None = None,
    clean_store_fn: Callable[[str, str], str | None] | None = None,
) -> dict[str, Any]:
    """Run Songstats MCP (OAuth) and/or Enterprise REST (API key) lookup and merge results."""
    if mcp_client is not None and not isinstance(mcp_client, SongstatsMcpClient):
        return lookup_project_via_songstats(
            mcp_client, clean_title, primary_artist, aliases,
            orig_artist=orig_artist, isrc=isrc, spotify_url=spotify_url, clean_store_fn=clean_store_fn,
        )
    hit_mcp: dict[str, Any] = {}
    if _has_oauth_tokens():
        hit_mcp = lookup_project_via_songstats(
            mcp_client or SongstatsMcpClient(), clean_title, primary_artist, aliases,
            orig_artist=orig_artist, isrc=isrc, spotify_url=spotify_url, clean_store_fn=clean_store_fn,
        )
    if _has_api_key() and not (hit_mcp and hit_mcp.get("beatport") and hit_mcp.get("isrc")):
        hit_rest = SongstatsRestClient().lookup_track(
            clean_title, primary_artist, aliases,
            orig_artist=orig_artist, isrc=isrc, spotify_url=spotify_url, clean_store_fn=clean_store_fn,
        )
        return _merge_songstats_hits(hit_mcp, hit_rest)
    return hit_mcp
