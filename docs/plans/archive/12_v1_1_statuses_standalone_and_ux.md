# Archive 12 — Studio Vault `v1.1.0`: Songstats Fix, Custom Statuses, Plain-English UX & Standalone Engine

## Summary
- **Songstats Dual Connection**: Added RFC 8707 `resource` on `/oauth/token` + token refresh in `songstats_mcp.py`, stopped Enterprise API keys from shadowing `/mcp` OAuth tokens, and added `SongstatsRestClient` + unified routing (`songstats_rest.py`, `songstats_connection_info`).
- **Customizable Workflow Statuses & Colors**: Added `studio_vault/config/statuses.py`, `AppSettings.status_lifecycle`, dynamic `unsigned`/`signed`/`archived` role enforcement across dates/demos/`/v1/taxonomy`, `status_delete_reassign` RPC, and interactive `status_editor_ui.js`.
- **100% Standalone Engine**: Added native `.als` XML snapshot & musical diffing, `.als` save auto-commits, and binary-plist macOS Finder color tagging (`studio_vault/core/als_standalone.py`, `skill_bridge.py`, `git_timeline.py`), hiding external CLI LaunchAgent cards unless installed.
- **Plain-English UX, 4-Card Hub, Settings Tabs & `?` Tooltips**: Split **Share Unsigned Demos** and **Find Release Info & Links** into separate Home cards (`index.html`, `hub_and_board.css`), separated Settings into **General | Advanced** tabs (`settings_and_logs.js`), and rewrote/expanded all 30 `help_tooltips` for non-technical users.
