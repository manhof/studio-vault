# Archive `11` — Local Read-Only `/v1` REST API & `v1.0.0` Release

- **Version**: `1.0.0` (`com.studiovault.app`)
- **Modules**: `studio_vault/{local_api,local_api_runtime}.py`, `studio_vault/core/{readonly_api,readonly_helpers,openapi_schema}.py`, `studio_vault/web/js/local_api_ui.js`

## Architectural Contract
1. **Three-Layer Read-Only Enforcement**:
   - **HTTP Transport**: Dedicated `127.0.0.1:48770` server implements `GET` & `HEAD` only (`405 Method Not Allowed` with `Allow: GET, HEAD` on `POST`/`PUT`/`PATCH`/`DELETE`/`OPTIONS`).
   - **Query Isolation**: `ReadOnlyVaultService` calls non-persisting `DoctorService(..., persist=False, allow_refresh=False)` and `GitTimelineService.list_commits(..., persist_cache=False)`, computes uncached PCM peaks in memory, and never exposes raw `/audio/...` streaming.
   - **SQLite Engine**: `StudioStorage(db_path, read_only=True)` applies `PRAGMA query_only = ON;` and rejects all `transaction()` write attempts.
2. **Loopback Security & Optional Keychain Auth**:
   - Blocks non-loopback `Host` headers (`403`) and browser cross-origin probes (`Origin` / `Sec-Fetch-Site` -> `403`, zero CORS headers).
   - Open on `127.0.0.1` by default, with an optional **Require Bearer API Token** toggle stored strictly in macOS Keychain (`com.studiovault.app.catalog` / `local_api_token`).
3. **Discovery & Headless Mode**:
   - Writes `~/Library/Application Support/Studio Vault/local_api.json` (`0o600`, zero secrets).
   - Supports foreground headless serving via `python main.py --api-only [--port 48770]`.
