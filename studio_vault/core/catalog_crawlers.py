"""Multi-store catalog crawlers (SoundCloud RSS/oEmbed, Bandcamp, Apple/Deezer, MusicBrainz/Discogs/Traxsource)."""

from __future__ import annotations

import email.utils, html, json, re, sys, xml.etree.ElementTree as ET
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from urllib import parse as url_parse
from studio_vault import __version__

_ALLOWED_SONGLINK = ("spotify", "soundcloud", "bandcamp", "beatport", "traxsource")
_MIX_RIGHT_RE = re.compile(r"^(?:extended|radio|original|club|dub|instrumental|acapella|vip|bootleg|rework|mashup|vocal)?\s*(?:mix|edit|remix|version|dub|instrumental|master)$", re.I)
_ALBUM_STEM_RE = re.compile(r"(?:,\s*Vol\.?\b.*|\s*-\s*Disc\.?\b.*|\s*-\s*EP\b.*|\s*-\s*Single\b.*)$", re.I)

def _sc() -> Any:
    return sys.modules.get("studio_vault.core.store_connectors") or __import__("studio_vault.core.store_connectors", fromlist=["store_connectors"])

def _pool_map(fn: Callable[[Any], Any], items: Sequence[Any], workers: int) -> list[Any]:
    if not items:
        return []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(fn, items))

def _parse_date(raw_dt: str) -> str | None:
    if not (s := str(raw_dt or "").strip()):
        return None
    try:
        return s[:10] if re.match(r"^\d{4}-\d{2}-\d{2}", s) else email.utils.parsedate_to_datetime(s).strftime("%Y-%m-%d")
    except (TypeError, ValueError, OverflowError):
        return None

def _parse_hydration(raw_html: str) -> list[Any]:
    if not raw_html or not (m_h := re.search(r"window\.__sc_hydration\s*=\s*", raw_html)):
        return []
    try:
        hyd, _ = json.JSONDecoder().raw_decode(raw_html, m_h.end())
        return hyd if isinstance(hyd, list) else []
    except json.JSONDecodeError:
        return []

def _parse_sc_rss(rss_xml: str) -> list[dict[str, Any]]:
    if not rss_xml or "<item" not in rss_xml.lower():
        return []
    try:
        root = ET.fromstring(rss_xml)
    except (ET.ParseError, ValueError):
        return []
    sc_mod, out = _sc(), []
    for item in root.findall(".//item"):
        title, link = str(item.findtext("title") or "").strip(), str(item.findtext("link") or "").split("?", 1)[0].strip()
        if title and sc_mod._is_http_url(link):
            m_gid = re.search(r"tracks/(\d+)", str(item.findtext("guid") or ""))
            art = str(item.findtext("{http://www.itunes.com/dtds/podcast-1.0.dtd}author") or item.findtext("author") or "").strip()
            out.append({"title": title, "artist": art, "soundcloud": sc_mod.clean_store_url("soundcloud", link) or link, "track_id": m_gid.group(1) if m_gid else None, "purchase_url": None, "release_date": _parse_date(str(item.findtext("pubDate") or "")), "isrc": None, "upc": None, "label": None, "embedded_links": sc_mod.extract_store_urls_from_html(str(item.findtext("description") or ""))})
    return out

def _merge_sc_entry(by_perm: dict[str, dict[str, Any]], items: list[dict[str, Any]], row: dict[str, Any]) -> None:
    if (perm := row.get("soundcloud")) and (ex := by_perm.get(perm)):
        for fk in ("artwork_url", "release_date", "purchase_url", "isrc", "upc", "label", "artist"):
            ex[fk] = ex.get(fk) or row.get(fk)
        ex["embedded_links"] = {**(row.get("embedded_links") or {}), **ex.get("embedded_links", {})}
    else:
        if perm:
            by_perm[perm] = row
        items.append(row)

def _sc_get_json(sc_mod: Any, url: str, timeout: float = 10.0) -> Any:
    raw = sc_mod.curl_fetch_text(url, timeout=timeout)
    try: return json.loads(raw) if raw and raw.lstrip().startswith(("{", "[")) else None
    except (json.JSONDecodeError, ValueError): return None

def _hydrate_sc_track_dict(sc_mod: Any, trk: Mapping[str, Any]) -> dict[str, Any] | None:
    """Normalize a hydrated SoundCloud track payload into a catalog index entry."""
    title = str(trk.get("title") or "").strip()
    raw_perm = str(trk.get("permalink_url") or "").split("?", 1)[0].strip()
    perm = (sc_mod.clean_store_url("soundcloud", raw_perm) or raw_perm) if raw_perm else ""
    if not title or not perm or not sc_mod._is_http_url(perm):
        return None
    pm = trk.get("publisher_metadata") if isinstance(trk.get("publisher_metadata"), dict) else {}
    user = trk.get("user") if isinstance(trk.get("user"), dict) else {}
    pur, art_raw = str(trk.get("purchase_url") or "").strip(), str(trk.get("artwork_url") or "").strip()
    art_url = re.sub(r"-large\.(jpg|png)(?=$|\?)", r"-t500x500.\1", art_raw, flags=re.I) if sc_mod._is_http_url(art_raw) else None
    dt = str(trk.get("release_date") or trk.get("display_date") or trk.get("created_at") or "")[:10]
    return {"title": title, "artist": str(pm.get("artist") or user.get("username") or "").strip(), "soundcloud": perm, "purchase_url": pur if sc_mod._is_http_url(pur) else None, "artwork_url": art_url, "release_date": dt if sc_mod._DATE_RE.match(dt) else None, "isrc": pm.get("isrc") or None, "upc": pm.get("upc_or_ean") or pm.get("upc") or None, "label": trk.get("label_name") or pm.get("publisher") or None, "embedded_links": sc_mod.extract_store_urls_from_html(str(trk.get("description") or ""))}

def _resolve_sc_stubs(stub_ids: Sequence[str], progress_cb: Callable[[str], None] | None) -> list[dict[str, Any]]:
    sc_mod, ids = _sc(), [str(tid) for tid in dict.fromkeys(stub_ids) if tid][:60]
    if not ids:
        return []
    if callable(progress_cb):
        progress_cb(f"Resolving {len(ids)} SoundCloud track stubs...")

    def _fetch_oem(tid: str) -> dict[str, Any] | None:
        raw = sc_mod.curl_fetch_text(f"https://soundcloud.com/oembed?format=json&url=https://api.soundcloud.com/tracks/{url_parse.quote(tid)}", timeout=7.0)
        try:
            oem = json.loads(raw) if raw and raw.lstrip().startswith("{") else None
        except json.JSONDecodeError:
            return None
        if not isinstance(oem, dict) or not (raw_t := str(oem.get("title") or "").strip()):
            return None
        art = str(oem.get("author_name") or "").strip()
        return {"title": raw_t[:-len(f" by {art}")].strip() if art and raw_t.endswith(f" by {art}") else raw_t, "artist": art, "author_url": str(oem.get("author_url") or "").strip(), "embedded_links": sc_mod.extract_store_urls_from_html(f"{oem.get('description') or ''}\n{oem.get('html') or ''}")}

    def _fetch_label_rss(au: str) -> tuple[str, list[dict[str, Any]]]:
        page = sc_mod.curl_fetch_text(au, timeout=8.0)
        m_uid = re.search(r"soundcloud://users:(\d+)|api\.soundcloud\.com/users/(\d+)", page)
        uid = (m_uid.group(1) or m_uid.group(2)) if m_uid else next((str(e["data"]["id"]) for e in _parse_hydration(page) if isinstance(e, dict) and e.get("hydratable") == "user" and isinstance(e.get("data"), dict) and e["data"].get("id")), None)
        return au, (_parse_sc_rss(sc_mod.curl_fetch_text(f"https://feeds.soundcloud.com/users/soundcloud:users:{uid}/sounds.rss", timeout=8.0)) if uid else [])

    stubs = [s for s in _pool_map(_fetch_oem, ids, 6) if s]
    label_rss = dict(_pool_map(_fetch_label_rss, [u for u in dict.fromkeys(s["author_url"] for s in stubs if sc_mod._is_http_url(s["author_url"]))][:12], 4))
    return [
        {"title": st["title"], "artist": st["artist"], "soundcloud": (match["soundcloud"] if match else None) or emb.get("soundcloud"), "purchase_url": None, "release_date": match["release_date"] if match else None, "isrc": None, "upc": None, "label": st["artist"] or None, "embedded_links": emb}
        for st in stubs
        for match in [next((r for r in label_rss.get(st["author_url"], ()) if sc_mod.titles_match_strict(st["title"], r["title"])), None)]
        for emb in [{**(match["embedded_links"] if match else {}), **st["embedded_links"]}]
    ]

def fetch_soundcloud_catalog_index(profile_url: str, progress_cb: Callable[[str], None] | None = None) -> list[dict[str, Any]]:
    """Crawl SoundCloud SSR __sc_hydration, api-v2 playlists/uploads/batch tracks, RSS, and oEmbed fallback."""
    sc_mod, clean = _sc(), str(profile_url or "").strip()
    if not sc_mod._is_http_url(clean):
        return []
    parts = url_parse.urlsplit(clean)
    if not (segs := [s for s in parts.path.split("/") if s]):
        return []
    base, items, by_perm, seen_ids, stub_ids, user_id, api_client_id = f"{parts.scheme}://{parts.netloc}/{segs[0]}", [], {}, set(), [], None, None

    def _ingest_chunk(chunk: Sequence[Any]) -> None:
        nonlocal user_id
        for trk in (t for t in chunk if isinstance(t, dict)):
            if tid := trk.get("id"):
                if not trk.get("title"):
                    stub_ids.append(str(tid)); continue
                seen_ids.add(str(tid))
            user_id = str(trk["user"]["id"]) if (not user_id and isinstance(trk.get("user"), dict) and trk["user"].get("id")) else user_id
            if (row := _hydrate_sc_track_dict(sc_mod, trk)) is not None:
                _merge_sc_entry(by_perm, items, row)

    for url in dict.fromkeys([clean, f"{base}/tracks"] if "/sets/" in parts.path else [f"{base}/sets/released-music", f"{base}/tracks"]):
        if callable(progress_cb):
            progress_cb(f"Indexing SoundCloud {url}")
        for ent in _parse_hydration(sc_mod.curl_fetch_text(url, timeout=10.0)):
            k, d = (ent.get("hydratable"), ent.get("data")) if isinstance(ent, dict) else (None, None)
            if not api_client_id and k == "apiClient" and isinstance(d, dict) and d.get("id"):
                api_client_id = str(d["id"])
            user_id = str(d["id"]) if (not user_id and k == "user" and isinstance(d, dict) and d.get("id")) else user_id
            chunk = [d] if (k == "sound" and isinstance(d, dict)) else (d.get("tracks") or [] if k == "playlist" and isinstance(d, dict) else (d["collection"] if isinstance(d, dict) and isinstance(d.get("collection"), list) else []))
            _ingest_chunk(chunk)

    if api_client_id:
        cid_q = url_parse.quote(api_client_id)
        if user_id:
            uid_q = url_parse.quote(user_id)
            if isinstance(pl_d := _sc_get_json(sc_mod, f"https://api-v2.soundcloud.com/users/{uid_q}/playlists_without_albums?limit=25&client_id={cid_q}"), dict):
                for pl in (pl_d.get("collection") or []):
                    if isinstance(pl, dict) and isinstance(pl.get("tracks"), list):
                        _ingest_chunk(pl["tracks"])
            tr_d = _sc_get_json(sc_mod, f"https://api-v2.soundcloud.com/users/{uid_q}/tracks?limit=100&client_id={cid_q}")
            pages_left = 4
            while isinstance(tr_d, dict) and isinstance(tr_d.get("collection"), list):
                _ingest_chunk(tr_d["collection"])
                next_u = str(tr_d.get("next_href") or "").strip()
                if not next_u or pages_left <= 0:
                    break
                pages_left -= 1
                tr_d = _sc_get_json(sc_mod, next_u if "client_id=" in next_u else f"{next_u}{'&' if '?' in next_u else '?'}client_id={cid_q}")
        unhydrated = [tid for tid in dict.fromkeys(stub_ids) if tid not in seen_ids]
        if unhydrated and callable(progress_cb):
            progress_cb(f"Hydrating {len(unhydrated)} SoundCloud tracks...")
        for idx in range(0, len(unhydrated), 45):
            batch = _sc_get_json(sc_mod, f"https://api-v2.soundcloud.com/tracks?ids={','.join(unhydrated[idx:idx + 45])}&client_id={cid_q}")
            rows = batch if isinstance(batch, list) else (batch.get("collection") if isinstance(batch, dict) and isinstance(batch.get("collection"), list) else [])
            _ingest_chunk(rows)

    if user_id and (rss_xml := sc_mod.curl_fetch_text(f"https://feeds.soundcloud.com/users/soundcloud:users:{user_id}/sounds.rss", timeout=10.0)):
        for r_item in _parse_sc_rss(rss_xml):
            if r_tid := r_item.pop("track_id", None):
                seen_ids.add(str(r_tid))
            _merge_sc_entry(by_perm, items, r_item)
    if not api_client_id:
        for s_item in _resolve_sc_stubs([tid for tid in stub_ids if tid not in seen_ids], progress_cb):
            _merge_sc_entry(by_perm, items, s_item)
    return items

def _split_bc_title(raw_title: str, explicit_artist: str, alb_art: str) -> tuple[str, str]:
    title, art = raw_title.strip(), (explicit_artist or alb_art).strip()
    if " - " not in title:
        return title, art
    left, right = [p.strip() for p in title.split(" - ", 1)]
    low_exp = explicit_artist.lower()
    if explicit_artist and title.lower().startswith(low_exp + " - "):
        return right, explicit_artist
    return (right, left) if (left and right and not _MIX_RIGHT_RE.match(right) and low_exp in ("", "various", "various artists", alb_art.lower())) else (title, art)

def _parse_bc_page(rel_url: str, page_html: str) -> list[dict[str, Any]]:
    try:
        tr = json.loads(html.unescape(m.group(1))) if (m := re.search(r'data-tralbum="([^"]+)"', page_html)) else (json.JSONDecoder().raw_decode(page_html, m_js.end() - 1)[0] if (m_js := re.search(r"TralbumData\s*=\s*\{", page_html)) else None)
    except (json.JSONDecodeError, ValueError):
        return []
    if not isinstance(tr, dict):
        return []
    cur = tr.get("current") if isinstance(tr.get("current"), dict) else {}
    alb_title = (str(cur.get("title") or "").strip() or None) if (tr.get("item_type") == "album" or "/album/" in rel_url) else None
    alb_art, rel_dt = str(tr.get("artist") or cur.get("artist") or "").strip(), _parse_date(str(tr.get("album_release_date") or cur.get("release_date") or cur.get("publish_date") or ""))
    art_id = tr.get("art_id") or cur.get("art_id")
    art_d = {"artwork_url": f"https://f4.bcbits.com/img/a{art_id}_10.jpg"} if art_id else {}
    page_isrc = m_is.group(1) if (m_is := re.search(r'"isrc"\s*:\s*"([A-Z]{2}[A-Z0-9]{3}\d{7})"', page_html)) else None
    out = [{"title": (tc := _split_bc_title(str(trk["title"]).strip(), str(trk.get("artist") or "").strip(), alb_art))[0], "artist": tc[1], "album": alb_title, "bandcamp": url_parse.urljoin(rel_url, str(trk.get("title_link") or "").strip()).split("?", 1)[0] if trk.get("title_link") else rel_url, "release_date": rel_dt, "isrc": trk.get("isrc") or page_isrc, **art_d} for trk in (tr.get("trackinfo") if isinstance(tr.get("trackinfo"), list) else []) if isinstance(trk, dict) and str(trk.get("title") or "").strip()]
    return out or ([{"title": s_title, "artist": alb_art, "album": alb_title, "bandcamp": rel_url, "release_date": rel_dt, "isrc": page_isrc, **art_d}] if (s_title := str(cur.get("title") or "").strip()) else [])

def _extract_bc_candidates(music_html: str, base_url: str) -> list[tuple[str, str]]:
    cands, seen = [], set()
    if m_ci := re.search(r'data-client-items=["\']([^"\']+)["\']', music_html):
        try:
            for it in (raw if isinstance(raw := json.loads(html.unescape(m_ci.group(1))), list) else ()):
                if isinstance(it, dict) and (pu := str(it.get("page_url") or it.get("url") or "").strip()) and (fu := url_parse.urljoin(base_url, pu).split("?", 1)[0]) not in seen:
                    seen.add(fu); cands.append((fu, f"{it.get('title') or ''} {it.get('artist') or ''}".strip()))
        except (json.JSONDecodeError, ValueError):
            pass
    for m in re.finditer(r'<a[^>]+href=["\']((?:https?://[^"\']+)?/(?:album|track)/[^"\'?#]+)["\'][^>]*>([\s\S]*?)</a>', music_html, re.I):
        if (fu := url_parse.urljoin(base_url, m.group(1)).split("?", 1)[0]) not in seen:
            seen.add(fu); cands.append((fu, html.unescape(re.sub(r"<[^>]+>", " ", m.group(2))).strip()))
    return cands

def fetch_bandcamp_catalog_index(bc_urls: Sequence[str], target_hints: Sequence[str] = (), progress_cb: Callable[[str], None] | None = None) -> list[dict[str, Any]]:
    """Crawl Bandcamp /music (including data-client-items) and expand TralbumData track rows."""
    sc_mod, raw_rel = _sc(), []
    hint_toks = {t for h in target_hints for t in sc_mod._sig_tokens(h, 3)}
    for raw_u in bc_urls:
        if not sc_mod._is_http_url(clean_u := str(raw_u or "").strip()):
            continue
        if "/album/" in clean_u or "/track/" in clean_u:
            raw_rel.append(clean_u.split("?", 1)[0]); continue
        callable(progress_cb) and progress_cb(f"Indexing Bandcamp {clean_u}")
        cands = _extract_bc_candidates(sc_mod.curl_fetch_text(clean_u, timeout=9.0), clean_u)
        matched = [u for u, txt in cands if sc_mod._sig_tokens(f"{txt} {url_parse.urlsplit(u).path}", 3) & hint_toks] if hint_toks else []
        raw_rel.extend((matched[:24] if len(cands) > 24 else (matched + [u for u, _ in cands if u not in matched])[:24]) if hint_toks else [u for u, _ in cands[:20]])
    pages = _pool_map(lambda u: (u, sc_mod.curl_fetch_text(u, timeout=9.0)), list(dict.fromkeys(raw_rel)), 4)
    return [row for u, p_html in pages if p_html for row in _parse_bc_page(u, p_html)]

def inspect_bandcamp_release_url(url: str, clean_title: str, primary_artist: str = "", aliases: Sequence[str] = ()) -> dict[str, Any]:
    """Fetch a Bandcamp /album/ or /track/ page and return matching track link, album, date, and ISRC."""
    sc_mod, clean_u = _sc(), str(url or "").strip().split("?", 1)[0]
    if not sc_mod._is_http_url(clean_u) or "bandcamp.com" not in clean_u.lower() or not (p_html := sc_mod.curl_fetch_text(clean_u, timeout=9.0)):
        return {}
    rows = _parse_bc_page(clean_u, p_html)
    if not (hits := [r for r in rows if sc_mod.titles_match_strict(clean_title, str(r.get("title") or ""))]):
        return {}
    if not (primary_artist or aliases):
        return dict(hits[0])
    best = next((r for r in hits if sc_mod._match_artist_or_remix(str(r.get("artist") or ""), str(r.get("title") or ""), primary_artist, aliases)), None) or (hits[0] if len(rows) == 1 or str(hits[0].get("artist") or "").lower() in ("", "various", "various artists") else None)
    return dict(best) if best else {}

def _dz_ok(sc_mod: Any, it: Any, clean_title: str, primary_artist: str, aliases: Sequence[str]) -> bool:
    return isinstance(it, dict) and bool(it.get("id")) and sc_mod.titles_match_strict(clean_title, str(it.get("title") or "")) and sc_mod._match_artist_or_remix(str((it.get("artist") or {}).get("name") or ""), str(it.get("title") or ""), primary_artist, aliases)

def query_apple_and_deezer(search_term: str, clean_title: str, primary_artist: str, aliases: Sequence[str], *, check_songlink: bool = True, album_hint: str | None = None, existing_isrc: str | None = None) -> dict[str, Any]:
    """Query iTunes Search/Lookup, non-polluting song.link/Odesli, and 4-pass Deezer ISRC/UPC/Label."""
    sc_mod, out, term, track_id, dz_id = _sc(), {"links": {}, "sources": []}, (search_term or f"{primary_artist} {clean_title}").strip(), None, None
    for r in (sc_mod._http_get_json(f"https://itunes.apple.com/search?term={url_parse.quote(term)}&entity=song&limit=10") or {}).get("results", []):
        rt, ra, am_url = str(r.get("trackName") or ""), str(r.get("artistName") or ""), sc_mod.clean_store_url("apple_music", r.get("trackViewUrl"))
        if not (sc_mod.titles_match_strict(clean_title, rt) and sc_mod._match_artist_or_remix(ra, rt, primary_artist, aliases)) or sc_mod.is_polluted_store_link("apple_music", am_url, clean_title, primary_artist, aliases, str(r.get("collectionName") or "")):
            continue
        out["sources"].append("Apple Music"); out.update(apple_music=am_url, album=r.get("collectionName"), genre=r.get("primaryGenreName"))
        if am_url:
            out["links"]["apple_music"] = am_url
        out["release_date"] = dt if sc_mod._DATE_RE.match(dt := str(r.get("releaseDate") or "")[:10]) else out.get("release_date")
        out["artwork_url"] = art.replace("100x100bb.jpg", "1400x1400bb.jpg") if (art := str(r.get("artworkUrl100") or "")) else out.get("artwork_url")
        track_id = r.get("trackId")
        if (cid := r.get("collectionId")) and (cr := (sc_mod._http_get_json(f"https://itunes.apple.com/lookup?id={cid}") or {}).get("results", [])) and (lbl := re.sub(r"^[℗©\s()PpCc]*\d{4}\s*[-–—]?\s*", "", str(cr[0].get("copyright") or "")).strip()):
            out["label"] = lbl
        break
    if check_songlink and track_id:
        if (o_key := sc_mod.KeychainSecrets.get_secret("odesli_api_key")) and (sl_j := sc_mod._http_get_json(f"https://api.song.link/v1-alpha.1/links?url={url_parse.quote(out.get('apple_music') or f'https://music.apple.com/us/song/{track_id}')}&key={url_parse.quote(o_key)}")):
            out["song_link_url"], pb = sl_j.get("pageUrl"), (sl_j.get("linksByPlatform") if isinstance(sl_j.get("linksByPlatform"), dict) else {})
            out["links"].update({p: sc_mod.clean_store_url(p, (pb.get(p) or {}).get("url")) for p in _ALLOWED_SONGLINK if (pb.get(p) or {}).get("url")})
            dz_id = m_dz.group(1) if (m_dz := re.search(r"/track/(\d+)", str((pb.get("deezer") or {}).get("url") or ""))) else dz_id
        if not out.get("song_link_url") and (sl_html := sc_mod.curl_fetch_text(sl_u := f"https://song.link/i/{track_id}", timeout=7.0)):
            out["song_link_url"], ext = sl_u, sc_mod.extract_store_urls_from_html(sl_html)
            out["links"].update({p: sc_mod.clean_store_url(p, ext[p]) for p in _ALLOWED_SONGLINK if ext.get(p) and not out["links"].get(p)})
            if "spotify" not in out["links"] and (m_sp := re.search(r"SPOTIFY_TRACK::([A-Za-z0-9]+)", sl_html)):
                out["links"]["spotify"] = f"https://open.spotify.com/track/{m_sp.group(1)}"
            dz_id = m_dz.group(1) if (m_dz := re.search(r"(?:deezer\.com/(?:[a-z]+/)?track/|DEEZER_SONG::)(\d+)", sl_html)) else dz_id
    dz_queries = [f"https://api.deezer.com/search?q={url_parse.quote(term)}&limit=15"]
    if (eff_alb := str(out.get("album") or album_hint or "").strip()) and (alb_stem := _ALBUM_STEM_RE.sub("", eff_alb).strip()):
        q_alb = f'track:"{clean_title}" album:"{alb_stem}"'
        dz_queries.append(f"https://api.deezer.com/search?q={url_parse.quote(q_alb)}&limit=10")
    dz_queries.append(f"https://api.deezer.com/search?q={url_parse.quote(f'{clean_title} Original Mix')}&limit=15")
    if not dz_id and existing_isrc and str(existing_isrc).strip() and _dz_ok(sc_mod, dz_i := sc_mod._http_get_json(f"https://api.deezer.com/track/isrc:{url_parse.quote(str(existing_isrc).strip())}"), clean_title, primary_artist, aliases):
        dz_id = str(dz_i["id"])  # type: ignore[index]
    dz_id = dz_id or next((str(it["id"]) for dz_u in dz_queries for it in (sc_mod._http_get_json(dz_u) or {}).get("data", []) if _dz_ok(sc_mod, it, clean_title, primary_artist, aliases)), None)
    if dz_id and (dz_t := sc_mod._http_get_json(f"https://api.deezer.com/track/{dz_id}")):
        out["sources"].append("Deezer"); out["isrc"] = dz_t.get("isrc") or out.get("isrc")
        out["release_date"] = dt if (not out.get("release_date") and sc_mod._DATE_RE.match(dt := str(dz_t.get("release_date") or "")[:10])) else out.get("release_date")
        alb = dz_t.get("album") if isinstance(dz_t.get("album"), dict) else {}
        out.setdefault("album", alb.get("title")); out.setdefault("artwork_url", alb.get("cover_xl") or alb.get("cover_big"))
        if (alb_id := alb.get("id")) and (dz_a := sc_mod._http_get_json(f"https://api.deezer.com/album/{alb_id}")):
            out["upc"] = dz_a.get("upc") or out.get("upc"); out.setdefault("label", dz_a.get("label"))
    return out

def _apply_mb_direct(sc_mod: Any, out: dict[str, Any], clean_title: str, primary_artist: str, aliases: Sequence[str], q_art: str, isrc: str | None) -> None:
    mb_q = f'recording:"{clean_title}" AND artist:"{q_art}"'
    mb_url = f"https://musicbrainz.org/ws/2/isrc/{url_parse.quote(isrc.strip())}?inc=url-rels+releases+artist-credits&fmt=json" if (isrc and isrc.strip()) else f"https://musicbrainz.org/ws/2/recording?query={url_parse.quote(mb_q)}&fmt=json&limit=5"
    for rec in ((sc_mod._http_get_json(mb_url, headers={"User-Agent": f"StudioVault/{__version__}"}) or {}).get("recordings") or ()):
        rec_t, rec_a = str(rec.get("title") or "").strip(), " ".join(str(ac.get("name") or "") for ac in (rec.get("artist-credit") or ()) if isinstance(ac, dict)).strip()
        if rec_t and rec_a and sc_mod.titles_match_strict(clean_title, rec_t) and sc_mod.artist_matches_studio(rec_a, primary_artist, aliases):
            out["sources"].append("MusicBrainz")
            for rel in (r for r in (rec.get("releases") or ()) if isinstance(r, dict)):
                out.setdefault("album", rel.get("title"))
                out["release_date"] = dt if (not out.get("release_date") and sc_mod._DATE_RE.match(dt := str(rel.get("date") or "")[:10])) else out.get("release_date")
                for li in (x for x in (rel.get("label-info") or ()) if isinstance(x, dict)):
                    out.setdefault("catalog_number", li.get("catalog-number")); out.setdefault("label", (li.get("label") or {}).get("name") if isinstance(li.get("label"), dict) else None)
            for r_rel in (x for x in (rec.get("relations") or ()) if isinstance(x, dict) and isinstance(x.get("url"), dict)):
                out["links"].update({lk: lv for lk, lv in sc_mod.extract_store_urls_from_html(str(r_rel["url"].get("resource") or "")).items() if not out["links"].get(lk)})
            return

def query_discogs_mb_traxsource(skill_bridge: Any, clean_title: str, primary_artist: str, aliases: Sequence[str], *, include_traxsource: bool = False, isrc: str | None = None) -> dict[str, Any]:
    """Query Discogs and MusicBrainz (skill_bridge + WS/2 fallback) plus optional Traxsource search."""
    sc_mod, out = _sc(), {"links": {}, "sources": []}
    tl, q_art = (skill_bridge.get_lib("track_lookup") if skill_bridge is not None else None), (primary_artist or (aliases[0] if aliases else ""))
    if tl is not None and q_art:
        if callable(getattr(tl, "search_musicbrainz", None)) and (mb := tl.search_musicbrainz(clean_title, q_art)) and (mb_t := str(mb.get("title") or "").strip()) and (mb_a := str(mb.get("artist") or "").strip()) and sc_mod.titles_match_strict(clean_title, mb_t) and sc_mod.artist_matches_studio(mb_a, primary_artist, aliases):
            out["sources"].append("MusicBrainz"); out.update({k: mb[k] for k in ("album", "release_date", "label", "catalog_number", "isrc", "upc") if mb.get(k)})
            out["links"].update({k: v for k, v in dict(mb.get("links") or {}).items() if v})
        if callable(getattr(tl, "search_discogs", None)) and (dg := tl.search_discogs(clean_title, q_art)):
            raw_dg = str(dg.get("title") or ""); dg_art, dg_trk = raw_dg.split(" - ", 1) if " - " in raw_dg else (raw_dg, raw_dg)
            if sc_mod.titles_match_strict(clean_title, dg_trk) and sc_mod._match_artist_or_remix(dg_art, dg_trk, primary_artist, aliases):
                out["sources"].append("Discogs"); out.update({k: dg[k] for k in ("label", "catalog_number", "release_date", "upc") if dg.get(k) and not out.get(k)})
    if "MusicBrainz" not in out["sources"] and (isrc or (clean_title and q_art)):
        _apply_mb_direct(sc_mod, out, clean_title, primary_artist, aliases, q_art, isrc)
    if include_traxsource and (tx_html := sc_mod.curl_fetch_text(f"https://www.traxsource.com/search?term={url_parse.quote(f'{q_art} {clean_title}'.strip())}", timeout=7.0)) and "just a moment..." not in tx_html.lower():
        for m in re.finditer(r'<div[^>]*class="[^"]*trk-cell title[^"]*"[^>]*>[\s\S]*?<a[^>]+href="(/track/\d+/[^"]+)"[^>]*>([^<]+)</a>([\s\S]{0,600})', tx_html, re.I):
            if sc_mod.titles_match_strict(clean_title, t_txt := html.unescape(m.group(2)).strip()) and sc_mod._match_artist_or_remix(html.unescape(re.sub(r"<[^>]+>", " ", m.group(3))), t_txt, primary_artist, aliases):
                out["sources"].append("Traxsource"); out["links"]["traxsource"] = f"https://www.traxsource.com{m.group(1).split('?', 1)[0]}"; break
    return out
