"""Application bootstrap, window lifecycle, and graceful shutdown for Studio Vault."""

from __future__ import annotations

import argparse
import logging
import os
from dataclasses import asdict
from pathlib import Path
from typing import Any

from studio_vault import APP_NAME
from studio_vault.bridge import NativeBridge
from studio_vault.config.paths import bundle_dir, default_db_path, sanitize_tilde
from studio_vault.platform import (
    MIN_WINDOW_HEIGHT,
    MIN_WINDOW_WIDTH,
    clamp_window_layout,
    is_native_fullscreen,
    set_macos_dock_icon,
    toggle_native_fullscreen,
)
from studio_vault.server import AppServer
from studio_vault.types import WindowLayout

logger = logging.getLogger("studio_vault.app")

_WINDOW_LAYOUT_KV_KEY: str = "window_layout"
_WINDOW_BG_COLOR: str = "#0E0F11"


def _is_debug_enabled(cli_debug: bool) -> bool:
    if cli_debug:
        return True
    env_val = os.environ.get("STUDIO_VAULT_DEBUG", "").strip().lower()
    return env_val in ("1", "true", "yes", "on")


def _configure_logging(debug: bool) -> logging.Logger:
    root_logger = logging.getLogger("studio_vault")
    root_logger.setLevel(logging.DEBUG if debug else logging.INFO)
    if not any(isinstance(h, logging.StreamHandler) for h in root_logger.handlers):
        stream_handler = logging.StreamHandler()
        stream_handler.setFormatter(
            logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
        )
        root_logger.addHandler(stream_handler)
    return root_logger


def _attach_sqlite_log_handler(root_logger: logging.Logger, storage: Any) -> logging.Handler | None:
    try:
        from studio_vault.storage.diagnostics import SQLiteLogHandler
    except ImportError:
        try:
            from studio_vault.storage import SQLiteLogHandler  # type: ignore[attr-defined]
        except ImportError:
            return None
    try:
        handler = SQLiteLogHandler(storage)
        handler.setLevel(logging.INFO)
        root_logger.addHandler(handler)
        return handler
    except (RuntimeError, TypeError, ValueError, OSError) as exc:
        logger.debug("Unable to attach SQLiteLogHandler: %s", exc)
        return None


def _load_window_layout(storage: Any) -> WindowLayout:
    raw: Any = None
    get_layout = getattr(storage, "get_window_layout", None)
    if callable(get_layout):
        try:
            res = get_layout()
            if isinstance(res, WindowLayout):
                return clamp_window_layout(res)
            raw = res
        except (RuntimeError, TypeError, ValueError, OSError):
            raw = None

    if raw is None:
        for method_name in ("kv_get", "get_kv"):
            kv_fn = getattr(storage, method_name, None)
            if callable(kv_fn):
                try:
                    raw = kv_fn(_WINDOW_LAYOUT_KV_KEY)
                    break
                except (RuntimeError, TypeError, ValueError, OSError):
                    raw = None

    if isinstance(raw, dict):
        try:
            candidate = WindowLayout(
                width=int(raw.get("width", 1360)),
                height=int(raw.get("height", 880)),
                x=int(raw["x"]) if raw.get("x") is not None else None,
                y=int(raw["y"]) if raw.get("y") is not None else None,
                is_fullscreen=bool(raw.get("is_fullscreen", False)),
            )
            return clamp_window_layout(candidate)
        except (TypeError, ValueError):
            pass
    return clamp_window_layout(WindowLayout())


def _save_window_layout(storage: Any, layout: WindowLayout) -> None:
    clamped = clamp_window_layout(layout)
    save_fn = getattr(storage, "save_window_layout", None)
    if callable(save_fn):
        try:
            save_fn(clamped)
            return
        except (RuntimeError, TypeError, ValueError, OSError) as exc:
            logger.debug("save_window_layout fallback triggered: %s", exc)

    payload = asdict(clamped)
    for method_name in ("kv_set", "set_kv"):
        kv_fn = getattr(storage, method_name, None)
        if callable(kv_fn):
            try:
                kv_fn(_WINDOW_LAYOUT_KV_KEY, payload)
                return
            except (RuntimeError, TypeError, ValueError, OSError) as exc:
                logger.debug("Unable to persist window layout via %s: %s", method_name, exc)


def _find_app_icon() -> Path | None:
    pkg_dir = bundle_dir()
    candidates = (
        pkg_dir.parent / "packaging" / "icon.icns",
        pkg_dir.parent / "packaging" / "icon.png",
        pkg_dir / "web" / "icon.png",
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def _snapshot_window_layout(window: Any, fallback: WindowLayout) -> WindowLayout:
    try:
        is_fs = is_native_fullscreen(window)
        if is_fs:
            return WindowLayout(
                width=fallback.width,
                height=fallback.height,
                x=fallback.x,
                y=fallback.y,
                is_fullscreen=True,
            )
        width = int(getattr(window, "width", fallback.width) or fallback.width)
        height = int(getattr(window, "height", fallback.height) or fallback.height)
        raw_x = getattr(window, "x", fallback.x)
        raw_y = getattr(window, "y", fallback.y)
        x = int(raw_x) if raw_x is not None else fallback.x
        y = int(raw_y) if raw_y is not None else fallback.y
        return clamp_window_layout(
            WindowLayout(width=width, height=height, x=x, y=y, is_fullscreen=False)
        )
    except (AttributeError, RuntimeError, TypeError, ValueError):
        return fallback


def run_app(argv: list[str] | None = None) -> int:
    """Bootstrap Studio Vault in native macOS pywebview, --dev, or headless --api-only mode."""
    parser = argparse.ArgumentParser(prog="studio-vault", description=APP_NAME)
    parser.add_argument("--dev", action="store_true", help="Serve HTTP UI in foreground without GUI")
    parser.add_argument("--api-only", action="store_true", help="Serve read-only /v1 Local API in foreground without GUI")
    parser.add_argument("--port", type=int, default=0, help="Loopback HTTP port (0 = default/ephemeral)")
    parser.add_argument("--debug", action="store_true", help="Enable verbose logging & WebInspector")
    args = parser.parse_args(argv)

    debug = _is_debug_enabled(args.debug)
    root_logger = _configure_logging(debug)
    db_path = default_db_path()

    if args.api_only:
        from studio_vault.local_api_runtime import run_headless_readonly_api

        return run_headless_readonly_api(db_path, port_override=args.port)

    from studio_vault.backend import AppBackend
    from studio_vault.storage import StudioStorage

    storage = StudioStorage(db_path)
    sql_handler = _attach_sqlite_log_handler(root_logger, storage)
    backend = AppBackend(storage)

    listen_port = (args.port or 8770) if args.dev else args.port
    server = AppServer(backend, port=listen_port)
    shutdown_done = False

    def _shutdown_services() -> None:
        nonlocal shutdown_done
        if shutdown_done:
            return
        shutdown_done = True
        server.shutdown_server()
        backend_shutdown = getattr(backend, "shutdown", None)
        if callable(backend_shutdown):
            try:
                backend_shutdown()
            except (RuntimeError, OSError, ValueError) as exc:
                logger.warning("Backend shutdown warning: %s", exc)

    try:
        if args.dev:
            logger.info(
                "%s dev mode active (DB: %s) -> %s",
                APP_NAME,
                sanitize_tilde(db_path),
                server.url,
            )
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                logger.info("Stopping %s dev server...", APP_NAME)
            return 0

        import webview

        url = server.start_background()
        layout = _load_window_layout(storage)
        window_holder: dict[str, Any] = {"window": None}
        bridge = NativeBridge(lambda: window_holder["window"], backend)

        window = webview.create_window(
            APP_NAME,
            url,
            width=layout.width,
            height=layout.height,
            x=layout.x,
            y=layout.y,
            min_size=(MIN_WINDOW_WIDTH, MIN_WINDOW_HEIGHT),
            background_color=_WINDOW_BG_COLOR,
            text_select=False,
        )
        window_holder["window"] = window

        def _on_loaded() -> None:
            icon = _find_app_icon()
            if icon is not None:
                set_macos_dock_icon(icon)
            bridge.bind_window_events(window)
            if layout.is_fullscreen and not is_native_fullscreen(window):
                toggle_native_fullscreen(window)

        def _on_closing() -> None:
            snap = _snapshot_window_layout(window, layout)
            _save_window_layout(storage, snap)
            _shutdown_services()

        window.events.loaded += _on_loaded
        window.events.closing += _on_closing
        webview.start(debug=debug)
        return 0
    finally:
        _shutdown_services()
        if sql_handler is not None:
            root_logger.removeHandler(sql_handler)
            sql_handler.close()
        close_storage = getattr(storage, "close", None)
        if callable(close_storage):
            close_storage()


run = run_app

__all__ = ["run", "run_app"]
