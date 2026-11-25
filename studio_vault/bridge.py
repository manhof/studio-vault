"""Native pywebview dialog, drag-and-drop file path, and OS action bridge."""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from studio_vault.config.paths import expand_path, sanitize_tilde
from studio_vault.platform import (
    open_in_ableton_live,
    reveal_in_macos_finder,
    toggle_native_fullscreen,
)

logger = logging.getLogger("studio_vault.bridge")

_AUDIO_DIALOG_TYPES: tuple[str, ...] = (
    "Audio Files (*.wav;*.wave;*.aif;*.aiff;*.aifc;*.flac;*.mp3;*.m4a)",
    "All files (*.*)",
)
_IMAGE_DIALOG_TYPES: tuple[str, ...] = (
    "Images (*.png;*.jpg;*.jpeg;*.webp)",
    "All files (*.*)",
)
_REPORT_DIALOG_TYPES: tuple[str, ...] = (
    "Promo Reports (*.pdf;*.csv;*.txt;*.md;*.xlsx;*.xls;*.docx;*.png;*.jpg;*.jpeg)",
    "All files (*.*)",
)
_DRAGOVER_FILE_GUARD_JS: str = (
    "if (!window.__vaultDragBound) {"
    " window.__vaultDragBound = true;"
    " document.addEventListener('dragover', function(e) {"
    "   if (e.dataTransfer && Array.from(e.dataTransfer.types || []).indexOf('Files') !== -1) {"
    "     e.preventDefault();"
    "   }"
    " });"
    "}"
)


def _dialog_enum(kind: str) -> int:
    """Resolve pywebview FileDialog enum constant without triggering deprecation warnings."""
    try:
        import webview

        file_dialog = getattr(webview, "FileDialog", None)
        if file_dialog is not None:
            return int(getattr(file_dialog, kind))
    except ImportError:
        pass
    return 20 if kind == "FOLDER" else 10


class NativeBridge:
    """Registers native OS dialogs/actions on AppBackend and wires WKWebView file drops."""

    def __init__(self, window_getter: Callable[[], Any], backend: Any) -> None:
        self._window_getter = window_getter
        self._backend = backend
        self._register_callbacks()

    def _register_callbacks(self) -> None:
        register = getattr(self._backend, "register_native", None)
        if not callable(register):
            return
        callbacks: dict[str, Callable[..., Any]] = {
            "choose_folder": self.choose_folder,
            "choose_audio_file": self.choose_audio_file,
            "choose_image_file": self.choose_image_file,
            "choose_report_file": self.choose_report_file,
            "toggle_fullscreen": self.toggle_fullscreen,
            "open_in_ableton": self.open_in_ableton,
            "reveal_in_finder": self.reveal_in_finder,
            "quit_app": self.quit_app,
            "close_session": self.quit_app,
        }
        for name, func in callbacks.items():
            register(name, func)

    def _resolve_start_dir(self, directory: str = "") -> str:
        if directory and str(directory).strip():
            try:
                candidate = expand_path(directory)
                if candidate.is_dir():
                    return str(candidate)
                if candidate.parent.is_dir():
                    return str(candidate.parent)
            except (OSError, ValueError):
                pass
        return str(Path.home())

    def choose_folder(self, directory: str = "") -> str | None:
        """Open native macOS folder selection panel and return ~-sanitized path."""
        win = self._window_getter()
        if win is None:
            return None
        selected = win.create_file_dialog(
            _dialog_enum("FOLDER"),
            directory=self._resolve_start_dir(directory),
            allow_multiple=False,
        )
        if selected and len(selected) > 0:
            return sanitize_tilde(selected[0])
        return None

    def choose_audio_file(
        self, directory: str = "", allow_multiple: bool = False
    ) -> str | list[str] | None:
        """Open native macOS file picker filtered to studio audio formats."""
        win = self._window_getter()
        if win is None:
            return [] if allow_multiple else None
        selected = win.create_file_dialog(
            _dialog_enum("OPEN"),
            directory=self._resolve_start_dir(directory),
            allow_multiple=bool(allow_multiple),
            file_types=_AUDIO_DIALOG_TYPES,
        )
        if not selected:
            return [] if allow_multiple else None
        sanitized = [sanitize_tilde(item) for item in selected if item]
        if allow_multiple:
            return sanitized
        return sanitized[0] if sanitized else None

    def choose_image_file(self, directory: str = "") -> str | None:
        """Open native macOS file picker filtered to cover artwork image formats."""
        win = self._window_getter()
        if win is None:
            return None
        selected = win.create_file_dialog(
            _dialog_enum("OPEN"),
            directory=self._resolve_start_dir(directory),
            allow_multiple=False,
            file_types=_IMAGE_DIALOG_TYPES,
        )
        if selected and len(selected) > 0:
            return sanitize_tilde(selected[0])
        return None

    def choose_report_file(self, directory: str = "") -> str | None:
        """Open native macOS file picker filtered to promo feedback report formats."""
        win = self._window_getter()
        if win is None:
            return None
        selected = win.create_file_dialog(
            _dialog_enum("OPEN"),
            directory=self._resolve_start_dir(directory),
            allow_multiple=False,
            file_types=_REPORT_DIALOG_TYPES,
        )
        if selected and len(selected) > 0:
            return sanitize_tilde(selected[0])
        return None

    def toggle_fullscreen(self) -> bool:
        """Toggle native macOS Cocoa fullscreen mode."""
        win = self._window_getter()
        if win is None:
            return False
        return toggle_native_fullscreen(win)

    def open_in_ableton(self, als_path: str, ableton_app_path: str | None = None) -> bool:
        """Launch Ableton Live with the specified .als project file."""
        app_path = ableton_app_path
        if not app_path:
            settings_fn = getattr(self._backend, "settings_get", None)
            if callable(settings_fn):
                try:
                    cfg = settings_fn()
                    if isinstance(cfg, dict):
                        app_path = cfg.get("ableton_app_path")
                    else:
                        app_path = getattr(cfg, "ableton_app_path", None)
                except (RuntimeError, ValueError, TypeError, OSError):
                    app_path = None
        return open_in_ableton_live(als_path, ableton_app_path=app_path)

    def reveal_in_finder(self, target_path: str) -> bool:
        """Reveal target file or folder in macOS Finder."""
        return reveal_in_macos_finder(target_path)

    def quit_app(self) -> bool:
        """Schedule graceful pywebview window close after RPC response completes."""
        win = self._window_getter()
        if win is None:
            return False

        def _deferred_destroy() -> None:
            try:
                win.destroy()
            except (AttributeError, RuntimeError, OSError) as exc:
                logger.debug("Window destroy notice: %s", exc)

        timer = threading.Timer(0.05, _deferred_destroy)
        timer.daemon = True
        timer.start()
        return True

    def bind_window_events(self, window: Any | None = None) -> None:
        """Attach pywebview DOM drop handler to forward Finder file/folder paths to JS."""
        win = window if window is not None else self._window_getter()
        if win is None:
            return
        try:
            win.evaluate_js(_DRAGOVER_FILE_GUARD_JS)
        except (AttributeError, RuntimeError, OSError) as exc:
            logger.debug("Unable to install dragover guard: %s", exc)

        try:
            from webview.dom import DOMEventHandler

            win.dom.document.events.drop += DOMEventHandler(
                self._on_dom_drop,
                prevent_default=True,
                stop_propagation=False,
            )
        except (ImportError, AttributeError, RuntimeError) as exc:
            logger.debug("DOM drop hook unavailable in current environment: %s", exc)

    def _on_dom_drop(self, event: dict[str, Any]) -> None:
        if not isinstance(event, dict):
            return
        transfer = event.get("dataTransfer")
        if not isinstance(transfer, dict):
            return
        raw_files = transfer.get("files")
        if not isinstance(raw_files, list) or not raw_files:
            return

        dropped_paths: list[str] = []
        for entry in raw_files:
            if not isinstance(entry, dict):
                continue
            full_path = entry.get("pywebviewFullPath") or entry.get("path")
            if isinstance(full_path, str) and full_path.strip():
                dropped_paths.append(sanitize_tilde(full_path.strip()))

        if not dropped_paths:
            return
        win = self._window_getter()
        if win is None:
            return
        encoded = json.dumps(dropped_paths, ensure_ascii=False)
        try:
            win.evaluate_js(f"window.__vaultHandleDrop && window.__vaultHandleDrop({encoded})")
        except (AttributeError, RuntimeError, OSError) as exc:
            logger.warning("Failed forwarding dropped paths to frontend: %s", exc)


__all__ = ["NativeBridge"]
