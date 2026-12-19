"""Multi-store release enrichment, Songstats MCP, pollution audit/repair, and batch lookup."""

from __future__ import annotations

import http.client, json, logging, re, subprocess, threading
from collections.abc import Callable, Collection, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date
from typing import Any
from urllib import error as url_err, parse as url_parse
from studio_vault.config.paths import sanitize_tilde
from studio_vault.config.settings import AppSettings
from studio_vault.config.statuses import effective_released_statuses, effective_signed_statuses
from studio_vault.core.catalog_audit import BOOTLEG_TYPES, COMMERCIAL_LINK_KEYS, _extract_apple_id, audit_project_pollution, is_protected_artwork, prefetch_link_ownership_map
from studio_vault.core.credit_normalizer import infer_primary_artist_from_rows, normalize_project_credits
from studio_vault.core.release_and_mixes import is_signed_status, should_allow_lookup_release_date
from studio_vault.core.songstats_mcp import SongstatsMcpClient, is_songstats_configured
from studio_vault.core.songstats_rest import lookup_songstats_unified
from studio_vault.core.store_connectors import KeychainSecrets, _match_artist_or_remix, artist_matches_studio, clean_sc_track_title, clean_search_title, clean_store_url, expand_smart_link_urls, extract_soundcloud_links, fetch_bandcamp_catalog_index, fetch_soundcloud_catalog_index, infer_profile_urls, inspect_bandcamp_release_url, is_download_gate_url, is_polluted_store_link, normalize_links_dict, normalize_soundcloud_links, query_apple_and_deezer, query_discogs_mb_traxsource, query_spotify_track, titles_match_strict
from studio_vault.storage.json_sync import ProjectJsonSync

logger = logging.getLogger("studio_vault.core.enricher")
_REWORK_TYPES = frozenset({"remix", "bootleg", "edit"})
_DIRECT_HOSTS = ("bandcamp.com", "beatport.com", "traxsource.com", "music.apple.com", "open.spotify.com")
_PURCHASE_STORES = (("bandcamp.com", "bandcamp"), ("beatport.com", "beatport"), ("traxsource.com", "traxsource"), ("open.spotify.com", "spotify"))
_META_KEYS = ("album", "label", "catalog_number", "isrc", "upc", "artwork_url")
_SC_ART_RE = re.compile(r"-large\.(jpg|png)(?=$|\?)", re.I)

def classify_release_bucket(project_type: str | None) -> str:
    """Group project_type into 'original', 'remix', or 'bootleg'."""
    pt = str(project_type or "original").strip().lower()
    return "bootleg" if pt in ("bootleg", "edit") else ("remix" if pt == "remix" else "original")

def _sanitize_payload(value: Any) -> Any:
    if isinstance(value, str): return value if value.startswith(("http://", "https://")) else sanitize_tilde(value)
    if isinstance(value, dict): return {str(k): _sanitize_payload(v) for k, v in value.items()}
    return [_sanitize_payload(x) for x in value] if isinstance(value, list) else value

def _build_studio_context(storage: Any, skill_bridge: Any, row: Mapping[str, Any], artist_arg: str | None) -> tuple[str, tuple[str, ...], str, str, str]:
    settings = skill_bridge.settings() if skill_bridge is not None else AppSettings()
    prim = str(settings.primary_artist or "").strip() or (infer_primary_artist_from_rows(storage.list_raw_project_rows()) if storage is not None and hasattr(storage, "list_raw_project_rows") else "")
    aliases = tuple(str(a).strip() for a in (settings.primary_artist_aliases or ()) if a and str(a).strip())
    norm = normalize_project_credits(row, prim, aliases)
    ptype, exp_art = str(row.get("project_type") or "original").strip().lower(), str(artist_arg or "").strip()
    studio_primary = exp_art or prim or (norm.remixer if ptype in _REWORK_TYPES else norm.artist) or ""
    if studio_primary.lower() == "unknown artist": studio_primary = prim or ""
    extra = [exp_art] if exp_art and exp_art.lower() != studio_primary.lower() else []
    return studio_primary, tuple(dict.fromkeys([*aliases, *extra])), (norm.artist or ""), ptype, (exp_art or (norm.remixer if ptype in _REWORK_TYPES else norm.artist) or studio_primary)

def _best_match(items: Sequence[Mapping[str, Any]], clean_title: str, raw_title: str, primary_artist: str = "", aliases: Sequence[str] = ()) -> dict[str, Any] | None:
    hits = [dict(it) for it in items if titles_match_strict(clean_title, str(it.get("title") or "")) or titles_match_strict(raw_title, str(it.get("title") or ""))]
    if not hits: return None
    return next((h for h in hits if _match_artist_or_remix(str(h.get("artist") or ""), str(h.get("title") or ""), primary_artist, aliases)), None) if (primary_artist or aliases) else hits[0]

def _match_sc_catalog(
    sc_idx: Sequence[Mapping[str, Any]], clean_title: str, query_title: str, studio_primary: str = "",
    match_aliases: Sequence[str] = (), orig_artist: str = "", existing_label: str = "", existing_album: str = "", *, is_bootleg: bool = False,
) -> list[dict[str, Any]]:
    matched: list[tuple[tuple[int, int, int], dict[str, Any]]] = []
    has_art = bool(studio_primary or any(str(a or "").strip() for a in match_aliases))
    orig_ok = bool(orig_artist and orig_artist.strip().lower() not in ("", "unknown artist") and not artist_matches_studio(orig_artist, studio_primary, match_aliases))
    for it in sc_idx:
        if not (raw_t := str(it.get("title") or "").strip()): continue
        lbl, artist = str(it.get("label") or "").strip(), str(it.get("artist") or "").strip()
        sc_t = clean_sc_track_title(raw_t, studio_primary, match_aliases, lbl)
        sc_alt = clean_sc_track_title(raw_t, orig_artist, (), "") if orig_ok else ""
        cands = [sc_t, raw_t] + ([sc_alt] if sc_alt and sc_alt not in (sc_t, raw_t) else [])
        if not any(titles_match_strict(qt, c) for qt in (clean_title, query_title) for c in cands if qt and c): continue
        if has_art:
            stripped_studio = sc_t != raw_t and any(artist_matches_studio(p, studio_primary, match_aliases) for p in raw_t.split(" - ", 1))
            orig_ctx = bool(not is_bootleg and sc_alt and sc_alt != raw_t and any(artist_matches_studio(f"{artist} {lbl} {raw_t} {it.get('soundcloud') or ''}", x) for x in (existing_label, existing_album, lbl) if x))
            if not (_match_artist_or_remix(artist, raw_t, studio_primary, match_aliases) or stripped_studio or orig_ctx): continue
        rank = (0 if (has_art and artist_matches_studio(artist, studio_primary, match_aliases)) else (1 if (lbl and artist_matches_studio(artist, lbl)) else 2), 1 if (re.match(r"^\s*(?:premiere|free\s+download)\s*:", raw_t, re.I) or "premiere" in artist.lower()) else 0, 0 if (it.get("artwork_url") or it.get("embedded_links") or it.get("purchase_url")) else 1)
        matched.append((rank, dict(it)))
    matched.sort(key=lambda pair: pair[0])
    return [it for _, it in matched]

def _cancelled(ev: threading.Event | None) -> bool: return bool(ev is not None and ev.is_set())
def _emit_prog(cb: Callable[[dict[str, Any]], None] | None, payload: dict[str, Any]) -> None:
    if callable(cb): cb(payload)

def _merge_chunk(links: dict[str, str | None], meta: dict[str, Any], sources: list[str], chunk: Mapping[str, Any], catalog_date: str | None, *, is_catalog: bool, is_bootleg: bool) -> str | None:
    sources.extend(str(s) for s in dict.fromkeys(chunk.get("sources") or ()) if s and str(s) not in sources)
    blocked = set(COMMERCIAL_LINK_KEYS) if is_bootleg else set()
    for dk in ("apple_music", "spotify", "soundcloud", "bandcamp"):
        if dk not in blocked and chunk.get(dk) and not links.get(dk): links[dk] = clean_store_url(dk, str(chunk[dk]))
    links.update({lk: clean_store_url(lk, str(lv)) for lk, lv in (chunk.get("links") or {}).items() if lv and lk not in blocked and not links.get(lk)})
    meta.update({k: chunk[k] for k in _META_KEYS if chunk.get(k) and not meta[k] and not (is_bootleg and k in ("isrc", "upc"))})
    return str(chunk["release_date"]) if (is_catalog and chunk.get("release_date") and not catalog_date) else catalog_date

def _collect_sc_hits(sc_matches: Sequence[Mapping[str, Any]], links: dict[str, str | None], meta: dict[str, Any], sources: list[str], sc_links_found: list[str], catalog_date: str | None, *, is_bootleg: bool) -> tuple[str | None, str | None]:
    artist_date, sc_promo = None, None
    for sc_hit in sc_matches:
        art_u = sc_hit.get("artwork_url")
        chunk = {**sc_hit, "sources": ["SoundCloud"], **({"artwork_url": _SC_ART_RE.sub(r"-t500x500.\1", art_u.strip())} if isinstance(art_u, str) and art_u.strip() else {})}
        _merge_chunk(links, meta, sources, chunk, catalog_date, is_catalog=False, is_bootleg=is_bootleg)
        if sc_u := clean_store_url("soundcloud", str(chunk.get("soundcloud") or "").strip()): sc_links_found.append(sc_u)
        links.update({k: clean_store_url(k, str(v)) for k, v in (sc_hit.get("embedded_links") or {}).items() if v and not (is_bootleg and k in COMMERCIAL_LINK_KEYS) and not links.get(k)})
        artist_date = artist_date or (str(sc_hit["release_date"]) if sc_hit.get("release_date") else None)
        if pur := str(sc_hit.get("purchase_url") or "").strip():
            try: host = url_parse.urlsplit(pur).netloc.lower()
            except ValueError: host = ""
            if sk := next((s for d, s in _PURCHASE_STORES if d in host), None):
                if not (is_bootleg and sk in COMMERCIAL_LINK_KEYS): links.setdefault(sk, clean_store_url(sk, pur) if sk == "spotify" else pur.split("?", 1)[0])
            elif not any(h in host for h in _DIRECT_HOSTS) and (not sc_promo or (is_download_gate_url(sc_promo) and not is_download_gate_url(pur))):
                sc_promo = pur
    return artist_date, sc_promo

def _gather_multi_store(
    storage: Any, skill_bridge: Any, query_title: str, clean_title: str, studio_primary: str, match_aliases: Sequence[str], orig_artist: str,
    ptype: str, existing_rel: Mapping[str, Any], existing_links: Mapping[str, str | None], catalog_caches: Mapping[str, Any] | None, include_traxsource: bool,
    audit: Mapping[str, Any], *, overwrite_existing: bool = False, cancel_event: threading.Event | None = None, songstats_client: SongstatsMcpClient | None = None,
) -> dict[str, Any]:
    tl = skill_bridge.get_lib("track_lookup") if skill_bridge is not None else None
    if tl is not None and callable(getattr(tl, "lookup_track_info", None)) and not (hasattr(tl, "search_discogs") or hasattr(tl, "search_musicbrainz")):
        raw = dict(tl.lookup_track_info(query_title, studio_primary or orig_artist or "Unknown Artist"))
        return {"found": bool(raw.get("found")), **{k: raw.get(k) for k in _META_KEYS}, "catalog_date": raw.get("release_date"), "artist_date": None, "links": dict(raw.get("links") or {}), "soundcloud_links": list(raw.get("soundcloud_links") or ()), "sources": list(raw.get("sources") or ()), "suggested_smart_link": None, "song_link_url": None, "bc_album_confirmed": False, "mock_fast_path": True}
    is_bootleg, settings = ptype in BOOTLEG_TYPES, (skill_bridge.settings() if skill_bridge is not None else AppSettings())
    sc_url, bc_urls = infer_profile_urls(storage, settings)
    sc_idx = catalog_caches["soundcloud"] if (catalog_caches and "soundcloud" in catalog_caches) else (fetch_soundcloud_catalog_index(sc_url) if sc_url else [])
    bc_idx = catalog_caches["bandcamp"] if (catalog_caches and "bandcamp" in catalog_caches) else (fetch_bandcamp_catalog_index(bc_urls, target_hints=[query_title, str(existing_rel.get("album") or "")]) if bc_urls else [])
    sources, links, meta, sc_links_found, catalog_date, song_link_url, bc_album_confirmed = [], {}, {k: None for k in _META_KEYS}, [], None, None, False
    bad_links, distrust = set(audit.get("bad_links") or ()), bool(audit.get("distrust_meta"))
    ex_isrc_safe = None if distrust else (str(existing_rel.get("isrc") or "").strip() or None)
    if not is_bootleg and is_songstats_configured() and not _cancelled(cancel_event):
        if ss := lookup_songstats_unified(songstats_client, clean_title, studio_primary, match_aliases, orig_artist=orig_artist, isrc=ex_isrc_safe, spotify_url=(None if "spotify" in bad_links else existing_links.get("spotify"))):
            catalog_date = _merge_chunk(links, meta, sources, ss, catalog_date, is_catalog=True, is_bootleg=False)
            sc_links_found.extend(str(u) for u in (ss.get("soundcloud_links") or ()) if u)
    sc_matches = _match_sc_catalog(sc_idx or (), clean_title, query_title, studio_primary, match_aliases, orig_artist, str(existing_rel.get("label") or ""), str(existing_rel.get("album") or ""), is_bootleg=is_bootleg)
    artist_date, sc_promo = _collect_sc_hits(sc_matches, links, meta, sources, sc_links_found, catalog_date, is_bootleg=is_bootleg)
    if bc_hit := _best_match(bc_idx or (), clean_title, query_title, studio_primary, match_aliases):
        _merge_chunk(links, meta, sources, {**bc_hit, "sources": ["Bandcamp"]}, catalog_date, is_catalog=False, is_bootleg=is_bootleg)
        meta["album"], artist_date = bc_hit.get("album") or meta["album"], bc_hit.get("release_date") or artist_date
    if (ex_bc := existing_links.get("bandcamp")) and "/album/" in ex_bc and not _cancelled(cancel_event) and (bc_insp := inspect_bandcamp_release_url(ex_bc, clean_title, studio_primary, match_aliases)):
        bc_album_confirmed = True
        if bc_insp.get("bandcamp") and ("/track/" in str(bc_insp["bandcamp"]) or not links.get("bandcamp")): links["bandcamp"] = str(bc_insp["bandcamp"])
        _merge_chunk(links, meta, sources, {**bc_insp, "sources": ["Bandcamp"]}, catalog_date, is_catalog=False, is_bootleg=is_bootleg)
        artist_date = bc_insp.get("release_date") or artist_date
    if not is_bootleg and (studio_primary or match_aliases) and not _cancelled(cancel_event):
        ex_clean = {k: (None if distrust else existing_rel.get(k)) for k in ("upc", "label", "album")}
        core_ok = (all((meta["isrc"] or ex_isrc_safe, meta["upc"] or ex_clean["upc"], meta["label"] or ex_clean["label"], meta["album"] or ex_clean["album"], links.get("apple_music") or (None if "apple_music" in bad_links else existing_links.get("apple_music")), links.get("spotify") or (None if "spotify" in bad_links else existing_links.get("spotify")))) and not overwrite_existing and "apple_music" not in bad_links and "spotify" not in bad_links)
        if not core_ok:
            term = f"{orig_artist} {clean_title} {studio_primary}".strip() if (ptype in _REWORK_TYPES and orig_artist and orig_artist.lower() != studio_primary.lower()) else f"{studio_primary} {clean_title}".strip()
            ad = query_apple_and_deezer(term, clean_title, studio_primary, match_aliases, check_songlink=True, album_hint=existing_rel.get("album"), existing_isrc=ex_isrc_safe)
            catalog_date, song_link_url = _merge_chunk(links, meta, sources, ad, catalog_date, is_catalog=True, is_bootleg=False), ad.get("song_link_url")
            if not _cancelled(cancel_event) and KeychainSecrets.credentials_status()["spotify_configured"] and (not links.get("spotify") or "spotify" in bad_links or is_polluted_store_link("spotify", links.get("spotify"), clean_title, studio_primary, match_aliases) or not (meta["isrc"] or ex_isrc_safe) or not (meta["upc"] or ex_clean["upc"])):
                if sp := query_spotify_track(clean_title, studio_primary, match_aliases, isrc=meta["isrc"] or ex_isrc_safe): catalog_date = _merge_chunk(links, meta, sources, sp, catalog_date, is_catalog=True, is_bootleg=False)
            if not _cancelled(cancel_event) and (mb_tx := query_discogs_mb_traxsource(skill_bridge, clean_title, studio_primary, match_aliases, include_traxsource=include_traxsource, isrc=meta["isrc"] or ex_isrc_safe)):
                catalog_date = _merge_chunk(links, meta, sources, mb_tx, catalog_date, is_catalog=True, is_bootleg=False)
    suggested_smart_link = sc_promo or song_link_url
    for sl_cand in dict.fromkeys(u for u in (sc_promo, existing_links.get("smart_link")) if u and u != song_link_url):
        if not _cancelled(cancel_event) and not is_download_gate_url(sl_cand):
            links.update({lk: clean_store_url(lk, lv) for lk, lv in expand_smart_link_urls(sl_cand).items() if lv and not links.get(lk) and not (is_bootleg and lk in COMMERCIAL_LINK_KEYS)})
    sc_all = normalize_soundcloud_links(links.get("soundcloud"), sc_links_found)[1]
    if sc_all and not links.get("soundcloud"): links["soundcloud"] = sc_all[0]
    found = bool(sources or any(links.values()) or any(meta.values()) or catalog_date or artist_date)
    return {"found": found, **meta, "catalog_date": catalog_date, "artist_date": artist_date, "links": links, "soundcloud_links": sc_all, "sources": sources, "suggested_smart_link": suggested_smart_link, "song_link_url": song_link_url, "bc_album_confirmed": bc_album_confirmed, "mock_fast_path": False}

def _resolve_release_date(status: str, ptype: str, cat_dt: str | None, art_dt: str | None, settings: Any = None) -> tuple[str | None, str | None, str | None]:
    allow_date, skip_reason = should_allow_lookup_release_date(status, ptype, settings)
    if not is_signed_status(status, settings): return (None, cat_dt or art_dt, "Unsigned track") if (cat_dt or art_dt) else (None, None, None)
    if not allow_date:
        if art_dt:
            msg = "Bootleg/Edit commercial catalog date ignored (artist-direct date kept)" if (cat_dt and cat_dt != art_dt) else None
            return art_dt, (cat_dt if msg else None), msg
        return (None, cat_dt, skip_reason or "Bootleg/Edit catalog date ignored") if cat_dt else (None, None, None)
    return (cat_dt or art_dt), None, None

def _compute_link_diff(norm_found: Mapping[str, str | None], existing_links: Mapping[str, str | None], raw_links: Mapping[str, Any], suggested_smart: str | None, clean_title: str, studio_primary: str, match_aliases: Sequence[str], eff_album: str, *, fill_smart_link: bool, overwrite_existing: bool, repair_polluted: bool, bc_album_confirmed: bool, extra_bad_links: Collection[str] = (), is_bootleg: bool = False) -> tuple[dict[str, str], list[str], list[str]]:
    new_links, repaired, cleared = {}, [], []
    for lk, lv in norm_found.items():
        if lk == "smart_link":
            cand_sl = lv or (suggested_smart if fill_smart_link else None)
            if cand_sl and (fill_smart_link or overwrite_existing) and (overwrite_existing or not existing_links.get("smart_link")) and cand_sl != existing_links.get("smart_link"): new_links["smart_link"] = cand_sl
            continue
        cur_val, raw_val, bc_ok, extra_bad = existing_links.get(lk), str(raw_links.get(lk) or "").strip() or None, (lk == "bandcamp" and bc_album_confirmed), (lk in extra_bad_links)
        cur_poll = bool(cur_val and is_polluted_store_link(lk, cur_val, clean_title, studio_primary, match_aliases, eff_album))
        raw_poll = bool(raw_val and is_polluted_store_link(lk, raw_val, clean_title, studio_primary, match_aliases, eff_album))
        boot_comm = bool(is_bootleg and lk in COMMERCIAL_LINK_KEYS)
        cur_bad = bool(repair_polluted and cur_val and not bc_ok and (boot_comm or cur_poll or (extra_bad and not (raw_poll and cur_val != raw_val and not cur_poll))))
        raw_bad = bool(repair_polluted and raw_val and not bc_ok and (boot_comm or raw_poll or extra_bad))
        cand_clean = None if boot_comm else (lv if (lv and not is_polluted_store_link(lk, lv, clean_title, studio_primary, match_aliases, eff_album) and not (extra_bad and lv == cur_val)) else None)
        if cur_bad:
            if cand_clean: new_links[lk] = cand_clean; repaired.append(lk)
            else: cleared.append(lk)
        elif raw_bad:
            if cand_clean and cand_clean != cur_val: new_links[lk] = cand_clean; repaired.append(lk)
            elif cur_val and cur_val != raw_val: new_links[lk] = cur_val; repaired.append(lk)
        elif (lk == "bandcamp" and cur_val and "/album/" in cur_val and cand_clean and "/track/" in cand_clean and cand_clean != cur_val) or (cand_clean and (overwrite_existing or not cur_val) and cand_clean != cur_val):
            new_links[lk] = cand_clean
    return new_links, repaired, cleared

def _compute_field_diff(cand_fields: Mapping[str, Any], existing_rel: Mapping[str, Any], audit: Mapping[str, Any], *, overwrite_existing: bool, repair_polluted: bool) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
    new_fields, repaired_fields, cleared_fields = {}, {}, []
    clear_set, distrust = set(audit.get("clear_fields") or ()), bool(audit.get("distrust_meta"))
    for fk, fv in cand_fields.items():
        cur_s, fv_s = str(existing_rel.get(fk) or "").strip(), str(fv or "").strip()
        if repair_polluted and (fk in clear_set or (distrust and cur_s)):
            if fv and fv_s != cur_s: repaired_fields[fk] = fv
            elif fk in clear_set and cur_s: cleared_fields.append(fk)
        elif fv and (overwrite_existing or not cur_s) and fv_s != cur_s:
            new_fields[fk] = fv
    return new_fields, repaired_fields, cleared_fields

def _compute_sc_diff(existing_rel: Mapping[str, Any], g: Mapping[str, Any], clean_title: str, studio_primary: str, match_aliases: Sequence[str], eff_album: str, new_links: dict[str, str], repaired_links: list[str], cleared_links: list[str], existing_links: Mapping[str, str | None], *, repair_polluted: bool, overwrite_existing: bool) -> tuple[list[str], list[str], list[str], bool]:
    raw_ex = extract_soundcloud_links(existing_rel)
    ex_sc = [u for u in raw_ex if not (repair_polluted and is_polluted_store_link("soundcloud", u, clean_title, studio_primary, match_aliases, eff_album))]
    found_sc = [u for u in normalize_soundcloud_links((g.get("links") or {}).get("soundcloud"), g.get("soundcloud_links"))[1] if not is_polluted_store_link("soundcloud", u, clean_title, studio_primary, match_aliases, eff_album)]
    merged_sc = normalize_soundcloud_links(None, [*found_sc, *ex_sc] if (overwrite_existing and found_sc) else [*ex_sc, *found_sc])[1]
    ex_low = {u.lower() for u in ex_sc}
    new_sc, desired_p = [u for u in found_sc if u.lower() not in ex_low], (merged_sc[0] if merged_sc else None)
    if desired_p and desired_p != existing_links.get("soundcloud"):
        new_links["soundcloud"] = desired_p
        if "soundcloud" in cleared_links:
            cleared_links.remove("soundcloud")
            if "soundcloud" not in repaired_links: repaired_links.append("soundcloud")
    else: new_links.pop("soundcloud", None)
    return found_sc, merged_sc, new_sc, bool(new_sc or merged_sc != raw_ex)

def _apply_artwork_update(lookup_service: Any, project_id: str, art_url: Any, *, download_cover: bool, new_art: bool, cleared_artwork: bool) -> tuple[bool, str | None]:
    if lookup_service is None: return False, None
    if download_cover and new_art and isinstance(art_url, str):
        try: rel_p = lookup_service.set_project_artwork(project_id, art_url).get("artwork_file"); return bool(rel_p), rel_p
        except (OSError, http.client.HTTPException, RuntimeError, ValueError) as exc: logger.warning("Artwork download skipped for %s: %s", project_id, exc)
    elif cleared_artwork:
        try: lookup_service.clear_project_artwork_ref(project_id); return True, None
        except (OSError, KeyError, RuntimeError, ValueError) as exc: logger.warning("Artwork clear skipped for %s: %s", project_id, exc)
    return False, None

def enrich_single_project(
    storage: Any, skill_bridge: Any, project_id: str, *, title: str | None = None, artist: str | None = None, apply: bool = False, download_cover: bool = False,
    fill_smart_link: bool = False, overwrite_existing: bool = False, repair_polluted: bool = True, lookup_service: Any = None, catalog_caches: dict[str, Any] | None = None,
    include_traxsource: bool = True, cancel_event: threading.Event | None = None, songstats_client: SongstatsMcpClient | None = None, ownership_map: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Enrich a single project across stores, repairing/clearing polluted links, fields, and artwork when enabled."""
    if (row := storage.get_project_row(project_id)) is None: raise KeyError(f"Project not found: {project_id}")
    if not (query_title := str(title or row.get("title") or "").strip()): raise ValueError("Track title is required for online lookup.")
    clean_title = clean_search_title(query_title)
    studio_primary, match_aliases, orig_artist, ptype, display_artist = _build_studio_context(storage, skill_bridge, row, artist)
    existing_rel = dict(row.get("release") or {})
    raw_links = dict(existing_rel.get("links") or {}) if isinstance(existing_rel.get("links"), dict) else {}
    existing_links = normalize_links_dict(raw_links)
    eff_omap = ownership_map if ownership_map is not None else (prefetch_link_ownership_map([row]) if (ptype not in BOOTLEG_TYPES and not _cancelled(cancel_event)) else None)
    audit = audit_project_pollution(row, clean_title, studio_primary, match_aliases, eff_omap)
    g = _gather_multi_store(storage, skill_bridge, query_title, clean_title, studio_primary, match_aliases, orig_artist, ptype, existing_rel, existing_links, catalog_caches, include_traxsource, audit, overwrite_existing=overwrite_existing, cancel_event=cancel_event, songstats_client=songstats_client)
    if g.get("label") and skill_bridge is not None: g["label"] = skill_bridge.normalize_label(str(g["label"]))
    eff_date, blocked_date, skip_msg = _resolve_release_date(str(row.get("status") or "spark"), ptype, g.get("catalog_date"), g.get("artist_date"), skill_bridge.settings() if skill_bridge is not None else None)
    cand_fields = {"label": g.get("label"), "release_date": eff_date, "catalog_number": g.get("catalog_number"), "isrc": g.get("isrc"), "upc": g.get("upc"), "album": g.get("album")}
    new_fields, repaired_fields, cleared_fields = _compute_field_diff(cand_fields, existing_rel, audit, overwrite_existing=overwrite_existing, repair_polluted=repair_polluted)
    eff_album, norm_found, suggested_smart_link = str(existing_rel.get("album") or g.get("album") or "").strip(), normalize_links_dict(g.get("links")), g.get("suggested_smart_link")
    new_links, repaired_links, cleared_links = _compute_link_diff(norm_found, existing_links, raw_links, suggested_smart_link, clean_title, studio_primary, match_aliases, eff_album, fill_smart_link=fill_smart_link, overwrite_existing=overwrite_existing, repair_polluted=repair_polluted, bc_album_confirmed=bool(g.get("bc_album_confirmed")), extra_bad_links=audit["bad_links"], is_bootleg=(ptype in BOOTLEG_TYPES and not g.get("mock_fast_path")))
    found_sc, merged_sc, new_soundcloud_links, sc_changed = _compute_sc_diff(existing_rel, g, clean_title, studio_primary, match_aliases, eff_album, new_links, repaired_links, cleared_links, existing_links, repair_polluted=repair_polluted, overwrite_existing=overwrite_existing)
    norm_found["soundcloud"] = found_sc[0] if found_sc else None
    art_url, has_art = g.get("artwork_url"), (bool((row.get("artwork") or {}).get("file")) if isinstance(row.get("artwork"), dict) else False)
    if eff_omap and "apple_music" not in audit["bad_links"] and (not art_url or "t500x500" in str(art_url)):
        am_entry = (eff_omap.get("apple") or {}).get(_extract_apple_id(existing_links.get("apple_music"))) if isinstance(eff_omap, Mapping) else None
        if isinstance(am_entry, Mapping) and am_entry.get("artwork_url"): art_url = am_entry["artwork_url"]
    has_art_url, prot_art = (isinstance(art_url, str) and art_url.startswith(("http://", "https://"))), is_protected_artwork(row.get("artwork"))
    repaired_artwork = bool(repair_polluted and audit["polluted_artwork"] and not prot_art and has_art_url)
    cleared_artwork = bool(repair_polluted and audit["is_bootleg"] and audit["polluted_artwork"] and not prot_art and not repaired_artwork)
    new_art = bool(has_art_url and (overwrite_existing or (not prot_art and (not has_art or repaired_artwork))))
    applied, art_updated, artwork_rel = False, False, None
    if apply and (g.get("found") or new_fields or repaired_fields or cleared_fields or new_links or cleared_links or sc_changed or (download_cover and new_art) or cleared_artwork):
        art_updated, artwork_rel = _apply_artwork_update(lookup_service, project_id, art_url, download_cover=download_cover, new_art=new_art, cleared_artwork=cleared_artwork)
        if new_fields or repaired_fields or cleared_fields or new_links or cleared_links or sc_changed or ("hypeddit" in raw_links):
            def _mutate(payload: dict[str, Any]) -> None:
                rel = dict(payload["release"]) if isinstance(payload.get("release"), dict) else {}
                rel.update({**new_fields, **repaired_fields, **{fk: None for fk in cleared_fields}})
                raw_l = dict(rel.get("links") or {})
                if (leg_hy := raw_l.pop("hypeddit", None)) and not raw_l.get("smart_link"): raw_l["smart_link"] = leg_hy
                rel["links"] = {**normalize_links_dict(raw_l), **new_links, **{ck: None for ck in cleared_links}}
                if len(merged_sc) >= 2: rel["soundcloud_links"] = merged_sc
                else: rel.pop("soundcloud_links", None)
                payload["release"] = rel
            ProjectJsonSync.write_project_json(storage, project_id, mutator_fn=_mutate, status_note=f"Online metadata applied ({', '.join(g.get('sources') or ()) or 'Catalog'})")
        applied = bool(new_fields or repaired_fields or cleared_fields or new_links or cleared_links or sc_changed or art_updated)
    res: dict[str, Any] = {"found": bool(g.get("found")), "project_id": project_id, "title": query_title, "artist": display_artist, "bucket": classify_release_bucket(ptype), **cand_fields, "artwork_url": art_url, "links": norm_found, "soundcloud_links": found_sc, "existing_label": existing_rel.get("label"), "existing_release_date": existing_rel.get("release_date"), "sources": list(g.get("sources") or ()), "new_fields": new_fields, "repaired_fields": repaired_fields, "cleared_fields": cleared_fields, "new_links": new_links, "repaired_links": repaired_links, "cleared_links": cleared_links, "new_soundcloud_links": new_soundcloud_links, "suggested_smart_link": suggested_smart_link, "song_link_url": g.get("song_link_url"), "missing_smart_link": bool(suggested_smart_link and not existing_links.get("smart_link")), "new_artwork_available": new_art, "repaired_artwork": repaired_artwork, "cleared_artwork": cleared_artwork, "applied": applied}
    if skip_msg: res["catalog_release_date"], res["release_date_skipped_reason"] = blocked_date, skip_msg
    if artwork_rel: res["bundled_artwork"] = sanitize_tilde(artwork_rel)
    return _sanitize_payload(res)

def expand_and_apply_smart_link(storage: Any, git_queue: Any, project_id: str, smart_url: str, apply: bool = False) -> dict[str, Any]:
    """Expand a Smart Link / promo landing page into direct store URLs and optionally save missing links."""
    if storage.get_project_row(project_id) is None: raise KeyError(f"Project not found: {project_id}")
    clean_url, parsed = str(smart_url or "").strip(), url_parse.urlsplit(str(smart_url or "").strip())
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc: raise ValueError("A valid http(s) Smart Link URL is required.")
    extracted = expand_smart_link_urls(clean_url)
    if apply:
        def _mutate(payload: dict[str, Any]) -> None:
            rel = dict(payload["release"]) if isinstance(payload.get("release"), dict) else {}
            raw_l = dict(rel.get("links") or {}); raw_l.pop("hypeddit", None)
            links = normalize_links_dict(raw_l); links["smart_link"] = clean_url
            links.update({lk: lv for lk, lv in extracted.items() if lk in links and lv and not links.get(lk)})
            rel["links"] = links; payload["release"] = rel
        ProjectJsonSync.write_project_json(storage, project_id, mutator_fn=_mutate, status_note="Expanded smart link store URLs")
        if git_queue is not None: git_queue.schedule(project_id, "expanded smart link store URLs")
    return {"ok": True, "project_id": project_id, "smart_url": clean_url, "extracted_links": extracted, "applied": bool(apply)}

def _is_batch_actionable(it: Mapping[str, Any]) -> bool:
    return bool(it.get("new_fields") or it.get("repaired_fields") or it.get("cleared_fields") or it.get("new_links") or it.get("repaired_links") or it.get("cleared_links") or it.get("new_soundcloud_links") or it.get("new_artwork_available") or it.get("repaired_artwork") or it.get("cleared_artwork"))

def batch_enrich_released_projects(
    storage: Any, skill_bridge: Any, git_queue: Any, lookup_service: Any, *, dry_run: bool = True, include_unreleased: bool = False, project_ids: Sequence[str] | None = None,
    download_artwork: bool = True, fill_smart_link: bool = False, overwrite_existing: bool = False, repair_polluted: bool = True, progress_cb: Callable[[dict[str, Any]], None] | None = None, cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    """Run parallel multi-store enrichment across signed/released projects with progress and cancellation."""
    settings_obj = skill_bridge.settings() if skill_bridge is not None else AppSettings()
    signed_all = effective_signed_statuses(settings_obj)
    allowed = signed_all if include_unreleased else (effective_released_statuses(settings_obj) or signed_all)
    id_filter = set(project_ids) if project_ids is not None else None
    today_iso = date.today().isoformat()
    targets = [r for r in storage.list_raw_project_rows() if (id_filter is None or r["project_id"] in id_filter) and (str(r.get("status") or "").strip().lower() in allowed or (str(r.get("status") or "").strip().lower() in signed_all and isinstance(r.get("release"), dict) and bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", rd := str(r["release"].get("release_date") or "").strip()[:10])) and rd <= today_iso))]
    sc_url, bc_urls = infer_profile_urls(storage, settings_obj)
    total = len(targets)
    target_hints = list(dict.fromkeys(s for r in targets for s in (str(r.get("title") or "").strip(), str((r.get("release") or {}).get("album") or "").strip() if isinstance(r.get("release"), dict) else "") if s))
    idx_cb = lambda m: _emit_prog(progress_cb, {"phase": "indexing", "completed": 0, "total": total, "current_title": "", "current_step": m})
    idx_cb("Indexing SoundCloud, Bandcamp & link ownership...")
    caches = {
        "soundcloud": fetch_soundcloud_catalog_index(sc_url, progress_cb=idx_cb) if (sc_url and not _cancelled(cancel_event)) else [],
        "bandcamp": fetch_bandcamp_catalog_index(bc_urls, target_hints=target_hints, progress_cb=idx_cb) if (bc_urls and not _cancelled(cancel_event)) else [],
    }
    ownership_map = prefetch_link_ownership_map(targets) if (targets and not _cancelled(cancel_event)) else {"apple": {}, "spotify": {}}
    ss_client = SongstatsMcpClient() if (is_songstats_configured() and not _cancelled(cancel_event)) else None
    def _run_one(row: Mapping[str, Any]) -> dict[str, Any] | None:
        if _cancelled(cancel_event): return None
        pid = str(row["project_id"])
        try: return enrich_single_project(storage, skill_bridge, pid, apply=not dry_run, download_cover=bool(download_artwork and not dry_run), fill_smart_link=fill_smart_link, overwrite_existing=overwrite_existing, repair_polluted=repair_polluted, lookup_service=lookup_service, catalog_caches=caches, include_traxsource=False, cancel_event=cancel_event, songstats_client=ss_client, ownership_map=ownership_map)
        except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError, subprocess.SubprocessError, url_err.URLError, http.client.HTTPException, RuntimeError) as exc:
            logger.warning("Batch enrich failed for %s: %s", pid, exc)
            return {"project_id": pid, "title": str(row.get("title") or ""), "bucket": classify_release_bucket(row.get("project_type")), "found": False, "error": sanitize_tilde(str(exc)), "new_fields": {}, "repaired_fields": {}, "cleared_fields": [], "new_links": {}, "repaired_links": [], "cleared_links": [], "new_soundcloud_links": [], "soundcloud_links": [], "new_artwork_available": False, "repaired_artwork": False, "cleared_artwork": False, "applied": False}
    ordered_results: dict[int, dict[str, Any]] = {}
    if targets and not _cancelled(cancel_event):
        pool = ThreadPoolExecutor(max_workers=4)
        try:
            futs, done_n = {pool.submit(_run_one, row): idx for idx, row in enumerate(targets)}, 0
            for fut in as_completed(futs):
                if (res_one := fut.result()) is not None:
                    ordered_results[futs[fut]] = res_one; done_n += 1
                    _emit_prog(progress_cb, {"phase": "enriching", "completed": done_n, "total": total, "item": res_one, "current_title": str(res_one.get("title") or ""), "current_step": f"Checked '{res_one.get('title') or ''}'"})
                if _cancelled(cancel_event):
                    [p.cancel() for p in futs]; break
        finally: pool.shutdown(wait=not _cancelled(cancel_event), cancel_futures=True)
    results = [ordered_results[i] for i in sorted(ordered_results)]
    buckets: dict[str, list[dict[str, Any]]] = {"original": [], "remix": [], "bootleg": []}
    for res in results:
        buckets.setdefault(str(res.get("bucket") or "original"), []).append(res)
        if not dry_run and res.get("applied") and git_queue is not None: git_queue.schedule(str(res["project_id"]), "batch release enrichment")
    for b_list in buckets.values(): b_list.sort(key=lambda it: (not (_is_batch_actionable(it) or it.get("suggested_smart_link")), str(it.get("title") or "").lower()))
    return {"ok": True, "dry_run": bool(dry_run), "include_unreleased": bool(include_unreleased), "cancelled": _cancelled(cancel_event), "credentials": KeychainSecrets.credentials_status(), "total_scanned": len(targets), "matched_count": sum(1 for r in results if r.get("found")), "actionable_count": sum(1 for r in results if _is_batch_actionable(r)), "updated_count": sum(1 for r in results if not dry_run and r.get("applied")), "buckets": buckets, "bucket_counts": {k: len(v) for k, v in buckets.items()}, "results": results}
