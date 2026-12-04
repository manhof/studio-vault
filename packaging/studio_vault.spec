# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller macOS .app bundle specification for Studio Vault."""

from pathlib import Path
import sys

SPEC_DIR = Path(SPECPATH).resolve()
REPO_ROOT = SPEC_DIR.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from studio_vault import APP_NAME, BUNDLE_ID, __version__  # noqa: E402

ICON_ICNS = SPEC_DIR / "icon.icns"
ICON_PNG = SPEC_DIR / "icon.png"

datas = [
    (str(REPO_ROOT / "studio_vault" / "web"), "studio_vault/web"),
    (str(REPO_ROOT / "studio_vault" / "config" / "defaults.json"), "studio_vault/config"),
    (str(REPO_ROOT / "LICENSE"), "."),
    (str(REPO_ROOT / "THIRD_PARTY_LICENSES.txt"), "."),
]
if ICON_PNG.is_file():
    datas.append((str(ICON_PNG), "packaging"))
if ICON_ICNS.is_file():
    datas.append((str(ICON_ICNS), "packaging"))
GUIDE_PDF = REPO_ROOT / "docs" / "Studio-Vault-User-Guide.pdf"
if GUIDE_PDF.is_file():
    datas.append((str(GUIDE_PDF), "docs"))

a = Analysis(
    [str(REPO_ROOT / "main.py")],
    pathex=[str(REPO_ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=["webview.platforms.cocoa"],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "_tkinter", "PIL", "pytest", "setuptools", "pip", "wheel"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=APP_NAME,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=str(SPEC_DIR / "entitlements.plist"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name=APP_NAME,
)

app = BUNDLE(
    coll,
    name=f"{APP_NAME}.app",
    icon=str(ICON_ICNS) if ICON_ICNS.is_file() else None,
    bundle_identifier=BUNDLE_ID,
    info_plist={
        "CFBundleName": APP_NAME,
        "CFBundleDisplayName": APP_NAME,
        "CFBundleShortVersionString": __version__,
        "CFBundleVersion": __version__,
        "LSMinimumSystemVersion": "13.0",
        "NSHighResolutionCapable": True,
        "NSRequiresAquaSystemAppearance": False,
        "NSHumanReadableCopyright": (
            "Copyright © 2026 Studio Vault Contributors. Licensed under the MIT License."
        ),
        "NSAppleEventsUsageDescription": (
            "Studio Vault uses macOS Finder and Ableton Live events to reveal folders and open sessions."
        ),
    },
)
