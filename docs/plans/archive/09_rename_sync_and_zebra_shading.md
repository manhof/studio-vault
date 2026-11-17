# Archive `09` — Title/Folder Rename Sync, `.als` Version Lock & Zebra Shading (`v0.7.1`)

## Summary of Delivered Capabilities

1. **`.als` Version Promotion, Main-Mix Sync & Explicit Activation Lock (`rename_sync.py`, `scanner.py`, `watcher_hub.py`, `skill_bridge.py`)**:
   - Added `als_needs_resync` and `reconcile_als_versions_and_title` (`_plan_als_state`) to promote the newest `-Vxx` iteration within each `.als` family, promote Main/Original Mix `.als` files matching `title` (never overriding with `Radio Edit` or alternate mix cuts), record superseded titles in `previous_titles`, and stamp `vault_uid`.
   - Respects `active_als_locked` written by `SkillBridge.activate_als` (`git_activate_als` RPC) so user-selected `.als` cuts stay locked across scans unless the file disappears from disk.

2. **Moved/Renamed Folder Reconciliation & Safe Disk Rename (`rename_sync.py`, `scanner.py`, `projects_api.py`, `catalog_and_merge_api.py`, `songstats_and_art_ui.js`, `metadata_editor.js`)**:
   - `reconcile_moved_or_deleted_projects` runs at the end of `LibraryScanner.scan_roots()`, matching Finder-renamed folders via pre-sync `meta_sha256` or title/`previous_titles` + `created_at`/`.als` while migrating `artwork_thumbs`/`git_commits_cache` and pruning ghost or deleted SQLite rows under mounted roots.
   - Added `can_rename_project_folder`, `rename_project_folders_on_disk`, `rename_project_folder` RPC, and `createFolderRenameRow` (`folder_rename_available`, `Formerly:` chips) to rename dedicated single-track `<Song>/<Song> Project` folders on disk while blocking shared multi-project EP/library roots (`is_dedicated_song_folder`) and preserving `.git` history, Finder tags, notes, and bounces.

3. **Former-Title External Bounce Matching & `kqueue` Watch (`bounce_indexer.py`, `watcher_hub.py`, `projects_api.py`)**:
   - Added `extract_former_title_keys` (`(Formerly ...)`, `(fka ...)`, `(aka ...)`), `previous_titles` lookup, and trailing date-stamp stripping in `normalize_track_key`, plus immediate `index_project_bounces` on title updates.
   - `WatcherHub` now discovers and watches nested `external_bounce_dirs` via `_ext_bounce_roots` / `_watch_external_bounces` and triggers debounced `refresh_all_external_bounces` sweeps.

4. **Alternating Row, Card & Column Zebra Shading (`defaults.json`, `settings.py`, `base.css`, `hub_and_board.css`, `help_and_lookup.css`, `theme.js`)**:
   - Added `alternating_rows` (`True` by default), Appearance drawer checkbox (`theme.js`), `--row-odd`/`--row-alt`/`--card-alt`/`--col-alt` tokens, `html[data-zebra="off"]` override, and `:nth-child(even)` rules layered before `:hover`, `.is-playing`, and `.drag-over` states.
