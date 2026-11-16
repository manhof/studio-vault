"""Multi-store release enrichment, Smart-Link expansion, polluted-link repair, and batch lookup."""

from __future__ import annotations

import http.client, json, logging, subprocess, threading
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any
from urllib import error as url_err, parse as url_parse
from studio_vault.config.paths import sanitize_tilde
from studio_vault.config.settings import AppSettings
from studio_vault.core.credit_normalizer import infer_primary_artist_from_rows, normalize_project_credits
from studio_vault.core.release_and_mixes import is_signed_status, should_allow_lookup_release_date
from studio_vault.core.store_connectors import KeychainSecrets, _match_artist_or_remix, clean_search_title, clean_store_url, expand_smart_link_urls, fetch_bandcamp_catalog_index, fetch_soundcloud_catalog_index, infer_profile_urls, inspect_bandcamp_release_url, is_polluted_store_link, normalize_links_dict, query_apple_and_deezer, query_discogs_mb_traxsource, query_spotify_track, titles_match_strict
from studio_vault.storage.json_sync import ProjectJsonSync

logger = logging.getLogger("studio_vault.core.enricher")
_REWORK_TYPES = frozenset({"remix", "bootleg", "edit"})
_DIRECT_HOSTS = ("bandcamp.com", "beatport.com", "traxsource.com", "music.apple.com", "open.spotify.com")
_PURCHASE_STORES = (("bandcamp.com", "bandcamp"), ("beatport.com", "beatport"), ("traxsource.com", "traxsource"), ("open.spotify.com", "spotify"))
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
    prim = str(settings.primary_artist or "").strip() or (infer_primary_artist_from_rows(storage.list_raw_project_rows()) if storage is not None and hasattr(storage, "list_raw_project_rows") else "")
    aliases = tuple(str(a).strip() for a in (settings.primary_artist_aliases or ()) if a and str(a).strip())
    norm = normalize_project_credits(row, prim, aliases)
    ptype, exp_art = str(row.get("project_type") or "original").strip().lower(), str(artist_arg or "").strip()
    studio_primary = exp_art or prim or (norm.remixer if ptype in _REWORK_TYPES else norm.artist) or ""
    if studio_primary.lower() == "unknown artist":
        studio_primary = prim or ""
    extra = [exp_art] if exp_art and exp_art.lower() != studio_primary.lower() else []
    display_artist = exp_art or (norm.remixer if ptype in _REWORK_TYPES else norm.artist) or studio_primary
    return studio_primary, tuple(dict.fromkeys([*aliases, *extra])), (norm.artist or ""), ptype, display_artist

def _best_match(items: Sequence[Mapping[str, Any]], clean_title: str, raw_title: str, primary_artist: str = "", aliases: Sequence[str] = ()) -> dict[str, Any] | None:
    hits = [dict(it) for it in items if titles_match_strict(clean_title, str(it.get("title") or "")) or titles_match_strict(raw_title, str(it.get("title") or ""))]
    if not hits:
        return None
    if primary_artist or aliases:
        if art_hit := next((h for h in hits if _match_artist_or_remix(str(h.get("artist") or ""), str(h.get("title") or ""), primary_artist, aliases)), None):
            return art_hit
    return hits[0]

def _cancelled(ev: threading.Event | None) -> bool:
    return bool(ev is not None and ev.is_set())

def _emit_prog(cb: Callable[[dict[str, Any]], None] | None, payload: dict[str, Any]) -> None:
    if callable(cb):
        cb(payload)

def _gather_multi_store(
    storage: Any, skill_bridge: Any, query_title: str, clean_title: str,
    studio_primary: str, match_aliases: Sequence[str], orig_artist: str, ptype: str,
    existing_rel: Mapping[str, Any], existing_links: Mapping[str, str | None],
    catalog_caches: Mapping[str, Any] | None, include_traxsource: bool,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    tl = skill_bridge.get_lib("track_lookup") if skill_bridge is not None else None
    if tl is not None and callable(getattr(tl, "lookup_track_info", None)) and not (hasattr(tl, "search_discogs") or hasattr(tl, "search_musicbrainz")):
        raw = dict(tl.lookup_track_info(query_title, studio_primary or orig_artist or "Unknown Artist"))
        return {"found": bool(raw.get("found")), **{k: raw.get(k) for k in _META_KEYS}, "catalog_date": raw.get("release_date"), "artist_date": None, "links": dict(raw.get("links") or {}), "sources": list(raw.get("sources") or ()), "suggested_smart_link": None, "song_link_url": None, "bc_album_confirmed": False}
    settings = skill_bridge.settings() if skill_bridge is not None else AppSettings()
    sc_url, bc_urls = infer_profile_urls(storage, settings)
    sc_idx = catalog_caches.get("soundcloud") if (catalog_caches and "soundcloud" in catalog_caches) else (fetch_soundcloud_catalog_index(sc_url) if sc_url else [])
    bc_idx = catalog_caches.get("bandcamp") if (catalog_caches and "bandcamp" in catalog_caches) else (fetch_bandcamp_catalog_index(bc_urls, target_hints=[query_title, str(existing_rel.get("album") or "")]) if bc_urls else [])
    sources: list[str] = []
    links: dict[str, str | None] = {}
    meta: dict[str, Any] = {k: None for k in _META_KEYS}
    catalog_date, artist_date, sc_promo, song_link_url, bc_album_confirmed = None, None, None, None, False

    def _merge(chunk: Mapping[str, Any], *, is_catalog: bool = True) -> None:
        nonlocal catalog_date
        sources.extend(str(s) for s in dict.fromkeys(chunk.get("sources") or ()) if s and str(s) not in sources)
        for dk in ("apple_music", "spotify", "soundcloud", "bandcamp"):
            if chunk.get(dk) and not links.get(dk):
                links[dk] = clean_store_url(dk, str(chunk[dk]))
        links.update({lk: clean_store_url(lk, str(lv)) for lk, lv in (chunk.get("links") or {}).items() if lv and not links.get(lk)})
        meta.update({k: chunk[k] for k in _META_KEYS if chunk.get(k) and not meta[k]})
        catalog_date = str(chunk["release_date"]) if (is_catalog and chunk.get("release_date") and not catalog_date) else catalog_date

    if sc_hit := _best_match(sc_idx or (), clean_title, query_title, studio_primary, match_aliases):
        _merge({**sc_hit, "sources": ["SoundCloud"]}, is_catalog=False)
        links.update({elk: clean_store_url(elk, str(elv)) for elk, elv in (sc_hit.get("embedded_links") or {}).items() if elv and not links.get(elk)})
        artist_date = sc_hit.get("release_date") or artist_date
        if pur := sc_hit.get("purchase_url"):
            try:
                host = url_parse.urlsplit(pur).netloc.lower()
            except ValueError:
                host = ""
            if sk := next((store_k for dom, store_k in _PURCHASE_STORES if dom in host), None):
                links.setdefault(sk, clean_store_url(sk, pur) if sk == "spotify" else pur.split("?", 1)[0])
            elif not any(h in host for h in _DIRECT_HOSTS):
                sc_promo = pur
    if bc_hit := _best_match(bc_idx or (), clean_title, query_title, studio_primary, match_aliases):
        _merge({**bc_hit, "sources": ["Bandcamp"]}, is_catalog=False)
        meta["album"] = bc_hit.get("album") or meta["album"]
        artist_date = bc_hit.get("release_date") or artist_date
    if (ex_bc := existing_links.get("bandcamp")) and "/album/" in ex_bc and not _cancelled(cancel_event):
        if bc_insp := inspect_bandcamp_release_url(ex_bc, clean_title, studio_primary, match_aliases):
            bc_album_confirmed = True
            if bc_insp.get("bandcamp") and ("/track/" in str(bc_insp["bandcamp"]) or not links.get("bandcamp")):
                links["bandcamp"] = str(bc_insp["bandcamp"])
            _merge({**bc_insp, "sources": ["Bandcamp"]}, is_catalog=False)
            artist_date = bc_insp.get("release_date") or artist_date
    ex_isrc = str(existing_rel.get("isrc") or "").strip() or None
    if (studio_primary or match_aliases) and not _cancelled(cancel_event):
        term = f"{orig_artist} {clean_title} {studio_primary}".strip() if (ptype in _REWORK_TYPES and orig_artist and orig_artist.lower() != studio_primary.lower()) else f"{studio_primary} {clean_title}".strip()
        ad = query_apple_and_deezer(term, clean_title, studio_primary, match_aliases, check_songlink=True, album_hint=existing_rel.get("album"), existing_isrc=ex_isrc)
        _merge(ad); song_link_url = ad.get("song_link_url")
        if not _cancelled(cancel_event) and KeychainSecrets.credentials_status()["spotify_configured"] and (not links.get("spotify") or is_polluted_store_link("spotify", links.get("spotify"), clean_title, studio_primary, match_aliases) or not meta["isrc"] or not meta["upc"]):
            if sp := query_spotify_track(clean_title, studio_primary, match_aliases, isrc=meta["isrc"] or ex_isrc):
                _merge(sp)
        if not _cancelled(cancel_event) and (mb_tx := query_discogs_mb_traxsource(skill_bridge, clean_title, studio_primary, match_aliases, include_traxsource=include_traxsource, isrc=meta["isrc"] or ex_isrc)):
            _merge(mb_tx)
    suggested_smart_link = sc_promo or song_link_url
    for sl_cand in dict.fromkeys(u for u in (sc_promo, existing_links.get("smart_link")) if u and u != song_link_url):
        if _cancelled(cancel_event):
            break
        links.update({lk: clean_store_url(lk, lv) for lk, lv in expand_smart_link_urls(sl_cand).items() if lv and not links.get(lk)})
    found = bool(sources or any(links.values()) or any(meta.values()) or catalog_date or artist_date)
    return {"found": found, **meta, "catalog_date": catalog_date, "artist_date": artist_date, "links": links, "sources": sources, "suggested_smart_link": suggested_smart_link, "song_link_url": song_link_url, "bc_album_confirmed": bc_album_confirmed}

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

def _compute_link_diff(
    norm_found: Mapping[str, str | None], existing_links: Mapping[str, str | None], raw_links: Mapping[str, Any],
    suggested_smart: str | None, clean_title: str, studio_primary: str, match_aliases: Sequence[str], eff_album: str,
    *, fill_smart_link: bool, overwrite_existing: bool, repair_polluted: bool, bc_album_confirmed: bool,
) -> tuple[dict[str, str], list[str], list[str]]:
    new_links: dict[str, str] = {}
    repaired, cleared = [], []
    for lk, lv in norm_found.items():
        if lk == "smart_link":
            cand_sl = lv or (suggested_smart if fill_smart_link else None)
            if cand_sl and (fill_smart_link or overwrite_existing) and (overwrite_existing or not existing_links.get("smart_link")) and cand_sl != existing_links.get("smart_link"):
                new_links["smart_link"] = cand_sl
            continue
        cur_val, raw_val = existing_links.get(lk), str(raw_links.get(lk) or "").strip() or None
        bc_ok = lk == "bandcamp" and bc_album_confirmed
        cur_bad = bool(repair_polluted and cur_val and not bc_ok and is_polluted_store_link(lk, cur_val, clean_title, studio_primary, match_aliases, eff_album))
        raw_bad = bool(repair_polluted and raw_val and not bc_ok and is_polluted_store_link(lk, raw_val, clean_title, studio_primary, match_aliases, eff_album))
        cand_clean = lv if (lv and not is_polluted_store_link(lk, lv, clean_title, studio_primary, match_aliases, eff_album)) else None
        if cur_bad:
            if cand_clean:
                new_links[lk] = cand_clean; repaired.append(lk)
            else:
                cleared.append(lk)
        elif raw_bad:
            if cand_clean and cand_clean != cur_val:
                new_links[lk] = cand_clean; repaired.append(lk)
            elif cur_val and cur_val != raw_val:
                new_links[lk] = cur_val; repaired.append(lk)
        elif (lk == "bandcamp" and cur_val and "/album/" in cur_val and cand_clean and "/track/" in cand_clean and cand_clean != cur_val) or (cand_clean and (overwrite_existing or not cur_val) and cand_clean != cur_val):
            new_links[lk] = cand_clean
    return new_links, repaired, cleared

def enrich_single_project(
    storage: Any, skill_bridge: Any, project_id: str, *, title: str | None = None, artist: str | None = None,
    apply: bool = False, download_cover: bool = False, fill_smart_link: bool = False,
    overwrite_existing: bool = False, repair_polluted: bool = True, lookup_service: Any = None,
    catalog_caches: dict[str, Any] | None = None, include_traxsource: bool = True,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    """Enrich a single project across stores, repairing/clearing polluted links when enabled."""
    if (row := storage.get_project_row(project_id)) is None:
        raise KeyError(f"Project not found: {project_id}")
    if not (query_title := str(title or row.get("title") or "").strip()):
        raise ValueError("Track title is required for online lookup.")
    clean_title = clean_search_title(query_title)
    studio_primary, match_aliases, orig_artist, ptype, display_artist = _build_studio_context(storage, skill_bridge, row, artist)
    existing_rel = dict(row.get("release") or {})
    raw_links = dict(existing_rel.get("links") or {}) if isinstance(existing_rel.get("links"), dict) else {}
    existing_links = normalize_links_dict(raw_links)
    g = _gather_multi_store(storage, skill_bridge, query_title, clean_title, studio_primary, match_aliases, orig_artist, ptype, existing_rel, existing_links, catalog_caches, include_traxsource, cancel_event)
    if g.get("label") and skill_bridge is not None:
        g["label"] = skill_bridge.normalize_label(str(g["label"]))
    eff_date, blocked_date, skip_msg = _resolve_release_date(str(row.get("status") or "spark"), ptype, g.get("catalog_date"), g.get("artist_date"))
    cand_fields = {"label": g.get("label"), "release_date": eff_date, "catalog_number": g.get("catalog_number"), "isrc": g.get("isrc"), "upc": g.get("upc"), "album": g.get("album")}
    new_fields = {fk: fv for fk, fv in cand_fields.items() if fv and (overwrite_existing or not existing_rel.get(fk)) and str(fv).strip() != str(existing_rel.get(fk) or "").strip()}
    norm_found, suggested_smart = normalize_links_dict(g.get("links")), g.get("suggested_smart_link")
    new_links, repaired_links, cleared_links = _compute_link_diff(
        norm_found, existing_links, raw_links, suggested_smart, clean_title, studio_primary, match_aliases,
        str(existing_rel.get("album") or g.get("album") or "").strip(), fill_smart_link=fill_smart_link,
        overwrite_existing=overwrite_existing, repair_polluted=repair_polluted, bc_album_confirmed=bool(g.get("bc_album_confirmed")),
    )
    art_url = g.get("artwork_url")
    has_art = bool((row.get("artwork") or {}).get("file")) if isinstance(row.get("artwork"), dict) else False
    new_art = bool(isinstance(art_url, str) and art_url.startswith(("http://", "https://")) and (overwrite_existing or not has_art))
    applied, artwork_rel = False, None
    if apply and (g.get("found") or new_fields or new_links or cleared_links or (download_cover and new_art)):
        if download_cover and new_art and lookup_service is not None and isinstance(art_url, str):
            try:
                artwork_rel = lookup_service.set_project_artwork(project_id, art_url).get("artwork_file")
            except (OSError, http.client.HTTPException, RuntimeError, ValueError) as exc:
                logger.warning("Artwork download skipped for %s: %s", project_id, exc)
        if new_fields or new_links or cleared_links or ("hypeddit" in raw_links):
            def _mutate(payload: dict[str, Any]) -> None:
                rel = dict(payload["release"]) if isinstance(payload.get("release"), dict) else {}
                rel.update(new_fields)
                raw_l = dict(rel.get("links") or {})
                if (leg_hy := raw_l.pop("hypeddit", None)) and not raw_l.get("smart_link"):
                    raw_l["smart_link"] = leg_hy
                rel["links"] = {**normalize_links_dict(raw_l), **new_links, **{ck: None for ck in cleared_links}}
                payload["release"] = rel
            ProjectJsonSync.write_project_json(storage, project_id, mutator_fn=_mutate, status_note=f"Online metadata applied ({', '.join(g.get('sources') or ()) or 'Catalog'})")
        applied = bool(new_fields or new_links or cleared_links or artwork_rel)
    res: dict[str, Any] = {
        "found": bool(g.get("found")), "project_id": project_id, "title": query_title, "artist": display_artist,
        "bucket": classify_release_bucket(ptype), **cand_fields, "artwork_url": art_url, "links": norm_found,
        "existing_label": existing_rel.get("label"), "existing_release_date": existing_rel.get("release_date"),
        "sources": list(g.get("sources") or ()), "new_fields": new_fields, "new_links": new_links,
        "repaired_links": repaired_links, "cleared_links": cleared_links, "suggested_smart_link": suggested_smart,
        "song_link_url": g.get("song_link_url"), "missing_smart_link": bool(suggested_smart and not existing_links.get("smart_link")),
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
    clean_url, parsed = str(smart_url or "").strip(), url_parse.urlsplit(str(smart_url or "").strip())
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise ValueError("A valid http(s) Smart Link URL is required.")
    extracted = expand_smart_link_urls(clean_url)
    if apply:
        def _mutate(payload: dict[str, Any]) -> None:
            rel = dict(payload["release"]) if isinstance(payload.get("release"), dict) else {}
            raw_l = dict(rel.get("links") or {}); raw_l.pop("hypeddit", None)
            links = normalize_links_dict(raw_l); links["smart_link"] = clean_url
            links.update({lk: lv for lk, lv in extracted.items() if lk in links and lv and not links.get(lk)})
            rel["links"] = links; payload["release"] = rel
        ProjectJsonSync.write_project_json(storage, project_id, mutator_fn=_mutate, status_note="Expanded smart link store URLs")
        if git_queue is not None:
            git_queue.schedule(project_id, "expanded smart link store URLs")
    return {"ok": True, "project_id": project_id, "smart_url": clean_url, "extracted_links": extracted, "applied": bool(apply)}

def batch_enrich_released_projects(
    storage: Any, skill_bridge: Any, git_queue: Any, lookup_service: Any, *,
    dry_run: bool = True, include_unreleased: bool = False, project_ids: Sequence[str] | None = None,
    download_artwork: bool = True, fill_smart_link: bool = False, overwrite_existing: bool = False,
    repair_polluted: bool = True, progress_cb: Callable[[dict[str, Any]], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    """Run parallel multi-store enrichment across signed/released projects with progress and cancellation."""
    allowed = {"signed/released", "signed/unreleased"} if include_unreleased else {"signed/released"}
    id_filter = set(project_ids) if project_ids is not None else None
    targets = [r for r in storage.list_raw_project_rows() if str(r.get("status") or "").strip().lower() in allowed and (id_filter is None or r["project_id"] in id_filter)]
    sc_url, bc_urls = infer_profile_urls(storage, skill_bridge.settings() if skill_bridge is not None else AppSettings())
    total = len(targets)
    target_hints = list(dict.fromkeys(s for r in targets for s in (str(r.get("title") or "").strip(), str((r.get("release") or {}).get("album") or "").strip() if isinstance(r.get("release"), dict) else "") if s))
    _emit_prog(progress_cb, {"phase": "indexing", "completed": 0, "total": total, "current_title": "", "current_step": "Indexing SoundCloud & Bandcamp catalogs..."})
    sc_idx = fetch_soundcloud_catalog_index(sc_url, progress_cb=lambda m: _emit_prog(progress_cb, {"phase": "indexing", "completed": 0, "total": total, "current_title": "", "current_step": m})) if (sc_url and not _cancelled(cancel_event)) else []
    bc_idx = fetch_bandcamp_catalog_index(bc_urls, target_hints=target_hints, progress_cb=lambda m: _emit_prog(progress_cb, {"phase": "indexing", "completed": 0, "total": total, "current_title": "", "current_step": m})) if (bc_urls and not _cancelled(cancel_event)) else []
    caches = {"soundcloud": sc_idx, "bandcamp": bc_idx}

    def _run_one(row: Mapping[str, Any]) -> dict[str, Any] | None:
        if _cancelled(cancel_event):
            return None
        pid = str(row["project_id"])
        try:
            return enrich_single_project(storage, skill_bridge, pid, apply=not dry_run, download_cover=bool(download_artwork and not dry_run), fill_smart_link=fill_smart_link, overwrite_existing=overwrite_existing, repair_polluted=repair_polluted, lookup_service=lookup_service, catalog_caches=caches, include_traxsource=False, cancel_event=cancel_event)
        except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError, subprocess.SubprocessError, url_err.URLError, http.client.HTTPException, RuntimeError) as exc:
            logger.warning("Batch enrich failed for %s: %s", pid, exc)
            return {"project_id": pid, "title": str(row.get("title") or ""), "bucket": classify_release_bucket(row.get("project_type")), "found": False, "error": sanitize_tilde(str(exc)), "new_fields": {}, "new_links": {}, "repaired_links": [], "cleared_links": [], "new_artwork_available": False, "applied": False}

    ordered_results: dict[int, dict[str, Any]] = {}
    if targets and not _cancelled(cancel_event):
        pool = ThreadPoolExecutor(max_workers=4)
        try:
            futs = {pool.submit(_run_one, row): idx for idx, row in enumerate(targets)}
            done_n = 0
            for fut in as_completed(futs):
                if (res_one := fut.result()) is not None:
                    ordered_results[futs[fut]] = res_one; done_n += 1
                    _emit_prog(progress_cb, {"phase": "enriching", "completed": done_n, "total": total, "item": res_one, "current_title": str(res_one.get("title") or ""), "current_step": f"Checked '{res_one.get('title') or ''}'"})
                if _cancelled(cancel_event):
                    for p in futs:
                        p.cancel()
                    break
        finally:
            pool.shutdown(wait=not _cancelled(cancel_event), cancel_futures=True)

    results = [ordered_results[i] for i in sorted(ordered_results)]
    buckets: dict[str, list[dict[str, Any]]] = {"original": [], "remix": [], "bootleg": []}
    for res in results:
        buckets.setdefault(str(res.get("bucket") or "original"), []).append(res)
        if not dry_run and res.get("applied") and git_queue is not None:
            git_queue.schedule(str(res["project_id"]), "batch release enrichment")
    for b_list in buckets.values():
        b_list.sort(key=lambda it: (not bool(it.get("new_fields") or it.get("new_links") or it.get("cleared_links") or it.get("new_artwork_available") or it.get("suggested_smart_link")), str(it.get("title") or "").lower()))
    return {
        "ok": True, "dry_run": bool(dry_run), "include_unreleased": bool(include_unreleased), "cancelled": _cancelled(cancel_event),
        "credentials": KeychainSecrets.credentials_status(), "total_scanned": len(targets),
        "matched_count": sum(1 for r in results if r.get("found")),
        "actionable_count": sum(1 for r in results if r.get("new_fields") or r.get("new_links") or r.get("cleared_links") or r.get("new_artwork_available")),
        "updated_count": sum(1 for r in results if not dry_run and r.get("applied")), "buckets": buckets,
        "bucket_counts": {k: len(v) for k, v in buckets.items()}, "results": results,
    }
