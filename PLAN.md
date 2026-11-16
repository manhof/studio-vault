# Studio Vault — Executive Master Plan (`v0.6.0`)

## 1. TL;DR

**Studio Vault (`0.6.0`)** is a standalone macOS desktop application (`com.studiovault.app`) combining a Cocoa `pywebview` shell, token-secured loopback HTTP/1.1 byte-range server, SQLite WAL cache, and zero-build Vanilla ES Modules over `ableton-manager` Git repositories:

1. **Topbar Batch Pull, Live Lookup Progress, Duplicate Combining & Catalog Accuracy (`v0.6.0`)**: Places **`Pull Release Info`** and **`Combine Duplicates`** (`#dup-badge`) directly in the main topbar/Hub; streams cancellable background batch lookups (`batch_lookup_start`/`status`/`cancel`) with live progress bars, ticker, guided Spotify Keychain setup & test (`catalog_credentials_test`), and default **`Repair polluted / affiliate links`**; merges sibling duplicate `.als` folders nondestructively (`duplicate_merger.py` + `"merged_into"` tombstones + 1-click **Unmerge**); and adds multi-pass Deezer compilation/`isrc:` lookups, Bandcamp `data-client-items` & compilation splits, SoundCloud RSS + `oembed` stubs, and canonical Apple/clean URL normalization.
2. **Dual Persistence (`SQLite WAL` + `project.json` + `GitSyncQueue`)**: Sub-6ms workspace queries and 800-bin waveform peak `BLOB` storage in `~/Library/Application Support/Studio Vault/studio_vault.db`, synchronized atomically with each song's `<Song_Project>/project.json` and committed via a `15s` debounced Git queue.
3. **Multi-Store Release Enrichment, Smart-Link Extraction & Contextual Help (`v0.5.0`)**: Enriches releases across Apple Music/iTunes, `song.link`/Odesli, Deezer (ISRC/UPC/Label), SoundCloud (`__sc_hydration`), Bandcamp (`TralbumData`), Discogs, MusicBrainz, Traxsource, and optional macOS Keychain Spotify Client Credentials (`com.studiovault.app.catalog`); migrates `hypeddit` -> `smart_link` (`Smart Link / Pre-Save`); expands promo pages into missing store links; runs 3-bucket (`Originals`, `Official Remixes`, `Bootlegs & Edits`) dry-run batch pulls; validates `http(s)` external links (`open_external_url`); and renders `?` contextual help tooltips (`help_tips.js`).
3. **Watched-Scoped Spotlight Discovery, `30s` Fallback & Inbox Deduplication (`v0.4.1`)**: Scopes `/usr/bin/mdfind` to configured `watched_library_dirs` (or a `30s` non-`~/Library` fallback), suppresses transient overnight `mds` warnings (`< 3` consecutive), enforces 1-per-folder deduplication, and adds `Ignore Folder` + `Dismiss All`.
4. **Signed-Only Release Dates, Sortable Release Column & Pinned Multi-Mix Cuts (`v0.4.0`)**: Restricts `release_date` to signed statuses (`signed/unreleased`, `signed/released`) and skips bootleg/edit catalog dates, replaces legacy `Version` with sortable `Release Date`, and discovers folder `.als` cuts with non-destructive multi-mix pinning (`▶ .als · N ▾`).
5. **Multi-Select Facets, Credit Engine & Direct `.als` Launch (`v0.3.0`)**: Multi-select popovers for **Statuses**, **Types**, and **Collaborators** (`Any`/`All`/`Solo`), deterministic `credit_normalizer.py`, and 1-click `.als` launch across all views.
6. **3-Source Bounce Player, `kqueue` Watcher, "Latest Change" & Themes (`v0.2.0`)**: Streams WAV/AIFF/FLAC/MP3 bounces via `HTTP 206` with Retina waveforms, watches studio folders via `kqueue`, highlights newest musical/feedback deltas, and supports `12px`–`22px` scaling + custom themes.

---

## 2. Module Architecture & Ownership

| Layer | Modules |
| :--- | :--- |
| **Core Contracts & Config** | `main.py`, `studio_vault/__init__.py`, `studio_vault/types.py`, `studio_vault/config/{paths,settings,defaults.json}` |
| **SQLite WAL & Sync** | `studio_vault/storage/{connection,migrations,projects,feedback,media,diagnostics,json_sync}.py` |
| **Ableton, Enrichment & Watchers** | `studio_vault/core/{skill_bridge,scanner,bounce_indexer,activity_summary,credit_normalizer,release_and_mixes,store_connectors,catalog_crawlers,release_enricher,batch_lookup_jobs,duplicate_merger,git_timeline,doctor_service,lookup_service,demo_exporter,watcher_hub,spotlight_discovery}.py` |
| **Runtime, Audio & Cocoa** | `studio_vault/{app,platform,bridge,server,waveform}.py` |
| **RPC Dispatch Mixins** | `studio_vault/backend/{__init__,projects_api,feedback_api,player_api,git_api,watcher_api,settings_api,catalog_and_merge_api}.py` |
| **Web UI, Lookup & Help** | `studio_vault/web/index.html`, `studio_vault/web/app.css`, `studio_vault/web/css/*.css`, `studio_vault/web/js/{api,app,batch_lookup_modal,board,bus,duplicate_merge_ui,feedback_panel,filters,git_and_doctor,help_tips,keyboard,library_maintenance,metadata_editor,mix_launcher,multiselect,player,release_lookup_ui,settings_and_logs,state,theme,toasts,watcher_and_demos,wave}.js` |
| **QA & macOS Packaging** | `tests/*`, `packaging/*`, `Start Studio Vault.command`, `build_mac_app.sh`, `README.md`, `docs/plans/*` |

---

## 3. Locked Architectural Decisions

- **Standalone Identity**: Bundle ID `com.studiovault.app`, header `X-Vault-Token`, env prefix `STUDIO_VAULT_*`, High-Contrast Dark default (`--bg: #10141b`, `--panel: #181f2a`, `--accent: #38bdf8`) with WCAG relative-luminance contrast adaptation.
- **Keychain-Only Catalog Secrets & Smart-Link Policy**: Optional Spotify/Odesli API credentials reside strictly in macOS Keychain (`com.studiovault.app.catalog`, testable via `STUDIO_VAULT_KEYCHAIN_FAKE_FILE`) and RPCs return booleans only; legacy `hypeddit` keys auto-migrate to `smart_link`; `batch_release_lookup` defaults to `dry_run=True` and `fill_smart_link=False`; `open_external_url` rejects non-`http(s)` schemes.
- **Zero-PII Credits & Signed-Only Release Dates**: `primary_artist` auto-seeds into SQLite settings from library frequency; `release_date` is strictly restricted to `signed_statuses` (and commercial catalog dates skipped on `bootleg`/`edit` projects).
- **Single-Card Non-Destructive Mix Pinning**: Pinning multiple `.als` mix cuts keeps a single card on the board/table while exposing a Mix Launcher popover; unpinning never hides `.als` files from folder discovery.
- **Half-Screen Split-View & Portable Packaging**: Grid clamping (`minmax(0, 1fr)`, `max-width: 100vw`, `min-width: 0`) prevents horizontal overflow down to `680px`; standalone `.app` builds pass an `otool -L` gate rejecting `/opt/homebrew` or `/usr/local/Cellar` linkage.

---

## 4. Plan Registry & Archive Links

- Lazy-loaded plan index: [docs/plans/index.md](./docs/plans/index.md)
- `v0.1.0` initial architecture: [docs/plans/archive/01_initial_studio_vault_architecture.md](./docs/plans/archive/01_initial_studio_vault_architecture.md)
- `v0.2.0` readability, themes & latest-change spotlight: [docs/plans/archive/02_readability_themes_and_latest_change.md](./docs/plans/archive/02_readability_themes_and_latest_change.md)
- `v0.3.0` multi-select filters, credit engine & direct `.als` launch: [docs/plans/archive/03_multiselect_credits_and_als_launch.md](./docs/plans/archive/03_multiselect_credits_and_als_launch.md)
- `v0.4.0` signed-only release dates, sortable release column & pinned mixes: [docs/plans/archive/04_release_dates_and_pinned_mixes.md](./docs/plans/archive/04_release_dates_and_pinned_mixes.md)
- `v0.4.1` watched-scoped Spotlight discovery & inbox deduplication: [docs/plans/archive/05_spotlight_watch_scope_and_inbox_dedup.md](./docs/plans/archive/05_spotlight_watch_scope_and_inbox_dedup.md)
- `v0.5.0` multi-store release enrichment, Smart-Link extraction & contextual help: [docs/plans/archive/06_release_enrichment_smart_link_and_help_tips.md](./docs/plans/archive/06_release_enrichment_smart_link_and_help_tips.md)
- `v0.6.0` topbar batch pull, live lookup progress, duplicate combining & catalog fixes: [docs/plans/archive/07_topbar_live_lookup_and_duplicate_merge.md](./docs/plans/archive/07_topbar_live_lookup_and_duplicate_merge.md)
