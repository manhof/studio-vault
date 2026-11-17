# Archive `08` — Songstats MCP OAuth, Multi-SoundCloud, Bootleg Isolation & Cover Repair (`v0.7.0`)

## Summary of Delivered Capabilities

1. **Songstats MCP Streamable HTTP & OAuth 2.1 PKCE (`songstats_mcp.py`, `catalog_and_merge_api.py`, `settings_api.py`, `defaults.json`, `songstats_and_art_ui.js`)**:
   - Added `SongstatsOAuthManager` (Dynamic Client Registration + `S256` PKCE loopback callback) and `SongstatsMcpClient` (`2025-03-26` Streamable HTTP supporting both `application/json` and `text/event-stream` SSE payloads, `Mcp-Session-Id` propagation, and automatic single-retry refresh on `HTTP 401`).
   - Persisted `songstats_client_id`, `songstats_access_token`, `songstats_refresh_token`, and `songstats_api_key` strictly in macOS Keychain (`com.studiovault.app.catalog`) alongside `~/.gemini/config/mcp_config.json`; exposed `songstats_connect_start`, `songstats_auth_status`, `songstats_disconnect`, and `songstats_api_key` save/clear RPCs with zero token leakage.
   - `lookup_project_via_songstats` extracts Beatport (`/track/`), Traxsource (`/track/`), Spotify, Apple Music, multi-upload SoundCloud links, `isrc`, `label`, `release_date`, and upgrades Beatport `500x500` artwork URLs to `1400x1400` under strict title/artist matching.

2. **SoundCloud `api-v2` Hydration & Multi-Upload Persistence (`catalog_crawlers.py`, `store_connectors.py`, `projects_api.py`, `metadata_editor.js`, `songstats_and_art_ui.js`)**:
   - Upgraded `fetch_soundcloud_catalog_index` to hydrate `>60` SSR stubs via `/users/{uid}/playlists_without_albums`, paginated `/users/{uid}/tracks`, and 45-ID chunked `api-v2.soundcloud.com/tracks?ids=...` calls with `-t500x500.jpg` artwork and distinct permalinks preserved across label/artist uploads.
   - Added `clean_sc_track_title`, removed `"no"` from `_STOPWORDS` (fixing `"No Rest"`), added `mashup` to `_HYPHEN_MIX_RE`/`_SC_MIX_SUFFIX_RE`, and implemented `normalize_soundcloud_links` / `extract_soundcloud_links` so `release.soundcloud_links` persists when `>= 2` and pops cleanly when `< 2`.

3. **Download-Gate & Hypeddit Carousel Guards (`store_connectors.py`, `release_enricher.py`)**:
   - Added `is_download_gate_url` guarding `promo.*`, `boostdj.co`, `toneden.io`, and `birdfeed.dirtybirdrecords.com` from store scraping while keeping `suggested_smart_link`; stripped `#other-tracks`/`.more-tracks`/`.related-tracks` recommendation carousels before extracting Hypeddit links.

4. **Strict Bootleg Isolation & Ownership/Cover Repair (`catalog_audit.py`, `release_enricher.py`, `lookup_service.py`, `batch_lookup_modal.js`, `release_lookup_ui.js`, `songstats_and_art_ui.js`)**:
   - Enforced strict SoundCloud/Bandcamp-only enrichment for `bootleg`/`edit` projects (never calling Songstats, iTunes, Deezer, Spotify, or Beatport) and purged polluted commercial DSP links, ISRCs, UPCs, `<2019` dates, albums, and `mzstatic.com`/`dzcdn.net` covers (`clear_project_artwork_ref` when no SC cover exists).
   - Added `prefetch_link_ownership_map` and `audit_project_pollution` to detect wrong-artist Apple Music/Spotify links and stale pop covers, while `is_protected_artwork` preserves Beatport CDN (`geo-media.beatport.com`) and manual local covers; added `1400x1400` $\rightarrow$ `500x500` Beatport CDN fallback and inline **Set Cover URL** input.
