# Archive `03` — Multi-Select Filters, Credit Normalization & Direct `.als` Launch (`v0.3.0`)

## Summary of Delivered Capabilities

1. **Multi-Select Facet Filtering (`multiselect.js`, `filters.js`, `filters_and_chips.css`)**:
   - Replaced single-choice `<select>` dropdowns with accessible multi-select checkbox popovers (`All Statuses`, `All Types`, `All Collaborators`) supporting live contextual project counts, `Select All` / `Clear`, inline collaborator substring search, `Match: Any | All` mode toggle, `Solo (No Collaborators)` filter, removable active-filter pills, and side-by-side filtered Kanban columns.
2. **Deterministic Credit & Collaborator Engine (`credit_normalizer.py`, `projects.py`, `projects_api.py`)**:
   - Runtime Zero-PII `primary_artist` auto-seeding from indexed remixer/artist frequency (configurable in Settings).
   - Strips misparsed `<BPM>` / `<Key>` prefixes from sketch folder `artist` and `title` fields while backfilling `bpm`, `scale`, and `camelot`.
   - Inherits `<Song_Folder>` sibling credits across multi-project folders, splits compound co-producer strings containing `primary_artist` without splitting band names, normalizes inverted `featured_artists` and bootleg/remix `remixer` roles, and builds a clean `collaborator_pool` free of `primary_artist`, numeric BPMs, `project_type` strings, and bootleg original vocalists.
   - Includes `repair_library_credits(dry_run=True|False)` RPC + Settings preview modal to optionally sync normalized credits back to `project.json` Git repositories.
3. **1-Click Direct `.als` Launch (`board.js`, `app.js`, `resolve_project_als_path`)**:
   - Added `.als` / `Open .als` launch buttons directly on Kanban cards, Studio Table rows, and Open Feedback items (`ev.stopPropagation()`), backed by `open_project_als` with fallback resolution across `als_file`, `als_versions`, and newest non-backup `.als` on disk.
