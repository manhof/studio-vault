# Studio Vault `v0.2.0` — Readability Scaling, Custom Themes & Latest-Change Spotlight

## 1. Upgrade Goals

1. **Larger Default Readability & Customizable UI Scaling (`12px`–`22px`)**:
   - Raised default base font size to `16px` (`--base-font-px: 16`, `--ui-scale: calc(var(--base-font-px) / 16)`) and replaced all fixed `10px`–`18px` declarations across CSS modules with proportional `--fs-xs`..`--fs-xl` variables.
   - Scaled Kanban column widths and slide-over drawers proportionally while preserving half-screen Split-View clamping (`minmax(0, 1fr)`, `max-width: 100vw`).
   - Added live `Aa Appearance` slider + size pills + `⌘+` / `⌘-` / `⌘0` keyboard zoom shortcuts.

2. **High-Contrast Legibility + Theme Presets + Custom Color Pickers**:
   - Upgraded `:root` default to **High-Contrast Dark** (`#10141b` / `#181f2a` / `#222b3a` surfaces, `#47566f` borders, `#f8fafc` / `#e2e8f0` / `#b4c0d4` text, `#38bdf8` sky-cyan accent).
   - Added **Daylight Studio (Light)**, **Warm Console (Amber)**, and **Midnight Teal** presets alongside `<input type="color">` pickers for core UI tokens and all 10 lifecycle status colors, with WCAG relative luminance `--on-accent` calculation and live `<canvas>` waveform repainting via `clearCssTokenCache()` + `theme:changed`.

3. **At-a-Glance "Latest Change" Spotlight**:
   - Added `studio_vault/core/activity_summary.py` (`build_latest_change`, `summarize_row_last_change`) synthesizing the newest studio activity across Ableton `.als` commits, `project.json` `history[]` `als_changes`, `@ MM:SS` feedback markers, session notes, status updates, and bounces—while preserving secondary visibility of the latest musical `.als` delta (`last_als_summary` + `last_als_commit`).
   - Pinned `#proj-latest-change` at the top of `#project-drawer` with a one-click **`View Diff →`** jump to the Git diff inspector, plus `Latest:` previews on Kanban cards and a sortable `Last Changed` column in the Studio Table.
