# 🎵 Antrarr

**Music recommendations from your listening history, downloaded in lossless quality into your own Navidrome library.**

[![Release](https://img.shields.io/badge/release-v1.0.0-6c63ff.svg)](https://github.com/imyash0722/Antrarr/releases)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Python: 3.9+](https://img.shields.io/badge/Python-3.9%2B-blue.svg)](https://www.python.org/)
[![Audio: FLAC Level 8](https://img.shields.io/badge/Audio-FLAC%20Level%208%20Lossless-purple.svg)](#stage-3--flac-level-8-standardization)
[![Playlist: XSPF 1.0](https://img.shields.io/badge/Playlist-XSPF%201.0%20%2B%20M3U8-19b89e.svg)](#unified-playlist-architecture-xspf-10)
[![ListenBrainz](https://img.shields.io/badge/Discovery-ListenBrainz%20%2B%20Spotify-f5b642.svg)](#stage-1--listenbrainz-discovery--spotify-resolution)
[![CI](https://github.com/imyash0722/Antrarr/actions/workflows/ci.yml/badge.svg)](https://github.com/imyash0722/Antrarr/actions/workflows/ci.yml)

Antrarr is a self-hosted companion for [Navidrome](https://www.navidrome.org/). It shows you [ListenBrainz](https://listenbrainz.org/) recommendations, and when you approve a track it downloads it through [Antra](https://antra.hoshi.cfd), converts it to FLAC and adds it to the library and folder you chose.

![The Discover screen, shown with sample data](docs/discover.png)

## How it works

```mermaid
flowchart LR
    A[ListenBrainz<br>recommendations] --> B{You approve}
    B --> C[Antra<br>download]
    C --> D[FLAC level 8]
    D --> E[(Navidrome<br>library)]
```

1. **Discover:** open Antrarr, or **Discover (LB)** inside Navidrome, to see Weekly and Daily Jams, collaborative filtering recommendations, fresh releases and trending tracks.
2. **Approve:** pick a library and folder, then download one track or everything missing from a playlist. Nothing downloads until you click.
3. **Listen:** Antrarr downloads, converts, writes the playlist and asks Navidrome to rescan.

## Features

- **Fits into Navidrome:** sign in with your Navidrome account; each user only reaches their own libraries.
- **No double downloads:** tracks you own are marked **In Library**, and queued tracks aren't queued again.
- **Folder of your choice:** type a new folder name or pick an existing one.
- **Paste a link:** queue any Spotify or Apple Music track, album or playlist.
- **Lossless engine:** standardizes your existing files to FLAC level 8 and verifies the audio.
- **Portable playlists:** canonical XSPF with a synced M3U8 copy for Navidrome.

## Quick start

You need a Linux server with Navidrome, Python 3.9+, `ffmpeg`, `flac`, `sqlite`, an Antra account and, for personal recommendations, a ListenBrainz account. The Python packages are `aiohttp`, `requests` and `websockets` (14 or newer).

```bash
git clone https://github.com/imyash0722/Antrarr.git
cd Antrarr
sudo ./install.sh
```

The script installs the Python packages on Arch-based systems. On other systems, install them yourself for `/usr/bin/python3`.

Then:

1. Add your Antra credentials to `/etc/antrarr/config.json` and check the library paths under `flac.roots`.
2. Set up the [reverse proxy](#navidrome-reverse-proxy-integration-caddy).
3. Start the service:

```bash
sudo systemctl enable --now antrarr.service
curl http://127.0.0.1:4536/antrarr/health
```

4. Open `http://<your-server>:4533/antrarr/`, sign in and save your ListenBrainz username.

> [!WARNING]
> The FLAC engine **replaces files** in the watched libraries, including lossy ones such as MP3. Back up your music first, and preview the changes with `antrarr flac dry-run` before starting the service.

---

## The pipeline in detail

### Discovery and link resolution
- Each recording is matched to a Spotify link through ListenBrainz Labs, then MusicBrainz URL relations, then iTunes search (Apple Music).
- **Trending Now** works before you link a ListenBrainz account.

### Downloading
- Albums and large playlists are split into batches of at most 100 tracks.
- Progress is streamed live, and interrupted batches resume after a restart.
- Downloads are staged outside the folders Navidrome watches.

### Stage 3 — FLAC Level 8 Standardization
- Watches all configured roots **and** auto-discovers libraries from Navidrome's `library` table.
- Strictly lossless encoding rules:
  - `.flac` → `flac -8 --verify`, keeps strictly smaller output with matching PCM MD5.
  - Integer lossless (`.m4a` ALAC, `.wav`, `.aiff`, `.ape`, `.wv`, `.tta`, `.tak`, etc.) → exact `s16` or `s32` (24-bit) FLAC-8 verified by decoded PCM MD5 equality.
  - Float/lossy (`.mp3`, `.aac`, `.ogg`, `.opus`, `.wma`, `.ac3`, `.dts`, etc.) → **24-bit integer FLAC-8** so decoded samples are not truncated to 16-bit.
- Preserves embedded artwork (transcoding exotic image codecs like WebP/GIF to PNG), ReplayGain, and lyrics, adding `LYRICS`, `ISRC`, and `COMMENT` aliases when only `lyrics-*`, `TSRC`, or `comment-*` exist.
- Skips `.part`/`.tmp`/hidden transfers, `0`-byte stubs, and real-video containers.
- Snapshots and restores Navidrome `annotation` rows (play counts, ratings, starred) and manual `playlist_tracks` when extensions change.
- Automatically pauses heavy background scans while `minecraft-server.service` is active.

### Unified Playlist Architecture (XSPF 1.0)
- **Canonical format: XSPF 1.0 (`.xspf`)** — maintained by **Xiph.Org**, the same open-source foundation as FLAC.
- Stores full structured metadata plus an Antrarr `<extension application="https://github.com/imyash0722/Antrarr">`:
  - `recording_mbid`, `isrc`, `spotify_uri`, `apple_music_url`, `flac_md5`, `sample_rate`, `bit_depth`, `source`.
- **Universal importer**: `.xspf`, `.jspf`, `.m3u`, `.m3u8`, `.pls`, `.cue`, `.asx`, `.wpl`.
- **Navidrome projection**: automatically writes and syncs UTF-8 Extended **`.m3u8`** (`#EXTM3U`, `#PLAYLIST`, `#EXTINF`) alongside each `.xspf` for full Navidrome and Subsonic client compatibility.
- **API export**: download any playlist on demand as `.xspf`, `.jspf`, or `.m3u8`.

---

## Configuration

Copy [`config.example.json`](config.example.json) to `/etc/antrarr/config.json` (`chmod 0600`) and set your Antra credentials. Environment variables prefixed with `ANTRARR_` override JSON settings.

| Section / Key | Default | Description |
| --- | --- | --- |
| `server.host` / `server.port` | `127.0.0.1:4536` | Internal Antrarr HTTP/API bind |
| `server.navidrome_upstream` | `http://127.0.0.1:4535` | Upstream Navidrome bind |
| `antra.base_url` | `https://antra.hoshi.cfd` | Antra server endpoint |
| `antra.username` / `password` | `""` | Antra account credentials *(never commit!)* |
| `flac.compression_level` | `"8"` | Target libFLAC compression level |
| `flac.workers` | `3` | Concurrent conversion workers |
| `flac.poll_seconds` | `15` | Watcher poll interval |
| `flac.min_age_seconds` | `30` | Upload stability minimum age |
| `flac.pause_on_minecraft` | `true` | Pause watcher during Minecraft uptime |
| `playlists.canonical_format` | `"xspf"` | Canonical playlist format |
| `playlists.project_m3u8` | `true` | Auto-sync `.m3u8` for Navidrome |

Every key is listed in [`config.example.json`](config.example.json).

---

## Navidrome Reverse-Proxy Integration (Caddy)

Bind Navidrome to `127.0.0.1:4535` in `/etc/navidrome/navidrome.toml`, run Antrarr on `127.0.0.1:4536`, and front `:4533` with Caddy:

```caddy
http://:4533 {
    handle /antrarr {
        reverse_proxy 127.0.0.1:4536
    }
    handle /antrarr/* {
        reverse_proxy 127.0.0.1:4536
    }
    @nd_shell path /app /app/ /app/index.html
    handle @nd_shell {
        reverse_proxy 127.0.0.1:4536
    }
    handle {
        reverse_proxy 127.0.0.1:4535 {
            flush_interval -1
        }
    }
}
```

Subsonic API traffic (`/rest/*`), streaming audio, and static assets pass straight through to Navidrome with zero buffering (`flush_interval -1`).

---

## CLI Usage

```bash
antrarr serve                                         # Run unified server + Stage 2 & 3 daemons
antrarr discover --feed trending                      # Browse ListenBrainz trending + Spotify URLs
antrarr discover --user <lb_user> --feed createdfor   # Weekly/Daily Jams for a user
antrarr download <spotify-url-or-mbid> --library Music --folder Discover
antrarr queue status|add <url>|errors|retry|remove <id>|clear-errors
antrarr flac status|dry-run|scan|convert <file>|migrate-db
antrarr playlist list|standardize <file>|export <file> --format xspf|m3u8|jspf
```

## Web API Endpoints

All `/antrarr/api/*` endpoints (except `/api/auth/login`) require `X-ND-Authorization: Bearer <jwt>` and `X-ND-User-Id: <id>` verified against Navidrome.

- `GET /antrarr/health` — Public health check & FLAC-8 stats
- `GET /antrarr/api/me` / `POST /antrarr/api/me/listenbrainz`
- `GET /antrarr/api/discover?feed=createdfor|recommendations|fresh|trending`
- `POST /antrarr/api/discover/resolve` / `POST /antrarr/api/discover/download`
- `GET /antrarr/api/folders?library_id=<id>`
- `POST /antrarr/api/queue/add` / `GET /antrarr/api/jobs` / `POST /antrarr/api/jobs/{id}/retry` / `DELETE /antrarr/api/jobs/{id}`
- `GET /antrarr/api/flac/status` / `POST /antrarr/api/flac/scan` *(admin)*
- `GET /antrarr/api/playlists` / `GET /antrarr/api/playlists/export` / `POST /antrarr/api/playlists/standardize`

---

## Development

```bash
pip install -r requirements.txt
python3 -m unittest discover -s tests -v
```

See [`CONTRIBUTING.md`](CONTRIBUTING.md) before opening a pull request, and [`CHANGELOG.md`](CHANGELOG.md) for what changed.

---

## Contributors

- **Yashwanth Karthik** ([@imyash0722](https://github.com/imyash0722)) — Creator & Maintainer
- **Thirukumaran** ([@kthiru-44](https://github.com/kthiru-44)) — Contributor

See [`CONTRIBUTORS.md`](CONTRIBUTORS.md) and [`CONTRIBUTING.md`](CONTRIBUTING.md).

## License

MIT License — see [`LICENSE`](LICENSE).
