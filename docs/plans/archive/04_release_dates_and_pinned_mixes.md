# Archive `04` — Signed-Only Release Dates, Table Release Column & Track-Pinned Multi-Mix Cuts (`v0.4.0`)

## Summary of Delivered Capabilities

1. **Signed-Only Release Date Guardrail & 1-Click Clear (`release_and_mixes.py`, `projects_api.py`, `lookup_service.py`, `metadata_editor.js`)**:
   - Config-driven `signed_statuses` (`signed/unreleased`, `signed/released`) and `no_catalog_date_types` (`bootleg`, `edit`) in `studio_vault/config/defaults.json`.
   - Suppresses stale `release.release_date` on unsigned tracks across `list_projects` cards and `get_project_detail` payloads, enforces `release_date: null` when saving unsigned metadata, and atomically clears `release.release_date` in `project.json` + SQLite when a signed track transitions back to an unsigned status.
   - Blocks online catalog `Lookup` (`lookup_track_info`) from writing `release_date` onto unsigned tracks or bootleg/edit projects (`catalog_release_date` + `release_date_skipped_reason` surfaced for UI feedback while preserving `album`, `label`, and streaming `links`).
   - Added `clear_release_date` RPC (`release_date`, `bounce_date`, or `both`) with `restore_value` undo support, plus a batch `clean_release_dates(dry_run=True|False, clear_bootleg_dates=True|False)` audit modal in `library_maintenance.js`.
2. **Legacy `Version` Column Removal & Sortable `Release Date` Studio Table Column (`board.js`, `filters.js`)**:
   - Removed legacy iteration/version clutter from Studio Table rows and replaced it with a dedicated sortable `Release Date` column (`YYYY-MM-DD` on signed tracks, `—` on unsigned tracks).
3. **Full Folder `.als` Discovery & Non-Destructive Multi-Mix Pinning (`release_and_mixes.py`, `git_api.py`, `mix_launcher.js`)**:
   - Discovers every top-level `.als` file in `<Project_Dir>` (excluding hidden dotfiles and `.bak` backups), classifies mix cuts via `defaults.json["mix_classification"]` (`Main / Original Mix`, `Extended Mix`, `Radio Edit`, `Instrumental Mix`, `Dub Mix`, etc.), and supports custom `mix_type` overrides.
   - `toggle_project_als_pin` (`git_pin_als`) updates `pinned_files` and `versions[filename]` non-destructively—unpinning a mix never hides it from the drawer's `Other .als Files in Folder` list and never spawns duplicate project cards.
   - Added a track-pinned **Mix Launcher** popover (`openAlsOrMixPicker`) on Board, Table, and Open Feedback `.als` buttons (`▶ .als · N ▾` when mixes are pinned) plus a pinned-mix strip in the project drawer header for 1-click Ableton Live launch of any pinned mix cut.
