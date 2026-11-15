# Studio Vault — Executive Master Plan (`v0.2.0`)

## 1. TL;DR

**Studio Vault (`0.2.0`)** is a standalone macOS desktop application (`com.studiovault.app`) combining a Cocoa `pywebview` shell, token-secured loopback HTTP/1.1 byte-range server, SQLite WAL cache, and zero-build Vanilla ES Modules over `ableton-manager` Git repositories:

1. **Dual Persistence (`SQLite WAL` + `project.json` + `GitSyncQueue`)**: Sub-6ms workspace queries and 800-bin waveform peak `BLOB` storage in `~/Library/Application Support/Studio Vault/studio_vault.db`, synchronized atomically with each song's `<Song_Project>/project.json` (`notes[]`, `feedback_markers[]`, collaborators, Camelot key, BPM, release links) and committed via a `15s` debounced Git queue.
2. **At-a-Glance "Latest Change" Spotlight (`v0.2.0`)**: Pinned `#proj-latest-change` banner in every Track Drawer plus Kanban card and Table `Last Changed` previews synthesizing Ableton `.als` musical deltas, `@ MM:SS` markers, notes, status moves, and bounces with a one-click `View Diff →` jump.
3. **Customizable Font Scaling & High-Contrast Themes (`v0.2.0`)**: Proportional `--base-font-px` (`16px` default, `12px`–`22px` live slider + `⌘+`/`⌘-`/`⌘0`), 4 high-legibility theme presets (**High-Contrast Dark**, **Daylight Studio**, **Warm Console**, **Midnight Teal**), and custom `<input type="color">` pickers for UI tokens and all 10 lifecycle statuses.
4. **3-Source Bounce Player, `kqueue` Watcher & Spotlight Discovery**: Streams WAV/AIFF/FLAC/MP3 bounces over `HTTP 206 Partial Content` with Retina `<canvas>` waveforms, watches studio folders via `kqueue`, and discovers untracked `.als` sessions via Spotlight (`mdfind`).

---

## 2. Module Architecture & Ownership

| Layer | Modules |
| :--- | :--- |
| **Core Contracts & Config** | `main.py`, `studio_vault/__init__.py`, `studio_vault/types.py`, `studio_vault/config/{paths,settings,defaults.json}` |
| **SQLite WAL & Sync** | `studio_vault/storage/{connection,migrations,projects,feedback,media,diagnostics,json_sync}.py` |
| **Ableton, Activity & Watchers** | `studio_vault/core/{skill_bridge,scanner,bounce_indexer,activity_summary,git_timeline,doctor_service,lookup_service,demo_exporter,watcher_hub,spotlight_discovery}.py` |
| **Runtime, Audio & Cocoa** | `studio_vault/{app,platform,bridge,server,waveform}.py` |
| **RPC Dispatch Mixins** | `studio_vault/backend/{__init__,projects_api,feedback_api,player_api,git_api,watcher_api,settings_api}.py` |
| **Web UI, Theme & Player** | `studio_vault/web/index.html`, `studio_vault/web/app.css`, `studio_vault/web/css/*.css`, `studio_vault/web/js/{api,app,board,bus,feedback_panel,filters,git_and_doctor,keyboard,metadata_editor,player,settings_and_logs,state,theme,toasts,watcher_and_demos,wave}.js` |
| **QA & macOS Packaging** | `tests/*`, `packaging/*`, `Start Studio Vault.command`, `build_mac_app.sh`, `README.md`, `docs/plans/*` |

---

## 3. Locked Architectural Decisions

- **Standalone Identity**: Bundle ID `com.studiovault.app`, header `X-Vault-Token`, env prefix `STUDIO_VAULT_*`, High-Contrast Dark default (`--bg: #10141b`, `--panel: #181f2a`, `--accent: #38bdf8`) with WCAG relative-luminance contrast adaptation.
- **Backwards-Compatible `project.json`**: Notes and `@ MM:SS` markers live in top-level `"notes"` and `"feedback_markers"` arrays inside `project.json` without breaking `ableton-manager` CLI workflows.
- **Half-Screen Split-View Resilience**: Grid clamping (`minmax(0, 1fr)`, `max-width: 100vw`, `min-width: 0`) and proportional `--ui-scale` container sizing prevent horizontal overflow down to `680px`.
- **Portable Apple Silicon Packaging**: Built on `/usr/bin/python3` (`pywebview` Cocoa) and gated by an `otool -L` check rejecting `/opt/homebrew` or `/usr/local/Cellar` linkage.

---

## 4. Plan Registry & Archive Links

- Lazy-loaded plan index: [docs/plans/index.md](./docs/plans/index.md)
- `v0.1.0` initial architecture: [docs/plans/archive/01_initial_studio_vault_architecture.md](./docs/plans/archive/01_initial_studio_vault_architecture.md)
- `v0.2.0` readability, themes & latest-change spotlight: [docs/plans/archive/02_readability_themes_and_latest_change.md](./docs/plans/archive/02_readability_themes_and_latest_change.md)
