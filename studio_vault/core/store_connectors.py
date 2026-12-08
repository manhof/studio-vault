"""macOS Keychain catalog credential store, URL sanitizers, matching guards, and Spotify API connector."""

from __future__ import annotations

import base64, hashlib, html, http.client, json, logging, os, re, ssl, subprocess, threading, time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib import error as url_err, parse as url_parse, request as url_req
from studio_vault import __version__
from studio_vault.config.settings import AppSettings, load_static_defaults

logger = logging.getLogger("studio_vault.core.connectors")
_SAFARI_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.6 Safari/605.1.15"
_DEFAULT_LINKS = ("spotify", "apple_music", "soundcloud", "youtube", "beatport", "traxsource", "bandcamp", "smart_link")
_STOPWORDS = frozenset({"mix", "original", "extended", "radio", "edit", "club", "dub", "remix", "bootleg", "feat", "ft", "version", "the", "a", "an", "to", "be", "in", "on", "of", "at", "by", "for", "with", "from", "and", "or"})
_MIX_TAG_RE = re.compile(r"\s*\[[^\]]*\]|\s*\([^)]*(?:extended|radio|original|club|dub|instrumental|acapella|bootleg|remix|edit|vip|rework|flip|mashup|version|mix|master|feat\.?|ft\.?)[^)]*\)", re.I)
_HYPHEN_MIX_RE = re.compile(r"\s+-\s+(?:extended|radio|original|club|dub|instrumental|bootleg|remix|edit|mashup).*$", re.I)
_SC_PREFIX_RE = re.compile(r"^(?:\s*(?:free\s+download|premiere)\s*:\s*)+", re.I)
_SC_FREE_DL_RE = re.compile(r"\s*/\s*free\s+download\b.*$", re.I)
_SC_FEAT_TAIL_RE = re.compile(r"\s+\b(?:feat|ft)\b\.?\s+[^(\[]+(?=\s*(?:\(|$))", re.I)
_SC_MIX_SUFFIX_RE = re.compile(r"^(?:(?:extended|radio|original|club|dub|instrumental|acapella|vip|bootleg|rework|mashup|vocal)\s*)?(?:mix|edit|remix|version|dub|instrumental|acapella|master|bootleg|rework|vip)$", re.I)
_GATE_DOMAINS = ("boostdj.co", "toneden.io", "birdfeed.dirtybirdrecords.com")
_SC_BAD_HANDLES = frozenset({"search", "pages", "discover", "you", "stream", "charts", "terms-of-use", "privacy", "imprint", "jobs", "press", "mobile", "pro", "creators", "upload", "people"})
_SC_BAD_SEGS = frozenset({"sets", "tracks", "albums", "reposts", "likes", "followers", "following", "popular-tracks", "comments", "recommended"})
_APPLE_DROP, _STORE_DROP = frozenset({"uo", "at", "ct", "itscg", "itsct", "ls", "mt", "app"}), frozenset({"si", "from", "ref", "fbclid", "gclid", "mc_cid", "mc_eid"})
_DATE_RE, _HTTP_ERRS = re.compile(r"^\d{4}-\d{2}-\d{2}$"), (OSError, http.client.HTTPException, url_err.URLError, ValueError, json.JSONDecodeError)
_STORE_PATTERNS: tuple[tuple[str, re.Pattern[str], bool], ...] = (
    ("spotify", re.compile(r"https://open\.spotify\.com/track/[A-Za-z0-9]+"), True),
    ("apple_music", re.compile(r"https://(?:geo\.)?music\.apple\.com/[^\s\"'<>\\)]+"), False),
    ("beatport", re.compile(r"https://(?:www\.)?beatport\.com/(?:track|release)/[^\s\"'<>\\)]+"), True),
    ("traxsource", re.compile(r"https://(?:www\.)?traxsource\.com/(?:track|title)/\d+/[^\s\"'<>\\)]+"), True),
    ("bandcamp", re.compile(r"https://[a-z0-9-]+\.bandcamp\.com/(?:track|album)/[^\s\"'<>\\)]+", re.I), True),
    ("youtube", re.compile(r"https://(?:(?:www\.|music\.)?youtube\.com/watch\?v=[A-Za-z0-9_-]+|youtu\.be/[A-Za-z0-9_-]+)", re.I), False),
)
_SPOTIFY_LOCK, _SPOTIFY_CACHE = threading.Lock(), {"token": "", "expires_at": 0.0, "cred_sig": ""}

class KeychainSecrets:
    """macOS Keychain credential storage for optional catalog API keys."""
    SERVICE_NAME, ACCOUNTS = "com.studiovault.app.catalog", ("spotify_client_id", "spotify_client_secret", "odesli_api_key", "songstats_client_id", "songstats_access_token", "songstats_refresh_token", "songstats_api_key", "local_api_token")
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
        return {"spotify_configured": bool(cls.get_secret("spotify_client_id") and cls.get_secret("spotify_client_secret")), "odesli_configured": bool(cls.get_secret("odesli_api_key")), "songstats_configured": bool(cls.get_secret("songstats_api_key") or cls.get_secret("songstats_access_token") or cls.get_secret("songstats_refresh_token"))}

def _is_http_url(url: str) -> bool:
    try:
        p = url_parse.urlsplit(str(url or "").strip())
        return p.scheme.lower() in ("http", "https") and bool(p.netloc)
    except ValueError: return False

def _drop_qp(query: str, drop: frozenset[str]) -> list[tuple[str, str]]:
    return [(qk, qv) for qk, qv in url_parse.parse_qsl(query, keep_blank_values=False) if qk.lower() not in drop and not qk.lower().startswith("utm_")]

def clean_store_url(key: str, url: str | None) -> str | None:
    """Strip store tracking parameters and normalize geo/affiliate Apple Music links."""
    if not (raw := str(url or "").strip()):
        return None
    if not _is_http_url(raw):
        return raw
    k, p = str(key or "").strip().lower(), url_parse.urlsplit(raw)
    netloc, path = p.netloc, p.path
    if k == "spotify" and "open.spotify.com" in netloc.lower():
        return url_parse.urlunsplit((p.scheme, netloc, path, url_parse.urlencode(_drop_qp(p.query, frozenset({"si"}))), ""))
    if k == "apple_music" and "music.apple.com" in netloc.lower():
        kept = _drop_qp(p.query, _APPLE_DROP)
        if netloc.lower() == "geo.music.apple.com":
            netloc = "music.apple.com"
            if any(qk == "i" for qk, _ in kept):
                path = re.sub(r"/album/_/(\d+)", r"/album/\1", path)
        return url_parse.urlunsplit((p.scheme, netloc, path, url_parse.urlencode(kept), ""))
    if k in ("soundcloud", "bandcamp", "beatport", "traxsource"):
        return url_parse.urlunsplit((p.scheme, netloc, path, url_parse.urlencode(_drop_qp(p.query, _STORE_DROP)), ""))
    return raw

def normalize_links_dict(raw_links: Mapping[str, Any] | None) -> dict[str, str | None]:
    """Normalize store link keys to defaults.json['supported_links'], migrating hypeddit -> smart_link."""
    raw = load_static_defaults().get("supported_links")
    keys = tuple(str(k).strip() for k in raw if k and str(k).strip() != "hypeddit") if isinstance(raw, (list, tuple)) and raw else _DEFAULT_LINKS
    src = dict(raw_links) if isinstance(raw_links, Mapping) else {}
    return {k: clean_store_url(k, str((src.get("smart_link") or src.get("hypeddit") or "") if k == "smart_link" else (src.get(k) or "")).strip()) for k in keys}

def clean_search_title(title: str) -> str:
    """Strip trailing mix/edit/bootleg parentheticals and bracket tags for clean store queries."""
    return (_HYPHEN_MIX_RE.sub("", _MIX_TAG_RE.sub("", raw)).strip(" -") or raw) if (raw := str(title or "").strip()) else ""

def clean_sc_track_title(raw_title: str, primary_artist: str = "", aliases: Sequence[str] = (), label: str = "") -> str:
    """Strip SoundCloud promo prefixes, [Label] tags, FREE DOWNLOAD tails, and known artist prefixes."""
    if not (raw := str(raw_title or "").strip()): return ""
    s = _SC_FREE_DL_RE.sub("", _SC_PREFIX_RE.sub("", raw)).strip()
    brackets = [b.strip() for b in re.findall(r"\[([^\]]+)\]", s) if b.strip()]
    s = _SC_FREE_DL_RE.sub("", " ".join(re.sub(r"\[[^\]]*\]", " ", s).split())).strip()
    if " - " in s:
        left, right = (p.strip() for p in s.split(" - ", 1))
        lbl = str(label or "").strip()
        trailing = [m.group(1) or m.group(2) for m in re.finditer(r"\(([^)]+)\)|\bby\s+([^\[\]()]+)$", raw, re.I) if m.group(1) or m.group(2)]
        lbl_hit = len(re.sub(r"[^a-z0-9]", "", lbl.lower())) >= 3 and (artist_matches_studio(left, lbl) or any(artist_matches_studio(x, lbl) or artist_matches_studio(lbl, x) for x in (*brackets, *trailing)))
        art_hit = bool(primary_artist or aliases) and artist_matches_studio(left, primary_artist, aliases)
        is_mix = bool(_SC_MIX_SUFFIX_RE.match(right)) or (bool(primary_artist or aliases) and artist_matches_studio(right, primary_artist, aliases) and bool(re.search(r"\b(?:remix|edit|bootleg|rework|vip|mashup|mix)\s*$", right, re.I)))
        if left and right and not is_mix and (art_hit or lbl_hit): s = right
        elif left and is_mix: s = left
    return _SC_FEAT_TAIL_RE.sub("", s).strip(" -") or s

def titles_match_strict(query_title: str, cand_title: str) -> bool:
    """Strictly match track titles with collapsed alphanumeric check and stopword-aware token guard."""
    if not query_title or not cand_title:
        return False
    q_base, c_base = clean_search_title(query_title), clean_search_title(cand_title)
    q_col, c_col = re.sub(r"[^a-z0-9]", "", q_base.lower()), re.sub(r"[^a-z0-9]", "", c_base.lower())
    if q_col and q_col == c_col:
        return True
    if "(" not in c_base and "[" not in c_base and len(q_np := re.sub(r"[^a-z0-9]", "", re.sub(r"\([^)]*\)|\[[^\]]*\]", "", q_base).lower())) >= 5 and q_np == c_col:
        return True
    q_sig, c_sig = {t for t in re.findall(r"[a-z0-9]+", q_base.lower()) if t not in _STOPWORDS}, {t for t in re.findall(r"[a-z0-9]+", c_base.lower()) if t not in _STOPWORDS}
    if not q_sig:
        return False
    if len(q_sig) == 1:
        return c_sig == q_sig
    return (q_sig <= c_sig and len(c_sig) <= 3) if len(q_sig) == 2 else ((len(q_sig & c_sig) / len(q_sig)) >= 0.80)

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

def _sig_tokens(text: str, min_len: int = 3) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]+", str(text or "").lower()) if len(t) >= min_len and t not in _STOPWORDS}

def is_polluted_store_link(key: str, url: str | None, clean_title: str, primary_artist: str = "", aliases: Sequence[str] = (), album: str = "") -> bool:
    """Detect affiliate redirects, mismatched slugs, and known false-match Apple/iTunes links."""
    if not (u := str(url or "").strip()): return False
    k, u_low = str(key or "").strip().lower(), u.lower()
    if k == "apple_music":
        if "ct=odesli_http" in u_low or "geo.music.apple.com" in u_low: return True
        ct_low = str(clean_title or "").lower()
        for rule in load_static_defaults().get("apple_false_positive_rules") or ():
            if isinstance(rule, Mapping) and str(rule.get("url_fragment") or "").lower() in u_low:
                ex_toks, req_toks, r_art = rule.get("excluded_title_tokens") or (), rule.get("required_title_tokens") or (), str(rule.get("artist") or "")
                if (ex_toks and any(str(t).lower() in ct_low for t in ex_toks)) or (not (req_toks and any(str(t).lower() in ct_low for t in req_toks)) and (not r_art or not artist_matches_studio(r_art, primary_artist, aliases))):
                    return True
        return False
    if k in ("soundcloud", "bandcamp"):
        segs = [s for s in url_parse.urlsplit(u).path.split("/") if s]
        slug = ((segs[-2] if (len(segs) >= 3 and segs[-1].startswith("s-")) else segs[-1]) if len(segs) >= 2 else "") if k == "soundcloud" else next((segs[segs.index(p) + 1] for p in ("track", "album") if p in segs and segs.index(p) + 1 < len(segs)), "")
        slug_toks, ref_toks = _sig_tokens(slug, 3), _sig_tokens(f"{clean_search_title(clean_title)} {album}", 3)
        if not slug or not slug_toks or not ref_toks: return False
        c_col, a_col, s_col = re.sub(r"[^a-z0-9]", "", clean_search_title(clean_title).lower()), re.sub(r"[^a-z0-9]", "", str(album or "").lower()), re.sub(r"[^a-z0-9]", "", slug.lower())
        return not ((len(c_col) >= 4 and c_col in s_col) or (len(a_col) >= 4 and a_col in s_col) or bool(slug_toks & ref_toks))
    return False

def curl_fetch_text(url: str, timeout: float = 8.0) -> str:
    """Fetch HTML/text from a public HTTP(S) URL via /usr/bin/curl with Safari User-Agent."""
    if not _is_http_url(clean := str(url or "").strip()): return ""
    try: return proc.stdout if (proc := subprocess.run(["/usr/bin/curl", "-sL", "--max-time", str(max(1.0, float(timeout))), "-A", _SAFARI_UA, clean], capture_output=True, text=True, check=False, timeout=float(timeout) + 2.0)).returncode == 0 else ""
    except (OSError, subprocess.SubprocessError, ValueError): return ""

def _http_get_json(url: str, headers: dict[str, str] | None = None, timeout: float = 8.0) -> dict[str, Any] | None:
    if not _is_http_url(url): return None
    try:
        with url_req.urlopen(url_req.Request(url, headers={"User-Agent": f"StudioVault/{__version__}", **(headers or {})}), timeout=timeout, context=ssl.create_default_context()) as resp:
            return parsed if isinstance(parsed := json.loads(resp.read().decode("utf-8", errors="replace")), dict) else None
    except _HTTP_ERRS: return None

def extract_store_urls_from_html(raw_html: str) -> dict[str, str]:
    """Extract clean streaming/store URLs embedded inside HTML or JSON hydration payloads."""
    if not raw_html: return {}
    text, found = html.unescape(raw_html).replace("\\/", "/").replace("\\u002F", "/").replace("\\u002f", "/"), {}
    for k, pat, sq in _STORE_PATTERNS:
        if (m := pat.search(text)) and (cleaned := clean_store_url(k, (m.group(0).split("?", 1)[0] if sq else m.group(0)).rstrip(".,;/" if k == "beatport" else ".,;?&"))):
            found[k] = cleaned
    if "bandcamp" not in found and ("bandcamp" in text.lower() or "tralbumdata" in text.lower()) and (m := re.search(r'<link[^>]+rel=["\']canonical["\'][^>]+href=["\'](https://[^"\']+/(?:track|album)/[^"\']+)["\']', text, re.I)):
        found["bandcamp"] = m.group(1).split("?", 1)[0].rstrip(".,;")
    if sc := next((f"https://soundcloud.com/{m.group(1)}/{m.group(2)}" for m in re.finditer(r"https://(?:www\.)?soundcloud\.com/([a-zA-Z0-9_-]+)/([a-zA-Z0-9_-]+)", text) if m.group(1).lower() not in _SC_BAD_HANDLES and m.group(2).lower() not in _SC_BAD_SEGS), None):
        found["soundcloud"] = sc
    return found

def is_valid_soundcloud_track_url(url: str | None) -> bool:
    """Validate soundcloud.com/<handle>/<slug> URLs, excluding discovery/profile/set endpoints."""
    if not _is_http_url(u := str(url or "").strip()): return False
    p = url_parse.urlsplit(u)
    segs = [s for s in p.path.split("/") if s]
    return p.netloc.lower().split(":", 1)[0] in ("soundcloud.com", "www.soundcloud.com", "m.soundcloud.com") and len(segs) >= 2 and segs[0].lower() not in _SC_BAD_HANDLES and segs[1].lower() not in _SC_BAD_SEGS and (len(segs) == 2 or (len(segs) == 3 and segs[2].lower() not in _SC_BAD_SEGS))

def normalize_soundcloud_links(primary: Any = None, extra: Any = None) -> tuple[str | None, list[str]]:
    """Clean, validate, and case-insensitively deduplicate primary + extra SoundCloud URLs."""
    raws = [primary] + (re.split(r"[\s,]+", extra.strip()) if isinstance(extra, str) else (list(extra) if isinstance(extra, (list, tuple, set)) else []))
    clean_list, seen = [], set()
    for item in raws:
        if is_valid_soundcloud_track_url(u := str(item or "").strip()) and (cu := clean_store_url("soundcloud", u)) and is_valid_soundcloud_track_url(cu) and cu.lower() not in seen:
            seen.add(cu.lower()); clean_list.append(cu)
    return (clean_list[0] if clean_list else None), clean_list

def extract_soundcloud_links(rel: Mapping[str, Any] | None) -> list[str]:
    """Read links.soundcloud, soundcloud_links, and links.soundcloud_links via normalize_soundcloud_links."""
    if not isinstance(rel, Mapping): return []
    links = rel.get("links") if isinstance(rel.get("links"), Mapping) else {}
    extras = [x for src in (rel.get("soundcloud_links"), links.get("soundcloud_links")) for x in (re.split(r"[\s,]+", src.strip()) if isinstance(src, str) else (src if isinstance(src, (list, tuple)) else ()))]
    return normalize_soundcloud_links(links.get("soundcloud"), extras)[1]

def is_download_gate_url(url: str | None) -> bool:
    """Return True for free-download gates whose promo pages embed unrelated carousel tracks."""
    if not _is_http_url(u := str(url or "").strip()): return False
    host = url_parse.urlsplit(u).netloc.lower().split(":", 1)[0]
    return host.startswith("promo.") or any(d in host for d in _GATE_DOMAINS)

def expand_smart_link_urls(page_url: str, timeout: float = 7.0) -> dict[str, str]:
    """Fetch a Smart Link / promo landing page and extract direct store URLs (skipping download gates)."""
    if not _is_http_url(page_url) or is_download_gate_url(page_url) or not (raw := curl_fetch_text(page_url, timeout=timeout)): return {}
    return extract_store_urls_from_html(re.split(r'(?:id|class)=["\'][^"\']*(?:other-tracks|more-tracks|related-tracks)', raw, maxsplit=1, flags=re.I)[0])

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
        req = url_req.Request("https://accounts.spotify.com/api/token", data=b"grant_type=client_credentials", headers={"Authorization": f"Basic {auth}", "Content-Type": "application/x-www-form-urlencoded", "User-Agent": f"StudioVault/{__version__}"})
        with url_req.urlopen(req, timeout=8.0, context=ssl.create_default_context()) as resp:
            tok_d = json.loads(resp.read().decode("utf-8"))
        if tok := str(tok_d.get("access_token") or ""):
            with _SPOTIFY_LOCK:
                _SPOTIFY_CACHE.update(token=tok, expires_at=now + float(tok_d.get("expires_in") or 3600), cred_sig=sig)
        return tok
    except _HTTP_ERRS:
        return ""

def test_catalog_credentials() -> dict[str, Any]:
    """Clear token cache and verify configured Keychain Spotify, Songstats, and Odesli credentials."""
    with _SPOTIFY_LOCK: _SPOTIFY_CACHE.update(token="", expires_at=0.0, cred_sig="")
    st = KeychainSecrets.credentials_status()
    sp_conf, od_conf, ss_conf = st["spotify_configured"], st["odesli_configured"], st["songstats_configured"]
    sp_valid, ss_valid, ss_msg = (bool(_spotify_access_token()) if sp_conf else False), False, ""
    if ss_conf:
        try:
            from studio_vault.core.songstats_rest import test_songstats_connection
            ss_res = test_songstats_connection()
            ss_valid = bool(ss_res.get("ok")) if isinstance(ss_res, Mapping) else bool(ss_res)
            ss_msg = str(ss_res.get("message") or "") if isinstance(ss_res, Mapping) else ""
        except (ImportError, OSError, RuntimeError, ValueError) as exc: ss_valid, ss_msg = False, str(exc)
    parts = ([("Spotify API credentials verified." if sp_valid else "Spotify credential verification failed.")] if sp_conf else []) + ([(ss_msg or ("Songstats MCP verified." if ss_valid else "Songstats MCP verification failed."))] if ss_conf else [])
    if od_conf: parts.append("Odesli API key saved." if parts else "Odesli API key saved (Spotify optional).")
    msg = " ".join(parts) if parts else "No catalog API keys configured; public connectors ready."
    return {"ok": (sp_valid if sp_conf else True) and (ss_valid if ss_conf else True), "spotify_configured": sp_conf, "spotify_valid": sp_valid, "odesli_configured": od_conf, "songstats_configured": ss_conf, "songstats_valid": ss_valid, "message": msg}

def query_spotify_track(clean_title: str, primary_artist: str, aliases: Sequence[str], isrc: str | None = None) -> dict[str, Any]:
    """Query Spotify Web API via Keychain Client Credentials when configured."""
    if not KeychainSecrets.credentials_status()["spotify_configured"] or not (token := _spotify_access_token()):
        return {}
    queries, hdrs = ([f"isrc:{isrc.strip()}"] if isrc and isrc.strip() else []) + [f'track:"{clean_title}" artist:"{primary_artist}"' if primary_artist else f'track:"{clean_title}"'], {"Authorization": f"Bearer {token}"}
    for q in queries:
        for trk in ((_http_get_json(f"https://api.spotify.com/v1/search?q={url_parse.quote(q)}&type=track&limit=5", headers=hdrs) or {}).get("tracks") or {}).get("items", []):
            t_name, art_s = str(trk.get("name") or ""), ", ".join(str(a.get("name") or "") for a in (trk.get("artists") or []) if isinstance(a, dict))
            if titles_match_strict(clean_title, t_name) and _match_artist_or_remix(art_s, t_name, primary_artist, aliases):
                alb = trk.get("album") if isinstance(trk.get("album"), dict) else {}
                imgs = alb.get("images") or []
                out: dict[str, Any] = {"sources": ["Spotify"], "spotify": clean_store_url("spotify", (trk.get("external_urls") or {}).get("spotify") or f"https://open.spotify.com/track/{trk.get('id')}"), "album": alb.get("name"), "release_date": str(alb.get("release_date") or "")[:10] or None, "isrc": (trk.get("external_ids") or {}).get("isrc"), "artwork_url": imgs[0].get("url") if imgs else None}
                if (alb_id := alb.get("id")) and (alb_d := _http_get_json(f"https://api.spotify.com/v1/albums/{alb_id}", headers=hdrs)):
                    out["upc"], out["label"] = (alb_d.get("external_ids") or {}).get("upc"), alb_d.get("label")
                return out
    return {}

from studio_vault.core.catalog_crawlers import fetch_bandcamp_catalog_index, fetch_soundcloud_catalog_index, inspect_bandcamp_release_url, query_apple_and_deezer, query_discogs_mb_traxsource  # noqa: E402, F401
