# Studio Vault — Executive Master Plan (`v0.1.0`)

## 1. TL;DR

**Studio Vault (`0.1.0`)** is a standalone macOS desktop application (`com.studiovault.app`) combining a Cocoa `pywebview` shell, token-secured loopback HTTP/1.1 byte-range server, SQLite WAL cache, and zero-build Vanilla ES Modules over `ableton-manager` Git repositories:

1. **Dual Persistence (`SQLite WAL` + `project.json` + `GitSyncQueue`)**: Sub-5ms workspace queries and 800-bin waveform peak `BLOB` storage in `~/Library/Application Support/Studio Vault/studio_vault.db`, synchronized atomically with each song's `<Song_Project>/project.json` (`notes[]`, `feedback_markers[]`, collaborators, Camelot key, BPM, release links) and committed via a `15s` debounced Git queue.
2. **3-Source Bounce Player & `@ MM:SS` Mix Feedback**: Streams WAV/AIFF/FLAC/MP3 bounces from `Masters/`, `Demos/`, and External Bounce Folders over `HTTP 206 Partial Content`, rendering Retina `<canvas>` waveforms with interactive `@ MM:SS` feedback pins and Markdown checklist export.
3. **Multi-Root `kqueue` Watcher & Spotlight Discovery**: Recursive macOS `kqueue` watching for atomic Ableton `Cmd+S` `.als` saves (with safe `com.antigravity.ableton-manager.watcher` handoff) plus `mdfind` Spotlight `.als` discovery (`auto_track` vs. `prompt`).

---

## 2. Execution Wave DAG & Module Ownership

```mermaid
flowchart LR
    W0["Wave 0: Contracts & Config"] --> W1A["Wave 1A: SQLite WAL & json_sync"]
    W0 --> W1B["Wave 1B: SkillBridge & Bounces"]
    W0 --> W1C["Wave 1C: HTTP 206, Waveform & Cocoa"]
    W1A --> W2A["Wave 2A: kqueue & Spotlight"]
    W1B --> W2A
    W1A --> W2B["Wave 2B: AppBackend RPC Mixins"]
    W1B --> W2B
    W1C --> W2B
    W2A --> W3["Wave 3: Dark Studio CSS & ES Modules"]
    W2B --> W3
    W3 --> W4["Wave 4: Mirror pytest + .app Packaging"]
```

| Wave | Layer | Owned Modules |
| :--- | :--- | :--- |
| **Wave 0** | Core Contracts & Config | `main.py`, `studio_vault/__init__.py`, `studio_vault/types.py`, `studio_vault/config/*` |
| **Wave 1A** | SQLite & Sync | `studio_vault/storage/{connection,migrations,projects,feedback,media,diagnostics,json_sync}.py` |
| **Wave 1B** | Ableton & Bounces | `studio_vault/core/{skill_bridge,scanner,bounce_indexer,git_timeline,doctor_service,lookup_service,demo_exporter}.py` |
| **Wave 1C** | Runtime & Audio | `studio_vault/{app,platform,bridge,server,waveform}.py` |
| **Wave 2A** | OS Watchers | `studio_vault/core/{watcher_hub,spotlight_discovery}.py` |
| **Wave 2B** | RPC Dispatch | `studio_vault/backend/{__init__,projects_api,feedback_api,player_api,git_api,watcher_api,settings_api}.py` |
| **Wave 3** | Web UI & Player | `studio_vault/web/index.html`, `studio_vault/web/app.css`, `studio_vault/web/css/*.css`, `studio_vault/web/js/*.js` |
| **Wave 4** | QA & macOS Bundle | `tests/*`, `packaging/*`, `Start Studio Vault.command`, `build_mac_app.sh`, `README.md`, `docs/plans/*` |

---

## 3. Locked Architectural Decisions

- **Standalone Identity**: Bundle ID `com.studiovault.app`, header `X-Vault-Token`, env prefix `STUDIO_VAULT_*`, dark studio palette (`--bg: #0e0f11`, `--panel: #16181c`, `--accent: #00d6b4`).
- **Backwards-Compatible `project.json`**: Notes and `@ MM:SS` markers live in top-level `"notes"` and `"feedback_markers"` arrays inside `project.json` without breaking `ableton-manager` CLI workflows.
- **Half-Screen Split-View Resilience**: Grid clamping (`minmax(0, 1fr)`, `max-width: 100vw`, `min-width: 0`) and `@media (max-width: 920px)` / `@media (max-width: 700px)` breakpoints prevent horizontal overflow down to `680px`.
- **Portable Apple Silicon Packaging**: Built on `/usr/bin/python3` (`pywebview` Cocoa) and gated by an `otool -L` check rejecting `/opt/homebrew` or `/usr/local/Cellar` linkage.

---

## 4. Plan Registry & Archive Links

- Lazy-loaded plan index: [docs/plans/index.md](./docs/plans/index.md)
- Detailed architecture specification: [docs/plans/archive/01_initial_studio_vault_architecture.md](./docs/plans/archive/01_initial_studio_vault_architecture.md)
