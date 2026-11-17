"""Lifecycle controller, discovery manifest writer, and headless --api-only runner."""

from __future__ import annotations

import http.client
import logging
import os
import signal
import threading
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from studio_vault import __version__
from studio_vault.config.paths import config_dir, sanitize_tilde, write_json_atomic
from studio_vault.config.settings import AppSettings
from studio_vault.core.readonly_api import ReadOnlyVaultService, open_readonly_storage
from studio_vault.local_api import LocalReadOnlyServer, resolve_local_api_token
from studio_vault.storage import StudioStorage

logger = logging.getLogger("studio_vault.local_api")


def local_api_manifest_path() -> Path:
    return config_dir() / "local_api.json"


def _write_manifest(payload: dict[str, Any]) -> None:
    try:
        path = local_api_manifest_path()
        write_json_atomic(path, payload)
        os.chmod(path, 0o600)
    except OSError as exc:
        logger.debug("Unable to write local_api.json manifest: %s", exc)


class LocalApiController:
    """Manages LocalReadOnlyServer lifecycle, PRAGMA query_only handle, hot-reload, and manifest."""

    def __init__(self, storage: StudioStorage, settings_getter: Callable[[], AppSettings], mode: str = "gui") -> None:
        self._storage = storage
        self._settings_getter = settings_getter
        self._mode = mode
        self._lock = threading.RLock()
        self._server: LocalReadOnlyServer | None = None
        self._ro_storage: Any | None = None
        self._owns_ro = False
        self._configured_port: int | None = None
        self.last_error: str | None = None

    @property
    def is_running(self) -> bool:
        return self._server is not None

    def _manifest_dict(self, running: bool, cfg: AppSettings) -> dict[str, Any]:
        port = self._server.port if self._server is not None else int(cfg.local_api_port)
        base = f"http://127.0.0.1:{port}/v1"
        return {
            "enabled": bool(cfg.local_api_enabled), "running": running, "read_only": True,
            "host": "127.0.0.1", "port": port, "base_url": base, "openapi_url": f"{base}/openapi.json",
            "auth_required": bool(cfg.local_api_require_token), "mode": self._mode,
            "version": __version__, "pid": os.getpid(),
            "started_at": self._server.started_at if self._server is not None else None,
        }

    def sync(self) -> dict[str, Any]:
        with self._lock:
            cfg = self._settings_getter()
            want_enabled, want_port, want_tok = bool(cfg.local_api_enabled), int(cfg.local_api_port), bool(cfg.local_api_require_token)
            if not want_enabled:
                self.stop()
                self.last_error = None
                _write_manifest(self._manifest_dict(False, cfg))
                return self.status()
            if self._server is not None and (self._server.port == want_port or (want_port == 0 and self._configured_port == 0)):
                self._server.require_token = want_tok
                self.last_error = None
                _write_manifest(self._manifest_dict(True, cfg))
                return self.status()
            self.stop()
            ro_store, owns = open_readonly_storage(self._storage)
            svc = ReadOnlyVaultService(ro_store, settings_getter=self._settings_getter, mode=self._mode)
            try:
                srv = LocalReadOnlyServer(svc, port=want_port, require_token=want_tok)
                srv.start_background()
                self._server, self._ro_storage, self._owns_ro, self._configured_port = srv, ro_store, owns, want_port
                self.last_error = None
                _write_manifest(self._manifest_dict(True, cfg))
            except OSError as exc:
                self.last_error = sanitize_tilde(f"Port {want_port} unavailable: {exc}")
                logger.warning("Local read-only API bind failed on 127.0.0.1:%s: %s", want_port, exc)
                if owns and hasattr(ro_store, "close"):
                    ro_store.close()
                _write_manifest(self._manifest_dict(False, cfg))
            return self.status()

    def stop(self) -> None:
        with self._lock:
            if self._server is not None:
                self._server.shutdown_server()
                self._server = None
            if self._ro_storage is not None and self._owns_ro and hasattr(self._ro_storage, "close"):
                self._ro_storage.close()
            self._ro_storage, self._owns_ro, self._configured_port = None, False, None
            _write_manifest(self._manifest_dict(False, self._settings_getter()))

    def status(self) -> dict[str, Any]:
        with self._lock:
            cfg = self._settings_getter()
            port = self._server.port if self._server is not None else int(cfg.local_api_port)
            base = f"http://127.0.0.1:{port}/v1"
            return {
                "enabled": bool(cfg.local_api_enabled), "running": self._server is not None,
                "read_only": True, "host": "127.0.0.1", "port": port,
                "base_url": base, "openapi_url": f"{base}/openapi.json",
                "discovery_file_tilde": sanitize_tilde(local_api_manifest_path()),
                "require_token": bool(cfg.local_api_require_token),
                "token_configured": bool(resolve_local_api_token()),
                "mode": self._mode, "last_error": self.last_error,
            }


def _probe_existing_vault_api(port: int) -> bool:
    conn = http.client.HTTPConnection("127.0.0.1", int(port), timeout=1.5)
    try:
        conn.request("GET", "/v1/health", headers={"Host": f"127.0.0.1:{port}"})
        resp = conn.getresponse()
        body = resp.read(2048).decode("utf-8", errors="ignore")
        return resp.status in (200, 401) and '"api_version"' in body
    except (OSError, http.client.HTTPException):
        return False
    finally:
        conn.close()


def run_headless_readonly_api(db_path: Path, port_override: int = 0) -> int:
    """Serve the Local Read-Only /v1 API in foreground without Cocoa GUI or writers."""
    try:
        ro_storage = StudioStorage(db_path, read_only=True)
    except (FileNotFoundError, OSError) as exc:
        logger.error("Cannot start headless Read-Only API: %s", sanitize_tilde(str(exc)))
        return 1
    srv: LocalReadOnlyServer | None = None
    stop_event = threading.Event()
    try:
        cfg = ro_storage.get_settings()
        target_port = int(port_override) if int(port_override or 0) > 0 else int(cfg.local_api_port)
        svc = ReadOnlyVaultService(ro_storage, settings_getter=lambda: cfg, mode="api_only")
        try:
            srv = LocalReadOnlyServer(svc, port=target_port, require_token=bool(cfg.local_api_require_token))
            srv.start_background()
        except OSError as exc:
            if _probe_existing_vault_api(target_port):
                logger.info("Studio Vault /v1 API is already running on http://127.0.0.1:%d/v1", target_port)
                return 0
            logger.error("Unable to bind read-only API on 127.0.0.1:%d: %s", target_port, exc)
            return 1
        _write_manifest({
            "enabled": True, "running": True, "read_only": True, "host": "127.0.0.1", "port": srv.port,
            "base_url": srv.base_url, "openapi_url": srv.openapi_url,
            "auth_required": bool(cfg.local_api_require_token), "mode": "api_only",
            "version": __version__, "pid": os.getpid(), "started_at": srv.started_at,
        })
        logger.info("Studio Vault v%s Read-Only API (DB: %s) -> %s", __version__, sanitize_tilde(db_path), srv.base_url)

        prev_term = signal.signal(signal.SIGTERM, lambda *_: stop_event.set())
        prev_int = signal.signal(signal.SIGINT, lambda *_: stop_event.set())
        try:
            while not stop_event.is_set():
                stop_event.wait(0.25)
        except KeyboardInterrupt:
            logger.info("Stopping Studio Vault headless Read-Only API...")
        finally:
            signal.signal(signal.SIGTERM, prev_term)
            signal.signal(signal.SIGINT, prev_int)
        return 0
    finally:
        if srv is not None:
            srv.shutdown_server()
            _write_manifest({
                "enabled": True, "running": False, "read_only": True, "host": "127.0.0.1", "port": srv.port,
                "base_url": srv.base_url, "openapi_url": srv.openapi_url, "mode": "api_only",
                "version": __version__, "pid": os.getpid(),
                "stopped_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            })
        ro_storage.close()


__all__ = ["LocalApiController", "local_api_manifest_path", "run_headless_readonly_api"]
