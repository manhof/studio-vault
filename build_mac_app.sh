#!/usr/bin/env zsh
# Standalone macOS .app, Gatekeeper .zip, and .dmg builder for Studio Vault.
# Enforces zero Homebrew dylib leakage via otool -L verification gate.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$REPO_ROOT"

SKIP_DMG=0
NO_INSTALL=0
for arg in "$@"; do
  case "$arg" in
    --skip-dmg)
      SKIP_DMG=1
      ;;
    --no-install)
      NO_INSTALL=1
      ;;
    -h|--help)
      echo "Usage: ./build_mac_app.sh [--skip-dmg] [--no-install]"
      exit 0
      ;;
    *)
      echo "Unknown option: $arg (supported: --skip-dmg, --no-install)" >&2
      exit 2
      ;;
  esac
done

VENV_PY="$REPO_ROOT/.venv/bin/python"
if [[ ! -x "$VENV_PY" ]]; then
  echo "[build] Bootstrapping .venv via /usr/bin/python3..."
  /usr/bin/python3 -m venv "$REPO_ROOT/.venv"
fi

if ! "$VENV_PY" -c "import PyInstaller, webview" >/dev/null 2>&1; then
  echo "[build] Installing build dependencies from requirements-dev.txt..."
  "$VENV_PY" -m pip install -r "$REPO_ROOT/requirements-dev.txt"
fi

if [[ ! -f "$REPO_ROOT/packaging/icon.icns" ]] || [[ ! -f "$REPO_ROOT/packaging/icon.png" ]]; then
  echo "[build] Generating packaging/icon.png and packaging/icon.icns..."
  "$VENV_PY" "$REPO_ROOT/packaging/generate_icon.py"
fi

VERSION="$("$VENV_PY" -c 'from studio_vault import __version__; print(__version__)')"
APP_BUNDLE="$REPO_ROOT/dist/Studio Vault.app"
ZIP_OUT="$REPO_ROOT/dist/Studio-Vault-${VERSION}-macOS.zip"
DMG_OUT="$REPO_ROOT/dist/Studio-Vault-${VERSION}.dmg"

echo "[build] Building Studio Vault v${VERSION}..."
rm -rf "$REPO_ROOT/build" "$APP_BUNDLE" "$ZIP_OUT" "$DMG_OUT"
"$VENV_PY" -m PyInstaller --noconfirm --clean "$REPO_ROOT/packaging/studio_vault.spec"

if [[ ! -d "$APP_BUNDLE" ]]; then
  echo "[build] ERROR: Expected bundle missing at $APP_BUNDLE" >&2
  exit 1
fi

echo "[build] Running otool -L Homebrew linkage gate..."
LEAK_FOUND=0
while IFS= read -r -d '' bin_file; do
  if /usr/bin/file -b "$bin_file" | /usr/bin/grep -q "Mach-O"; then
    BAD_LINKS="$(/usr/bin/otool -L "$bin_file" | /usr/bin/tail -n +2 | /usr/bin/grep -E '/opt/homebrew|/usr/local/(Cellar|opt)' || true)"
    if [[ -n "$BAD_LINKS" ]]; then
      echo "[build] FAIL: Non-portable linkage detected in $bin_file:" >&2
      echo "$BAD_LINKS" >&2
      LEAK_FOUND=1
    fi
  fi
done < <(/usr/bin/find "$APP_BUNDLE" -type f \( -name "*.so" -o -name "*.dylib" -o -path "*/Contents/MacOS/*" \) -print0)

if (( LEAK_FOUND != 0 )); then
  echo "[build] Aborting: bundle links against non-system Homebrew/Cellar libraries." >&2
  exit 1
fi
echo "[build] Linkage gate PASSED (zero /opt/homebrew or /usr/local/Cellar dependencies)."

ENTITLEMENTS="$REPO_ROOT/packaging/entitlements.plist"
if [[ -n "${CODESIGN_IDENTITY:-}" ]]; then
  echo "[build] Signing with Developer ID identity..."
  /usr/bin/codesign --force --deep --options runtime --timestamp \
    --entitlements "$ENTITLEMENTS" --sign "$CODESIGN_IDENTITY" "$APP_BUNDLE"
else
  echo "[build] Applying ad-hoc signature..."
  /usr/bin/codesign --force --deep --entitlements "$ENTITLEMENTS" -s - "$APP_BUNDLE"
fi
/usr/bin/codesign --verify --deep --strict "$APP_BUNDLE"

echo "[build] Creating Gatekeeper-safe archive: $(basename "$ZIP_OUT")"
/usr/bin/ditto -c -k --sequesterRsrc --keepParent "$APP_BUNDLE" "$ZIP_OUT"

if [[ -n "${CODESIGN_IDENTITY:-}" ]] && [[ -n "${NOTARY_PROFILE:-}" ]]; then
  echo "[build] Submitting archive for Apple notarization..."
  xcrun notarytool submit "$ZIP_OUT" --keychain-profile "$NOTARY_PROFILE" --wait
  xcrun stapler staple "$APP_BUNDLE"
  rm -f "$ZIP_OUT"
  /usr/bin/ditto -c -k --sequesterRsrc --keepParent "$APP_BUNDLE" "$ZIP_OUT"
fi

if (( SKIP_DMG == 0 )); then
  if "$VENV_PY" -c "import dmgbuild" >/dev/null 2>&1; then
    echo "[build] Building disk image: $(basename "$DMG_OUT")"
    "$VENV_PY" -m dmgbuild -s "$REPO_ROOT/packaging/dmg_settings.py" \
      -D app="$APP_BUNDLE" "Studio Vault" "$DMG_OUT"
    if [[ -n "${CODESIGN_IDENTITY:-}" ]]; then
      echo "[build] Signing disk image with Developer ID identity..."
      /usr/bin/codesign --force --timestamp --sign "$CODESIGN_IDENTITY" "$DMG_OUT"
      if [[ -n "${NOTARY_PROFILE:-}" ]]; then
        echo "[build] Notarizing and stapling disk image..."
        xcrun notarytool submit "$DMG_OUT" --keychain-profile "$NOTARY_PROFILE" --wait
        xcrun stapler staple "$DMG_OUT"
      fi
    fi
  else
    echo "[build] dmgbuild not installed; skipping .dmg (install requirements-dev.txt or pass --skip-dmg)." >&2
    exit 1
  fi
fi

if (( NO_INSTALL == 0 )) && [[ -x "$REPO_ROOT/scripts/install_latest_app.sh" ]]; then
  "$REPO_ROOT/scripts/install_latest_app.sh"
fi

echo "[build] Done -> $APP_BUNDLE"
