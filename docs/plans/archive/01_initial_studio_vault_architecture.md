# 01 — Initial Studio Vault Architecture (`v0.1.0`)

## Overview

**Studio Vault (`0.1.0`)** provides a native macOS GUI and real-time audio feedback workspace on top of Git-tracked Ableton Live project repositories (`ableton-manager`). Rather than embedding a heavy Node/Electron runtime, Studio Vault pairs macOS system `WKWebView` (`pywebview`) with a multi-threaded Python loopback HTTP/1.1 server, SQLite WAL storage, pure-stdlib PCM waveform extraction, and modular ES6 frontend views.

---

## 1. Storage & Bidirectional `project.json` Synchronization

### SQLite WAL Schema (`studio_vault.db`)
Stored in `~/Library/Application Support/Studio Vault/studio_vault.db` (overridable via `STUDIO_VAULT_CONFIG_DIR`) with `PRAGMA journal_mode=WAL` and `PRAGMA foreign_keys=ON`:
- `schema_versions`, `settings`, `kv_state`: Migration ledger, serialized `AppSettings`, and window geometry persistence.
- `projects` & `als_versions`: Cached project metadata, lifecycle status, BPM, musical scale, Camelot code (`1A`–`12B`), health status, `dirty_git` flag, and multi-cut `.als` iteration records.
- `bounces` & `waveform_peaks`: Indexed audio files (`managed_master`, `project_demo`, `external_folder`) and content-addressed `800-bin` `uint8` peak `BLOB`s (`waveform_peaks`).
- `track_notes` & `feedback_markers`: General session notes and `@ MM:SS` timestamped audio comments linked to specific bounces and mix versions.
- `discovery_queue` & `app_logs`: Spotlight `.als` inbox records (`pending`, `tracked`, `ignored`) and ring-buffered structured diagnostics.

### Atomic Dual-Write & `GitSyncQueue`
- `ProjectJsonSync.ingest_project_json` performs `mtime_ns` + `SHA-256` fast-path checks before parsing `<Song_Project>/project.json`.
- `ProjectJsonSync.write_project_json` writes atomically (`tempfile.mkstemp` + `os.fsync` + `os.replace`) while preserving all `ableton-manager` v2.0.0 keys and syncing `"notes"` and `"feedback_markers"`.
- `GitSyncQueue` coalesces rapid edits (status moves, collaborator tags, `@ MM:SS` markers) behind a configurable `15.0s` debounce timer and flushes immediately on project switch, `close_session`, or app shutdown.

---

## 2. Ableton Library Bridge, Bounce Indexer & OS Watchers

- **`SkillBridge` (`studio_vault/core/skill_bridge.py`)**: Thread-safe lazy loader for pure `ableton-manager/scripts/lib/*` modules (`project_meta`, `git_engine`, `als_parser`, `als_diff`, `als_autocommit`, `macos_utils`, `daemon_manager`) with complete stdlib fallbacks when running in isolated test environments.
- **3-Source `BounceIndexer` (`studio_vault/core/bounce_indexer.py`)**: Discovers audio bounces across `<Song>/Masters/` (and `../Masters/`), `<Song_Project>/Demos/`, and user-configured External Bounce Folders via normalized title/stem matching, plus zero-copy APFS `cp -c` bounce importing.
- **Multi-Root `WatcherHub` (`studio_vault/core/watcher_hub.py`)**: Uses `select.kqueue` (`KQ_FILTER_VNODE`) across watched studio directories to handle Ableton Live's atomic temp-file rename save pattern, auto-scaffolding new repositories or committing semantic `.als` diffs after debounce. Coordinates with `com.antigravity.ableton-manager.watcher` to prevent duplicate commits.
- **`SpotlightDiscoveryService` (`studio_vault/core/spotlight_discovery.py`)**: Periodically queries `/usr/bin/mdfind` for `.als` files outside watched roots, filtering `Backup/`, `Samples/`, and `.Trash/` paths and applying folder-level `auto_track` or `prompt` policies.

---

## 3. Loopback HTTP 206 Server, Waveform Extractor & RPC Backend

- **Security Model (`studio_vault/server.py`)**:
  - Binds strictly to `127.0.0.1:<ephemeral_port>` with a 24-byte `secrets.token_urlsafe` session token.
  - Rejects non-loopback `Host` headers (`403`) to prevent DNS-rebinding attacks.
  - Injects `<meta name="vault-token">` into `GET /` and requires `X-Vault-Token` (verified with `hmac.compare_digest`) on all `POST /api/<method>` RPC calls and `?t=<token>` on `/audio/<bounce_id>` and `/cover/<project_id>`.
  - Drains `Content-Length` bodies prior to early `403`/`404` responses so HTTP/1.1 keep-alive sockets remain clean.
- **Byte-Range Audio Streaming & `ENOBUFS` Protection**:
  - Parses `Range: bytes=start-end` and suffix `Range: bytes=-N` headers, returning `206 Partial Content` with `Accept-Ranges: bytes` and `Content-Range` (or `416 Range Not Satisfiable`), streaming in `64 KiB` chunks with macOS loopback `errno.ENOBUFS` retry backoff.
- **Pure-Stdlib PCM Waveform Engine (`studio_vault/waveform.py`)**:
  - Parses `RIFF/WAVE` (`16/24/32-bit PCM` and `IEEE float32`) and big-endian `FORM/AIFF` / `AIFC` sample frames without external C audio libraries, extracting 800 normalized `uint8` peak bins in `< 15 ms`.

---

## 4. Dark Studio Frontend & Native Packaging

- **Visual System (`studio_vault/web/css/*.css`)**: Dark studio tokens (`--bg: #0e0f11`, `--panel: #16181c`, `--accent: #00d6b4`), persistent `#btn-home` hub navigation, and CSS Grid Split-View overflow rules (`minmax(0, 1fr)`, `max-width: 100vw`, `min-width: 0`).
- **Pure ES Modules (`studio_vault/web/js/*.js`)**: 15 focused ES modules communicating through a lightweight `Bus` pub/sub layer and shared `S` state store—zero bundler required and zero inline `onclick=` attributes.
- **Standalone Packaging (`packaging/` & `build_mac_app.sh`)**:
  - Pure-stdlib icon generator (`packaging/generate_icon.py`) builds `icon.png` and `icon.icns` via `/usr/bin/sips` and `/usr/bin/iconutil`.
  - PyInstaller spec (`packaging/studio_vault.spec`) bundles `Studio Vault.app` (`LSMinimumSystemVersion: 13.0`), followed by an automated `otool -L` Homebrew linkage check, `codesign` signing, and `ditto` `.zip` / `dmgbuild` `.dmg` creation.
