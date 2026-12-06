#!/usr/bin/env zsh
# Install the freshly built dist/Studio Vault.app atomically to /Applications/Studio Vault.app,
# eject any mounted Studio Vault DMG volumes, prune stale dist/ installers, deduplicate
# LaunchServices (Spotlight/Launchpad), and keep the macOS Dock shortcut pointed at /Applications.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
APP_NAME="Studio Vault.app"
SOURCE_APP="${STUDIO_VAULT_SOURCE_APP:-$REPO_ROOT/dist/$APP_NAME}"
TARGET_APP="${STUDIO_VAULT_TARGET_APP:-/Applications/$APP_NAME}"
DIST_DIR="$REPO_ROOT/dist"

DRY_RUN=0
PIN_DOCK=0
LAUNCH_APP=0
CLEAN_DOWNLOADS=0
KEEP_SOURCE=0

for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=1 ;;
    --pin-dock) PIN_DOCK=1 ;;
    --launch) LAUNCH_APP=1 ;;
    --clean-downloads) CLEAN_DOWNLOADS=1 ;;
    --keep-source) KEEP_SOURCE=1 ;;
    -h|--help)
      echo "Usage: ./scripts/install_latest_app.sh [--dry-run] [--pin-dock] [--launch] [--clean-downloads] [--keep-source]"
      exit 0
      ;;
    *)
      echo "[install] Unknown option: $arg" >&2
      exit 2
      ;;
  esac
done

run_step() {
  if (( DRY_RUN == 1 )); then
    echo "[install][dry-run] $*"
  else
    "$@"
  fi
}

if [[ ! -d "$SOURCE_APP" ]]; then
  echo "[install] ERROR: Built app not found at $SOURCE_APP (run ./build_mac_app.sh first)." >&2
  exit 1
fi

VERSION="$(/usr/bin/plutil -extract CFBundleShortVersionString raw -o - "$SOURCE_APP/Contents/Info.plist" 2>/dev/null || echo "unknown")"
echo "[install] Installing Studio Vault v${VERSION} -> $TARGET_APP"

# 1. Gracefully quit any running Studio Vault instances so the bundle is never locked.
if /usr/bin/pgrep -f "Studio Vault.app/Contents/MacOS/Studio Vault" >/dev/null 2>&1; then
  echo "[install] Quitting running Studio Vault..."
  if (( DRY_RUN == 0 )); then
    /usr/bin/osascript -e 'tell application "Studio Vault" to quit' >/dev/null 2>&1 || true
    for _ in {1..15}; do
      /usr/bin/pgrep -f "Studio Vault.app/Contents/MacOS/Studio Vault" >/dev/null 2>&1 || break
      /bin/sleep 0.2
    done
    /usr/bin/pkill -TERM -f "Studio Vault.app/Contents/MacOS/Studio Vault" >/dev/null 2>&1 || true
  else
    echo "[install][dry-run] quit Studio Vault"
  fi
fi

# 2. Eject any mounted Studio Vault DMG volumes so old disk images leave Finder/Launcher.
for vol in /Volumes/Studio\ Vault*(N); do
  if [[ -d "$vol" ]]; then
    echo "[install] Ejecting mounted installer volume: $vol"
    run_step /usr/bin/hdiutil detach "$vol" -force >/dev/null 2>&1 || true
  fi
done

# 3. Prune older Studio-Vault-*.zip and Studio-Vault-*.dmg archives in dist/.
if [[ -d "$DIST_DIR" ]]; then
  for archive in "$DIST_DIR"/Studio-Vault-*.(zip|dmg)(N); do
    base="$(basename "$archive")"
    if [[ "$base" != "Studio-Vault-${VERSION}-macOS.zip" && "$base" != "Studio-Vault-${VERSION}.dmg" ]]; then
      echo "[install] Pruning stale archive: dist/$base"
      run_step /bin/rm -f "$archive"
    fi
  done
fi

# Optional: move stale Studio-Vault-*.dmg files in ~/Downloads to Trash safely.
if (( CLEAN_DOWNLOADS == 1 )); then
  for dl in "$HOME"/Downloads/Studio-Vault-*.dmg(N); do
    echo "[install] Moving stale installer to Trash: ~/Downloads/$(basename "$dl")"
    if (( DRY_RUN == 0 )); then
      /usr/bin/osascript -e 'on run {p}' -e 'tell application "Finder" to delete POSIX file p' -e 'end run' -- "$dl" >/dev/null 2>&1 || /bin/rm -f "$dl"
    else
      echo "[install][dry-run] trash ~/Downloads/$(basename "$dl")"
    fi
  done
fi

# 4. Atomically replace /Applications/Studio Vault.app via staging copy.
STAGE_APP="${TARGET_APP}.new"
BACKUP_APP="${TARGET_APP}.old"
if (( DRY_RUN == 1 )); then
  echo "[install][dry-run] ditto \"$SOURCE_APP\" \"$STAGE_APP\" && swap -> \"$TARGET_APP\""
else
  /bin/mkdir -p "$(dirname "$TARGET_APP")"
  /bin/rm -rf "$STAGE_APP" "$BACKUP_APP"
  /usr/bin/ditto "$SOURCE_APP" "$STAGE_APP"
  if [[ -e "$TARGET_APP" ]]; then
    /bin/mv "$TARGET_APP" "$BACKUP_APP"
  fi
  /bin/mv "$STAGE_APP" "$TARGET_APP"
  /bin/rm -rf "$BACKUP_APP"
fi

# 5. Deduplicate macOS LaunchServices (Spotlight & Launchpad) so only /Applications appears.
LSREG="/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"
if [[ -x "$LSREG" ]]; then
  run_step "$LSREG" -u "$SOURCE_APP" >/dev/null 2>&1 || true
  run_step "$LSREG" -f "$TARGET_APP" >/dev/null 2>&1 || true
fi

# 5b. Prevent Spotlight from indexing dist/ and remove the duplicate build bundle once installed.
if [[ -d "$DIST_DIR" ]]; then
  run_step /usr/bin/touch "$DIST_DIR/.metadata_never_index"
  if (( KEEP_SOURCE == 0 )) && [[ "$SOURCE_APP" == "$DIST_DIR/"* && "$SOURCE_APP" != "$TARGET_APP" ]]; then
    echo "[install] Removing duplicate build bundle: dist/$APP_NAME"
    run_step /bin/rm -rf "$SOURCE_APP" "$DIST_DIR/Studio Vault"
  fi
fi

# 6. Keep macOS Dock shortcut pointed at /Applications/Studio Vault.app (and optionally pin it).
DOCK_CHANGED=0
if (( DRY_RUN == 1 )); then
  echo "[install][dry-run] verify/repair Dock shortcut -> $TARGET_APP (pin=${PIN_DOCK})"
else
  DOCK_STATUS="$(/usr/bin/python3 - "$TARGET_APP" "$PIN_DOCK" <<'PY'
import os, plistlib, subprocess, sys, urllib.parse

target = sys.argv[1]
pin_dock = sys.argv[2] == "1"
target_url = "file://" + urllib.parse.quote(target.rstrip("/") + "/")

try:
    raw = subprocess.check_output(["/usr/bin/defaults", "export", "com.apple.dock", "-"])
    dock = plistlib.loads(raw)
except Exception:
    print("UNCHANGED")
    sys.exit(0)
apps = dock.setdefault("persistent-apps", [])
changed = False
kept_one = False
new_apps = []

for entry in apps:
    td = entry.get("tile-data", {})
    label = str(td.get("file-label", ""))
    fd = td.get("file-data", {})
    url = str(fd.get("_CFURLString", ""))
    is_sv = ("studio vault" in label.lower()) or ("studio%20vault" in url.lower()) or ("studio vault" in url.lower())
    if not is_sv:
        new_apps.append(entry)
        continue
    if kept_one:
        changed = True
        continue
    kept_one = True
    if url != target_url or label != "Studio Vault":
        td["file-label"] = "Studio Vault"
        fd["_CFURLString"] = target_url
        fd["_CFURLStringType"] = 15
        td.pop("book", None)
        changed = True
    new_apps.append(entry)

if not kept_one and pin_dock:
    new_apps.append({
        "tile-type": "file-tile",
        "tile-data": {
            "file-label": "Studio Vault",
            "file-data": {"_CFURLString": target_url, "_CFURLStringType": 15},
        },
    })
    changed = True

if changed:
    dock["persistent-apps"] = new_apps
    payload = plistlib.dumps(dock, fmt=plistlib.FMT_BINARY)
    subprocess.run(["/usr/bin/defaults", "import", "com.apple.dock", "-"], input=payload, check=True)
    print("CHANGED")
else:
    print("UNCHANGED")
PY
)"
  if [[ "$DOCK_STATUS" == "CHANGED" ]]; then
    DOCK_CHANGED=1
    echo "[install] Updated Dock shortcut -> $TARGET_APP (restarting Dock)..."
    /usr/bin/killall Dock >/dev/null 2>&1 || true
  fi
fi

# 7. Optionally launch the freshly installed /Applications/Studio Vault.app.
if (( LAUNCH_APP == 1 )); then
  echo "[install] Launching $TARGET_APP..."
  run_step /usr/bin/open -a "$TARGET_APP"
fi

echo "[install] Done -> $TARGET_APP (v${VERSION})"
