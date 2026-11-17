# Studio Vault — Executive Master Plan (`v1.0.0`)

## 1. TL;DR

**Studio Vault (`1.0.0`)** is a standalone macOS desktop application (`com.studiovault.app`) combining a Cocoa `pywebview` shell, token-secured loopback HTTP/1.1 byte-range server, SQLite WAL cache, zero-build Vanilla ES Modules, and a local read-only `/v1` REST API over `ableton-manager` Git repositories:

1. **Local Read-Only `/v1` REST API & `--api-only` Mode (`v1.0.0`)**: Exposes `http://127.0.0.1:48770/v1` + OpenAPI 3.1.0 (`local_api.py`, `local_api_runtime.py`, `readonly_api.py`, `readonly_helpers.py`, `openapi_schema.py`, `local_api_ui.js`) backed by SQLite `PRAGMA query_only = ON`, `GET`/`HEAD`-only enforcement (`405`), browser `Origin`/`Host` blocking (`403`), optional Keychain Bearer auth (`local_api_token`), `local_api.json` discovery manifest, and foreground `--api-only` CLI serving.
2. **Deep AU/VST3/VST Plugin Health Scanner & Folder Rename UX (`v0.7.2`)**: Adds `plugin_registry.py` (FourCC/`Info.plist` + VST3 `moduleinfo.json` CID + read-only `Live-plugins-*.db` + recursive vendor walk + nested Rack scanning), expands Doctor chips (`git_and_doctor.js`), and adds **`Rename Folder…`** in the Drawer Header (`promptDrawerFolderRename`).
2. **Title/Folder Rename Sync, `.als` Version/Lock Reconciliation, External Bounce Watch & Zebra Shading (`v0.7.1`)**: Adds `rename_sync.py` to promote latest `-Vxx` & title-matching Main Mix `.als` cuts (respecting `active_als_locked` on `git_activate_als`), migrate moved/renamed folders (`artwork_thumbs` & `git_commits_cache`) and prune dead rows on scan, expose safe single-track disk renames (`rename_project_folder` guarded by `is_dedicated_song_folder`), index `(Formerly ...)` & `previous_titles` bounces with live `kqueue` watching over `external_bounce_dirs`, and add toggleable `alternating_rows` zebra shading (`--row-odd`, `--row-alt`, `--card-alt`, `--col-alt`, `html[data-zebra="off"]`).
2. **Songstats MCP OAuth, Multi-SoundCloud, Bootleg Isolation & Ownership/Cover Repair (`v0.7.0`)**: Integrates the Songstats MCP Streamable HTTP (`2025-03-26`) client (`songstats_mcp.py`) with OAuth 2.1 Dynamic Client Registration + PKCE (`S256`) loopback tokens stored strictly in macOS Keychain (`com.studiovault.app.catalog`) alongside `~/.gemini/config/mcp_config.json`; hydrates `>60` SoundCloud stubs via `api-v2`, persists multi-upload `release.soundcloud_links`, guards download gates (`promo.*`, `boostdj.co`, `toneden.io`) and Hypeddit carousels, enforces strict SoundCloud/Bandcamp-only bootleg isolation + commercial purge, and runs Apple/Spotify link ownership + protected Beatport/local cover repair (`catalog_audit.py`).
3. **Topbar Batch Pull, Live Lookup Progress, Duplicate Combining & Catalog Accuracy (`v0.6.0`)**: Exposes **`Pull Release Info`** and **`Combine Duplicates`** (`#dup-badge`) in the topbar/Hub; streams cancellable background batch lookups (`batch_lookup_start`/`status`/`cancel`); merges sibling duplicate `.als` folders nondestructively (`duplicate_merger.py` + `"merged_into"` tombstones + **Unmerge**); and adds Deezer compilation/`isrc:`, Bandcamp `data-client-items`, and SoundCloud RSS/`oembed` support.
4. **Multi-Store Release Enrichment, Smart-Link Extraction & Contextual Help (`v0.5.0`)**: Enriches releases across Apple Music/iTunes, `song.link`/Odesli, Deezer, SoundCloud, Bandcamp, Discogs, MusicBrainz, Traxsource, and Keychain Spotify Client Credentials; migrates `hypeddit` -> `smart_link`; runs 3-bucket (`Originals`, `Official Remixes`, `Bootlegs & Edits`) dry-run batch pulls; validates `http(s)` external links (`open_external_url`); and renders `?` help tooltips (`help_tips.js`).
5. **Watched-Scoped Spotlight Discovery, `30s` Fallback & Inbox Deduplication (`v0.4.1`)**: Scopes `/usr/bin/mdfind` to `watched_library_dirs` (or a `30s` non-`~/Library` fallback), suppresses transient `mds` warnings (`< 3` consecutive), enforces 1-per-folder deduplication, and adds `Ignore Folder` + `Dismiss All`.
6. **Signed-Only Release Dates, Sortable Release Column & Pinned Multi-Mix Cuts (`v0.4.0`)**: Restricts `release_date` to signed statuses (`signed/unreleased`, `signed/released`) and skips commercial bootleg/edit dates, adds sortable `Release Date`, and pins multi-mix `.als` cuts (`▶ .als · N ▾`).
7. **Multi-Select Facets, Credit Engine & Direct `.als` Launch (`v0.3.0`)**: Multi-select popovers (**Statuses**, **Types**, **Collaborators**), deterministic `credit_normalizer.py`, and 1-click `.als` launch.
8. **Dual Persistence (`SQLite WAL` + `project.json` + `GitSyncQueue`), Bounce Player & Themes (`v0.2.0`)**: `<6 ms` SQLite WAL queries + 800-bin waveform peak `BLOB`s in `~/Library/Application Support/Studio Vault/studio_vault.db`, atomic `<Song_Project>/project.json` writes with `15s` debounced Git commits, `HTTP 206` bounce streaming, `kqueue` auto-commits, and `12px`–`22px` theme presets.

---

## 2. Module Architecture & Ownership

| Layer | Modules |
| :--- | :--- |
| **Core Contracts & Config** | `main.py`, `studio_vault/__init__.py`, `studio_vault/types.py`, `studio_vault/config/{paths,settings,defaults.json}` |
| **SQLite WAL & Sync** | `studio_vault/storage/{connection,migrations,projects,feedback,media,diagnostics,json_sync}.py` |
| **Ableton, Enrichment & Watchers** | `studio_vault/core/{skill_bridge,scanner,rename_sync,bounce_indexer,activity_summary,credit_normalizer,release_and_mixes,store_connectors,catalog_crawlers,songstats_mcp,catalog_audit,release_enricher,batch_lookup_jobs,duplicate_merger,git_timeline,plugin_registry,doctor_service,lookup_service,demo_exporter,watcher_hub,spotlight_discovery,readonly_api,readonly_helpers,openapi_schema}.py` |
| **Runtime, Audio & Cocoa** | `studio_vault/{app,platform,bridge,server,local_api,local_api_runtime,waveform}.py` |
| **RPC Dispatch Mixins** | `studio_vault/backend/{__init__,projects_api,feedback_api,player_api,git_api,watcher_api,settings_api,catalog_and_merge_api}.py` |
| **Web UI, Lookup & Help** | `studio_vault/web/index.html`, `studio_vault/web/app.css`, `studio_vault/web/css/*.css`, `studio_vault/web/js/{api,app,batch_lookup_modal,board,bus,duplicate_merge_ui,feedback_panel,filters,git_and_doctor,help_tips,keyboard,library_maintenance,local_api_ui,metadata_editor,mix_launcher,multiselect,player,release_lookup_ui,settings_and_logs,songstats_and_art_ui,state,theme,toasts,watcher_and_demos,wave}.js` |
| **QA & macOS Packaging** | `tests/*`, `packaging/*`, `Start Studio Vault.command`, `build_mac_app.sh`, `README.md`, `docs/plans/*` |

---

## 3. Locked Architectural Decisions

- **Standalone Identity**: Bundle ID `com.studiovault.app`, header `X-Vault-Token`, env prefix `STUDIO_VAULT_*`, High-Contrast Dark default (`--bg: #10141b`, `--panel: #181f2a`, `--accent: #38bdf8`) with WCAG relative-luminance contrast adaptation.
- **Keychain-Only Catalog & Songstats MCP OAuth**: Spotify, Odesli, and Songstats OAuth/API secrets (`songstats_client_id`, `songstats_access_token`, `songstats_refresh_token`, `songstats_api_key`) reside strictly in macOS Keychain (`com.studiovault.app.catalog`, testable via `STUDIO_VAULT_KEYCHAIN_FAKE_FILE`) alongside `~/.gemini/config/mcp_config.json`; RPCs expose booleans only and `open_external_url` rejects non-`http(s)` schemes.
- **Multi-SoundCloud & Download-Gate Guards**: `links.soundcloud` holds the primary upload URL while `release.soundcloud_links` persists `>= 2` deduplicated SoundCloud URLs (`< 2` popped cleanly); `is_download_gate_url` blocks `promo.*`/`boostdj.co`/`toneden.io` scraping and Hypeddit strips `#other-tracks`/`.more-tracks` recommendation carousels.
- **Strict Bootleg Isolation & Ownership/Cover Audit**: `bootleg`/`edit` projects query SoundCloud/Bandcamp only (never Songstats/iTunes/Deezer/Spotify/Beatport) and purge polluted commercial links, ISRCs/UPCs, `<2019` dates, and `mzstatic.com`/`dzcdn.net` covers; non-bootlegs verify Apple/Spotify link ownership (`prefetch_link_ownership_map`) while `is_protected_artwork` preserves Beatport CDN (`geo-media.beatport.com`) and manual local covers.
- **Zero-PII Credits, Signed-Only Release Dates & Mix Pinning**: `primary_artist` auto-seeds from library frequency; `release_date` is restricted to `signed_statuses`; multi-mix `.als` pinning keeps a single board/table card (`▶ .als · N ▾`).
- **Half-Screen Split-View & Portable Packaging**: Grid clamping (`minmax(0, 1fr)`, `max-width: 100vw`, `min-width: 0`) prevents horizontal overflow down to `680px`; standalone `.app` builds pass an `otool -L` gate rejecting `/opt/homebrew` or `/usr/local/Cellar` linkage.
- **Safe Rename Sync, `.als` Lock & Zebra CSS Layering**: `rename_project_folders_on_disk` requires `is_dedicated_song_folder` (blocking shared EP/library roots) while preserving `.git`, notes, and bounces; `active_als_locked` pins user-activated `.als` selections across rescans; `alternating_rows` (`html[data-zebra="off"]`) places `:nth-child(even)` shading before `:hover`/`.is-playing`/`.drag-over`.
- **Three-Layer Read-Only Local API**: `LocalReadOnlyServer` (`127.0.0.1:48770/v1`) allows `GET`/`HEAD` only (`405`), blocks browser `Origin`/`Host` probes (`403`), backs optional Bearer auth with macOS Keychain (`local_api_token`), and queries a `PRAGMA query_only = ON` SQLite connection.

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
- `v0.7.0` Songstats MCP OAuth, multi-SoundCloud, bootleg isolation & cover repair: [docs/plans/archive/08_songstats_mcp_multi_sc_and_cover_repair.md](./docs/plans/archive/08_songstats_mcp_multi_sc_and_cover_repair.md)
- `v0.7.1` title/folder rename sync, `.als` `Vxx`/lock, external bounce watch & zebra shading: [docs/plans/archive/09_rename_sync_and_zebra_shading.md](./docs/plans/archive/09_rename_sync_and_zebra_shading.md)
- `v0.7.2` deep AU/VST3/VST plugin health scanner & Drawer Header folder rename shortcut: [docs/plans/archive/10_doctor_plugins_and_folder_rename_ux.md](./docs/plans/archive/10_doctor_plugins_and_folder_rename_ux.md)
- `v1.0.0` local read-only `/v1` REST API, OpenAPI 3.1.0 & `--api-only` mode: [docs/plans/archive/11_v1_local_readonly_api.md](./docs/plans/archive/11_v1_local_readonly_api.md)
