# Archive `06` — Multi-Store Release Enrichment, Smart-Link Extraction & Contextual Help (`v0.5.0`)

## Summary of Delivered Capabilities

1. **Multi-Store Connectors & macOS Keychain Catalog Auth (`store_connectors.py`, `settings_api.py`, `settings.py`, `defaults.json`)**:
   - Added `KeychainSecrets` (`com.studiovault.app.catalog`) storing optional `spotify_client_id`, `spotify_client_secret`, and `odesli_api_key` strictly in macOS Keychain (never written to `project.json`, SQLite, or Git), with `STUDIO_VAULT_KEYCHAIN_FAKE_FILE` isolation for tests and `catalog_credentials_status` / `catalog_credentials_save` / `catalog_credentials_clear` RPCs returning booleans only.
   - Added `titles_match_strict`, `clean_search_title`, `artist_matches_studio` (primary artist & `primary_artist_aliases` matching), `infer_profile_urls`, SoundCloud `__sc_hydration` SSR crawler (`fetch_soundcloud_catalog_index`), Bandcamp `TralbumData` / `data-tralbum` crawler (`fetch_bandcamp_catalog_index`), `query_apple_and_deezer` (iTunes Search/Lookup + `song.link`/Odesli + Deezer ISRC/UPC/Label), `query_spotify_track`, and `query_discogs_mb_traxsource`.
   - Extended `AppSettings` with `soundcloud_profile_url` and `bandcamp_profile_urls`.

2. **Smart Link / Pre-Save Migration, Promo Link Expansion & Safe External Launch (`store_connectors.py`, `release_enricher.py`, `projects_api.py`, `git_api.py`, `platform.py`)**:
   - Replaced legacy `hypeddit` UI key with `smart_link` (`Smart Link / Pre-Save`) in `defaults.json["supported_links"]` and `defaults.json["link_labels"]`, while `normalize_links_dict` migrates existing `release.links.hypeddit` entries seamlessly into `smart_link`.
   - Added `expand_smart_link` (`expand_and_apply_smart_link` / `extract_store_urls_from_html`) to extract Spotify, Apple Music, Bandcamp, Beatport, Traxsource, and tracking-stripped SoundCloud URLs from Smart-Link landing pages into missing link fields without overwriting existing URLs.
   - Added `open_external_url` (`platform.py`, `settings_api.py`) validating `http`/`https` schemes and network locations before invoking `/usr/bin/open` (blocking unsafe schemes such as `javascript:`).

3. **3-Bucket Batch Release Lookup & Contextual `?` Help Badges (`release_enricher.py`, `lookup_service.py`, `release_lookup_ui.js`, `help_tips.js`, `help_and_lookup.css`, `metadata_editor.js`, `settings_and_logs.js`, `library_maintenance.js`, `mix_launcher.js`, `git_and_doctor.js`, `keyboard.js`)**:
   - `batch_enrich_released_projects` (`batch_release_lookup` RPC) scans `signed/released` (and optionally `signed/unreleased`) tracks concurrently via `ThreadPoolExecutor(max_workers=4)`, excludes unsigned tracks, groups matches into 3 buckets (`original`, `remix`, `bootleg`), honors `dry_run` + `fill_smart_link=False` defaults, respects signed/bootleg date guardrails, and writes only selected `project_ids`.
   - `release_lookup_ui.js` & `metadata_editor.js` render interactive store-link rows (`Extract Links`, `Copy`, `↗`, `Find ↗`), per-track `Pull Release Info` previews, and the 3-bucket `Batch Pull Release Info` modal (`openBatchReleaseLookupModal`, also launched from `library_maintenance.js`), while `settings_and_logs.js` exposes macOS Keychain credential save/clear controls (`catalog_credentials_save`/`clear`/`status`).
   - `help_tips.js` + `defaults.json["help_tooltips"]` attach accessible hover/focus/click-to-pin `?` tooltips (dismissed via `Esc` in `keyboard.js`) across Metadata, Mixes, Git Diff, Batch Lookup, and Settings (`help_and_lookup.css`).
