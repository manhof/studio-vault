"""macOS Cocoa / PyObjC window, Dock icon, Ableton Live, and Finder integration."""

from __future__ import annotations

import logging
import subprocess
import sys
import urllib.parse
from pathlib import Path
from typing import Any

from studio_vault.config.paths import expand_path, sanitize_tilde
from studio_vault.types import WindowLayout

logger = logging.getLogger("studio_vault.platform")

MIN_WINDOW_WIDTH: int = 720
MIN_WINDOW_HEIGHT: int = 620
_DEFAULT_MAX_WIDTH: int = 3840
_DEFAULT_MAX_HEIGHT: int = 2400
_NS_WINDOW_STYLE_MASK_FULLSCREEN: int = 1 << 14


def _load_cocoa() -> tuple[Any, Any] | None:
    """Lazily import AppKit and PyObjCTools.AppHelper on macOS without failing headless runs."""
    if sys.platform != "darwin":
        return None
    try:
        import AppKit  # type: ignore[import-not-found]
        from PyObjCTools import AppHelper  # type: ignore[import-not-found]

        return AppKit, AppHelper
    except ImportError:
        return None


def set_macos_dock_icon(icon_path: Path) -> None:
    """Assign custom application Dock icon when running from source on macOS."""
    resolved = Path(icon_path)
    if not resolved.is_file():
        return
    cocoa = _load_cocoa()
    if cocoa is None:
        return
    appkit, _app_helper = cocoa
    try:
        image = appkit.NSImage.alloc().initWithContentsOfFile_(str(resolved.resolve()))
        if image is not None:
            appkit.NSApplication.sharedApplication().setApplicationIconImage_(image)
    except (AttributeError, OSError, RuntimeError, TypeError) as exc:
        logger.debug("Unable to set Dock icon from %s: %s", sanitize_tilde(resolved), exc)


def _resolve_ns_window(window: Any) -> Any | None:
    if window is None:
        return None
    native = getattr(window, "native", None)
    if native is not None:
        return native
    if hasattr(window, "styleMask") or hasattr(window, "toggleFullScreen_"):
        return window
    return None


def is_native_fullscreen(window: Any) -> bool:
    """Return True if the underlying Cocoa NSWindow is currently in native fullscreen."""
    ns_win = _resolve_ns_window(window)
    if ns_win is not None and hasattr(ns_win, "styleMask"):
        try:
            mask = int(ns_win.styleMask())
            return bool(mask & _NS_WINDOW_STYLE_MASK_FULLSCREEN)
        except (AttributeError, RuntimeError, TypeError, ValueError):
            return False
    return bool(getattr(window, "fullscreen", False))


def toggle_native_fullscreen(window: Any) -> bool:
    """Toggle macOS native fullscreen on the Cocoa main thread via AppHelper.callAfter."""
    if window is None:
        return False
    target_state = not is_native_fullscreen(window)
    ns_win = _resolve_ns_window(window)
    if ns_win is not None and hasattr(ns_win, "toggleFullScreen_"):
        cocoa = _load_cocoa()
        try:
            if cocoa is not None:
                _appkit, app_helper = cocoa
                app_helper.callAfter(ns_win.toggleFullScreen_, None)
            else:
                ns_win.toggleFullScreen_(None)
            return target_state
        except (AttributeError, RuntimeError, TypeError) as exc:
            logger.warning("Native fullscreen toggle failed: %s", exc)
            return False

    toggle_fn = getattr(window, "toggle_fullscreen", None)
    if callable(toggle_fn):
        try:
            toggle_fn()
            return target_state
        except (AttributeError, RuntimeError, TypeError) as exc:
            logger.warning("Fallback fullscreen toggle failed: %s", exc)
    return False


def _visible_screen_rects() -> list[tuple[int, int, int, int]]:
    """Return list of (x, y, width, height) visible screen bounds in top-left desktop coords."""
    cocoa = _load_cocoa()
    if cocoa is None:
        return []
    appkit, _app_helper = cocoa
    try:
        screens = list(appkit.NSScreen.screens() or [])
        if not screens:
            return []
        primary_frame = screens[0].frame()
        primary_height = int(round(float(primary_frame.size.height)))
        rects: list[tuple[int, int, int, int]] = []
        for scr in screens:
            vis = scr.visibleFrame()
            vx = int(round(float(vis.origin.x)))
            vy_bottom = int(round(float(vis.origin.y)))
            vw = int(round(float(vis.size.width)))
            vh = int(round(float(vis.size.height)))
            vy_top = primary_height - (vy_bottom + vh)
            if vw > 0 and vh > 0:
                rects.append((vx, vy_top, vw, vh))
        return rects
    except (AttributeError, RuntimeError, TypeError, ValueError):
        return []


def clamp_window_layout(layout: WindowLayout) -> WindowLayout:
    """Clamp window dimensions and position to visible screen bounds and minimum Split-View size."""
    rects = _visible_screen_rects()
    if not rects:
        width = max(MIN_WINDOW_WIDTH, min(int(layout.width), _DEFAULT_MAX_WIDTH))
        height = max(MIN_WINDOW_HEIGHT, min(int(layout.height), _DEFAULT_MAX_HEIGHT))
        x = max(0, int(layout.x)) if layout.x is not None else None
        y = max(25, int(layout.y)) if layout.y is not None else None
        return WindowLayout(
            width=width,
            height=height,
            x=x,
            y=y,
            is_fullscreen=bool(layout.is_fullscreen),
        )

    target_rect = rects[0]
    if layout.x is not None and layout.y is not None:
        cx = int(layout.x) + max(MIN_WINDOW_WIDTH, int(layout.width)) // 2
        cy = int(layout.y) + max(MIN_WINDOW_HEIGHT, int(layout.height)) // 2
        for rect in rects:
            rx, ry, rw, rh = rect
            if rx <= cx <= rx + rw and ry <= cy <= ry + rh:
                target_rect = rect
                break

    sx, sy, sw, sh = target_rect
    max_w = max(MIN_WINDOW_WIDTH, sw)
    max_h = max(MIN_WINDOW_HEIGHT, sh)
    width = max(MIN_WINDOW_WIDTH, min(int(layout.width), max_w))
    height = max(MIN_WINDOW_HEIGHT, min(int(layout.height), max_h))

    if layout.x is None or layout.y is None:
        return WindowLayout(
            width=width,
            height=height,
            x=None,
            y=None,
            is_fullscreen=bool(layout.is_fullscreen),
        )

    clamped_x = max(sx, min(int(layout.x), sx + sw - width))
    clamped_y = max(sy, min(int(layout.y), sy + sh - height))
    return WindowLayout(
        width=width,
        height=height,
        x=clamped_x,
        y=clamped_y,
        is_fullscreen=bool(layout.is_fullscreen),
    )


def open_in_ableton_live(als_path: str | Path, ableton_app_path: str | None = None) -> bool:
    """Open a validated .als project file in Ableton Live via macOS /usr/bin/open."""
    try:
        target = expand_path(als_path)
    except (OSError, ValueError) as exc:
        logger.warning("Invalid Ableton project path %s: %s", sanitize_tilde(als_path), exc)
        return False

    if not target.is_file() or target.suffix.lower() != ".als":
        logger.warning("Refusing to open non-.als file: %s", sanitize_tilde(target))
        return False

    try:
        if ableton_app_path and str(ableton_app_path).strip():
            app_bundle = expand_path(ableton_app_path)
            if app_bundle.exists():
                proc = subprocess.run(
                    ["/usr/bin/open", "-a", str(app_bundle), str(target)],
                    check=False,
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                if proc.returncode == 0:
                    return True
        fallback = subprocess.run(
            ["/usr/bin/open", str(target)],
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )
        return fallback.returncode == 0
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("Failed launching Ableton Live for %s: %s", sanitize_tilde(target), exc)
        return False


def reveal_in_macos_finder(target_path: str | Path) -> bool:
    """Reveal a file or directory in macOS Finder via /usr/bin/open -R."""
    try:
        target = expand_path(target_path)
    except (OSError, ValueError) as exc:
        logger.warning("Invalid Finder target %s: %s", sanitize_tilde(target_path), exc)
        return False

    if not target.exists():
        logger.warning("Finder target does not exist: %s", sanitize_tilde(target))
        return False

    try:
        proc = subprocess.run(
            ["/usr/bin/open", "-R", str(target)],
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("Failed revealing %s in Finder: %s", sanitize_tilde(target), exc)
        return False


def open_external_url(url: str) -> bool:
    """Open a validated http/https URL in the user's default macOS browser."""
    clean = str(url or "").strip()
    if not clean:
        return False
    try:
        parsed = urllib.parse.urlsplit(clean)
    except ValueError:
        return False
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return False
    try:
        proc = subprocess.run(
            ["/usr/bin/open", clean],
            check=False,
            capture_output=True,
            text=True,
            timeout=8,
        )
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("Failed opening external URL: %s", exc)
        return False


open_in_ableton = open_in_ableton_live
reveal_in_finder = reveal_in_macos_finder

__all__ = [
    "MIN_WINDOW_HEIGHT",
    "MIN_WINDOW_WIDTH",
    "clamp_window_layout",
    "is_native_fullscreen",
    "open_external_url",
    "open_in_ableton",
    "open_in_ableton_live",
    "reveal_in_finder",
    "reveal_in_macos_finder",
    "set_macos_dock_icon",
    "toggle_native_fullscreen",
]
