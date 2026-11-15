"""Loopback HTTP/1.1 RPC and HTTP 206 byte-range audio streaming server."""

from __future__ import annotations

import errno
import hmac
import json
import logging
import os
import secrets
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from studio_vault.config.paths import web_root_dir
from studio_vault.types import to_wire

logger = logging.getLogger("studio_vault.server")

STREAM_CHUNK_BYTES: int = 65536
MAX_RPC_BODY_BYTES: int = 16 * 1024 * 1024
_DISCONNECT_ERRNOS: frozenset[int] = frozenset(
    {errno.EPIPE, errno.ECONNRESET, errno.ETIMEDOUT, errno.ENOTCONN}
)

MIME_TYPES: dict[str, str] = {
    ".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8", ".json": "application/json; charset=utf-8", ".svg": "image/svg+xml",
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".ico": "image/x-icon",
    ".woff2": "font/woff2", ".wav": "audio/wav", ".wave": "audio/wav", ".aif": "audio/aiff", ".aiff": "audio/aiff",
    ".aifc": "audio/aiff", ".flac": "audio/flac", ".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".aac": "audio/aac", ".ogg": "audio/ogg",
}


def _write_retrying(wfile: Any, data: bytes) -> None:
    """Write bytes to socket stream, retrying macOS loopback ENOBUFS up to 50x."""
    view = memoryview(data)
    offset, total = 0, len(view)
    while offset < total:
        for attempt in range(51):
            try:
                written = wfile.write(view[offset:])
                offset += (total - offset) if written is None else int(written)
                break
            except OSError as exc:
                if exc.errno == errno.ENOBUFS and attempt < 50:
                    time.sleep(0.01)
                    continue
                raise


def _parse_byte_range(range_hdr: str, total_size: int) -> tuple[int, int] | None:
    """Parse HTTP Range header into inclusive (start, end) or None if unsatisfiable."""
    if total_size <= 0 or not range_hdr.startswith("bytes="):
        return None
    spec = range_hdr[6:].strip()
    if not spec or "," in spec or "-" not in spec:
        return None
    start_str, end_str = spec.split("-", 1)
    try:
        if start_str == "":
            suffix = int(end_str)
            return (max(0, total_size - suffix), total_size - 1) if suffix > 0 else None
        start = int(start_str)
        if start < 0 or start >= total_size:
            return None
        end = (total_size - 1) if end_str == "" else min(int(end_str), total_size - 1)
        return (start, end) if (end_str == "" or int(end_str) >= start) else None
    except ValueError:
        return None


class _VaultHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class _VaultRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 30
    app_server: AppServer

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
        port = self.app_server.port
        return host in (f"127.0.0.1:{port}", f"localhost:{port}")

    def _valid_token(self, candidate: str) -> bool:
        return bool(candidate) and hmac.compare_digest(candidate, self.app_server.token)

    def _respond(
        self, status: int, ctype: str, body: bytes, headers: dict[str, str] | None = None
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for key, val in (headers or {}).items():
            self.send_header(key, val)
        self.end_headers()
        if self.command != "HEAD" and body:
            _write_retrying(self.wfile, body)

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._respond(status, "application/json; charset=utf-8", raw, {"Cache-Control": "no-store"})

    def _send_plain(self, status: int, text: str, headers: dict[str, str] | None = None) -> None:
        self._respond(status, "text/plain; charset=utf-8", text.encode("utf-8"), headers)

    def do_OPTIONS(self) -> None:  # noqa: N802
        self.close_connection = True
        self._send_plain(403, "Forbidden")

    def do_HEAD(self) -> None:  # noqa: N802
        self._dispatch_get_or_head(is_head=True)

    def do_GET(self) -> None:  # noqa: N802
        self._dispatch_get_or_head(is_head=False)

    def _dispatch_get_or_head(self, is_head: bool) -> None:
        if not self._valid_host():
            self.close_connection = True
            return self._send_plain(403, "Forbidden host")
        parsed = urllib.parse.urlsplit(self.path)
        route, query = parsed.path, urllib.parse.parse_qs(parsed.query)
        q_token = (query.get("t") or [""])[0]

        if route == "/":
            if "t" in query and not self._valid_token(q_token):
                return self._send_plain(403, "Invalid token")
            return self._serve_index()

        is_audio = route.startswith("/audio/")
        if is_audio or route.startswith("/cover/"):
            if not self._valid_token(q_token):
                return self._send_plain(403, "Invalid token")
            prefix = "/audio/" if is_audio else "/cover/"
            entity_id = urllib.parse.unquote(route[len(prefix) :]).strip("/")
            backend = self.app_server.backend
            path = backend.resolve_audio_path(entity_id) if is_audio else backend.resolve_artwork_path(entity_id)
            return self._serve_media(path, support_ranges=is_audio, is_head=is_head)

        rel = route[len("/static/") :] if route.startswith("/static/") else route.lstrip("/")
        self._serve_static(urllib.parse.unquote(rel), is_head=is_head)

    def _serve_index(self) -> None:
        index_path = self.app_server.web_dir / "index.html"
        if not index_path.is_file():
            return self._send_plain(404, "Not found")
        html = index_path.read_text(encoding="utf-8")
        meta = f'<meta name="vault-token" content="{self.app_server.token}">'
        html = html.replace("</head>", f"  {meta}\n</head>", 1) if "</head>" in html else f"{meta}\n{html}"
        self._respond(200, MIME_TYPES[".html"], html.encode("utf-8"), {"Cache-Control": "no-cache"})

    def _serve_static(self, relpath: str, is_head: bool) -> None:
        if not relpath or "\x00" in relpath or relpath.startswith("/") or ".." in Path(relpath).parts:
            return self._send_plain(403, "Path traversal blocked")
        target = (self.app_server.web_dir / relpath).resolve()
        if not target.is_relative_to(self.app_server.web_dir):
            return self._send_plain(403, "Path traversal blocked")
        if not target.is_file():
            return self._send_plain(404, "Not found")
        self._serve_media(target, support_ranges=False, is_head=is_head)

    def _serve_media(self, filepath: Path | str | None, support_ranges: bool, is_head: bool) -> None:
        if filepath is None:
            return self._send_plain(404, "Not found")
        path = Path(filepath)
        try:
            if not path.is_file():
                return self._send_plain(404, "Not found")
            total_size = path.stat().st_size
        except OSError:
            return self._send_plain(404, "Not found")

        mime = MIME_TYPES.get(path.suffix.lower(), "application/octet-stream")
        range_hdr = self.headers.get("Range", "").strip() if support_ranges else ""
        if range_hdr:
            byte_range = _parse_byte_range(range_hdr, total_size)
            if byte_range is None:
                return self._send_plain(
                    416, "Range Not Satisfiable", {"Content-Range": f"bytes */{total_size}"}
                )
            start, end = byte_range
            length, status = end - start + 1, 206
        else:
            start, end, length, status = 0, total_size - 1, total_size, 200

        self.send_response(status)
        self.send_header("Content-Type", mime)
        if support_ranges:
            self.send_header("Accept-Ranges", "bytes")
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{total_size}")
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()

        if is_head or length <= 0:
            return
        with open(path, "rb") as handle:
            if start > 0:
                handle.seek(start, os.SEEK_SET)
            remaining = length
            while remaining > 0:
                chunk = handle.read(min(STREAM_CHUNK_BYTES, remaining))
                if not chunk:
                    break
                _write_retrying(self.wfile, chunk)
                remaining -= len(chunk)

    def do_POST(self) -> None:  # noqa: N802
        try:
            content_len = max(0, int(self.headers.get("Content-Length", "0")))
        except ValueError:
            content_len = 0
        if content_len > MAX_RPC_BODY_BYTES:
            self.close_connection = True
            return self._send_json(400, {"ok": False, "error": "Payload exceeds maximum RPC size"})
        raw_body = self.rfile.read(content_len) if content_len > 0 else b""

        if not self._valid_host():
            self.close_connection = True
            return self._send_json(403, {"ok": False, "error": "Forbidden host"})
        route = urllib.parse.urlsplit(self.path).path
        if not route.startswith("/api/"):
            return self._send_json(404, {"ok": False, "error": "Unknown endpoint"})
        if not self._valid_token(self.headers.get("X-Vault-Token", "")):
            return self._send_json(403, {"ok": False, "error": "Invalid or missing token"})

        method = route[len("/api/") :].strip("/")
        if not method or "/" in method or method.startswith("_"):
            return self._send_json(400, {"ok": False, "error": "Invalid RPC method name"})
        try:
            params = json.loads(raw_body.decode("utf-8")) if raw_body.strip() else {}
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            return self._send_json(400, {"ok": False, "error": f"Malformed JSON body: {exc}"})
        if not isinstance(params, dict):
            return self._send_json(400, {"ok": False, "error": "RPC body must be a JSON object"})

        try:
            result = self.app_server.backend.dispatch_rpc(method, params)
            self._send_json(200, {"ok": True, "result": to_wire(result)})
        except (ValueError, TypeError, KeyError) as exc:
            self._send_json(400, {"ok": False, "error": str(exc)})
        except (RuntimeError, LookupError, OSError, ArithmeticError) as exc:
            logger.exception("Unhandled RPC error in %s", method)
            self._send_json(500, {"ok": False, "error": str(exc)})


class AppServer:
    """Token-authenticated loopback HTTP server for Studio Vault RPC and media."""

    def __init__(self, backend: Any, port: int = 0, web_dir: Path | None = None) -> None:
        self.backend = backend
        self.web_dir: Path = (Path(web_dir) if web_dir is not None else web_root_dir()).resolve()
        self.token: str = secrets.token_urlsafe(24)
        self._thread: threading.Thread | None = None
        self._closed: bool = False

        handler_cls = type("_BoundVaultHandler", (_VaultRequestHandler,), {"app_server": self})
        self._httpd = _VaultHTTPServer(("127.0.0.1", int(port)), handler_cls)
        self.port: int = int(self._httpd.server_address[1])
        self.url: str = f"http://127.0.0.1:{self.port}/?t={self.token}"

    def start_background(self) -> str:
        """Start serving on a background daemon thread and return the launch URL."""
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(
                target=self._httpd.serve_forever, name="studio-vault-httpd", daemon=True
            )
            self._thread.start()
        return self.url

    def serve_forever(self) -> None:
        """Serve requests in the foreground (used by --dev browser mode)."""
        self._httpd.serve_forever()

    def shutdown_server(self) -> None:
        """Stop HTTP server loop and release loopback socket."""
        if self._closed:
            return
        self._closed = True
        if self._thread is not None and self._thread.is_alive():
            self._httpd.shutdown()
            self._thread.join(timeout=2.0)
        self._httpd.server_close()


if __name__ == "__main__":
    from studio_vault.app import run_app

    cli_args = sys.argv[1:] if "--dev" in sys.argv[1:] else ["--dev", *sys.argv[1:]]
    raise SystemExit(run_app(cli_args))
