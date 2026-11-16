# Archive `05` — Watched-Scoped Spotlight Discovery, `30s` Non-Library Fallback & Inbox Deduplication (`v0.4.1`)

## Summary of Delivered Capabilities

1. **Watched-First Spotlight Scope & `30s` Non-`~/Library` Fallback (`spotlight_discovery.py`, `defaults.json`)**:
   - `_resolve_mdfind_scopes(cfg)` prioritizes configured `watched_library_dirs` (`-onlyin <watched_1> [-onlyin <watched_2> ...]`), isolating Spotlight sweeps away from `~/Library/CloudStorage`, caches, and legacy archive trees (~`263ms` per sweep vs multi-second full-home scans).
   - When `watched_library_dirs` is empty, falls back to config-driven `spotlight_fallback_dirs` (`~/Music`, `~/Desktop`, `~/Downloads`, `~/Documents`) so `~/Library` and `~/.Trash` are never traversed.
   - Increased default `spotlight_timeout_sec` to `30.0s` (`spotlight_sweep_interval_sec: 180.0s`) and added consecutive-timeout suppression (`spotlight_consecutive_warn_threshold: 3`): transient overnight macOS `mds` reindex timeouts log at `DEBUG` and only emit `WARNING` if `>= 3` consecutive sweeps time out, resetting on the next clean sweep.
2. **Stale Inbox Pruning, 1-Per-Folder Deduplication & Bulk Dismissal (`diagnostics.py`, `watcher_api.py`)**:
   - `prune_discovery_inbox(allowed_roots, ignored_fragments)` automatically purges stale `pending` rows outside active watched roots, matching `spotlight_ignored_fragments`, or missing on disk, and deduplicates multiple `pending` rows sharing the same project folder.
   - `scan_once()` enforces **1-per-project-folder deduplication** across `pending`, `tracked`, and `ignored` parent directories so multi-mix folders with multiple `.als` cuts surface at most one inbox candidate.
   - Added `discovery_ignore_folder(folder)` (persists tilde-sanitized `discovery_folder_rules[folder] = "ignore"` and dismisses matching pending rows) and `discovery_dismiss_all()` (`dismiss_pending_discovery`) RPCs.
3. **Watcher Drawer Scope Pill, `Ignore Folder`, `Dismiss All` & 100-Row DOM Cap (`watcher_and_demos.js`)**:
   - Displays a `Scoped to Watched Folders` or `User Folders Fallback (30s)` badge in the Spotlight section header.
   - Adds `Dismiss All (N)` next to `Scan Mac Now`, `Ignore Folder` per inbox item, and caps rendered inbox DOM nodes at `100` rows (`Showing first 100 of N pending items`) for instant drawer rendering.
