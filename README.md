# Library Shelf (`wwang.library-shelf`)

Public library bar widget and popup panel for Omarchy: track checkouts, hold pickup deadlines, queue positions, renewals, and Libby availability with zero extra dependencies.

[Omarchy Plugins](https://plugins.omarchy.org/plugin.html?id=wwang.library-shelf) · [Notes](https://wwang.tech/writing/library-shelf/)

![Library Shelf preview](preview.png)

*Left: active pickups, due-soon renewals, consolidated library trip alerts, and hold queue changes. Right: live availability across multiple libraries, Libby wait times, and reading topics.*

## Features

- **Any BiblioCommons or Vega Discover Library Worldwide**: Add any `*.bibliocommons.com` or Vega Discover (`*.iiivega.com` or custom library catalog domain) library by URL or subdomain slug (for example `seattle.bibliocommons.com`, `tpl`, or `catalog.examplelibrary.org`). Platform, display name, pickup branches, and OverDrive/Libby catalog keys are detected automatically.
- **Loans, Pickups & Trip Alerts**: Tracks active checkouts, hold pickup deadlines (`pickupByDate`), hold queue positions and movement (`Queue #4 (↑3)`), and same-library trip summaries (`1 ready · 1 due soon`), with single-item `Renew`, batch `Renew due soon`, `Place hold`, and `Cancel` hold.
- **Cross-Library & Libby Discovery**: Search across all added libraries and their OverDrive/Libby catalogs concurrently to compare physical copies, call numbers, and digital wait times, or click a Goodreads pick or custom reading topic chip.
- **Goodreads Integration**: Import a `goodreads_library_export.csv` export (recommended), or optionally sync visible Featured and Currently Reading shelves from a public Goodreads profile ID/URL.
- **Manual / Libby Quick Track**: Add manual due-date or pickup reminders with `+7d`, `+14d`, and `+21d` shortcuts.
- **Desktop Due-Date Reminders**: Deduplicated notifications via `omarchy-notification-send` for holds ready for pickup and upcoming/overdue returns.

## Requirements

Zero extra packages beyond stock Omarchy: the helper uses only the Python 3 standard library and `secret-tool` (`libsecret` / `gnome-keyring`, preinstalled on Omarchy; `python-keyring` is used automatically as a fallback if installed).

## Installation

```bash
omarchy plugin add https://github.com/tianshanghong/omarchy-library-shelf.git --enable
```

Or validate and enable locally from `~/.config/omarchy/plugins/wwang.library-shelf`:

```bash
omarchy plugin validate ~/.config/omarchy/plugins/wwang.library-shelf
omarchy-shell shell rescanPlugins
omarchy plugin enable wwang.library-shelf --section centerEnd --after omarchy.weather
```

## Removal

```bash
omarchy plugin remove wwang.library-shelf
```

Optionally remove cached local state (`~/.local/share/omarchy-library-shelf`) and stored library card credentials from your keyring (`secret-tool clear service omarchy.wwang.library-shelf username <provider>:<slug>`, or click **Disconnect** inside **Accounts** before removing the plugin).

## Security & Privacy

- **System Keyring**: Library card numbers and PINs are passed over `stdin` (never argv or shell commands) and stored exclusively in your desktop keyring (`omarchy.wwang.library-shelf` via `secret-tool`), never in `shell.json`, `state.json`, or logs. Local state files live outside the plugin folder under `~/.local/share/omarchy-library-shelf` with `0700`/`0600` permissions.
- **HTTPS Allowlist, DNS Rebinding Guard & Size Caps**: Network requests allow HTTPS only to `gateway.bibliocommons.com`, `*.bibliocommons.com`, `*.iiivega.com`, `thunder.api.overdrive.com`, `*.overdrive.com`, `libbyapp.com`, `www.goodreads.com`, and user-configured public catalog / SSO hosts (custom hosts are verified to resolve only to globally routable public IP addresses).
- **Plain-Text Rendering**: Untrusted book titles, authors, and branch labels are markup-neutralized and rendered with `Text.PlainText`.
- **Opt-In Background Sync**: Periodic background syncing runs only when enabled in **Accounts** and at least one library card is connected.

## Shortcuts & IPC

- Panel hotkeys: `1` (Shelf), `2` (Discover), `3` (Accounts), `r` (Sync), `Esc` (Close).
- Shell IPC:
  - `omarchy-shell wwang.library-shelf open`
  - `omarchy-shell wwang.library-shelf toggle`
  - `omarchy-shell wwang.library-shelf tab discover`
  - `omarchy-shell wwang.library-shelf refresh`
  - `omarchy-shell wwang.library-shelf status`

## Tests

```bash
omarchy plugin validate ~/.config/omarchy/plugins/wwang.library-shelf
python3 -B -m unittest discover -s ~/.config/omarchy/plugins/wwang.library-shelf/tests -p 'test_*.py' -v
python3 -B ~/.config/omarchy/plugins/wwang.library-shelf/tests/qml_logic.py
```
