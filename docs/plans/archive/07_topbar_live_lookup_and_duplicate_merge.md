# Archive `07` — Topbar Batch Pull, Live Progress, Duplicate Combining & Catalog Accuracy (`v0.6.0`)

## Summary of Delivered Capabilities

1. **Topbar Shortcuts & Guided Keychain Setup (`index.html`, `app.js`, `batch_lookup_modal.js`, `settings_and_logs.js`)**:
   - Added **`Pull Release Info`** (`#btn-batch-pull` in topbar + `#btn-hub-batch-pull` on Hub) and **`Combine Duplicates`** (`#btn-combine-dups` with live `#dup-badge` count) visible across Hub and Workspace views.
   - Added inline & Settings **`Connect Spotify / Odesli Keys`** card (`renderKeychainQuickCard`) with **Open Spotify Dashboard ↗**, 1-click copy chip for `http://127.0.0.1:8000/callback`, **`Save & Test Connection`** (`catalog_credentials_test`), and live token verification.

2. **Background Lookup Jobs, Live Progress & Cancel (`batch_lookup_jobs.py`, `catalog_and_merge_api.py`, `batch_lookup_modal.js`, `release_lookup_ui.js`)**:
   - Implemented thread-safe `BatchLookupJobManager` (`batch_lookup_start`, `batch_lookup_status`, `batch_lookup_cancel`) powering `350ms`-polled progress bars, elapsed timers, active track/store status banners, live 10-item event ticker, **`Stop & Review Found So Far`**, live **Apply** progress (artwork download + metadata writes), and inline elapsed progress during single-track **`Pull Release Info`**.

3. **Nondestructive Duplicate Track Combining (`duplicate_merger.py`, `duplicate_merge_ui.js`, `release_and_mixes.py`, `credit_normalizer.py`, `bounce_indexer.py`, `json_sync.py`, `scanner.py`, `mix_launcher.js`)**:
   - Leaves `.als` and `Samples/` folders untouched on disk while merging sibling song project folders (`merged_project_dirs`), metadata, links, notes, and feedback markers into a unified Primary track with **Swap Primary**, **`Combine Manually...`**, and 1-click **`Unmerge`**.
   - Discovers, pins, reveals, and launches `.als` mixes and audio bounces across merged sibling folders, while `"merged_into"` tombstones prevent 2-pass rescans from re-creating duplicates.

4. **Catalog Accuracy & Polluted-Link Repair (`store_connectors.py`, `catalog_crawlers.py`, `release_enricher.py`)**:
   - Preserves canonical `music.apple.com` URLs against `odesli_http` overwrites, cleans `?si=`/`uo=4` tracking params, adds multi-pass Deezer compilation/`isrc:` lookups, expands Bandcamp `data-client-items` + compilation track splitting + `/album/` $\rightarrow$ `/track/` upgrades, resolves SoundCloud RSS & parallel `oembed` stubs + buy links (`Beatport` `/release/`, `Traxsource` `/title/`), tightens `_STOPWORDS`/`titles_match_strict` and verified MusicBrainz checks, and adds default **`Repair polluted / affiliate links`** (`repaired_links`/`cleared_links`) without overwriting manual links.
