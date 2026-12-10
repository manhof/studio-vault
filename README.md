# Studio Vault (`v1.4.1`)

**Version**: `1.4.1` · **Platform**: macOS 13+ (Apple Silicon & Intel) · **License**: [MIT](./LICENSE)

**Studio Vault** is a free, standalone Mac app made for **Ableton Live** producers and DJs. It keeps all of your songs, mixes, studio bounces, mix notes, and release links organized in one visual workspace — right on your Mac, with no cloud account or subscription required.

> **New to Studio Vault?** Open the app and click **`?`** in the top-right corner for the built-in searchable **User Guide** (including a 30-second TL;DR and an ELI5 explanation of Local-First & Local Access), or read the printable [Studio-Vault-User-Guide.pdf](./docs/Studio-Vault-User-Guide.pdf).

---

## What Studio Vault Does for You

### 01 / Your Tracks (Board, List & Waveform Player)
- **Visual Song Board & List**: See every song organized by stage (from early *Spark* ideas and *WIPs* to *Ready to Send*, *Signed / Unreleased*, and *Signed / Released*), or view everything in a sortable table.
- **Built-In Bounce Player & Mix Notes**: Click any song to listen to your latest WAV, AIFF, FLAC, or MP3 bounce on a smooth waveform player. Press `M` (or click the waveform) to leave timestamped notes like `@ 01:24 — bring vocal up 1 dB` and check them off as you finish your mix.
- **Alternate Mix Cuts in One Place**: Keep *Original Mix*, *Extended Mix*, *Radio Edit*, *Dub*, or *Instrumental* Ableton files neatly grouped under a single song card and open any version in Ableton Live with one click.
- **Project Health Check**: Quickly check whether all audio samples and AU / VST3 / VST plugins used in a song are installed on your Mac before opening or sharing a project.

### 02 / Studio Folders & Automatic Backups
- **Automatic Save History & Named Versions**: Tell Studio Vault where your Ableton folders live. Every time you press **Save** in Ableton Live, Studio Vault quietly saves a restore point in the background — and you can give any saved version a simple name (like *Before vocal rewrite* or *Best drop*) to jump back safely anytime.
- **Plain-English Version Comparison**: Compare any two saved versions of your Ableton song without even opening Live — see what changed in plain English (BPM, musical key, added/removed plugins, volume sliders, clips, or automation).
- **New Song Inbox**: Finds loose Ableton `.als` projects on your Mac so you can track them or organize them into your main studio folder whenever you're ready.

### 03 / Share Demos & Signed Promos
- **One-Click Clean Sharing Folders**: Copy the newest audio bounce for your **Unsigned Demos** (`~/Downloads/Studio Vault Demos`) or **Signed / Unreleased Promos** (`~/Downloads/Studio Vault Promos`) into a clean folder ready to send to labels, collaborators, or DJs.
- **Zero Extra Hard-Drive Bloat**: On modern Macs (APFS), copying bounces into your sharing folder takes almost zero extra disk space and leaves your original project folders untouched.

### 04 / Find Release Info & Store Links
- **Auto-Fill Artwork, Dates & Links**: Automatically search public music stores (Spotify, Apple Music, Beatport, Traxsource, Bandcamp, SoundCloud, Deezer, Discogs, MusicBrainz, and Songlink) plus optional **Songstats** to fill in cover art, record labels, ISRCs, release dates, and fan links for your released tracks.

### Custom Workflow Stages & Finder Folder Colors
- **Make the Stages Yours**: Rename, reorder, add, or remove workflow stages in **Settings → General**, and pick how each stage behaves (*Unsigned / In Progress*, *Signed / Unreleased*, *Signed / Released*, or *Archived / Other*).
- **Automatic Mac Finder Color Tags**: Every stage uses one of macOS Finder's **7 official folder tag colors** (*Blue, Yellow, Orange, Green, Purple, Gray, Red*) and automatically color-tags your song and Ableton project folders in Finder so they are easy to spot at a glance.
- **Comfortable Reading & Themes**: Switch between Dark, Light, Warm Console, and Midnight Teal themes, and scale text size live (`⌘+` / `⌘-` / `⌘0`).

---

## Getting Started in 3 Easy Steps

1. **Open Studio Vault**:
   - If you downloaded a release archive, unzip it and drag **`Studio Vault.app`** into `/Applications`, then open it.
   - If you downloaded the source code, double-click **`Start Studio Vault.command`** in Finder (it sets itself up automatically on your Mac).
2. **Add Your Ableton Folder**:
   - On the Home Screen, click **Add Music Folder** (under *02 / Studio Folders & Auto-Backup*) and choose the folder where you keep your Ableton projects.
3. **Explore & Play**:
   - Click **Open Board** to see your tracks, play bounces, drop mix notes, or customize your stages in **Settings**. Anytime you're unsure what something does, hover or click the **`?`** icon next to it for a simple explanation.

---

## Handy Keyboard Shortcuts

| Key | What It Does |
| :--- | :--- |
| `Space` | Play or pause the current bounce |
| `Left` / `Right` | Jump back or forward `5s` (hold `Shift` for `15s`) |
| `M` | Drop a timestamped mix note (`@ MM:SS`) where the song is playing |
| `Z` | Undo your last track stage move |
| `/` | Jump straight to the search box |
| `1` / `2` / `3` | Switch between **Board**, **List**, and **Mix Notes** views |
| `⌘+` / `⌘-` / `⌘0` | Make text larger, smaller, or reset to default size |
| `H` or `?` | Show all keyboard shortcuts |
| `Esc` | Close the open menu, popup, or side panel |

---

## Privacy & Where Your Files Stay

- **Local-First & Zero Telemetry**: Zero telemetry, zero analytics, and zero cloud accounts required. Studio Vault never uploads your music, project files, or mix notes to an external server. A small `project.json` summary lives inside each project folder alongside a fast local index in `~/Library/Application Support/Studio Vault/`.
- **Strictly User-Triggered Network Features**: Outbound HTTPS requests occur only when you explicitly invoke optional features (catalog/store metadata lookup, cover art fetch, Songstats connection, or checking GitHub Releases for app updates). The optional Local Read-Only API binds exclusively to loopback (`127.0.0.1`).
- **Mac Keychain Protection**: Optional logins or API keys for Spotify, Songlink, or Songstats are stored strictly inside macOS's built-in **Keychain** (`com.studiovault.app.catalog`) — never in plain-text files.

---

## For Developers & Power Users

### Run from Terminal or Browser Dev Mode
```zsh
cd studio-vault
./Start\ Studio\ Vault.command               # Launch native macOS window
.venv/bin/python main.py --dev --port 8770   # Run local browser dev server
```

### Build Standalone `Studio Vault.app` & Run Tests
```zsh
/usr/bin/python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest                             # Run automated test suite
./build_mac_app.sh --skip-dmg                # Build & update /Applications/Studio Vault.app (cleans old DMGs/ZIPs)
./build_mac_app.sh                           # Full build (.app + .zip + .dmg) & update /Applications
./scripts/install_latest_app.sh --pin-dock   # Pin /Applications/Studio Vault.app to your Dock (always launches latest)
```

### Optional Local Read-Only API (`/v1`)
Other local tools on your Mac can read your catalog safely via `GET http://127.0.0.1:48770/v1` while Studio Vault is open (or headlessly via `.venv/bin/python main.py --api-only --port 48770`). Manage port and optional Bearer token settings under **Settings → Advanced**.

```zsh
curl -s http://127.0.0.1:48770/v1/health | python3 -m json.tool
curl -s "http://127.0.0.1:48770/v1/projects?limit=25"
```

### Architecture Reference
- Master architecture & roadmap: [PLAN.md](./PLAN.md) · Stage archive: [docs/plans/index.md](./docs/plans/index.md)

---

## Trademarks & Non-Affiliation

Studio Vault is an independent open-source project and is not affiliated with, endorsed by, or sponsored by Ableton AG, Apple Inc., Spotify, SoundCloud, Bandcamp, Beatport, Traxsource, Songstats, or any other linked music platform. All trademarks are the property of their respective owners.

## License

Released under the [MIT License](./LICENSE). See [THIRD_PARTY_LICENSES.txt](./THIRD_PARTY_LICENSES.txt) for bundled open-source package notices.
