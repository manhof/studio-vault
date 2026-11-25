"""dmgbuild configuration for Studio Vault macOS disk image."""

from __future__ import annotations

from pathlib import Path

_SPEC_DIR = Path(globals().get("__file__", Path.cwd() / "packaging" / "dmg_settings.py")).resolve().parent
_REPO_ROOT = _SPEC_DIR.parent
_DEFINED = globals().get("defines", {})

app_path = str(_DEFINED.get("app", _REPO_ROOT / "dist" / "Studio Vault.app"))
app_name = Path(app_path).name

format = "UDZO"
size = None
files = [app_path]
symlinks = {"Applications": "/Applications"}

icon_path = _SPEC_DIR / "icon.icns"
if icon_path.is_file():
    badge_icon = str(icon_path)

background = "builtin-arrow"
window_rect = ((220, 180), (620, 400))
icon_size = 116
text_size = 13
icon_locations = {
    app_name: (165, 195),
    "Applications": (455, 195),
}
