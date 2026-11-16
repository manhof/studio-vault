"""Multi-store release enrichment, Smart-Link expansion, and 3-bucket batch catalog engine."""

from __future__ import annotations

import http.client, json, logging, subprocess
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from urllib import error as url_err, parse as url_parse

from studio_vault.config.paths import sanitize_tilde
from studio_vault.config.settings import AppSettings
from studio_vault.core.credit_normalizer import infer_primary_artist_from_rows, normalize_project_credits
from studio_vault.core.release_and_mixes import is_signed_status, should_allow_lookup_release_date
from studio_vault.core.store_connectors import (
    KeychainSecrets, clean_search_title, expand_smart_link_urls, fetch_bandcamp_catalog_index,
    fetch_soundcloud_catalog_index, infer_profile_urls, normalize_links_dict,
    query_apple_and_deezer, query_discogs_mb_traxsource, query_spotify_track, titles_match_strict,
)
from studio_vault.storage.json_sync import ProjectJsonSync

logger = logging.getLogger("studio_vault.core.enricher")
_REWORK_TYPES = frozenset({"remix", "bootleg", "edit"})
_DIRECT_HOSTS = ("bandcamp.com", "beatport.com", "traxsource.com", "music.apple.com", "open.spotify.com")
_META_KEYS = ("album", "label", "catalog_number", "isrc", "upc", "artwork_url")


def classify_release_bucket(project_type: str | None) -> str:
    """Group project_type into 'original', 'remix', or 'bootleg'."""
    pt = str(project_type or "original").strip().lower()
    return "bootleg" if pt in ("bootleg", "edit") else ("remix" if pt == "remix" else "original")


def _sanitize_payload(value: Any) -> Any:
    if isinstance(value, str):
        return value if value.startswith(("http://", "https://")) else sanitize_tilde(value)
    if isinstance(value, dict):
        return {str(k): _sanitize_payload(v) for k, v in value.items()}
    return [_sanitize_payload(x) for x in value] if isinstance(value, list) else value


def _build_studio_context(storage: Any, skill_bridge: Any, row: Mapping[str, Any], artist_arg: str | None) -> tuple[str, tuple[str, ...], str, str, str]:
    settings = skill_bridge.settings() if skill_bridge is not None else AppSettings()
    prim = str(settings.primary_artist or "").strip()
    if not prim and storage is not None and hasattr(storage, "list_raw_project_rows"):
        prim = infer_primary_artist_from_rows(storage.list_raw_project_rows())
    aliases = tuple(str(a).strip() for a in (settings.primary_artist_aliases or ()) if a and str(a).strip())
    norm = normalize_project_credits(row, prim, aliases)
    ptype, exp_art = str(row.get("project_type") or "original").strip().lower(), str(artist_arg or "").strip()
    studio_primary = exp_art or prim or (norm.remixer if ptype in _REWORK_TYPES else norm.artist) or ""
    if studio_primary.lower() == "unknown artist":
        studio_primary = prim or ""
    extra = [exp_art] if exp_art and exp_art.lower() != studio_primary.lower() else []
    display_artist = exp_art or (norm.remixer if ptype in _REWORK_TYPES else norm.artist) or studio_primary
    return studio_primary, tuple(dict.fromkeys([*aliases, *extra])), (norm.artist or ""), ptype, display_artist


def _best_match(items: Sequence[Mapping[str, Any]], clean_title: str, raw_title: str) -> dict[str, Any] | None:
    return next((dict(it) for it in items if titles_match_strict(clean_title, str(it.get("title") or "")) or titles_match_strict(raw_title, str(it.get("title") or ""))), None)


def _gather_multi_store(
    storage: Any, skill_bridge: Any, query_title: str, clean_title: str,
    studio_primary: str, match_aliases: Sequence[str], orig_artist: str, ptype: str,
    existing_links: Mapping[str, str | None], catalog_caches: Mapping[str, Any] | None, include_traxsource: bool,
) -> dict[str, Any]:
    tl = skill_bridge.get_lib("track_lookup") if skill_bridge is not None else None
    if tl is not None and callable(getattr(tl, "lookup_track_info", None)) and not (hasattr(tl, "search_discogs") or hasattr(tl, "search_musicbrainz")):
        raw = dict(tl.lookup_track_info(query_title, studio_primary or orig_artist or "Unknown Artist"))
        return {
            "found": bool(raw.get("found")), **{k: raw.get(k) for k in _META_KEYS},
            "catalog_date": raw.get("release_date"), "artist_date": None,
            "links": dict(raw.get("links") or {}), "sources": list(raw.get("sources") or ()),
            "suggested_smart_link": None, "song_link_url": None,
        }

    settings = skill_bridge.settings() if skill_bridge is not None else AppSettings()
    sc_url, bc_urls = infer_profile_urls(storage, settings)
    sc_idx = catalog_caches.get("soundcloud") if (catalog_caches and "soundcloud" in catalog_caches) else (fetch_soundcloud_catalog_index(sc_url) if sc_url else [])
    bc_idx = catalog_caches.get("bandcamp") if (catalog_caches and "bandcamp" in catalog_caches) else (fetch_bandcamp_catalog_index(bc_urls) if bc_urls else [])

    sources: list[str] = []
    links: dict[str, str | None] = {}
    meta: dict[str, Any] = {k: None for k in _META_KEYS}
    catalog_date: str | None = None
    artist_date: str | None = None
    sc_promo: str | None = None
    song_link_url: str | None = None

    def _merge(chunk: Mapping[str, Any], *, is_catalog: bool = True) -> None:
        nonlocal catalog_date
        for s in (chunk.get("sources") or ()):
            if s and s not in sources:
                sources.append(str(s))
        for lk, lv in (chunk.get("links") or {}).items():
            if lv and not links.get(lk):
                links[lk] = lv
        for direct_k in ("apple_music", "spotify", "soundcloud", "bandcamp"):
            if chunk.get(direct_k) and not links.get(direct_k):
                links[direct_k] = chunk[direct_k]
        for k in _META_KEYS:
            if chunk.get(k) and not meta[k]:
                meta[k] = chunk[k]
        if is_catalog and chunk.get("release_date") and not catalog_date:
            catalog_date = str(chunk["release_date"])

    if sc_hit := _best_match(sc_idx or (), clean_title, query_title):
        _merge({**sc_hit, "sources": ["SoundCloud"]}, is_catalog=False)
        artist_date = sc_hit.get("release_date") or artist_date
        if pur := sc_hit.get("purchase_url"):
            try:
                host = url_parse.urlsplit(pur).netloc.lower()
            except ValueError:
                host = ""
            if "bandcamp.com" in host:
                links.setdefault("bandcamp", pur.split("?", 1)[0])
            elif "beatport.com" in host:
                links.setdefault("beatport", pur.split("?", 1)[0])
            elif not any(h in host for h in _DIRECT_HOSTS):
                sc_promo = pur

    if bc_hit := _best_match(bc_idx or (), clean_title, query_title):
        _merge({**bc_hit, "sources": ["Bandcamp"]}, is_catalog=False)
        if bc_hit.get("album"):
            meta["album"] = bc_hit["album"]
        artist_date = bc_hit.get("release_date") or artist_date

    if studio_primary or match_aliases:
        term = f"{orig_artist} {clean_title} {studio_primary}".strip() if (ptype in _REWORK_TYPES and orig_artist and orig_artist.lower() != studio_primary.lower()) else f"{studio_primary} {clean_title}".strip()
        ad = query_apple_and_deezer(term, clean_title, studio_primary, match_aliases, check_songlink=True)
        _merge(ad)
        song_link_url = ad.get("song_link_url")
        if KeychainSecrets.credentials_status()["spotify_configured"] and (not links.get("spotify") or not meta["isrc"] or not meta["upc"]):
            if sp := query_spotify_track(clean_title, studio_primary, match_aliases, isrc=meta["isrc"]):
                _merge(sp)
        if mb_tx := query_discogs_mb_traxsource(skill_bridge, clean_title, studio_primary, match_aliases, include_traxsource=include_traxsource):
            _merge(mb_tx)

    suggested_smart_link = sc_promo or song_link_url
    for sl_cand in dict.fromkeys(u for u in (sc_promo, existing_links.get("smart_link")) if u and u != song_link_url):
        for lk, lv in expand_smart_link_urls(sl_cand).items():
            if lv and not links.get(lk):
                links[lk] = lv

    found = bool(sources or any(links.values()) or any(meta.values()) or catalog_date or artist_date)
    return {"found": found, **meta, "catalog_date": catalog_date, "artist_date": artist_date, "links": links, "sources": sources, "suggested_smart_link": suggested_smart_link, "song_link_url": song_link_url}


def _resolve_release_date(status: str, ptype: str, cat_dt: str | None, art_dt: str | None) -> tuple[str | None, str | None, str | None]:
    allow_date, skip_reason = should_allow_lookup_release_date(status, ptype)
    if not is_signed_status(status):
        return (None, cat_dt or art_dt, "Unsigned track") if (cat_dt or art_dt) else (None, None, None)
    if not allow_date:
        if art_dt:
            msg = "Bootleg/Edit commercial catalog date ignored (artist-direct date kept)" if (cat_dt and cat_dt != art_dt) else None
            return art_dt, (cat_dt if msg else None), msg
        return (None, cat_dt, skip_reason or "Bootleg/Edit catalog date ignored") if cat_dt else (None, None, None)
    return (cat_dt or art_dt), None, None


def enrich_single_project(
    storage: Any, skill_bridge: Any, project_id: str, *, title: str | None = None, artist: str | None = None,
    apply: bool = False, download_cover: bool = False, fill_smart_link: bool = False,
    overwrite_existing: bool = False, lookup_service: Any = None,
    catalog_caches: dict[str, Any] | None = None, include_traxsource: bool = True,
) -> dict[str, Any]:
    """Enrich a single project across streaming/catalog stores, respecting signed/bootleg date rules."""
    if (row := storage.get_project_row(project_id)) is None:
        raise KeyError(f"Project not found: {project_id}")
    if not (query_title := str(title or row.get("title") or "").strip()):
        raise ValueError("Track title is required for online lookup.")
    clean_title = clean_search_title(query_title)
    studio_primary, match_aliases, orig_artist, ptype, display_artist = _build_studio_context(storage, skill_bridge, row, artist)
    existing_rel = dict(row.get("release") or {})
    existing_links = normalize_links_dict(existing_rel.get("links"))

    g = _gather_multi_store(storage, skill_bridge, query_title, clean_title, studio_primary, match_aliases, orig_artist, ptype, existing_links, catalog_caches, include_traxsource)
    if g.get("label") and skill_bridge is not None:
        g["label"] = skill_bridge.normalize_label(str(g["label"]))

    eff_date, blocked_date, skip_msg = _resolve_release_date(str(row.get("status") or "spark"), ptype, g.get("catalog_date"), g.get("artist_date"))
    cand_fields = {"label": g.get("label"), "release_date": eff_date, "catalog_number": g.get("catalog_number"), "isrc": g.get("isrc"), "upc": g.get("upc"), "album": g.get("album")}
    new_fields = {fk: fv for fk, fv in cand_fields.items() if fv and (overwrite_existing or not existing_rel.get(fk)) and str(fv).strip() != str(existing_rel.get(fk) or "").strip()}
    norm_found = normalize_links_dict(g.get("links"))
    suggested_smart = g.get("suggested_smart_link")
    new_links: dict[str, str] = {}
    for lk, lv in norm_found.items():
        if lk == "smart_link":
            cand_sl = lv or (suggested_smart if fill_smart_link else None)
            if cand_sl and (fill_smart_link or overwrite_existing) and (overwrite_existing or not existing_links.get("smart_link")) and cand_sl != existing_links.get("smart_link"):
                new_links["smart_link"] = cand_sl
        elif lv and (overwrite_existing or not existing_links.get(lk)) and lv != existing_links.get(lk):
            new_links[lk] = lv

    art_url = g.get("artwork_url")
    has_art = bool((row.get("artwork") or {}).get("file")) if isinstance(row.get("artwork"), dict) else False
    new_art = bool(isinstance(art_url, str) and art_url.startswith(("http://", "https://")) and (overwrite_existing or not has_art))

    applied, artwork_rel = False, None
    if apply and (g.get("found") or new_fields or new_links or (download_cover and new_art)):
        if download_cover and new_art and lookup_service is not None and isinstance(art_url, str):
            try:
                artwork_rel = lookup_service.set_project_artwork(project_id, art_url).get("artwork_file")
            except (OSError, RuntimeError, ValueError) as exc:
                logger.warning("Artwork download skipped for %s: %s", project_id, exc)
        if new_fields or new_links or (isinstance(existing_rel.get("links"), dict) and "hypeddit" in existing_rel["links"]):
            def _mutate(payload: dict[str, Any]) -> None:
                rel = dict(payload["release"]) if isinstance(payload.get("release"), dict) else {}
                rel.update(new_fields)
                raw_l = dict(rel.get("links") or {})
                if (leg_hy := raw_l.pop("hypeddit", None)) and not raw_l.get("smart_link"):
                    raw_l["smart_link"] = leg_hy
                rel["links"] = {**normalize_links_dict(raw_l), **new_links}
                payload["release"] = rel

            srcs = ", ".join(g.get("sources") or ()) or "Catalog"
            ProjectJsonSync.write_project_json(storage, project_id, mutator_fn=_mutate, status_note=f"Online metadata applied ({srcs})")
        applied = bool(new_fields or new_links or artwork_rel)

    res: dict[str, Any] = {
        "found": bool(g.get("found")), "project_id": project_id, "title": query_title, "artist": display_artist,
        "bucket": classify_release_bucket(ptype), **cand_fields, "artwork_url": art_url, "links": norm_found,
        "existing_label": existing_rel.get("label"), "existing_release_date": existing_rel.get("release_date"),
        "sources": list(g.get("sources") or ()), "new_fields": new_fields, "new_links": new_links,
        "suggested_smart_link": suggested_smart, "song_link_url": g.get("song_link_url"),
        "missing_smart_link": bool(suggested_smart and not existing_links.get("smart_link")),
        "new_artwork_available": new_art, "applied": applied,
    }
    if skip_msg:
        res["catalog_release_date"], res["release_date_skipped_reason"] = blocked_date, skip_msg
    if artwork_rel:
        res["bundled_artwork"] = sanitize_tilde(artwork_rel)
    return _sanitize_payload(res)


def expand_and_apply_smart_link(storage: Any, git_queue: Any, project_id: str, smart_url: str, apply: bool = False) -> dict[str, Any]:
    """Expand a Smart Link / promo landing page into direct store URLs and optionally save missing links."""
    if storage.get_project_row(project_id) is None:
        raise KeyError(f"Project not found: {project_id}")
    clean_url = str(smart_url or "").strip()
    parsed = url_parse.urlsplit(clean_url)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise ValueError("A valid http(s) Smart Link URL is required.")
    extracted = expand_smart_link_urls(clean_url)
    if apply:
        def _mutate(payload: dict[str, Any]) -> None:
            rel = dict(payload["release"]) if isinstance(payload.get("release"), dict) else {}
            raw_l = dict(rel.get("links") or {})
            raw_l.pop("hypeddit", None)
            links = normalize_links_dict(raw_l)
            links["smart_link"] = clean_url
            for lk, lv in extracted.items():
                if lk in links and lv and not links.get(lk):
                    links[lk] = lv
            rel["links"] = links
            payload["release"] = rel

        ProjectJsonSync.write_project_json(storage, project_id, mutator_fn=_mutate, status_note="Expanded smart link store URLs")
        if git_queue is not None:
            git_queue.schedule(project_id, "expanded smart link store URLs")
    return {"ok": True, "project_id": project_id, "smart_url": clean_url, "extracted_links": extracted, "applied": bool(apply)}


def batch_enrich_released_projects(
    storage: Any, skill_bridge: Any, git_queue: Any, lookup_service: Any, *,
    dry_run: bool = True, include_unreleased: bool = False, project_ids: Sequence[str] | None = None,
    download_artwork: bool = True, fill_smart_link: bool = False, overwrite_existing: bool = False,
) -> dict[str, Any]:
    """Run parallel multi-store enrichment across signed/released projects grouped into 3 buckets."""
    allowed = {"signed/released", "signed/unreleased"} if include_unreleased else {"signed/released"}
    id_filter = set(project_ids) if project_ids is not None else None
    targets = [r for r in storage.list_raw_project_rows() if str(r.get("status") or "").strip().lower() in allowed and (id_filter is None or r["project_id"] in id_filter)]
    settings = skill_bridge.settings() if skill_bridge is not None else AppSettings()
    sc_url, bc_urls = infer_profile_urls(storage, settings)
    caches = {"soundcloud": fetch_soundcloud_catalog_index(sc_url) if sc_url else [], "bandcamp": fetch_bandcamp_catalog_index(bc_urls) if bc_urls else []}

    def _run_one(row: Mapping[str, Any]) -> dict[str, Any]:
        pid = str(row["project_id"])
        try:
            return enrich_single_project(
                storage, skill_bridge, pid, apply=not dry_run, download_cover=bool(download_artwork and not dry_run),
                fill_smart_link=fill_smart_link, overwrite_existing=overwrite_existing, lookup_service=lookup_service,
                catalog_caches=caches, include_traxsource=False,
            )
        except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError, subprocess.SubprocessError, url_err.URLError, http.client.HTTPException, RuntimeError) as exc:
            logger.warning("Batch enrich failed for %s: %s", pid, exc)
            return {"project_id": pid, "title": str(row.get("title") or ""), "bucket": classify_release_bucket(row.get("project_type")), "found": False, "error": sanitize_tilde(str(exc)), "new_fields": {}, "new_links": {}, "new_artwork_available": False, "applied": False}

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(_run_one, targets))

    buckets: dict[str, list[dict[str, Any]]] = {"original": [], "remix": [], "bootleg": []}
    updated_count = 0
    for res in results:
        buckets.setdefault(str(res.get("bucket") or "original"), []).append(res)
        if not dry_run and res.get("applied"):
            updated_count += 1
            if git_queue is not None:
                git_queue.schedule(str(res["project_id"]), "batch release enrichment")
    for b_list in buckets.values():
        b_list.sort(key=lambda it: (not bool(it.get("new_fields") or it.get("new_links") or it.get("new_artwork_available") or it.get("suggested_smart_link")), str(it.get("title") or "").lower()))
    return {
        "ok": True, "dry_run": bool(dry_run), "include_unreleased": bool(include_unreleased),
        "credentials": KeychainSecrets.credentials_status(),
        "total_scanned": len(targets), "matched_count": sum(1 for r in results if r.get("found")),
        "actionable_count": sum(1 for r in results if r.get("new_fields") or r.get("new_links") or r.get("new_artwork_available")),
        "updated_count": updated_count, "buckets": buckets, "bucket_counts": {k: len(v) for k, v in buckets.items()}, "results": results,
    }
