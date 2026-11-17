"""Catalog pollution audit, Apple/Spotify ownership prefetch, and artwork protection guards."""

from __future__ import annotations

import http.client
import json
import re
from collections.abc import Mapping, Sequence
from typing import Any
from urllib import error as url_err, parse as url_parse

from studio_vault.config.settings import load_static_defaults
from studio_vault.core.store_connectors import (
    _http_get_json,
    _match_artist_or_remix,
    _spotify_access_token,
    is_polluted_store_link,
    normalize_links_dict,
)

BOOTLEG_TYPES: frozenset[str] = frozenset({"bootleg", "edit"})
COMMERCIAL_LINK_KEYS: tuple[str, ...] = ("spotify", "apple_music", "beatport", "traxsource")

_APPLE_SONG_QP_RE = re.compile(r"[?&]i=(\d+)")
_APPLE_PATH_ID_RE = re.compile(r"/(?:album|song)/[^/]+/(\d+)")
_SPOTIFY_TRACK_RE = re.compile(r"open\.spotify\.com/track/([A-Za-z0-9]+)")
_FETCH_ERRS = (OSError, ValueError, KeyError, TypeError, http.client.HTTPException, url_err.URLError, json.JSONDecodeError)


def _extract_apple_id(url: str | None) -> str:
    raw = str(url or "").strip()
    if not raw:
        return ""
    if m_q := _APPLE_SONG_QP_RE.search(raw):
        return m_q.group(1)
    if m_p := _APPLE_PATH_ID_RE.search(raw):
        return m_p.group(1)
    return ""


def _extract_spotify_id(url: str | None) -> str:
    if m := _SPOTIFY_TRACK_RE.search(str(url or "").strip()):
        return m.group(1)
    return ""


def prefetch_link_ownership_map(rows: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, dict[str, str]]]:
    """Batch-fetch Apple Music and Spotify track ownership metadata for non-bootleg rows."""
    apple_ids: list[str] = []
    spotify_ids: list[str] = []
    seen_am: set[str] = set()
    seen_sp: set[str] = set()

    for row in rows:
        ptype = str(row.get("project_type") or "original").strip().lower()
        if ptype in BOOTLEG_TYPES:
            continue
        rel = row.get("release") if isinstance(row.get("release"), Mapping) else {}
        raw_links = rel.get("links") if isinstance(rel.get("links"), Mapping) else {}
        links = normalize_links_dict(raw_links)
        if am_id := _extract_apple_id(links.get("apple_music") or raw_links.get("apple_music")):
            if am_id not in seen_am:
                seen_am.add(am_id)
                apple_ids.append(am_id)
        if sp_id := _extract_spotify_id(links.get("spotify") or raw_links.get("spotify")):
            if sp_id not in seen_sp:
                seen_sp.add(sp_id)
                spotify_ids.append(sp_id)

    apple_map: dict[str, dict[str, str]] = {}
    spotify_map: dict[str, dict[str, str]] = {}

    for idx in range(0, len(apple_ids), 45):
        chunk = apple_ids[idx : idx + 45]
        try:
            resp = _http_get_json(f"https://itunes.apple.com/lookup?id={','.join(url_parse.quote(x) for x in chunk)}")
        except _FETCH_ERRS:
            resp = None
        for it in (resp or {}).get("results") or ():
            if not isinstance(it, Mapping):
                continue
            tid = str(it.get("trackId") or "").strip()
            cid = str(it.get("collectionId") or "").strip()
            art_raw = str(it.get("artworkUrl100") or "").strip()
            entry = {
                "artist": str(it.get("artistName") or "").strip(),
                "title": str(it.get("trackName") or it.get("collectionName") or "").strip(),
                "artwork_url": art_raw.replace("100x100bb.jpg", "1400x1400bb.jpg") if art_raw else "",
            }
            if tid:
                apple_map[tid] = entry
            elif cid and cid not in apple_map:
                apple_map[cid] = entry

    if spotify_ids:
        try:
            token = _spotify_access_token()
        except _FETCH_ERRS:
            token = ""
        if token:
            hdrs = {"Authorization": f"Bearer {token}"}
            for idx in range(0, len(spotify_ids), 45):
                chunk = spotify_ids[idx : idx + 45]
                try:
                    resp = _http_get_json(
                        f"https://api.spotify.com/v1/tracks?ids={','.join(url_parse.quote(x) for x in chunk)}",
                        headers=hdrs,
                    )
                except _FETCH_ERRS:
                    resp = None
                for trk in (resp or {}).get("tracks") or ():
                    if not isinstance(trk, Mapping) or not trk.get("id"):
                        continue
                    art_s = ", ".join(
                        str(a.get("name") or "").strip()
                        for a in (trk.get("artists") or ())
                        if isinstance(a, Mapping) and a.get("name")
                    )
                    spotify_map[str(trk["id"])] = {
                        "artist": art_s,
                        "title": str(trk.get("name") or "").strip(),
                    }

    return {"apple": apple_map, "spotify": spotify_map}


def is_protected_artwork(art: Mapping[str, Any] | None) -> bool:
    """Return True when artwork is local/manual or comes from Beatport's verified CDN."""
    if not isinstance(art, Mapping) or not art.get("file"):
        return False
    src = str(art.get("original_source") or "").strip()
    return not src.startswith(("http://", "https://")) or "geo-media.beatport.com" in src.lower()


def audit_project_pollution(
    row: Mapping[str, Any],
    clean_title: str,
    studio_primary: str,
    aliases: Sequence[str] = (),
    ownership_map: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Audit a project row for polluted store links, wrong commercial metadata, and mismatched cover art."""
    ptype = str(row.get("project_type") or "original").strip().lower()
    rel = row.get("release") if isinstance(row.get("release"), Mapping) else {}
    raw_links = rel.get("links") if isinstance(rel.get("links"), Mapping) else {}
    links = normalize_links_dict(raw_links)
    art = row.get("artwork") if isinstance(row.get("artwork"), Mapping) else {}

    is_bootleg = ptype in BOOTLEG_TYPES
    bad_links: set[str] = set()
    clear_fields: set[str] = set()
    distrust_meta = False
    polluted_artwork = False

    src_raw = str(art.get("original_source") or "").strip()
    src_low = src_raw.lower()
    has_pop_src = bool(not is_protected_artwork(art) and art.get("file") and ("mzstatic.com" in src_low or "dzcdn.net" in src_low))
    album_str = str(rel.get("album") or "").strip()

    if is_bootleg:
        for ck in COMMERCIAL_LINK_KEYS:
            if links.get(ck) or str(raw_links.get(ck) or "").strip():
                bad_links.add(ck)
        for sk in ("soundcloud", "bandcamp"):
            if links.get(sk) and is_polluted_store_link(sk, links[sk], clean_title, studio_primary, aliases, album_str):
                bad_links.add(sk)
        if str(rel.get("isrc") or "").strip():
            clear_fields.add("isrc")
            distrust_meta = True
        if str(rel.get("upc") or "").strip():
            clear_fields.add("upc")
            distrust_meta = True
        if (dt := str(rel.get("release_date") or "").strip()) and dt[:4].isdigit() and dt < "2019-01-01":
            clear_fields.add("release_date")
            distrust_meta = True
        if album_str and (
            bool(links.get("apple_music") or str(raw_links.get("apple_music") or "").strip())
            or (
                not links.get("bandcamp")
                and ("mzstatic.com" in src_low or "dzcdn.net" in src_low or distrust_meta or bool(bad_links & set(COMMERCIAL_LINK_KEYS)))
            )
        ):
            clear_fields.add("album")
            distrust_meta = True
        if has_pop_src:
            polluted_artwork = True
    else:
        apple_map = ownership_map.get("apple") if isinstance(ownership_map, Mapping) and isinstance(ownership_map.get("apple"), Mapping) else {}
        spotify_map = ownership_map.get("spotify") if isinstance(ownership_map, Mapping) and isinstance(ownership_map.get("spotify"), Mapping) else {}
        has_artist = bool(str(studio_primary or "").strip() or any(str(a or "").strip() for a in aliases))

        am_url = links.get("apple_music")
        raw_am = str(raw_links.get("apple_music") or "").strip()
        am_tid = _extract_apple_id(am_url or raw_am)
        apple_info = apple_map.get(am_tid) if am_tid else None

        if am_url and is_polluted_store_link("apple_music", am_url, clean_title, studio_primary, aliases, album_str):
            bad_links.add("apple_music")
            distrust_meta = True
        elif raw_am and is_polluted_store_link("apple_music", raw_am, clean_title, studio_primary, aliases, album_str):
            bad_links.add("apple_music")
            if not isinstance(apple_info, Mapping):
                distrust_meta = True
        if isinstance(apple_info, Mapping) and has_artist and not _match_artist_or_remix(
            str(apple_info.get("artist") or ""), str(apple_info.get("title") or ""), studio_primary, aliases
        ):
            bad_links.add("apple_music")
            distrust_meta = True

        sp_tid = _extract_spotify_id(links.get("spotify"))
        sp_info = spotify_map.get(sp_tid) if sp_tid else None
        if isinstance(sp_info, Mapping) and has_artist and not _match_artist_or_remix(
            str(sp_info.get("artist") or ""), str(sp_info.get("title") or ""), studio_primary, aliases
        ):
            bad_links.add("spotify")
            distrust_meta = True

        for sk in ("soundcloud", "bandcamp"):
            if links.get(sk) and is_polluted_store_link(sk, links[sk], clean_title, studio_primary, aliases, album_str):
                bad_links.add(sk)

        if has_pop_src:
            apple_art = str(apple_info.get("artwork_url") or "").strip() if isinstance(apple_info, Mapping) else ""
            if "apple_music" in bad_links:
                polluted_artwork = True
            elif apple_art and "mzstatic.com" in src_low and src_raw != apple_art:
                polluted_artwork = True
            elif not am_url and any(str(art.get("copied_at") or "").startswith(p) for p in (load_static_defaults().get("legacy_batch_artwork_dates") or ()) if p):
                polluted_artwork = True

    return {
        "is_bootleg": is_bootleg,
        "bad_links": bad_links,
        "clear_fields": clear_fields,
        "distrust_meta": distrust_meta,
        "polluted_artwork": polluted_artwork,
    }
