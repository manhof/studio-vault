# Studio Vault — Executive Master Plan (`v0.4.1`)

## 1. TL;DR

**Studio Vault (`0.4.1`)** is a standalone macOS desktop application (`com.studiovault.app`) combining a Cocoa `pywebview` shell, token-secured loopback HTTP/1.1 byte-range server, SQLite WAL cache, and zero-build Vanilla ES Modules over `ableton-manager` Git repositories:

1. **Dual Persistence (`SQLite WAL` + `project.json` + `GitSyncQueue`)**: Sub-6ms workspace queries and 800-bin waveform peak `BLOB` storage in `~/Library/Application Support/Studio Vault/studio_vault.db`, synchronized atomically with each song's `<Song_Project>/project.json` and committed via a `15s` debounced Git queue.
2. **Watched-Scoped Spotlight Discovery, `30s` Fallback & Inbox Deduplication (`v0.4.1`)**: Scopes `/usr/bin/mdfind` directly to configured `watched_library_dirs` (or a `30s` non-`~/Library` fallback across `~/Music`, `~/Desktop`, `~/Downloads`, `~/Documents`), suppresses transient overnight `mds` timeout warnings (`< 3` consecutive), enforces 1-per-project-folder inbox deduplication with stale-row pruning, and adds `Ignore Folder` + `Dismiss All` controls with a 100-row DOM cap.
3. **Signed-Only Release Dates, Sortable Release Column & Pinned Multi-Mix Cuts (`v0.4.0`)**: Config-driven `signed_statuses` + `no_catalog_date_types` guardrails preventing unsigned or bootleg/edit catalog release-date pollution (with 1-click clear/undo + batch library cleanup), a sortable `Release Date` Studio Table column replacing legacy `Version`, and full folder `.als` discovery with non-destructive multi-mix pinning + Mix Launcher popover (`▶ .als · N ▾`).
4. **Multi-Select Facets, Credit Engine & Direct `.als` Launch (`v0.3.0`)**: Multi-select checkbox popovers for **Statuses**, **Types**, and **Collaborators** (`Any`/`All`/`Solo`, live facet counts, removable chips, side-by-side filtered Kanban columns), deterministic `credit_normalizer.py` guaranteeing accurate `primary_artist` / collaborator credits, and 1-click `.als` launch across all views.
5. **3-Source Bounce Player, `kqueue` Watcher, "Latest Change" & Themes (`v0.2.0`)**: Streams WAV/AIFF/FLAC/MP3 bounces over `HTTP 206 Partial Content` with Retina `<canvas>` waveforms, watches studio folders via `kqueue`, highlights the newest musical/feedback delta, and supports `12px`–`22px` UI scaling + custom themes.

---

## 2. Module Architecture & Ownership

| Layer | Modules |
| :--- | :--- |
| **Core Contracts & Config** | `main.py`, `studio_vault/__init__.py`, `studio_vault/types.py`, `studio_vault/config/{paths,settings,defaults.json}` |
| **SQLite WAL & Sync** | `studio_vault/storage/{connection,migrations,projects,feedback,media,diagnostics,json_sync}.py` |
| **Ableton, Dates, Mixes & Watchers** | `studio_vault/core/{skill_bridge,scanner,bounce_indexer,activity_summary,credit_normalizer,release_and_mixes,git_timeline,doctor_service,lookup_service,demo_exporter,watcher_hub,spotlight_discovery}.py` |
| **Runtime, Audio & Cocoa** | `studio_vault/{app,platform,bridge,server,waveform}.py` |
| **RPC Dispatch Mixins** | `studio_vault/backend/{__init__,projects_api,feedback_api,player_api,git_api,watcher_api,settings_api}.py` |
| **Web UI, Mixes & Player** | `studio_vault/web/index.html`, `studio_vault/web/app.css`, `studio_vault/web/css/*.css`, `studio_vault/web/js/{api,app,board,bus,feedback_panel,filters,git_and_doctor,keyboard,library_maintenance,metadata_editor,mix_launcher,multiselect,player,settings_and_logs,state,theme,toasts,watcher_and_demos,wave}.js` |
| **QA & macOS Packaging** | `tests/*`, `packaging/*`, `Start Studio Vault.command`, `build_mac_app.sh`, `README.md`, `docs/plans/*` |

---

## 3. Locked Architectural Decisions

- **Standalone Identity**: Bundle ID `com.studiovault.app`, header `X-Vault-Token`, env prefix `STUDIO_VAULT_*`, High-Contrast Dark default (`--bg: #10141b`, `--panel: #181f2a`, `--accent: #38bdf8`) with WCAG relative-luminance contrast adaptation.
- **Zero-PII Credits & Signed-Only Release Dates**: `primary_artist` auto-seeds into SQLite settings from library remixer/artist frequency; `release_date` is strictly restricted to `signed_statuses` (and skipped during online catalog lookup on `bootleg`/`edit` projects).
- **Single-Card Non-Destructive Mix Pinning**: Pinning multiple `.als` mix cuts (`Extended Mix`, `Radio Edit`, `Instrumental Mix`, etc.) keeps a single track card on the board/table while exposing a Mix Launcher popover; unpinning never hides `.als` files from folder discovery.
- **Half-Screen Split-View & Portable Packaging**: Grid clamping (`minmax(0, 1fr)`, `max-width: 100vw`, `min-width: 0`) prevents horizontal overflow down to `680px`; standalone `.app` builds pass an `otool -L` gate rejecting `/opt/homebrew` or `/usr/local/Cellar` linkage.

---

## 4. Plan Registry & Archive Links

- Lazy-loaded plan index: [docs/plans/index.md](./docs/plans/index.md)
- `v0.1.0` initial architecture: [docs/plans/archive/01_initial_studio_vault_architecture.md](./docs/plans/archive/01_initial_studio_vault_architecture.md)
- `v0.2.0` readability, themes & latest-change spotlight: [docs/plans/archive/02_readability_themes_and_latest_change.md](./docs/plans/archive/02_readability_themes_and_latest_change.md)
- `v0.3.0` multi-select filters, credit engine & direct `.als` launch: [docs/plans/archive/03_multiselect_credits_and_als_launch.md](./docs/plans/archive/03_multiselect_credits_and_als_launch.md)
- `v0.4.0` signed-only release dates, sortable release column & pinned mixes: [docs/plans/archive/04_release_dates_and_pinned_mixes.md](./docs/plans/archive/04_release_dates_and_pinned_mixes.md)
- `v0.4.1` watched-scoped Spotlight discovery & inbox deduplication: [docs/plans/archive/05_spotlight_watch_scope_and_inbox_dedup.md](./docs/plans/archive/05_spotlight_watch_scope_and_inbox_dedup.md)
