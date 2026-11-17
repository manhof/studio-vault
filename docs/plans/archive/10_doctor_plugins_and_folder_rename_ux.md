# Archive `10` — Deep Plugin Health Scanner & Folder Rename UX (`v0.7.2`)

## Summary of Delivered Capabilities

1. **Config-Driven Deep macOS Plugin Registry (`plugin_registry.py`, `als_doctor.py`, `doctor_service.py`)**:
   - Added `ableton-manager/scripts/lib/plugin_registry.py` and mirrored `studio_vault/core/plugin_registry.py`, driven by `config.json` (`doctor.plugin_dirs` & `doctor.ableton_plugin_db_dir`) and `studio_vault/config/defaults.json` (`doctor_plugin_dirs` & `ableton_plugin_db_dir`) without calling slow `/usr/bin/auval`.
   - Recursively walks AU (`.component`), VST3 (`.vst3`), and VST (`.vst`) plugin directories while pruning bundle internals and excluding vendor directory names.
   - Extracts Apple `AudioComponents` `(type, subtype, manufacturer)` FourCC tuples and `description`/`Vendor: Name` strings from `Info.plist`, Steinberg `moduleinfo.json` 32-hex CIDs (tolerating trailing commas), and read-only `Live-plugins-*.db` records (`m.path` verified on disk).
   - Scans every `.//PluginDesc` across nested Ableton Racks (`AudioEffectGroupDevice`, `InstrumentGroupDevice`, `DrumGroupDevice`), attaches `alt_formats` hints for missing plugins, and self-heals stale pre-`v0.7.2` `critical` plugin caches in `DoctorService.get_cached_health()`.

2. **Folder Mismatch Header Shortcut & Rename Sync Hardening (`rename_sync.py`, `projects_api.py`, `als_versions.py`, `index.html`, `app.js`, `songstats_and_art_ui.js`, `git_and_doctor.js`, `mix_launcher.js`)**:
   - Added `has_folder_title_mismatch()` + `folder_mismatch` on `api_get_project_detail`, guarded `prefer_als` against demoting newer title-matching `.als` files, and pruned transient ghost SQLite rows during `rename_project_folders_on_disk`.
   - Added `#btn-rename-folder` (`Rename Folder…`) beside `Finder` in the Drawer Header (`promptDrawerFolderRename`) and upgraded **Project Health (Doctor)** UI (`renderDoctorSection`) with `[FORMAT]` tags, alternate-format hints, and a collapsible `Installed & Verified Plugins` list.
