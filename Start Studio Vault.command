#!/usr/bin/env zsh
# Double-clickable macOS Finder launcher for Studio Vault source checkout.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"

VENV_DIR="$SCRIPT_DIR/.venv"
STAMP_FILE="$VENV_DIR/.deps_installed"

if [[ ! -x "$VENV_DIR/bin/python" ]]; then
  echo "[Studio Vault] Creating virtual environment via /usr/bin/python3..."
  /usr/bin/python3 -m venv "$VENV_DIR"
fi

if [[ ! -f "$STAMP_FILE" ]] || [[ "$SCRIPT_DIR/requirements.txt" -nt "$STAMP_FILE" ]] || ! "$VENV_DIR/bin/python" -c "import webview" >/dev/null 2>&1; then
  echo "[Studio Vault] Installing runtime dependencies..."
  "$VENV_DIR/bin/python" -m pip install --upgrade pip >/dev/null
  "$VENV_DIR/bin/python" -m pip install -r "$SCRIPT_DIR/requirements.txt"
  touch "$STAMP_FILE"
fi

# Safely terminate any stale source-mode Studio Vault instance before launching.
MAIN_SCRIPT="$SCRIPT_DIR/main.py"
STALE_PIDS=($(/usr/bin/pgrep -f "$MAIN_SCRIPT" 2>/dev/null || true))
if (( ${#STALE_PIDS[@]} > 0 )); then
  for pid in "${STALE_PIDS[@]}"; do
    if [[ "$pid" != "$$" ]]; then
      kill -TERM "$pid" 2>/dev/null || true
    fi
  done
  sleep 0.3
fi

exec "$VENV_DIR/bin/python" "$MAIN_SCRIPT" "$@"
