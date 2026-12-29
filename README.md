<div align="center">

# MULTI_DOWNLOADER

**One unified downloader for videos, galleries, cloud shares, Telegram chats, and web pages.**

Combines [**yt-dlp**](https://github.com/yt-dlp/yt-dlp), [**gallery-dl**](https://github.com/mikf/gallery-dl), [**terabox-dl**](https://github.com/alphaq0099/Terabox-DL), [**telegram-dl**](https://github.com/alphaq0099/Telegram-dl), [**cyberdrop-dl**](https://github.com/Cyberdrop-DL/cyberdrop-dl), and **anypic-dl** behind a smart router, automatic failover, and a shared SQLite deduplication archive.

![Version](https://img.shields.io/badge/version-4.9.0-7c3aed?style=flat-square)
![Python](https://img.shields.io/badge/python-3.10%2B-3776ab?style=flat-square&logo=python&logoColor=white)
![Platforms](https://img.shields.io/badge/platforms-Windows%20%7C%20Linux%20%7C%20macOS-1f2937?style=flat-square)
![Interfaces](https://img.shields.io/badge/UI-TUI%20%7C%20GUI%20%7C%20CLI-059669?style=flat-square)
![License](https://img.shields.io/badge/license-MIT-blue?style=flat-square)

[Features](#-features-at-a-glance) · [Engines](#-supported-media--engines) · [Install](#-installation) · [Terminal UI](#-terminal-ui-multi-dl-tui) · [CLI](#-direct-downloads-cli) · [Config](#%EF%B8%8F-configuration--authentication) · [Roadmap](ROADMAP.md)

<br>

![MULTI_DOWNLOADER Terminal UI](assets/terminal_preview.png)

</div>

---

## ✨ Features at a Glance

| Capability | Details |
| :--- | :--- |
| **6 Engines, 1 Interface** | Video streams, audio tracks, image galleries, cloud archives, Telegram chats, and generic web pages handled under one roof. |
| **Smart Auto-Routing** | Paste any link — domains are inspected and dispatched to the best matching engine automatically. |
| **Automatic Failover** | If a primary extractor fails, the link falls back to secondary engines without manual intervention. |
| **3 Interfaces (TUI / GUI / CLI)** | Full tabbed [Textual](https://textual.textualize.io/) Terminal UI, [Flet](https://flet.dev/) Desktop GUI, and a scriptable CLI / interactive shell. |
| **Clipboard Auto-Watcher** | Copy any supported link anywhere and `watch` captures and downloads it in the background with optional chimes. |
| **Unified SQLite Archive** | Deduplicates every completed transfer in `data/archive.db` — plus per-file tracking via `download_files`. |
| **Priority Queue & Limits** | Persistent queue (`data/queue.json`) with priority ordering, per-engine/per-domain concurrency limits, and safe resume. |
| **Isolated Config Sandboxes** | Each backend keeps its own configuration profile so nothing collides with global system tools. |

---

## 🚀 Supported Media & Engines

| Engine | Platforms & Media Types | Highlights |
| :--- | :--- | :--- |
| **`yt-dlp`** | YouTube, Twitch, TikTok, Vimeo, X/Twitter, SoundCloud, Reddit, 1000+ streaming sites | 4K/8K stream merging, PO-token sidecar, browser cookies, subtitles |
| **`gallery-dl`** | Imgur, Reddit, X/Twitter, Instagram, Pixiv, Danbooru, ArtStation, Flickr, DeviantArt, 300+ boards | Fast batch downloads, album metadata, custom naming |
| **`terabox-dl`** | TeraBox shares (`terabox.com`, `1024tera.com`, `teraboxlink.com`, `mirrobox.com`, etc.) | Direct link extraction, chunked streaming, HTTP Range resume |
| **`telegram-dl`** | Public/private channels, groups, and topic forums (`t.me/...`) | Native Telethon MTProto client, login wizard, session reuse |
| **`cyberdrop-dl`** | Bunkr, Pixeldrain, Catbox, Gofile, Saint.to, Mega.nz, Google Drive folders, Yandex Disk, lockers | Multi-threaded crawling, sandboxed config, auto-retry |
| **`anypic-dl`** | Image-bearing webpages, blogs, and direct picture URLs with no dedicated extractor | Static/dynamic discovery; system Edge/Chrome fallback; optional `moli` / `camoufox` / `scrapling` browser engines |

> **Routing note:** Bare homepages (`https://site/`) go to `yt-dlp`'s generic extractor by default. Set `"claim_homepages": true` in `configs/anypic-dl.json` to let `anypic-dl` scrape homepages. Direct image links always route to `anypic-dl`.
>
> **Archive note:** Multi-image `anypic-dl` pages are stored as one container row (`<slug> (N files)`) and also write additive child rows in `download_files`. Inspect per-file entries with:
> ```bash
> python multi-dl.py archive --files [page-url]
> ```
>
> **Browser fallback:** Playwright is included in `requirements.txt`. On Windows it drives installed **Edge** (`browser_channel: auto`) with zero extra downloads, falling back to Chrome then bundled Chromium. Configure `browser_engine` (`auto`, `moli`, `camoufox`, `scrapling`) and `browser_channel` in `configs/anypic-dl.json`.

---

## 📋 Prerequisites

| Requirement | Notes |
| :--- | :--- |
| **Python 3.10+** | Check with `python --version`. |
| **FFmpeg** *(required for video/audio merging)* | `winget install Gyan.FFmpeg` · `choco install ffmpeg` · `brew install ffmpeg` · `sudo apt install ffmpeg` |
| **Node.js** *(optional, recommended)* | Enables the local YouTube PO-token sidecar (`winget install OpenJS.NodeJS` or [nodejs.org](https://nodejs.org/)). |

---

## 📥 Installation

```bash
# 1. Clone the repository
git clone https://github.com/alphaq0099/multi-dl.git
cd multi-dl

# 2. Create and activate a virtual environment
python -m venv .venv
.\.venv\Scripts\Activate.ps1      # Windows (PowerShell)
# source .venv/bin/activate       # Linux / macOS

# 3. Install dependencies and register the global `multi-dl` command
pip install -e .                  # Installs dependencies + `multi-dl` on PATH (core + TUI)
# pip install -e ".[gui]"         # Optional: include the Flet desktop GUI
# uv tool install -e .            # Alternative isolated install with uv

# 4. Verify from any directory
multi-dl --version
```

> **Tip:** Editable install (`-e .`) is recommended because `config.json`, `data/`, `configs/`, `downloads/`, and in-app `Update engines` (`pip install --upgrade` / `git pull`) all run directly against this checkout. If you prefer not to install the package, you can still run `python multi-dl.py ...` (or `pip install -r requirements.txt`).

---

## 🎮 Usage

Once installed, run `multi-dl` from **any directory** (every command below also works with `python multi-dl.py`).

### 🖥️ Terminal UI (`multi-dl tui`)

A tabbed Textual interface: **Add Links · Downloads · Queue · Failed · Archived · Settings** (with logs behind `Ctrl+L`).

```bash
multi-dl tui          # Launch the TUI
multi-dl tui --demo   # Preview with fake cards & throw-away state
```

**Highlights**
- **Fast Link Pasting:** Paste space- or line-separated URLs and press **Enter** (or click **Download**) to queue and start immediately. **Right-click** pastes a link and automatically moves the cursor to the next line for rapid multi-link pasting; **Ctrl+V** pastes as-is; **Ctrl+J** inserts a newline.
- **Dynamic Status Bar:** Shows only what's relevant on a single non-wrapping line:
  - Idle: `Idle` (or `Idle · 1 Queue · 5 Failed` when counts are non-zero)
  - Downloading: `3 Downloading · 5 Queue · 2 Failed · 2.1 MB/s`
  - Updating engines: `Updating: yt-dlp · checking… (2/7)` (never reports `Idle` while updating)
- **Live Controls & Filters:** Non-blocking input lets you add links while downloads run. **Save For Later** writes named lists to `data/saves/`; **Load Save** in Queue loads them back. **Filter** opens link-aware options (audio/video/images, max resolution, force, no-archive). **x** stops only the selected download card (moving it to Failed so Retry resumes from the partial file).
- **Compact Settings & Safe Engine Updates:** Related settings share horizontal rows (`Concurrent downloads` / `Min free space`, `Completion chime` / `Notification duration`, `Engine settings` / `Update engines`). **Update engines** upgrades all backends in the background with live status-bar progress and a summary toast — and a **mutual-exclusion safety gate** prevents engine updates while downloads are active (and vice versa).
- **Paged Archive & Better Diagnostics:** Archived loads 50 newest entries and appends 50 more as you scroll; search pages the same way. View-only Yandex Disk folders are reported clearly instead of being retried through `yt-dlp`.

| Key | Action |
| :--- | :--- |
| `Ctrl+1` … `Ctrl+6` | Switch tabs |
| `a` | Focus the Add Links input |
| `s` | Stop the active batch (interrupted items are re-queued) |
| `x` / `Del` | Stop the selected download card only |
| `r` | Retry failed items |
| `Ctrl+W` | Toggle clipboard watch (off by default) |
| `Ctrl+L` | Open the logs panel |
| `Ctrl+P` | Command palette |
| `Ctrl+Q` | Quit (queue survives) |

#### Screenshots

| **Add Links** | **Downloads** |
| :---: | :---: |
| ![Add Links tab with SFW links, Filter, and Save For Later](assets/tui-add-links.png) | ![Downloads tab with live progress cards](assets/tui-downloads.png) |
| **Queue** | **Failed** |
| ![Queue table with engine colors and priority arrows](assets/tui-queue.png) | ![Failed table with reasons and retry actions](assets/tui-failed.png) |
| **Archived** | **Settings** |
| ![Archived table with paging and search](assets/tui-archived.png) | ![Settings with paired rows, sticky footer, and engine controls](assets/tui-settings.png) |

---

### ⚡ Direct Downloads (CLI)

```bash
multi-dl "https://www.youtube.com/watch?v=dQw4w9WgXcQ"   # Video / audio stream
multi-dl "https://imgur.com/a/sample_album"              # Image gallery
multi-dl "https://terabox.com/s/1abcdef..."              # TeraBox share
multi-dl "https://t.me/channel_name/123"                 # Telegram post/media
multi-dl "URL_1" "URL_2" "URL_3" -c 4                    # Multiple links, 4 workers
multi-dl links.txt -c 4                                  # Batch from text file
multi-dl watch                                           # Clipboard auto-watcher
```

> **Default interface:** `multi-dl default tui` or `multi-dl default cli` sets what bare `multi-dl` launches (stored in `config.json` as `general.default_interface`). Run `multi-dl default` to inspect the current value.

### 🪟 Desktop GUI (Flet)

```powershell
.\multi-dl-gui.bat     # Windows launcher
# or
python multi-dl-gui.py
```

Includes live link analysis, quality preset filters (Extract MP3, Video Only, Images Only), progress cards with ETA, searchable SQLite archive, and one-click clipboard monitoring.

### 💬 Interactive Shell

Run `python multi-dl.py` with no URL arguments to open the prompt (when default interface is `cli`):

`watch` · `retry` · `open` · `archive` · `queue` · `config` · `update` · `help` · `exit`

---

## ⚙️ Configuration & Authentication

### Central Settings (`config.json`)

```bash
python multi-dl.py config                                 # View all settings
python multi-dl.py config set download_dir "D:/Downloads" # Change download root
python multi-dl.py config set concurrent_downloads 4      # Change worker pool size
python multi-dl.py config set organize_by_site true       # Toggle per-site folders
```

| Setting | Default | Description |
| :--- | :--- | :--- |
| `download_dir` | `"downloads"` | Root folder for all downloaded media |
| `organize_by_backend` | `true` | Group files under `downloads/<engine>/` |
| `organize_by_site` | `true` | Group files under `downloads/<engine>/<site>/` |
| `concurrent_downloads` | `3` | Maximum simultaneous worker streams |
| `min_free_space_mb` | `500` | Stop before starting if free disk space is lower (`0` disables) |
| `notification_timeout` | `4` | Toast duration in seconds (`1`–`60`) |
| `allow_private_hosts` | `false` | Allow loopback/LAN/private URLs (blocked by default) |
| `archive_enabled` | `true` | Enable SQLite deduplication archive |

<details>
<summary><b>Queue Management, Auth Wizard, Cookies, Proxy, Archive & Updates</b></summary>

#### Queue Management (`data/queue.json`)
```bash
python multi-dl.py queue add links.txt
python multi-dl.py queue add "https://..." -p 10
python multi-dl.py queue list
python multi-dl.py queue start -c 5
python multi-dl.py queue retry
python multi-dl.py queue clear --status completed
```

#### Authentication Wizard
```bash
python multi-dl.py auth            # Interactive menu
python multi-dl.py auth telegram   # Configure api_id, api_hash, phone & 2FA session
python multi-dl.py auth terabox    # Configure ndus cookie
```

#### Browser Cookies
```bash
python multi-dl.py "https://www.youtube.com/watch?v=..." --cookies-from-browser firefox
python multi-dl.py "https://example.com/media" --cookies "cookies.txt"
```

#### Network Proxy
```bash
python multi-dl.py proxy set "socks5://127.0.0.1:1080"
python multi-dl.py proxy set "http://user:password@proxy.example.com:8080"
python multi-dl.py proxy test
python multi-dl.py proxy off
```

#### Deduplication Archive (`data/archive.db`)
```bash
python multi-dl.py archive --stats
python multi-dl.py archive --list --limit 25
python multi-dl.py archive --search "nature timelapse"
python multi-dl.py archive --files [page-url]
python multi-dl.py "https://example.com/video.mp4" --force
python multi-dl.py "https://example.com/video.mp4" --no-archive
```

#### Updating Engines
```bash
python multi-dl.py update
python multi-dl.py update yt-dlp
python multi-dl.py update gallery-dl
```

</details>

---

## 📖 Command Reference

| Command / Option | Description |
| :--- | :--- |
| `python multi-dl.py "<URL>"` | Download a single URL with automatic engine routing |
| `python multi-dl.py <file.txt>` | Immediately download all links from a text file |
| `-c <N>` | Set concurrent download slots (e.g. `-c 4`) |
| `-f "<format>"` | Custom format string for `yt-dlp` |
| `-o "<dir>"` | Override output directory for the current transfer |
| `--backend <name>` | Force engine (`yt-dlp`, `gallery-dl`, `terabox-dl`, `telegram-dl`, `cyberdrop-dl`, `anypic-dl`) |
| `--force` | Force download even if already archived or on disk |
| `--no-archive` | Skip reading/writing the SQLite archive |
| `watch` | Start real-time clipboard monitor |
| `retry` | Re-queue and retry all failed links from the previous run |
| `queue start / add / list` | Manage persistent queue in `data/queue.json` |
| `archive [--stats / --files]` | Inspect SQLite archive metrics, history, and container child files |
| `auth [service]` | Launch interactive credential wizard |
| `update [engine]` | Check and upgrade download engines |
| `proxy [set / test / off]` | Manage HTTP/SOCKS5 proxy configuration |
| `route "<URL>"` | Preview which engine will handle a URL |
| `tui [--demo]` | Launch the Textual Terminal UI |
| `python multi-dl-gui.py` | Launch the Flet desktop GUI |

---

## 📁 Output Directory Structure

```text
downloads/
├── yt-dlp/
│   └── youtube/
│       └── Milky_Way_4K.mp4
├── gallery-dl/
│   └── imgur/
│       └── landscape_01.png
├── terabox-dl/
│   └── terabox/
│       └── Design_Assets_Master.zip
└── telegram-dl/
    └── tech_digest/
        └── document.pdf
```

---

## 🤝 Upstream Projects & Credits

- [**yt-dlp**](https://github.com/yt-dlp/yt-dlp) — Video & audio extraction framework
- [**gallery-dl**](https://github.com/mikf/gallery-dl) — Image board & gallery crawler
- [**Telethon**](https://github.com/LonamiWebs/Telethon) — Pure Python MTProto client for Telegram
- [**Terabox-DL**](https://github.com/alphaq0099/Terabox-DL) — TeraBox extractor & chunked streamer
- [**cyberdrop-dl**](https://github.com/Cyberdrop-DL/cyberdrop-dl) — File locker & forum media crawler
- [**Textual**](https://textual.textualize.io/) — Terminal UI framework
- [**Flet**](https://flet.dev/) — Flutter-based desktop GUI framework
- [**FFmpeg**](https://ffmpeg.org/) — Multimedia processing & stream muxing

---

## 📄 License

Licensed under the [MIT License](LICENSE).
