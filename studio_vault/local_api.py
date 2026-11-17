"""Standalone loopback GET/HEAD-only HTTP server exposing Studio Vault /v1 REST endpoints."""

from __future__ import annotations

import errno
import hmac
import json
import logging
import os
import sqlite3
import threading
import urllib.parse
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from studio_vault import __version__
from studio_vault.config.paths import sanitize_tilde
from studio_vault.core.openapi_schema import build_openapi_spec
from studio_vault.core.readonly_api import ReadOnlyVaultService
from studio_vault.core.store_connectors import KeychainSecrets

logger = logging.getLogger("studio_vault.local_api")
_DISCONNECT_ERRNOS: frozenset[int] = frozenset({errno.EPIPE, errno.ECONNRESET, errno.ETIMEDOUT, errno.ENOTCONN})


def resolve_local_api_token() -> str:
    """Resolve optional Local API Bearer token dynamically from env or macOS Keychain."""
    env_tok = os.environ.get("STUDIO_VAULT_LOCAL_API_TOKEN", "").strip()
    return env_tok or KeychainSecrets.get_secret("local_api_token")


class _ReadOnlyHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class _ReadOnlyRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 30
    api_server: LocalReadOnlyServer

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def end_headers(self) -> None:
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        super().end_headers()

    def handle_one_request(self) -> None:
        try:
            super().handle_one_request()
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True
        except OSError as exc:
            if exc.errno in _DISCONNECT_ERRNOS:
                self.close_connection = True
                return
            raise

    def _valid_host(self) -> bool:
        host = self.headers.get("Host", "").strip().lower()
        p = self.api_server.port
        return host in (f"127.0.0.1:{p}", f"localhost:{p}", "127.0.0.1", "localhost")

    def _browser_blocked(self) -> bool:
        if (self.headers.get("Origin") or "").strip():
            return True
        return (self.headers.get("Sec-Fetch-Site") or "").strip().lower() in ("cross-site", "same-site")

    def _authorized(self) -> bool:
        if not self.api_server.require_token:
            return True
        expected = resolve_local_api_token()
        if not expected:
            return False
        auth = (self.headers.get("Authorization") or "").strip()
        cand = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        if not cand:
            cand = (self.headers.get("X-Studio-Vault-Key") or "").strip()
        return bool(cand) and hmac.compare_digest(cand, expected)

    def _send_bytes(self, status: int, ctype: str, body: bytes, hdrs: dict[str, str] | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (hdrs or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD" and body:
            self.wfile.write(body)

    def _send_envelope(self, status: int, *, data: Any = None, error: str | None = None, hdrs: dict[str, str] | None = None) -> None:
        payload: dict[str, Any] = {"ok": error is None, "version": __version__, "api_version": "v1", "read_only": True}
        payload["data" if error is None else "error"] = data if error is None else error
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(status, "application/json; charset=utf-8", raw, {"Cache-Control": "no-store", **(hdrs or {})})

    def _reject_write_method(self) -> None:
        try:
            clen = int(self.headers.get("Content-Length", "0") or "0")
        except ValueError:
            clen = -1
        if 0 < clen <= 65536:
            self.rfile.read(clen)
        elif clen > 65536 or clen < 0:
            self.close_connection = True
        if not self._valid_host():
            self.close_connection = True
            return self._send_envelope(403, error="Forbidden host")
        if self._browser_blocked():
            self.close_connection = True
            return self._send_envelope(403, error="Cross-origin browser requests are not permitted")
        self._send_envelope(
            405, error="Read-only API: only GET and HEAD requests are permitted", hdrs={"Allow": "GET, HEAD"}
        )

    do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = _reject_write_method  # noqa: N815

    def do_HEAD(self) -> None:  # noqa: N802
        self._handle_read()

    def do_GET(self) -> None:  # noqa: N802
        self._handle_read()

    def _handle_read(self) -> None:
        if not self._valid_host():
            self.close_connection = True
            return self._send_envelope(403, error="Forbidden host")
        if self._browser_blocked():
            self.close_connection = True
            return self._send_envelope(403, error="Cross-origin browser requests are not permitted")
        if not self._authorized():
            return self._send_envelope(
                401, error="Unauthorized: valid Bearer API token required",
                hdrs={"WWW-Authenticate": 'Bearer realm="Studio Vault Local API"'},
            )

        parsed = urllib.parse.urlsplit(self.path)
        route, q = parsed.path.rstrip("/") or "/", urllib.parse.parse_qs(parsed.query)
        svc = self.api_server.service
        try:
            if route == "/v1/openapi.json":
                spec = json.dumps(build_openapi_spec(self.api_server.base_url, self.api_server.require_token), ensure_ascii=False).encode("utf-8")
                return self._send_bytes(200, "application/json; charset=utf-8", spec, {"Cache-Control": "no-store"})
            static_routes = {
                "/": lambda: svc.get_health(self.api_server.require_token, self.api_server.base_url),
                "/v1": lambda: svc.get_health(self.api_server.require_token, self.api_server.base_url),
                "/v1/health": lambda: svc.get_health(self.api_server.require_token, self.api_server.base_url),
                "/v1/stats": svc.get_stats,
                "/v1/taxonomy": svc.get_taxonomy,
                "/v1/projects": lambda: svc.list_projects(q),
                "/v1/bounces": lambda: svc.list_all_bounces(q),
                "/v1/feedback": lambda: svc.list_all_feedback(q),
                "/v1/releases": lambda: svc.list_releases(q),
            }
            if root_fn := static_routes.get(route):
                return self._send_envelope(200, data=root_fn())

            segs = [urllib.parse.unquote(s) for s in route.strip("/").split("/") if s]
            if len(segs) == 3 and segs[:2] == ["v1", "projects"]:
                return self._send_envelope(200, data=svc.get_project_detail(segs[2]))
            if len(segs) == 4 and segs[:2] == ["v1", "projects"]:
                pid, sub = segs[2], segs[3]
                if sub == "artwork":
                    asset = svc.get_artwork_asset(pid)
                    if asset is None:
                        return self._send_envelope(404, error="Artwork not found")
                    return self._send_bytes(200, asset[0], asset[1], {"Cache-Control": "private, max-age=60"})
                dispatch = {
                    "bounces": lambda: svc.list_project_bounces(pid, q),
                    "versions": lambda: svc.list_project_versions(pid),
                    "notes": lambda: svc.list_project_notes(pid, q),
                    "markers": lambda: svc.list_project_markers(pid, q),
                    "commits": lambda: svc.list_project_commits(pid, q),
                    "diff": lambda: svc.diff_project_als(pid, q),
                    "health": lambda: svc.get_project_health(pid, q),
                }
                if handler_fn := dispatch.get(sub):
                    return self._send_envelope(200, data=handler_fn())
            if len(segs) == 4 and segs[:2] == ["v1", "bounces"] and segs[3] == "peaks":
                return self._send_envelope(200, data=svc.get_bounce_peaks(segs[2], q))
            return self._send_envelope(404, error=f"Unknown read-only endpoint: {parsed.path}")
        except (KeyError, FileNotFoundError) as exc:
            return self._send_envelope(404, error=sanitize_tilde(str(exc)))
        except (ValueError, TypeError) as exc:
            return self._send_envelope(400, error=sanitize_tilde(str(exc)))
        except (RuntimeError, LookupError, OSError, sqlite3.Error) as exc:
            logger.exception("Local read-only API error on %s", parsed.path)
            return self._send_envelope(500, error=sanitize_tilde(str(exc)))


class LocalReadOnlyServer:
    """Thread-safe loopback GET/HEAD HTTP server exposing /v1 read-only endpoints."""

    def __init__(self, service: ReadOnlyVaultService, port: int = 48770, require_token: bool = False) -> None:
        self.service = service
        self.require_token = bool(require_token)
        self._thread: threading.Thread | None = None
        self._closed = False
        handler_cls = type("_BoundReadOnlyHandler", (_ReadOnlyRequestHandler,), {"api_server": self})
        self._httpd = _ReadOnlyHTTPServer(("127.0.0.1", int(port)), handler_cls)
        self.port = int(self._httpd.server_address[1])
        self.base_url = f"http://127.0.0.1:{self.port}/v1"
        self.openapi_url = f"{self.base_url}/openapi.json"
        self.started_at = datetime.now(timezone.utc).isoformat(timespec="seconds")

    def start_background(self) -> str:
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._httpd.serve_forever, name="studio-vault-readonly-api", daemon=True)
            self._thread.start()
        return self.base_url

    def serve_forever(self) -> None:
        self._httpd.serve_forever()

    def shutdown_server(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._thread is not None and self._thread.is_alive():
            self._httpd.shutdown()
            self._thread.join(timeout=2.0)
        self._httpd.server_close()


__all__ = ["LocalReadOnlyServer", "resolve_local_api_token"]
