"""macOS Keychain catalog credential store and multi-store metadata/link connectors."""

from __future__ import annotations

import base64, email.utils, hashlib, html, http.client, json, logging, os, re, ssl, subprocess, threading, time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib import error as url_err, parse as url_parse, request as url_req
from studio_vault.config.settings import AppSettings, load_static_defaults

logger = logging.getLogger("studio_vault.core.connectors")
_SAFARI_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.6 Safari/605.1.15"
_DEFAULT_LINKS = ("spotify", "apple_music", "soundcloud", "beatport", "traxsource", "bandcamp", "smart_link")
_STOPWORDS = frozenset({"mix", "original", "extended", "radio", "edit", "club", "dub", "remix", "bootleg", "feat", "ft", "version", "the", "a", "an"})
_MIX_TAG_RE = re.compile(r"\s*\[[^\]]*\]|\s*\([^)]*(?:extended|radio|original|club|dub|instrumental|acapella|bootleg|remix|edit|vip|rework|flip|mashup|version|mix|master|feat\.?|ft\.?)[^)]*\)", re.I)
_HYPHEN_MIX_RE = re.compile(r"\s+-\s+(?:extended|radio|original|club|dub|instrumental|bootleg|remix|edit).*$", re.I)
_SC_BAD_HANDLES = frozenset({"search", "pages", "discover", "you", "stream", "charts", "terms-of-use", "privacy", "imprint", "jobs", "press", "mobile", "pro", "creators", "upload", "people"})
_SC_BAD_SEGS = frozenset({"sets", "tracks", "albums", "reposts", "likes", "followers", "following", "popular-tracks", "comments", "recommended"})
_DATE_RE, _HTTP_ERRS = re.compile(r"^\d{4}-\d{2}-\d{2}$"), (OSError, http.client.HTTPException, url_err.URLError, ValueError, json.JSONDecodeError)
_STORE_PATTERNS: tuple[tuple[str, re.Pattern[str], bool], ...] = (
    ("spotify", re.compile(r"https://open\.spotify\.com/track/[A-Za-z0-9]+"), True), ("apple_music", re.compile(r"https://(?:geo\.)?music\.apple\.com/[^\s\"'<>\\)]+"), False), ("beatport", re.compile(r"https://(?:www\.)?beatport\.com/track/[^\s\"'<>\\)]+"), True), ("traxsource", re.compile(r"https://(?:www\.)?traxsource\.com/track/\d+/[^\s\"'<>\\)]+"), True), ("bandcamp", re.compile(r"https://[a-z0-9-]+\.bandcamp\.com/(?:track|album)/[^\s\"'<>\\)]+", re.I), True),
)
_SPOTIFY_LOCK, _SPOTIFY_CACHE = threading.Lock(), {"token": "", "expires_at": 0.0, "cred_sig": ""}

class KeychainSecrets:
    """macOS Keychain credential storage for optional catalog API keys."""
    SERVICE_NAME, ACCOUNTS = "com.studiovault.app.catalog", ("spotify_client_id", "spotify_client_secret", "odesli_api_key")
    _store_override: dict[str, str] | None = None

    @staticmethod
    def _run_security(args: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["/usr/bin/security", *args], capture_output=True, text=True, check=False, timeout=5.0)

    @classmethod
    def _access(cls, op: str, account: str, value: str = "") -> str | bool:
        if not (acct := str(account or "").strip()):
            if op == "set":
                raise ValueError("Keychain account name is required.")
            return "" if op == "get" else False
        clean, op = str(value or "").strip(), ("del" if op == "set" and not str(value or "").strip() else op)
        if op != "get" and acct.startswith("spotify_"):
            with _SPOTIFY_LOCK:
                _SPOTIFY_CACHE.update(token="", expires_at=0.0, cred_sig="")
        if cls._store_override is not None:
            return str(cls._store_override.get(acct) or "").strip() if op == "get" else ((cls._store_override.__setitem__(acct, clean) or True) if op == "set" else (cls._store_override.pop(acct, None) is not None))
        if raw_fake := os.environ.get("STUDIO_VAULT_KEYCHAIN_FAKE_FILE", "").strip():
            path = Path(os.path.expanduser(raw_fake))
            try:
                ld = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
                data = {str(k): str(v) for k, v in ld.items() if isinstance(v, str)} if isinstance(ld, dict) else {}
            except (OSError, json.JSONDecodeError, ValueError):
                data = {}
            if op == "get":
                return str(data.get(acct) or "").strip()
            existed = (data.pop(acct, None) is not None) if op == "del" else (data.__setitem__(acct, clean) or True)
            try:
                path.parent.mkdir(parents=True, exist_ok=True); path.write_text(json.dumps(data), encoding="utf-8"); os.chmod(path, 0o600)
                return existed
            except OSError:
                return False
        cmds = {"get": ["find-generic-password", "-s", cls.SERVICE_NAME, "-a", acct, "-w"], "set": ["add-generic-password", "-U", "-s", cls.SERVICE_NAME, "-a", acct, "-w", clean], "del": ["delete-generic-password", "-s", cls.SERVICE_NAME, "-a", acct]}
        try:
            proc = cls._run_security(cmds[op])
            return (proc.stdout.strip() if proc.returncode == 0 else "") if op == "get" else (proc.returncode == 0)
        except (OSError, subprocess.SubprocessError):
            return "" if op == "get" else False

    @classmethod
    def get_secret(cls, account: str) -> str: return str(cls._access("get", account))
    @classmethod
    def set_secret(cls, account: str, value: str) -> bool: return bool(cls._access("set", account, value))
    @classmethod
    def delete_secret(cls, account: str) -> bool: return bool(cls._access("del", account))
    @classmethod
    def credentials_status(cls) -> dict[str, bool]:
        return {"spotify_configured": bool(cls.get_secret("spotify_client_id") and cls.get_secret("spotify_client_secret")), "odesli_configured": bool(cls.get_secret("odesli_api_key"))}

def normalize_links_dict(raw_links: Mapping[str, Any] | None) -> dict[str, str | None]:
    """Normalize store link keys to defaults.json['supported_links'], migrating hypeddit -> smart_link."""
    raw = load_static_defaults().get("supported_links")
    keys = tuple(str(k).strip() for k in raw if k and str(k).strip() != "hypeddit") if isinstance(raw, (list, tuple)) and raw else _DEFAULT_LINKS
    src = dict(raw_links) if isinstance(raw_links, Mapping) else {}
    return {k: (str((src.get("smart_link") or src.get("hypeddit") or "") if k == "smart_link" else (src.get(k) or "")).strip() or None) for k in keys}

def clean_search_title(title: str) -> str:
    """Strip trailing mix/edit/bootleg parentheticals and bracket tags for clean store queries."""
    return (_HYPHEN_MIX_RE.sub("", _MIX_TAG_RE.sub("", raw)).strip(" -") or raw) if (raw := str(title or "").strip()) else ""

def titles_match_strict(query_title: str, cand_title: str) -> bool:
    """Strictly match track titles with collapsed alphanumeric check and single-token guard."""
    if not query_title or not cand_title:
        return False
    q_base, c_base = clean_search_title(query_title), clean_search_title(cand_title)
    q_col, c_col = re.sub(r"[^a-z0-9]", "", q_base.lower()), re.sub(r"[^a-z0-9]", "", c_base.lower())
    if q_col and q_col == c_col:
        return True
    if "(" not in c_base and "[" not in c_base and len(q_np := re.sub(r"[^a-z0-9]", "", re.sub(r"\([^)]*\)|\[[^\]]*\]", "", q_base).lower())) >= 5 and q_np == c_col:
        return True
    q_sig, c_sig = {t for t in re.findall(r"[a-z0-9]+", q_base.lower()) if t not in _STOPWORDS}, {t for t in re.findall(r"[a-z0-9]+", c_base.lower()) if t not in _STOPWORDS}
    return False if not q_sig else ((c_sig == q_sig) if len(q_sig) == 1 else ((len(q_sig & c_sig) / len(q_sig)) >= 0.65))

def _norm_artist(text: str) -> str:
    return " ".join(str(text or "").lower().replace("-", " ").split())

def artist_matches_studio(cand_text: str, primary_artist: str, aliases: Sequence[str] = ()) -> bool:
    """Verify primary_artist or an alias matches cand_text via substring or multi-word subset."""
    if not (cand_norm := _norm_artist(cand_text)):
        return False
    cand_toks = set(re.findall(r"[a-z0-9]+", cand_norm))
    return any((n_norm := _norm_artist(n)) and (n_norm in cand_norm or (len(nt := set(re.findall(r"[a-z0-9]+", n_norm))) >= 2 and nt <= cand_toks)) for n in (primary_artist, *aliases))

def _match_artist_or_remix(cand_artist: str, cand_title: str, primary_artist: str, aliases: Sequence[str]) -> bool:
    return artist_matches_studio(cand_artist, primary_artist, aliases) or any(artist_matches_studio(m.group(1), primary_artist, aliases) for m in re.finditer(r"\(([^)]*(?:remix|edit|bootleg|rework)[^)]*)\)", str(cand_title or ""), re.I))

def _is_http_url(url: str) -> bool:
    try:
        p = url_parse.urlsplit(str(url or "").strip())
        return p.scheme.lower() in ("http", "https") and bool(p.netloc)
    except ValueError:
        return False

def curl_fetch_text(url: str, timeout: float = 8.0) -> str:
    """Fetch HTML/text from a public HTTP(S) URL via /usr/bin/curl with Safari User-Agent."""
    if not _is_http_url(clean := str(url or "").strip()):
        return ""
    try:
        return proc.stdout if (proc := subprocess.run(["/usr/bin/curl", "-sL", "--max-time", str(max(1.0, float(timeout))), "-A", _SAFARI_UA, clean], capture_output=True, text=True, check=False, timeout=float(timeout) + 2.0)).returncode == 0 else ""
    except (OSError, subprocess.SubprocessError, ValueError):
        return ""

def _http_get_json(url: str, headers: dict[str, str] | None = None, timeout: float = 8.0) -> dict[str, Any] | None:
    if not _is_http_url(url):
        return None
    try:
        with url_req.urlopen(url_req.Request(url, headers={"User-Agent": "StudioVault/0.5.0", **(headers or {})}), timeout=timeout, context=ssl.create_default_context()) as resp:
            return parsed if isinstance(parsed := json.loads(resp.read().decode("utf-8", errors="replace")), dict) else None
    except _HTTP_ERRS:
        return None

def extract_store_urls_from_html(raw_html: str) -> dict[str, str]:
    """Extract clean streaming/store URLs embedded inside HTML or JSON hydration payloads."""
    if not raw_html:
        return {}
    text = html.unescape(raw_html).replace("\\/", "/").replace("\\u002F", "/").replace("\\u002f", "/")
    found = {k: ((m.group(0).split("?", 1)[0] if sq else m.group(0)).rstrip(".,;/" if k == "beatport" else ".,;?&")) for k, pat, sq in _STORE_PATTERNS if (m := pat.search(text))}
    if "bandcamp" not in found and ("bandcamp" in text.lower() or "tralbumdata" in text.lower()) and (m := re.search(r'<link[^>]+rel=["\']canonical["\'][^>]+href=["\'](https://[^"\']+/(?:track|album)/[^"\']+)["\']', text, re.I)):
        found["bandcamp"] = m.group(1).split("?", 1)[0].rstrip(".,;")
    if sc := next((f"https://soundcloud.com/{m.group(1)}/{m.group(2)}" for m in re.finditer(r"https://(?:www\.)?soundcloud\.com/([a-zA-Z0-9_-]+)/([a-zA-Z0-9_-]+)", text) if m.group(1).lower() not in _SC_BAD_HANDLES and m.group(2).lower() not in _SC_BAD_SEGS), None):
        found["soundcloud"] = sc
    return found

def expand_smart_link_urls(page_url: str, timeout: float = 7.0) -> dict[str, str]:
    """Fetch a Smart Link / promo landing page and extract direct store URLs."""
    return extract_store_urls_from_html(raw) if (_is_http_url(page_url) and (raw := curl_fetch_text(page_url, timeout=timeout))) else {}

def infer_profile_urls(storage: Any, settings: AppSettings) -> tuple[str, list[str]]:
    """Derive SoundCloud and Bandcamp profile URLs from existing project.json links if unconfigured."""
    sc_url, bc_urls = str(settings.soundcloud_profile_url or "").strip(), list(settings.bandcamp_profile_urls or [])
    if (sc_url and bc_urls) or storage is None or not hasattr(storage, "list_raw_project_rows"):
        return sc_url, bc_urls
    bc_seen = set(bc_urls)
    for row in storage.list_raw_project_rows():
        if not isinstance(links := (row.get("release") or {}).get("links") if isinstance(row.get("release"), dict) else None, dict):
            continue
        if not sc_url and isinstance(sc_raw := links.get("soundcloud"), str) and "soundcloud.com/" in sc_raw:
            if m_in := re.search(r"[?&]in=([a-zA-Z0-9_-]+)/sets/", sc_raw):
                sc_url = f"https://soundcloud.com/{m_in.group(1)}"
            elif (m_sc := re.search(r"soundcloud\.com/([a-zA-Z0-9_-]+)/", sc_raw)) and m_sc.group(1).lower() not in _SC_BAD_HANDLES:
                sc_url = f"https://soundcloud.com/{m_sc.group(1)}"
        if isinstance(bc_raw := links.get("bandcamp"), str) and (m_bc := re.search(r"https?://([a-z0-9-]+)\.bandcamp\.com", bc_raw, re.I)) and (mu := f"https://{m_bc.group(1).lower()}.bandcamp.com/music") not in bc_seen:
            bc_seen.add(mu); bc_urls.append(mu)
    return sc_url, bc_urls

def fetch_soundcloud_catalog_index(profile_url: str) -> list[dict[str, Any]]:
    """Parse SoundCloud SSR __sc_hydration for released tracks, promo purchase URLs, and ISRCs."""
    if not _is_http_url(clean := str(profile_url or "").strip()):
        return []
    parts = url_parse.urlsplit(clean)
    if not (segs := [s for s in parts.path.split("/") if s]):
        return []
    base, items, seen, dec = f"{parts.scheme}://{parts.netloc}/{segs[0]}", [], set(), json.JSONDecoder()
    for url in dict.fromkeys([clean, f"{base}/tracks"] if "/sets/" in parts.path else [f"{base}/sets/released-music", f"{base}/tracks"]):
        if not (raw_html := curl_fetch_text(url, timeout=10.0)) or not (m_h := re.search(r"window\.__sc_hydration\s*=\s*", raw_html)):
            continue
        try:
            hyd, _ = dec.raw_decode(raw_html, m_h.end())
        except json.JSONDecodeError:
            continue
        for ent in (hyd if isinstance(hyd, list) else ()):
            k, d = (ent.get("hydratable"), ent.get("data")) if isinstance(ent, dict) else (None, None)
            chunk = [d] if (k == "sound" and isinstance(d, dict)) else (d.get("tracks") or [] if k == "playlist" and isinstance(d, dict) else (d["collection"] if isinstance(d, dict) and isinstance(d.get("collection"), list) else []))
            for trk in (t for t in chunk if isinstance(t, dict)):
                if (title := str(trk.get("title") or "").strip()) and (perm := str(trk.get("permalink_url") or "").split("?", 1)[0].strip()) and perm not in seen:
                    seen.add(perm)
                    pm, dt, pur = (trk.get("publisher_metadata") if isinstance(trk.get("publisher_metadata"), dict) else {}), str(trk.get("release_date") or trk.get("display_date") or trk.get("created_at") or "")[:10], str(trk.get("purchase_url") or "").strip()
                    items.append({"title": title, "artist": str(pm.get("artist") or (trk.get("user") or {}).get("username") or "").strip(), "soundcloud": perm, "purchase_url": pur if _is_http_url(pur) else None, "release_date": dt if _DATE_RE.match(dt) else None, "isrc": pm.get("isrc") or None, "upc": pm.get("upc_or_ean") or pm.get("upc") or None, "label": trk.get("label_name") or pm.get("publisher") or None})
    return items

def _parse_bc_page(rel_url: str, page_html: str) -> list[dict[str, Any]]:
    try:
        tr = json.loads(html.unescape(m.group(1))) if (m := re.search(r'data-tralbum="([^"]+)"', page_html)) else (json.JSONDecoder().raw_decode(page_html, m_js.end() - 1)[0] if (m_js := re.search(r"TralbumData\s*=\s*\{", page_html)) else None)
    except (json.JSONDecodeError, ValueError):
        return []
    if not isinstance(tr, dict):
        return []
    cur = tr.get("current") if isinstance(tr.get("current"), dict) else {}
    alb_title = (str(cur.get("title") or "").strip() or None) if (tr.get("item_type") == "album" or "/album/" in rel_url) else None
    alb_art, raw_dt = str(tr.get("artist") or cur.get("artist") or "").strip(), str(tr.get("album_release_date") or cur.get("release_date") or cur.get("publish_date") or "").strip()
    try:
        rel_dt = raw_dt[:10] if re.match(r"^\d{4}-\d{2}-\d{2}", raw_dt) else (email.utils.parsedate_to_datetime(raw_dt).strftime("%Y-%m-%d") if raw_dt else None)
    except (TypeError, ValueError):
        rel_dt = None
    rows = tr.get("trackinfo") if isinstance(tr.get("trackinfo"), list) else []
    out = [{"title": str(trk["title"]).strip(), "artist": str(trk.get("artist") or alb_art).strip(), "album": alb_title, "bandcamp": url_parse.urljoin(rel_url, str(trk.get("title_link") or "").strip()).split("?", 1)[0] if trk.get("title_link") else rel_url, "release_date": rel_dt, "isrc": trk.get("isrc") or None} for trk in rows if isinstance(trk, dict) and str(trk.get("title") or "").strip()]
    return out or ([{"title": s_title, "artist": alb_art, "album": alb_title, "bandcamp": rel_url, "release_date": rel_dt, "isrc": None}] if (s_title := str(cur.get("title") or "").strip()) else [])

def fetch_bandcamp_catalog_index(bc_urls: Sequence[str]) -> list[dict[str, Any]]:
    """Crawl Bandcamp /music or /album pages via curl and expand TralbumData track rows."""
    rel_urls, seen = [], set()
    for raw_u in bc_urls:
        if not _is_http_url(clean_u := str(raw_u or "").strip()):
            continue
        if "/album/" in clean_u or "/track/" in clean_u:
            if (b := clean_u.split("?", 1)[0]) not in seen:
                seen.add(b); rel_urls.append(b)
            continue
        for idx, m in enumerate(re.finditer(r'href=["\']((?:https?://[^"\']+)?/(?:album|track)/[^"\'?#]+)', curl_fetch_text(clean_u, timeout=9.0))):
            if (joined := url_parse.urljoin(clean_u, m.group(1)).split("?", 1)[0]) not in seen:
                seen.add(joined); rel_urls.append(joined)
            if idx >= 11:
                break
    return [row for u in rel_urls if (p_html := curl_fetch_text(u, timeout=9.0)) for row in _parse_bc_page(u, p_html)]

def query_apple_and_deezer(search_term: str, clean_title: str, primary_artist: str, aliases: Sequence[str], *, check_songlink: bool = True) -> dict[str, Any]:
    """Query iTunes Search/Lookup, bridge via song.link/Odesli, and fetch Deezer ISRC/UPC/Label."""
    out: dict[str, Any] = {"links": {}, "sources": []}
    term, track_id, dz_id = (search_term or f"{primary_artist} {clean_title}").strip(), None, None
    for r in (_http_get_json(f"https://itunes.apple.com/search?term={url_parse.quote(term)}&entity=song&limit=5") or {}).get("results", []):
        if not (titles_match_strict(clean_title, rt := str(r.get("trackName") or "")) and _match_artist_or_remix(str(r.get("artistName") or ""), rt, primary_artist, aliases)):
            continue
        out["sources"].append("Apple Music")
        out.update(apple_music=r.get("trackViewUrl"), album=r.get("collectionName"), genre=r.get("primaryGenreName"))
        if _DATE_RE.match(dt := str(r.get("releaseDate") or "")[:10]):
            out["release_date"] = dt
        if art := str(r.get("artworkUrl100") or ""):
            out["artwork_url"] = art.replace("100x100bb.jpg", "1400x1400bb.jpg")
        track_id = r.get("trackId")
        if (cid := r.get("collectionId")) and (cr := (_http_get_json(f"https://itunes.apple.com/lookup?id={cid}") or {}).get("results", [])) and (lbl := re.sub(r"^[℗©\s()PpCc]*\d{4}\s*[-–—]?\s*", "", str(cr[0].get("copyright") or "")).strip()):
            out["label"] = lbl
        break
    if check_songlink and track_id:
        if (o_key := KeychainSecrets.get_secret("odesli_api_key")) and (sl_j := _http_get_json(f"https://api.song.link/v1-alpha.1/links?url={url_parse.quote(out.get('apple_music') or f'https://music.apple.com/us/song/{track_id}')}&key={url_parse.quote(o_key)}")):
            out["song_link_url"], pb = sl_j.get("pageUrl"), (sl_j.get("linksByPlatform") if isinstance(sl_j.get("linksByPlatform"), dict) else {})
            out["links"].update({p: (pb.get(p) or {}).get("url") for p in ("spotify", "soundcloud", "bandcamp", "beatport", "traxsource") if (pb.get(p) or {}).get("url")})
            if m_dz := re.search(r"/track/(\d+)", str((pb.get("deezer") or {}).get("url") or "")):
                dz_id = m_dz.group(1)
        if not out.get("song_link_url") and (sl_html := curl_fetch_text(sl_u := f"https://song.link/i/{track_id}", timeout=7.0)):
            out["song_link_url"] = sl_u; out["links"].update(extract_store_urls_from_html(sl_html))
            if "spotify" not in out["links"] and (m_sp := re.search(r"SPOTIFY_TRACK::([A-Za-z0-9]+)", sl_html)):
                out["links"]["spotify"] = f"https://open.spotify.com/track/{m_sp.group(1)}"
            if m_dz := re.search(r"(?:deezer\.com/(?:[a-z]+/)?track/|DEEZER_SONG::)(\d+)", sl_html):
                dz_id = m_dz.group(1)
    dz_id = dz_id or next((str(it.get("id") or "") for it in (_http_get_json(f"https://api.deezer.com/search?q={url_parse.quote(term)}&limit=5") or {}).get("data", []) if titles_match_strict(clean_title, str(it.get("title") or "")) and _match_artist_or_remix(str((it.get("artist") or {}).get("name") or ""), str(it.get("title") or ""), primary_artist, aliases)), None)
    if dz_id and (dz_t := _http_get_json(f"https://api.deezer.com/track/{dz_id}")):
        out["sources"].append("Deezer"); out["isrc"] = dz_t.get("isrc") or out.get("isrc")
        if not out.get("release_date") and _DATE_RE.match(dt := str(dz_t.get("release_date") or "")[:10]):
            out["release_date"] = dt
        alb = dz_t.get("album") if isinstance(dz_t.get("album"), dict) else {}
        out.setdefault("album", alb.get("title")); out.setdefault("artwork_url", alb.get("cover_xl") or alb.get("cover_big"))
        if (alb_id := alb.get("id")) and (dz_a := _http_get_json(f"https://api.deezer.com/album/{alb_id}")):
            out["upc"] = dz_a.get("upc") or out.get("upc"); out.setdefault("label", dz_a.get("label"))
    return out

def _spotify_access_token() -> str:
    cid, csec = KeychainSecrets.get_secret("spotify_client_id"), KeychainSecrets.get_secret("spotify_client_secret")
    if not cid or not csec:
        return ""
    sig, now = hashlib.sha256(f"{cid}:{csec}".encode("utf-8")).hexdigest(), time.time()
    with _SPOTIFY_LOCK:
        if _SPOTIFY_CACHE["token"] and _SPOTIFY_CACHE["cred_sig"] == sig and _SPOTIFY_CACHE["expires_at"] > now + 30:
            return str(_SPOTIFY_CACHE["token"])
    auth = base64.b64encode(f"{cid}:{csec}".encode("utf-8")).decode("ascii")
    try:
        req = url_req.Request("https://accounts.spotify.com/api/token", data=b"grant_type=client_credentials", headers={"Authorization": f"Basic {auth}", "Content-Type": "application/x-www-form-urlencoded", "User-Agent": "StudioVault/0.5.0"})
        with url_req.urlopen(req, timeout=8.0, context=ssl.create_default_context()) as resp:
            tok_d = json.loads(resp.read().decode("utf-8"))
        if tok := str(tok_d.get("access_token") or ""):
            with _SPOTIFY_LOCK:
                _SPOTIFY_CACHE.update(token=tok, expires_at=now + float(tok_d.get("expires_in") or 3600), cred_sig=sig)
        return tok
    except _HTTP_ERRS:
        return ""

def query_spotify_track(clean_title: str, primary_artist: str, aliases: Sequence[str], isrc: str | None = None) -> dict[str, Any]:
    """Query Spotify Web API via Keychain Client Credentials when configured."""
    if not KeychainSecrets.credentials_status()["spotify_configured"] or not (token := _spotify_access_token()):
        return {}
    queries, hdrs = ([f"isrc:{isrc.strip()}"] if isrc and isrc.strip() else []) + [f'track:"{clean_title}" artist:"{primary_artist}"' if primary_artist else f'track:"{clean_title}"'], {"Authorization": f"Bearer {token}"}
    for q in queries:
        for trk in ((_http_get_json(f"https://api.spotify.com/v1/search?q={url_parse.quote(q)}&type=track&limit=5", headers=hdrs) or {}).get("tracks") or {}).get("items", []):
            t_name, art_s = str(trk.get("name") or ""), ", ".join(str(a.get("name") or "") for a in (trk.get("artists") or []) if isinstance(a, dict))
            if titles_match_strict(clean_title, t_name) and _match_artist_or_remix(art_s, t_name, primary_artist, aliases):
                alb, imgs = trk.get("album") if isinstance(trk.get("album"), dict) else {}, (trk.get("album") or {}).get("images") or []
                out: dict[str, Any] = {"sources": ["Spotify"], "spotify": (trk.get("external_urls") or {}).get("spotify") or f"https://open.spotify.com/track/{trk.get('id')}", "album": alb.get("name"), "release_date": str(alb.get("release_date") or "")[:10] or None, "isrc": (trk.get("external_ids") or {}).get("isrc"), "artwork_url": imgs[0].get("url") if imgs else None}
                if (alb_id := alb.get("id")) and (alb_d := _http_get_json(f"https://api.spotify.com/v1/albums/{alb_id}", headers=hdrs)):
                    out["upc"], out["label"] = (alb_d.get("external_ids") or {}).get("upc"), alb_d.get("label")
                return out
    return {}

def query_discogs_mb_traxsource(skill_bridge: Any, clean_title: str, primary_artist: str, aliases: Sequence[str], *, include_traxsource: bool = False) -> dict[str, Any]:
    """Query Discogs and MusicBrainz via skill_bridge plus optional single-track Traxsource search."""
    out: dict[str, Any] = {"links": {}, "sources": []}
    tl, q_art = (skill_bridge.get_lib("track_lookup") if skill_bridge is not None else None), (primary_artist or (aliases[0] if aliases else ""))
    if tl is not None and q_art:
        if callable(getattr(tl, "search_musicbrainz", None)) and (mb := tl.search_musicbrainz(clean_title, q_art)) and titles_match_strict(clean_title, str(mb.get("title") or clean_title)) and artist_matches_studio(str(mb.get("artist") or q_art), primary_artist, aliases):
            out["sources"].append("MusicBrainz"); out.update({k: mb[k] for k in ("album", "release_date", "label", "catalog_number", "isrc", "upc") if mb.get(k)})
            out["links"].update({k: v for k, v in dict(mb.get("links") or {}).items() if v})
        if callable(getattr(tl, "search_discogs", None)) and (dg := tl.search_discogs(clean_title, q_art)):
            raw_dg = str(dg.get("title") or "")
            dg_art, dg_trk = raw_dg.split(" - ", 1) if " - " in raw_dg else (raw_dg, raw_dg)
            if titles_match_strict(clean_title, dg_trk) and _match_artist_or_remix(dg_art, dg_trk, primary_artist, aliases):
                out["sources"].append("Discogs"); out.update({k: dg[k] for k in ("label", "catalog_number", "release_date", "upc") if dg.get(k) and not out.get(k)})
    if include_traxsource and (tx_html := curl_fetch_text(f"https://www.traxsource.com/search?term={url_parse.quote(f'{q_art} {clean_title}'.strip())}", timeout=7.0)):
        for m in re.finditer(r'<div[^>]*class="[^"]*trk-cell title[^"]*"[^>]*>[\s\S]*?<a[^>]+href="(/track/\d+/[^"]+)"[^>]*>([^<]+)</a>([\s\S]{0,600})', tx_html, re.I):
            if titles_match_strict(clean_title, t_txt := html.unescape(m.group(2)).strip()) and _match_artist_or_remix(html.unescape(re.sub(r"<[^>]+>", " ", m.group(3))), t_txt, primary_artist, aliases):
                out["sources"].append("Traxsource"); out["links"]["traxsource"] = f"https://www.traxsource.com{m.group(1).split('?', 1)[0]}"; break
    return out
