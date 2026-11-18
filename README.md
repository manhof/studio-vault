# Studio Vault (`v1.1.2`)

**Version**: `1.1.2`  
**Bundle Identifier**: `com.studiovault.app`  
**Platform**: macOS 13+ (Apple Silicon & Intel, Cocoa `WKWebView` + SQLite WAL + Vanilla ES Modules)

**Studio Vault** is a 100% standalone native macOS desktop application for organizing **Ableton Live (`.als`)** sessions across customizable production stages, auditioning WAV/AIFF/FLAC/MP3 studio bounces on a 60fps Retina waveform player, capturing `@ MM:SS` timestamped mix notes synchronized into each song's version history, and exposing an optional read-only `/v1` local REST API.

---

## Key Capabilities

- **Songstats Dual Connection, Custom Statuses, Plain-English UX & Standalone Engine (`v1.1.0`)**: Fixes Songstats account OAuth login (`resource` parameter per RFC 8707) alongside native Songstats Enterprise REST API key lookups (`songstats_rest.py`); adds full customizable workflow stages & colors (`statuses.py`, `status_editor_ui.js`) with safe track reassignment and dynamic Demo/Release-Date role mapping; bundles native `.als` musical diffing, save auto-backups, and Finder color tagging (`als_standalone.py`) so Studio Vault works completely standalone without external skills; splits Home into 4 plain-English cards (separating **Share Unsigned Demos** from **Find Release Info & Links**); moves API, database, timing, and log diagnostics into an **Advanced** Settings tab; and provides everyday-language `?` helpers across every screen.

- **Local Read-Only `/v1` REST API & Headless `--api-only` Mode (`v1.0.0`)**: Exposes `http://127.0.0.1:48770/v1` and `/v1/openapi.json` (OpenAPI 3.1.0) while Studio Vault is running—or standalone via `--api-only`—backed by `GET`/`HEAD`-only HTTP enforcement (`405` on writes), browser `Origin`/`Host` blocking (`403`), optional Keychain Bearer tokens, and SQLite `PRAGMA query_only = ON`.
- **Deep Plugin Health Scanner & Drawer Header Folder Rename (`v0.7.2`)**: Recursively inspects macOS AU (`.component` `Info.plist` FourCC `AudioComponents`), VST3 (`moduleinfo.json` 32-hex CIDs), VST, and read-only `Live-plugins-*.db` catalogs without slow `auval`; scans plugins across arbitrarily nested Ableton Racks; auto-refreshes stale pre-`v0.7.2` critical plugin caches; renders `Name [FORMAT]`, cross-format availability hints, and collapsible installed plugin chips (`git_and_doctor.js`); and surfaces a 1-click **`Rename Folder…`** button in the Drawer Header whenever a dedicated song folder differs from its `Title`.

- **Safe Folder & Title Rename Sync, `.als` `Vxx`/Lock, External Bounce Watch & Zebra Shading (`v0.7.1`)**: Automatically promotes highest `-Vxx` iterations and title-matching Main Mix `.als` files while locking manual selections (`active_als_locked`); migrates Finder-renamed folders (`artwork_thumbs`/`git_commits_cache`) and prunes deleted rows on scan; supports 1-click **Rename Folder on Disk** (`rename_project_folder`, guarded against shared EP/library roots) with Git/note/bounce preservation; matches `(Formerly ...)` and `previous_titles` external bounces via live `kqueue` watches; and adds toggleable **Alternating Row & Card Shading** (`alternating_rows`).

- **Songstats MCP, Multi-SoundCloud, Strict Bootleg Isolation & Ownership/Cover Repair (`v0.7.0`)**: Integrates the **Songstats MCP** Streamable HTTP (`2025-03-26`) connector (`songstats_mcp.py`, JSON + SSE) with **OAuth 2.1 Dynamic Client Registration + PKCE (`S256`)** loopback flow (`songstats_connect_start`/`auth_status`/`disconnect`), Keychain token storage + automatic `401` refresh, and unified **Beatport** (`/track/`), **Traxsource** (`/track/`), Spotify, Apple Music, SoundCloud, ISRC, label, release date, and `1400x1400` Beatport artwork enrichment. Adds SoundCloud `api-v2` `>60`-stub batch hydration (`-t500x500.jpg`), multi-upload **`soundcloud_links`** editor (`songstats_and_art_ui.js`), download-gate (`promo.*`, `boostdj.co`, `toneden.io`) & Hypeddit carousel isolation, strict SoundCloud/Bandcamp-only bootleg isolation + commercial purge, and Apple/Spotify link ownership + protected Beatport/local cover repair (`catalog_audit.py`, `1400x1400` -> `500x500` CDN fallback, direct Cover URL paste).

- **Topbar Batch Pull, Live Lookup Progress, Duplicate Combining & Catalog Accuracy (`v0.6.0`)**: Exposes **`Pull Release Info`** and **`Combine Duplicates`** directly in the topbar & Hub; streams cancellable background batch lookups (`batch_lookup_start`/`status`/`cancel`) with a live progress bar, store ticker, guided Spotify Keychain setup & test (`catalog_credentials_test`), and default **`Repair polluted / affiliate links`**; combines same-song sibling `.als` folders nondestructively with **Swap Primary**, rescan-safe `"merged_into"` tombstones, multi-folder mix/bounce indexing, and 1-click **Unmerge**; and upgrades multi-pass Deezer compilation/`isrc:` lookups, Bandcamp `data-client-items` + compilation track splitting, SoundCloud RSS/`oembed` stub buy links, and canonical Apple/tracking-stripped store URLs.

- **Multi-Store Release Enrichment, Smart-Link Extraction & `?` Contextual Help (`v0.5.0`)**: Enriches release metadata, ISRC/UPC/label codes, artwork, and store URLs across Apple Music/iTunes, `song.link`/Odesli, Deezer, SoundCloud (`__sc_hydration`), Bandcamp (`TralbumData`), Discogs, MusicBrainz, Traxsource, and optional macOS Keychain Spotify Client Credentials (`com.studiovault.app.catalog`). Migrates legacy `hypeddit` links to **`Smart Link / Pre-Save`** (`smart_link`), extracts clean store URLs (stripping `?si=` tracking) from promo landing pages, provides a 3-bucket (`Originals`, `Official Remixes`, `Bootlegs & Edits`) dry-run **`Batch Pull Release Info`** modal (leaving `smart_link` blank unless opted in), safely validates external `http(s)` links, and adds accessible hover/click-to-pin **`?`** help tooltips.
- **10-Stage Studio Lifecycle & Table Workspace**: Kanban status board (`Spark`, `WIP`, `Needing Vocals`, `Feedback Required`, `Ready to Send`, `Signed / Unreleased`, `Signed / Released`, `Archived`, `DJ Mix - Primary`, `DJ Mix - Guest`), sortable table view, and dedicated Open Feedback view with dual-level macOS Finder color tag sync.
- **3-Source Audio Bounce Player & `@ MM:SS` Feedback**: Indexes studio bounces across `<Song>/Masters/`, in-project `Demos/`, and configured External Bounce Folders, plus zero-space APFS Copy-on-Write (`cp -c`) bounce import. Streams audio via loopback `HTTP 206 Partial Content` with instant 800-bin PCM peak waveforms (`RIFF/WAVE` & `FORM/AIFF`), A/B mix switching, and 1-key (`M`) timestamped feedback pins (`[ ]` / `[x]`).
- **Dual Persistence (`SQLite WAL` + `project.json` + Debounced Git)**: Fast `< 5 ms` board queries and waveform `BLOB` caching in `~/Library/Application Support/Studio Vault/studio_vault.db`, paired with atomic dual-writes to `<Song_Project>/project.json` (`notes[]`, `feedback_markers[]`, collaborators, Camelot key, BPM, album, label, links) and a `15s` debounced `GitSyncQueue` (flushed automatically on project switch, session close, or app quit).
- **Multi-Root `kqueue` Watcher & Watched-Scoped Spotlight Discovery (`v0.4.1`)**: Monitors studio folders via macOS kernel `kqueue` events (`NOTE_WRITE | NOTE_RENAME | NOTE_DELETE | NOTE_ATTRIB`) for atomic `Cmd+S` semantic `.als` auto-commits, coordinates safely with `com.antigravity.ableton-manager.watcher`, and scopes Spotlight (`mdfind`) `.als` discovery directly to configured watched folders (or a `30s` non-`~/Library` fallback across `~/Music`, `~/Desktop`, `~/Downloads`, and `~/Documents`) with transient overnight `mds` timeout suppression, 1-per-folder inbox deduplication, `Ignore Folder` rules, and 1-click `Dismiss All`.
- **Splice-Style Git History, Semantic `.als` Diffs & Unsigned Demo Exporter**: Inspect commit timelines, run musical XML diffs between `.als` revisions, activate/pin multi-mix `.als` cuts, run repository health diagnostics, and APFS-clone unsigned WIP/Ready-to-Send bounces into a promo export folder.
- **At-a-Glance "Latest Change" Spotlight & Customizable Appearance (`v0.2.0`)**: Pinned Latest Change banner in every track drawer (plus card/table previews) showing the newest `.als` musical delta, feedback marker, note, or bounce with one-click `View Diff →`, paired with `12px`–`22px` live UI font scaling (`⌘+`/`⌘-`/`⌘0`), High-Contrast Dark / Daylight Light / Warm Console / Midnight Teal presets, and custom UI + status color pickers.
- **Multi-Select Filters, Credit Normalization & Direct `.als` Launch (`v0.3.0`)**: Multi-select checkbox popovers for **Statuses**, **Types**, and **Collaborators** (`Any` / `All` / `Solo` + live cross-counts + removable filter pills + filtered Kanban columns), deterministic credit normalization (`primary_artist` role resolution, BPM/key sketch cleanup, compound co-producer splitting, and optional 1-click `project.json` sync), and direct 1-click **`.als` / `Open .als`** launch buttons on Kanban cards, Studio Table rows, and Open Feedback items.
- **Signed-Only Release Dates, Sortable Release Column & Pinned Multi-Mix Launcher (`v0.4.0`)**: Enforces release dates exclusively on signed tracks (`signed/unreleased`, `signed/released`), blocks online catalog release-date pollution on unsigned or bootleg/edit tracks, adds 1-click date clear + undo and batch library cleanup, replaces legacy `Version` with a sortable **`Release Date`** Studio Table column, and discovers all project-folder `.als` mixes with non-destructive multi-mix pinning + a **Mix Launcher** popover (`▶ .als · N ▾`) on a single track card.

---

## Quick Start

### 1. Launch from Source (Finder or Terminal)

Double-click **`Start Studio Vault.command`** in Finder, or run from macOS `zsh`:

```zsh
cd ~/Documents/antigravity/studio-vault
./Start\ Studio\ Vault.command
```

The launcher bootstraps `.venv` via `/usr/bin/python3` if missing, installs `requirements.txt`, stops any stale source instance, and opens the native Cocoa window.

### 2. Run in Browser Development Mode

```zsh
.venv/bin/python main.py --dev --port 8770
```

Prints the token-authenticated loopback URL (`http://127.0.0.1:8770/?t=<SESSION_TOKEN>`) for browser inspection while preserving strict `X-Vault-Token` and `Host` DNS-rebinding protections.

### 3. Local Read-Only REST API (`/v1`) & Headless Mode

While Studio Vault is open (or standalone via `.venv/bin/python main.py --api-only --port 48770`), external scripts can query `GET` endpoints on `http://127.0.0.1:48770/v1` (discovery manifest: `~/Library/Application Support/Studio Vault/local_api.json`):

```zsh
curl -s http://127.0.0.1:48770/v1/health | python3 -m json.tool
curl -s "http://127.0.0.1:48770/v1/projects?status=ready%20to%20send&limit=25"
# When Keychain Bearer auth is enabled in Settings:
curl -s -H "Authorization: Bearer <LOCAL_API_TOKEN>" http://127.0.0.1:48770/v1/openapi.json
```

---

## Keyboard Shortcuts

| Key | Action |
| :--- | :--- |
| `Space` | Play / Pause active studio bounce |
| `Left` / `Right` | Seek `-5s` / `+5s` (`Shift` for `-15s` / `+15s`) |
| `M` | Drop `@ MM:SS` timestamped feedback marker at playhead |
| `Z` | Undo last project status move |
| `/` | Focus instant search bar |
| `1` / `2` / `3` | Switch Workspace: `Board` / `Table` / `Open Feedback` |
| `⌘+` / `⌘-` / `⌘0` | Increase, decrease, or reset UI font scale (`12px`–`22px`) |
| `H` or `?` | Open Keyboard Shortcuts modal |
| `Esc` | Close active popover, modal, or drawer |

---

## Configuration & Environment Variables

User preferences persist in SQLite (`settings` table) alongside static defaults in `studio_vault/config/defaults.json`—zero hardcoded user paths are stored in source files. Optional catalog credentials (`spotify_client_id`, `spotify_client_secret`, `odesli_api_key`, plus Songstats OAuth/API secrets `songstats_client_id`, `songstats_access_token`, `songstats_refresh_token`, `songstats_api_key`) live solely in macOS Keychain (`com.studiovault.app.catalog`):

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `STUDIO_VAULT_CONFIG_DIR` | `~/Library/Application Support/Studio Vault` | Override directory for `studio_vault.db` and runtime state |
| `STUDIO_VAULT_KEYCHAIN_FAKE_FILE` | *(unset)* | Optional JSON file path isolating catalog credentials in tests |
| `STUDIO_VAULT_DEBUG` | `0` | Set to `1` to enable `DEBUG` logs and `WKWebView` WebInspector |

---

## Testing & Standalone `.app` Packaging

Install developer dependencies (`pytest`, `pyinstaller`, `dmgbuild`):

```zsh
/usr/bin/python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
```

Run the segmented test suite:

```zsh
.venv/bin/pytest -m "not slow"    # Fast unit, SQLite, HTTP 206, PCM waveform & ES/CSS contract suite
.venv/bin/pytest                  # Full suite including Git subprocess & watcher integration tests
```

Build the standalone macOS application (`dist/Studio Vault.app`, Gatekeeper `.zip`, and `.dmg`) with the automated `otool -L` Homebrew linkage verification gate:

```zsh
./build_mac_app.sh                # Full build (.app + .zip + .dmg)
./build_mac_app.sh --skip-dmg     # Fast CI build (.app + .zip + otool -L gate)
```

Optional Developer ID signing and notarization environment hooks:

```zsh
CODESIGN_IDENTITY="Developer ID Application: <TEAM_NAME>" \
NOTARY_PROFILE="<KEYCHAIN_NOTARY_PROFILE>" \
./build_mac_app.sh
```

---

## Architecture & Plans

- Executive roadmap: [PLAN.md](./PLAN.md)
- Plan registry: [docs/plans/index.md](./docs/plans/index.md)
- Initial architecture archive: [docs/plans/archive/01_initial_studio_vault_architecture.md](./docs/plans/archive/01_initial_studio_vault_architecture.md)
- Readability, themes & latest-change archive (`v0.2.0`): [docs/plans/archive/02_readability_themes_and_latest_change.md](./docs/plans/archive/02_readability_themes_and_latest_change.md)
- Multi-select filters, credit engine & direct `.als` launch archive (`v0.3.0`): [docs/plans/archive/03_multiselect_credits_and_als_launch.md](./docs/plans/archive/03_multiselect_credits_and_als_launch.md)
- Signed-only release dates, sortable release column & pinned mixes archive (`v0.4.0`): [docs/plans/archive/04_release_dates_and_pinned_mixes.md](./docs/plans/archive/04_release_dates_and_pinned_mixes.md)
- Watched-scoped Spotlight discovery & inbox deduplication archive (`v0.4.1`): [docs/plans/archive/05_spotlight_watch_scope_and_inbox_dedup.md](./docs/plans/archive/05_spotlight_watch_scope_and_inbox_dedup.md)
- Multi-store release enrichment, Smart-Link extraction & contextual help archive (`v0.5.0`): [docs/plans/archive/06_release_enrichment_smart_link_and_help_tips.md](./docs/plans/archive/06_release_enrichment_smart_link_and_help_tips.md)
- Topbar batch pull, live lookup progress, duplicate combining & catalog fixes archive (`v0.6.0`): [docs/plans/archive/07_topbar_live_lookup_and_duplicate_merge.md](./docs/plans/archive/07_topbar_live_lookup_and_duplicate_merge.md)
- Songstats MCP OAuth, multi-SoundCloud, bootleg isolation & cover repair archive (`v0.7.0`): [docs/plans/archive/08_songstats_mcp_multi_sc_and_cover_repair.md](./docs/plans/archive/08_songstats_mcp_multi_sc_and_cover_repair.md)
- Title/folder rename sync, `.als` `Vxx`/lock, external bounce watch & zebra shading archive (`v0.7.1`): [docs/plans/archive/09_rename_sync_and_zebra_shading.md](./docs/plans/archive/09_rename_sync_and_zebra_shading.md)
- Deep AU/VST3/VST plugin health scanner & Drawer Header folder rename shortcut (`v0.7.2`): [docs/plans/archive/10_doctor_plugins_and_folder_rename_ux.md](./docs/plans/archive/10_doctor_plugins_and_folder_rename_ux.md)
- Local Read-Only `/v1` REST API, OpenAPI 3.1.0 & `--api-only` mode (`v1.0.0`): [docs/plans/archive/11_v1_local_readonly_api.md](./docs/plans/archive/11_v1_local_readonly_api.md)
- Songstats OAuth+REST, Custom Statuses, Standalone Engine & Plain-English UX (`v1.1.0`): [docs/plans/archive/12_v1_1_statuses_standalone_and_ux.md](./docs/plans/archive/12_v1_1_statuses_standalone_and_ux.md)
