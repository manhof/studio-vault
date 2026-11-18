"""Songstats MCP Streamable HTTP (2025-03-26) client, OAuth 2.1 PKCE manager, and track lookup."""

from __future__ import annotations

import base64, contextlib, hashlib, hmac, html, http.client, http.server, json, logging, re, secrets, ssl, sys, threading, time
from collections.abc import Callable, Mapping, Sequence
from typing import Any
from urllib import error as url_err, parse as url_parse, request as url_req
from studio_vault import __version__
from studio_vault.config.settings import load_static_defaults
from studio_vault.core.store_connectors import KeychainSecrets

logger = logging.getLogger("studio_vault.core.songstats_mcp")
_ACCTS = _ACCT_CID, _ACCT_TOK, _ACCT_REF, _ACCT_KEY = "songstats_client_id", "songstats_access_token", "songstats_refresh_token", "songstats_api_key"
_DEF_MCP, _DEF_ISSUER, _UA, _PROTO = "https://api.songstats.com/mcp", "https://api.songstats.com", f"StudioVault/{__version__}", "2025-03-26"
_DATE_RE, _URL_SCAN_RE, _BP_SIZE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}"), re.compile(r"https?://[^\s\"'<>\\)]+"), re.compile(r"(geo-media\.beatport\.com/image_size/)\d+x\d+(/)", re.I)
_SC_URL_RE = re.compile(r"https?://(?:www\.|m\.)?soundcloud\.com/([A-Za-z0-9_-]+)/([A-Za-z0-9_-]+(?:/s-[A-Za-z0-9_-]+)?)", re.I)
_CONTAINER_KEYS, _ENTITY_SKIP = ("track_info", "track", "tracks", "results", "items", "data", "matches", "recordings", "response", "payload"), ("artist", "label", "playlist", "curator", "chart", "radio", "festival")
_SC_BAD_HANDLES = frozenset({"search", "pages", "discover", "you", "stream", "charts", "terms-of-use", "privacy", "imprint", "jobs", "press", "mobile", "pro", "creators", "upload", "people"})
_SC_BAD_SEGS = frozenset({"sets", "tracks", "albums", "reposts", "likes", "followers", "following", "popular-tracks", "comments", "recommended"})
_STORE_RULES = (("beatport", "beatport.com/", ("/track/", "/release/")), ("traxsource", "traxsource.com/", ("/track/", "/title/")), ("spotify", "open.spotify.com/", ("/track/", "/album/")), ("bandcamp", ".bandcamp.com/", ("/track/", "/album/")))

def _sc() -> Any: return sys.modules.get("studio_vault.core.store_connectors") or __import__("studio_vault.core.store_connectors", fromlist=["store_connectors"])
def is_songstats_configured() -> bool:
    """Return True when a Songstats API key, access token, or refresh token exists in Keychain."""
    return bool(KeychainSecrets.get_secret(_ACCT_KEY) or KeychainSecrets.get_secret(_ACCT_TOK) or KeychainSecrets.get_secret(_ACCT_REF))
def _header_ci(headers: Any, name: str) -> str:
    return next((str(v or "").strip() for k, v in headers.items() if str(k).lower() == name.lower()), "") if hasattr(headers, "items") else ""
def _post_http(url: str, body: bytes, headers: Mapping[str, str], timeout: float) -> tuple[Any, bytes]:
    with url_req.urlopen(url_req.Request(url, data=body, headers={"User-Agent": _UA, **dict(headers)}, method="POST"), timeout=timeout, context=ssl.create_default_context()) as r: return r.headers, r.read()
def _oauth_html(title: str, msg: str, *, ok: bool = True) -> bytes:
    ac = "#34d399" if ok else "#fb7185"
    return f'<!doctype html><html><head><meta charset="utf-8"><title>{html.escape(title)}</title><style>body{{margin:0;min-height:100vh;display:grid;place-items:center;background:#10141b;color:#f8fafc;font-family:-apple-system,sans-serif}}.card{{background:#181f2a;border:1px solid #313d52;border-top:3px solid {ac};border-radius:12px;padding:28px 32px;max-width:460px;text-align:center}}</style></head><body><div class="card"><h1>{html.escape(title)}</h1><p>{html.escape(msg)}</p></div></body></html>'.encode("utf-8")

class SongstatsOAuthManager:
    """Thread-safe OAuth 2.1 Dynamic Client Registration + PKCE (S256) loopback manager."""

    def __init__(self, *, mcp_url: str | None = None, issuer: str | None = None, timeout: float = 12.0, flow_timeout: float = 180.0) -> None:
        self._lock, self._mcp_url_override, self._issuer_override = threading.RLock(), mcp_url, issuer.rstrip("/") if issuer else None
        self._timeout, self._flow_timeout, self._state, self._error, self._flow_seq = float(timeout), float(flow_timeout), "idle", "", 0
        self._thread: threading.Thread | None = None; self._done_event: threading.Event | None = None

    @property
    def mcp_url(self) -> str: return self._mcp_url_override or str(load_static_defaults().get("songstats_mcp_url") or _DEF_MCP).strip() or _DEF_MCP
    @property
    def issuer(self) -> str: return (self._issuer_override or str(load_static_defaults().get("songstats_oauth_issuer") or _DEF_ISSUER).strip() or _DEF_ISSUER).rstrip("/")

    def _stop_flow_locked(self) -> threading.Thread | None:
        self._flow_seq += 1
        if self._done_event is not None: self._done_event.set()
        prev, self._thread, self._done_event = self._thread, None, None
        return prev

    def _post_oauth(self, path: str, body: bytes, ctype: str) -> dict[str, Any]:
        _, raw = _post_http(f"{self.issuer}{path}", body, {"Content-Type": ctype, "Accept": "application/json"}, self._timeout)
        if not isinstance(data := json.loads(raw.decode("utf-8", errors="replace")), dict): raise ValueError(f"Invalid OAuth JSON from {path}")
        return data

    def _save_tokens(self, tok: Mapping[str, Any], client_id: str = "") -> str:
        if not (access := str(tok.get("access_token") or "").strip()): raise ValueError("Missing access_token")
        if client_id: KeychainSecrets.set_secret(_ACCT_CID, client_id)
        KeychainSecrets.set_secret(_ACCT_TOK, access)
        if rt := str(tok.get("refresh_token") or "").strip(): KeychainSecrets.set_secret(_ACCT_REF, rt)
        return access

    def start_flow(self, open_browser_fn: Callable[[str], bool]) -> dict[str, Any]:
        """Start OAuth 2.1 PKCE loopback authorization flow and launch browser."""
        with self._lock: prev_thread = self._stop_flow_locked()
        if prev_thread is not None and prev_thread.is_alive(): prev_thread.join(timeout=1.5)
        mgr, done_event, cb_lock, handled, ctx = self, threading.Event(), threading.Lock(), {"done": False}, {}

        class _Srv(http.server.ThreadingHTTPServer): daemon_threads, allow_reuse_address = True, True
        class _Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None: return
            def _reply(self, st: int, title: str, msg: str, ok: bool = True) -> None:
                body = _oauth_html(title, msg, ok=ok)
                self.send_response(st); self.send_header("Content-Type", "text/html; charset=utf-8"); self.send_header("Content-Length", str(len(body))); self.send_header("Cache-Control", "no-store"); self.end_headers(); self.wfile.write(body); self.wfile.flush()
            def do_GET(self) -> None:  # noqa: N802
                parsed = url_parse.urlsplit(self.path)
                if parsed.path != "/callback": self.send_response(204 if parsed.path == "/favicon.ico" else 404); self.end_headers(); return
                qs, seq = url_parse.parse_qs(parsed.query), int(ctx["seq"])
                got_state = (qs.get("state") or [""])[0].strip()
                if not got_state or not hmac.compare_digest(got_state, ctx["state"]):
                    self._reply(400, "Songstats Authorization Failed", "Invalid OAuth callback state. Return to Studio Vault to retry.", ok=False); return
                with cb_lock:
                    if handled["done"]: self._reply(200, "Studio Vault Connected", "Studio Vault Connected — You can return to Studio Vault"); return
                    handled["done"] = True
                def _fail(st: int, err: str, msg: str) -> None:
                    with mgr._lock:
                        if mgr._flow_seq == seq: mgr._state, mgr._error = "error", err
                    done_event.set(); self._reply(st, "Songstats Authorization Failed", msg, ok=False)
                if err := (qs.get("error_description") or qs.get("error") or [""])[0].strip(): _fail(400, f"Songstats authorization declined: {err}", "Authorization declined. Return to Studio Vault to retry."); return
                if not (code := (qs.get("code") or [""])[0].strip()): _fail(400, "Missing OAuth authorization code.", "Missing authorization code. Return to Studio Vault to retry."); return
                try:
                    tok = mgr._post_oauth("/oauth/token", url_parse.urlencode({"grant_type": "authorization_code", "client_id": ctx["client_id"], "code": code, "redirect_uri": ctx["redirect_uri"], "code_verifier": ctx["code_verifier"], "resource": ctx["resource"]}).encode("utf-8"), "application/x-www-form-urlencoded")
                    with mgr._lock:
                        if mgr._flow_seq == seq: mgr._save_tokens(tok, ctx["client_id"]); mgr._state, mgr._error = "connected", ""
                    self._reply(200, "Studio Vault Connected", "Studio Vault Connected — You can return to Studio Vault")
                except (OSError, http.client.HTTPException, url_err.URLError, ValueError, json.JSONDecodeError) as exc: logger.warning("Songstats OAuth token exchange failed: %s", type(exc).__name__); _fail(502, "Token exchange failed with Songstats.", "Token exchange failed. Return to Studio Vault to retry.")
                finally: done_event.set()

        server = _Srv(("127.0.0.1", 0), _Handler); server.timeout = 0.2
        redirect_uri = f"http://127.0.0.1:{server.server_address[1]}/callback"
        try:
            reg = self._post_oauth("/oauth/register", json.dumps({"client_name": "Studio Vault", "redirect_uris": [redirect_uri], "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"], "token_endpoint_auth_method": "none"}).encode("utf-8"), "application/json")
            if not (client_id := str(reg.get("client_id") or "").strip()): raise ValueError("Missing client_id")
        except (OSError, http.client.HTTPException, url_err.URLError, ValueError, json.JSONDecodeError) as exc:
            self._safe_close(server)
            err_msg = f"Songstats OAuth registration failed: {exc}"
            with self._lock: self._state, self._error = "error", err_msg
            return {"ok": False, "state": "error", "error": err_msg}
        verifier, csrf_state = secrets.token_urlsafe(48), secrets.token_urlsafe(24)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
        def _serve(seq: int) -> None:
            deadline = time.monotonic() + self._flow_timeout
            try:
                while not done_event.is_set() and time.monotonic() < deadline: server.handle_request()
                if not done_event.is_set():
                    with self._lock:
                        if self._flow_seq == seq: self._state, self._error = "error", "Timed out waiting for Songstats authorization."
            finally: done_event.set(); self._safe_close(server)
        with self._lock:
            interleaved = self._stop_flow_locked()
            seq = self._flow_seq
            ctx.update(client_id=client_id, redirect_uri=redirect_uri, code_verifier=verifier, state=csrf_state, resource=self.mcp_url, seq=seq)
            self._state, self._error, self._done_event = "waiting", "", done_event
            thread = threading.Thread(target=_serve, args=(seq,), name=f"songstats-oauth-{seq}", daemon=True)
            self._thread = thread
        if interleaved is not None and interleaved.is_alive(): interleaved.join(timeout=1.5)
        auth_url = f"{self.issuer}/oauth/authorize?" + url_parse.urlencode({"response_type": "code", "client_id": client_id, "redirect_uri": redirect_uri, "scope": "mcp:read", "code_challenge": challenge, "code_challenge_method": "S256", "state": csrf_state, "resource": self.mcp_url})
        thread.start()
        if callable(open_browser_fn):
            try: open_browser_fn(auth_url)
            except (OSError, RuntimeError, ValueError) as exc: logger.warning("Songstats browser launch failed: %s", exc)
        return {"ok": True, "state": "waiting", "auth_url": auth_url, "redirect_uri": redirect_uri}

    @staticmethod
    def _safe_close(server: Any) -> None:
        with contextlib.suppress(OSError): server.server_close()

    def refresh_access_token(self) -> str:
        """Refresh OAuth access token using Keychain refresh_token and client_id."""
        with self._lock:
            refresh_tok, client_id = KeychainSecrets.get_secret(_ACCT_REF), KeychainSecrets.get_secret(_ACCT_CID)
            if not refresh_tok: return ""
            try: return self._save_tokens(self._post_oauth("/oauth/token", url_parse.urlencode({"grant_type": "refresh_token", "refresh_token": refresh_tok, "resource": self.mcp_url, **({"client_id": client_id} if client_id else {})}).encode("utf-8"), "application/x-www-form-urlencoded"))
            except Exception as exc: logger.warning("Songstats token refresh failed: %s", type(exc).__name__); return ""

    def get_bearer_token(self) -> str:
        """Return Songstats OAuth access token or refreshed OAuth token from Keychain."""
        return KeychainSecrets.get_secret(_ACCT_TOK) or self.refresh_access_token()
    def status(self) -> dict[str, Any]:
        """Return non-secret Songstats OAuth and Keychain configuration status."""
        with self._lock: return {"state": self._state, "songstats_configured": is_songstats_configured(), "error": self._error}
    def disconnect(self) -> dict[str, Any]:
        """Stop active OAuth flow, delete all Songstats Keychain secrets, and reset state."""
        with self._lock:
            prev_thread = self._stop_flow_locked()
            for acct in _ACCTS: KeychainSecrets.delete_secret(acct)
            self._state, self._error = "idle", ""
        if prev_thread is not None and prev_thread.is_alive(): prev_thread.join(timeout=1.5)
        return {"ok": True, **self.status()}

SONGSTATS_OAUTH = SongstatsOAuthManager()

class SongstatsMcpClient:
    """Client for Songstats MCP Streamable HTTP (protocol version 2025-03-26)."""

    def __init__(self, oauth_mgr: SongstatsOAuthManager | None = None, *, mcp_url: str | None = None, timeout: float = 12.0) -> None:
        self._oauth, self._mcp_url_override, self._timeout = oauth_mgr or SONGSTATS_OAUTH, mcp_url, float(timeout)
        self._lock, self._session_id, self._tools, self._initialized, self._rpc_id = threading.RLock(), None, None, False, 0

    @property
    def mcp_url(self) -> str: return self._mcp_url_override or self._oauth.mcp_url

    @staticmethod
    def _parse_rpc_body(raw_text: str, content_type: str, req_id: int | None) -> dict[str, Any]:
        if not (text := raw_text.strip()): return {}
        if "text/event-stream" not in content_type.lower():
            with contextlib.suppress(json.JSONDecodeError):
                p = json.loads(text)
                if isinstance(p, dict): return p
                if isinstance(p, list) and (ds := [x for x in p if isinstance(x, dict)]): return next((d for d in ds if req_id is not None and d.get("id") == req_id), ds[-1])
        payloads: list[dict[str, Any]] = []
        for block in re.split(r"\r?\n\r?\n", text):
            dlines = [ln[5:].lstrip(" ") for ln in block.splitlines() if ln.startswith("data:")]
            if not (joined := "\n".join(dlines).strip()) or joined == "[DONE]": continue
            for chunk in (joined, *dlines):
                if chunk.strip() and chunk.strip() != "[DONE]":
                    with contextlib.suppress(json.JSONDecodeError):
                        if isinstance(obj := json.loads(chunk), dict):
                            payloads.append(obj)
                            if chunk is joined: break
        if not payloads: raise ValueError("Empty or invalid Songstats MCP response body.")
        return next((p for p in payloads if req_id is not None and p.get("id") == req_id), payloads[-1])

    def _post_rpc(self, method: str, params: dict[str, Any] | None = None, *, is_notification: bool = False, retry_auth: bool = True, _token_override: str = "") -> dict[str, Any]:
        if not (token := _token_override or self._oauth.get_bearer_token()): raise RuntimeError("Songstats is not configured.")
        with self._lock:
            if not is_notification: self._rpc_id += 1
            req_id, session_id = (None if is_notification else self._rpc_id), self._session_id
        payload = {"jsonrpc": "2.0", "method": method, **({"id": req_id} if req_id is not None else {}), **({"params": params or {}} if (params is not None or not is_notification) else {})}
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json", "Accept": "application/json, text/event-stream", **({"Mcp-Session-Id": session_id} if session_id else {})}
        try: resp_headers, raw = _post_http(self.mcp_url, json.dumps(payload).encode("utf-8"), headers, self._timeout)
        except url_err.HTTPError as exc:
            if exc.code == 401 and retry_auth and (new_tok := self._oauth.refresh_access_token()): return self._post_rpc(method, params, is_notification=is_notification, retry_auth=False, _token_override=new_tok)
            raise RuntimeError(f"Songstats MCP HTTP {exc.code} on {method}") from exc
        if new_sid := _header_ci(resp_headers, "Mcp-Session-Id"):
            with self._lock: self._session_id = new_sid
        if is_notification and not raw.strip(): return {}
        rpc = self._parse_rpc_body(raw.decode("utf-8", errors="replace"), _header_ci(resp_headers, "Content-Type"), req_id)
        if rpc.get("error"): raise RuntimeError(f"Songstats MCP error on {method}: {rpc['error']}")
        return rpc

    def ensure_initialized(self) -> list[dict[str, Any]]:
        """Run MCP initialize, notifications/initialized, and tools/list (cached per instance)."""
        with self._lock:
            if self._initialized and self._tools is not None: return list(self._tools)
            self._post_rpc("initialize", {"protocolVersion": _PROTO, "capabilities": {}, "clientInfo": {"name": "Studio Vault", "version": __version__}})
            self._post_rpc("notifications/initialized", is_notification=True)
            resp = self._post_rpc("tools/list", {})
            res = resp["result"] if isinstance(resp.get("result"), dict) else resp
            self._tools, self._initialized = [t for t in (res.get("tools") or []) if isinstance(t, dict) and t.get("name")], True
            return list(self._tools)

    def test_connection(self) -> dict[str, Any]:
        """Verify Songstats credentials and live MCP tool discovery without raising."""
        try:
            if not self._oauth.get_bearer_token(): return {"ok": False, "message": "Songstats is not connected. Authorize OAuth or save an API key first."}
            with self._lock: self._initialized, self._tools, self._session_id = False, None, None
            tools = self.ensure_initialized()
            return {"ok": True, "tool_count": len(tools), "tools": [str(t["name"]) for t in tools[:12]], "message": f"Songstats MCP verified ({len(tools)} tools ready)."}
        except Exception as exc: logger.warning("Songstats MCP connection test failed: %s", exc); return {"ok": False, "message": f"Songstats MCP verification failed: {exc}"}

    def call_tool(self, tool_name: str, arguments: dict[str, Any]) -> Any:
        """Execute MCP tools/call and unwrap structuredContent or text JSON/URL payloads."""
        resp = self._post_rpc("tools/call", {"name": tool_name, "arguments": arguments})
        res = resp["result"] if isinstance(resp.get("result"), dict) else resp
        if isinstance(res, dict) and res.get("isError"): raise RuntimeError(f"Songstats tool {tool_name} returned an error.")
        if isinstance(res, dict) and res.get("structuredContent") is not None: return res["structuredContent"]
        if not isinstance(content := res.get("content") if isinstance(res, dict) else None, list): return res
        parsed = []
        for blk in content:
            if isinstance(blk, dict) and isinstance(raw_txt := blk.get("text"), str) and (txt := raw_txt.strip()):
                with contextlib.suppress(json.JSONDecodeError): txt = json.loads(txt)
                parsed.append(txt)
        return parsed[0] if len(parsed) == 1 else parsed

def _first_text(val: Any) -> str:
    if isinstance(val, str): return val.strip()
    if isinstance(val, dict): return _first_text(val.get("name") or val.get("title") or val.get("label_name") or val.get("artist_name"))
    return ", ".join(p for p in (_first_text(x) for x in val) if p) if isinstance(val, list) else ""

def _collect_store_urls(raw_links: Any, extra_urls: Sequence[str], cleaner: Callable[[str, str], str | None]) -> dict[str, Any]:
    urls: list[str] = []
    def _gather(node: Any) -> None:
        if isinstance(node, str): urls.extend(m.group(0).rstrip(".,;?&") for m in _URL_SCAN_RE.finditer(node))
        elif isinstance(node, dict):
            for k, v in node.items(): urls.append(v.strip()) if (k in ("url", "link", "href", "permalink", "permalink_url") and isinstance(v, str)) else _gather(v)
        elif isinstance(node, list): [_gather(x) for x in node]
    _gather(raw_links); _gather(list(extra_urls))
    sc_links, buckets, am_url = [], {k: [] for k, _, _ in _STORE_RULES}, None
    for raw_u in urls:
        if not (u := raw_u.strip().rstrip(".,;")).startswith(("http://", "https://")): continue
        low = u.lower()
        if "soundcloud.com/" in low and (m := _SC_URL_RE.match(u)) and m.group(1).lower() not in _SC_BAD_HANDLES and m.group(2).split("/", 1)[0].lower() not in _SC_BAD_SEGS:
            if (norm := cleaner("soundcloud", f"https://soundcloud.com/{m.group(1)}/{m.group(2)}") or f"https://soundcloud.com/{m.group(1)}/{m.group(2)}") not in sc_links: sc_links.append(norm)
        elif "music.apple.com/" in low and not am_url: am_url = cleaner("apple_music", u)
        else:
            for sk, hf, pfs in _STORE_RULES:
                if hf in low and any(pf in low for pf in pfs) and (cu := cleaner(sk, u)): buckets[sk].append(cu); break
    for ek, ev in _sc().extract_store_urls_from_html("\n".join(urls)).items():
        if ek == "apple_music" and not am_url: am_url = cleaner("apple_music", ev)
        elif ek == "spotify" and ev not in buckets["spotify"]: buckets["spotify"].append(cleaner("spotify", ev) or ev)
    return {**{sk: next((u for u in buckets[sk] if "/track/" in u.lower()), buckets[sk][0] if buckets[sk] else None) for sk in buckets},
            "apple_music": am_url, "soundcloud": sc_links[0] if sc_links else None, "soundcloud_links": sc_links}

def _node_title(node: Mapping[str, Any]) -> str:
    return _first_text(node.get("title") or node.get("track_name") or (node.get("name") if not (node.get("songstats_artist_id") or node.get("songstats_label_id")) else ""))

def _normalize_track(node: Mapping[str, Any], extra_urls: Sequence[str], cleaner: Callable[[str, str], str | None]) -> dict[str, Any] | None:
    if not (title := _node_title(node)): return None
    lbl, rel = node.get("label") or node.get("label_name") or (node["labels"][0] if isinstance(node.get("labels"), list) and node["labels"] else None), str(node.get("release_date") or node.get("releaseDate") or node.get("released_at") or "").strip()
    ext, art_raw = node.get("external_ids") if isinstance(node.get("external_ids"), dict) else {}, node.get("artwork_url") or node.get("artwork") or node.get("cover_url") or node.get("image_url") or node.get("avatar")
    art_s = str(art_raw.get("url") if isinstance(art_raw, dict) else (art_raw or "")).strip()
    art_u = _BP_SIZE_RE.sub(r"\g<1>1400x1400\2", art_s).replace("{w}x{h}", "1400x1400").replace("%7Bw%7Dx%7Bh%7D", "1400x1400").replace("{w}", "1400").replace("{h}", "1400") if art_s.startswith(("http://", "https://")) else None
    urls = _collect_store_urls([node.get(k) for k in ("links", "external_urls", "permalink_url", "url") if node.get(k)], extra_urls, cleaner)
    return {"title": title, "artist": _first_text(node.get("artist_name") or node.get("artist") or node.get("artists")), "songstats_track_id": str(node.get("songstats_track_id") or "").strip() or None, "isrc": str(node.get("isrc") or ext.get("isrc") or "").strip() or None, "upc": str(node.get("upc") or node.get("upc_or_ean") or ext.get("upc") or "").strip() or None, "label": _first_text(lbl) or None, "album": _first_text(node.get("album") or node.get("release_title") or node.get("release")) or None, "release_date": rel[:10] if _DATE_RE.match(rel) else None, "artwork_url": art_u, **urls}

def extract_songstats_tracks(payload: Any, fallback_urls: Sequence[str] = (), *, clean_store_fn: Callable[[str, str], str | None] | None = None) -> list[dict[str, Any]]:
    """Recursively normalize Songstats MCP tool responses into track metadata + store links."""
    cleaner, plain = clean_store_fn or _sc().clean_store_url, [str(u).strip() for u in fallback_urls if isinstance(u, str) and u.strip()]
    if isinstance(payload, list): plain.extend(x.strip() for x in payload if isinstance(x, str) and x.strip())
    elif isinstance(payload, str) and payload.strip(): plain.append(payload.strip())
    found: list[tuple[Mapping[str, Any], list[str]]] = []
    def _walk(node: Any, ctx_urls: list[str]) -> bool:
        if isinstance(node, list): return any([_walk(item, ctx_urls) for item in node])
        if not isinstance(node, dict): return False
        sib = [*ctx_urls, json.dumps(node["links"]) if isinstance(node["links"], (dict, list)) else str(node["links"])] if node.get("links") else ctx_urls
        if any([_walk(node[ck], sib) for ck in _CONTAINER_KEYS if ck in node and isinstance(node[ck], (dict, list))]): return True
        if _node_title(node): found.append((node, ctx_urls)); return True
        return False
    _walk(payload, [])
    extra = plain if len(found) <= 1 else []
    return [c for n, ctx in found if (c := _normalize_track(n, [*ctx, *extra], cleaner))]
def _build_tool_calls(tools: Sequence[Mapping[str, Any]], clean_title: str, primary_artist: str, orig_artist: str, isrc: str | None, spotify_url: str | None) -> tuple[list[tuple[str, dict[str, Any]]], list[str]]:
    id_calls, search_calls, info_tools = [], [], []
    sp_id = m.group(1) if (m := re.search(r"open\.spotify\.com/track/([A-Za-z0-9]+)", str(spotify_url or ""))) else ""
    queries = [q for q in (f"{primary_artist} {clean_title}".strip(), f"{orig_artist} {clean_title} {primary_artist}".strip() if orig_artist and orig_artist.strip().lower() != primary_artist.strip().lower() else "") if q]
    for t in sorted(tools, key=lambda x: 0 if "track" in str(x.get("name") or "").lower() else 1):
        name, low, props = str(t.get("name") or ""), str(t.get("name") or "").lower(), (t.get("inputSchema") or {}).get("properties") if isinstance(t.get("inputSchema"), dict) else {}
        if not isinstance(props, dict): continue
        if "songstats_track_id" in props and ("track" in low or "info" in low): info_tools.append(name)
        if isrc and isrc.strip() and "isrc" in props: id_calls.append((name, {"isrc": isrc.strip()}))
        if sp_id and "spotify_track_id" in props: id_calls.append((name, {"spotify_track_id": sp_id}))
        elif sp_id and "spotify_id" in props: id_calls.append((name, {"spotify_id": sp_id}))
        elif spotify_url and "link" in props and ("track" in low or "info" in low): id_calls.append((name, {"link": spotify_url.strip()}))
        if any(b in low for b in _ENTITY_SKIP) and "track" not in low: continue
        extra = {"type": "track"} if ("type" in props and "track" in (props["type"].get("enum") or ())) else ({"scope": "tracks"} if ("scope" in props and "tracks" in (props["scope"].get("enum") or ())) else {})
        if q_key := next((k for k in ("q", "query", "search", "term") if k in props), None): search_calls.extend((name, {q_key: q, **extra}) for q in queries)
        elif "title" in props and clean_title: search_calls.append((name, {"title": clean_title, **({"artist": primary_artist} if "artist" in props and primary_artist else {}), **extra}))
    return id_calls + search_calls, info_tools
def lookup_project_via_songstats(client: SongstatsMcpClient, clean_title: str, primary_artist: str, aliases: Sequence[str] = (), *, orig_artist: str = "", isrc: str | None = None, spotify_url: str | None = None, clean_store_fn: Callable[[str, str], str | None] | None = None) -> dict[str, Any]:
    """Search and enrich a project release via Songstats MCP with strict title/artist guards."""
    sc_mod = _sc(); cleaner = clean_store_fn or sc_mod.clean_store_url
    try: tools = client.ensure_initialized()
    except Exception as exc: logger.debug("Songstats MCP unavailable during lookup: %s", exc); return {}
    calls, info_tools = _build_tool_calls(tools, clean_title, primary_artist, orig_artist, isrc, spotify_url)
    for tool_name, args in calls:
        try: raw = client.call_tool(tool_name, args)
        except Exception as exc: logger.debug("Songstats MCP tool %s failed: %s", tool_name, exc); continue
        for cand in extract_songstats_tracks(raw, clean_store_fn=cleaner):
            if not (sc_mod.titles_match_strict(clean_title, cand["title"]) and sc_mod._match_artist_or_remix(cand["artist"], cand["title"], primary_artist, aliases)): continue
            if (ss_id := cand.get("songstats_track_id")) and info_tools and tool_name not in info_tools:
                for itool in info_tools:
                    try:
                        for det in extract_songstats_tracks(client.call_tool(itool, {"songstats_track_id": ss_id}), clean_store_fn=cleaner):
                            if sc_mod.titles_match_strict(clean_title, det["title"]):
                                sc_all = list(dict.fromkeys([*det.get("soundcloud_links", ()), *cand.get("soundcloud_links", ())]))
                                cand = {**cand, **{k: v for k, v in det.items() if v}, "soundcloud_links": sc_all, "soundcloud": sc_all[0] if sc_all else cand.get("soundcloud")}; break
                    except (OSError, http.client.HTTPException, url_err.URLError, ValueError, json.JSONDecodeError, RuntimeError) as exc:
                        logger.debug("Songstats track detail %s skipped: %s", itool, exc)
            return {"sources": ["Songstats"], **{k: cand.get(k) for k in ("isrc", "upc", "label", "album", "release_date", "artwork_url", "spotify", "apple_music", "beatport", "traxsource", "soundcloud")}, "soundcloud_links": list(cand.get("soundcloud_links") or ()), "links": {k: cand[k] for k in ("spotify", "apple_music", "beatport", "traxsource", "soundcloud", "bandcamp") if cand.get(k)}}
    return {}
