# 🎵 Antrarr

[![Release](https://img.shields.io/badge/release-v1.0.0-6c63ff.svg)](https://github.com/imyash0722/Antrarr/releases)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Python: 3.9+](https://img.shields.io/badge/Python-3.9%2B-blue.svg)](https://www.python.org/)
[![Audio: FLAC Level 8](https://img.shields.io/badge/Audio-FLAC%20Level%208%20Lossless-purple.svg)](#stage-3--flac-level-8-standardization)
[![Playlist: XSPF 1.0](https://img.shields.io/badge/Playlist-XSPF%201.0%20%2B%20M3U8-19b89e.svg)](#unified-playlist-architecture-xspf-10)
[![ListenBrainz](https://img.shields.io/badge/Discovery-ListenBrainz%20%2B%20Spotify-f5b642.svg)](#stage-1--listenbrainz-discovery--spotify-resolution)
[![CI](https://github.com/imyash0722/Antrarr/actions/workflows/ci.yml/badge.svg)](https://github.com/imyash0722/Antrarr/actions/workflows/ci.yml)

> **Antrarr** *(formerly `tinapple-music-queuer`)* is a unified 3-stage self-hosted music pipeline integrating **ListenBrainz discovery**, **Antra lossless downloading**, **FLAC Level 8 standardization**, and **canonical XSPF 1.0 playlists** directly inside **Navidrome**.

---

## Architecture

```text
┌──────────────────────────────────────────────────────────────────────┐
│  Stage 1 — Discovery & Uploads (ListenBrainz + Direct URLs + Files)  │
│  • In-Navidrome "Discover (LB)" UI injected via reverse proxy        │
│  • Weekly Exploration / Weekly Jams / Daily Jams / CF Recs / Fresh   │
│  • Multi-stage link resolver:                                        │
│      ListenBrainz Labs spotify-id-from-mbid                          │
│        → MusicBrainz URL rels (Spotify / Apple)                      │
│        → iTunes Search fallback (Apple Music)                        │
│  • Manual Spotify / Apple Music URLs & filesystem uploads            │
└────────────────────────────────┬─────────────────────────────────────┘
                                 │
                                 ▼
┌──────────────────────────────────────────────────────────────────────┐
│  Stage 2 — Antra Lossless Downloader & Queue Daemon                  │
│  • Single tracks, albums, and chunked playlists (≤ 100 tracks/batch) │
│  • Realtime WebSocket progress tracking & per-track fault isolation  │
│  • Per-user library routing via verified Navidrome JWT auth          │
│  • Isolated staging directory (outside Navidrome watch paths)        │
└────────────────────────────────┬─────────────────────────────────────┘
                                 │
                                 ▼
┌──────────────────────────────────────────────────────────────────────┐
│  Stage 3 — FLAC Level 8 Engine & Canonical XSPF 1.0 Playlists        │
│  • Existing FLAC → `flac -8 --verify` (PCM MD5 verified, ≤ orig)     │
│  • Lossless non-FLAC (ALAC/WAV/AIFF/APE/WV/TTA) → bit-exact FLAC-8   │
│  • Lossy/float (MP3/AAC/Opus/Vorbis/WMA) → 24-bit integer FLAC-8     │
│  • Cover art, ReplayGain, lyrics & canonical tag aliases preserved   │
│  • Canonical XSPF 1.0 (.xspf) + synced UTF-8 Extended .m3u8          │
│  • Navidrome DB annotation/playlist preservation + targeted rescan   │
└──────────────────────────────────────────────────────────────────────┘
```

---

## Features

### Stage 1 — ListenBrainz Discovery & Spotify Resolution
- Injected directly inside **Navidrome WebUI** (`Discover (LB)` sidebar button) plus standalone UI at `/antrarr/`.
- Supports **Weekly/Daily Jams**, **Collaborative Filtering Recommendations**, **Fresh Releases**, and **Trending Now** (works even before linking an account).
- Resolves `recording_mbid` → Spotify track URL via ListenBrainz Labs `spotify-id-from-mbid`, falling back to MusicBrainz URL relations and iTunes/Apple Music search.
- Shows **In Library ✓** badges against the logged-in user's assigned Navidrome library (`TinMusic`, `Music`, or admin-selectable).

### Stage 2 — Antra Lossless Downloader
- Refactored from `tinapple-music-queuer` with **zero hardcoded credentials**.
- Supports single-track Spotify/Apple URLs as well as full albums and large playlists (auto-chunked to `<= 100` tracks).
- Streams live WebSocket events (`queued` → `resolving` → `downloading` → `extracting` → `compressing_flac8` → `scanning_navidrome` → `completed`).
- Auto-heals interrupted batches on daemon restart.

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
- `POST /antrarr/api/queue/add` / `GET /antrarr/api/jobs` / `POST /antrarr/api/jobs/{id}/retry` / `DELETE /antrarr/api/jobs/{id}`
- `GET /antrarr/api/flac/status` / `POST /antrarr/api/flac/scan` *(admin)*
- `GET /antrarr/api/playlists` / `GET /antrarr/api/playlists/export` / `POST /antrarr/api/playlists/standardize`

---

## Development & Tests

```bash
python3 -m unittest discover -s tests -v
```

---

## Contributors

- **Yashwanth Karthik** ([@imyash0722](https://github.com/imyash0722)) — Creator & Maintainer
- **Thirukumaran** ([@kthiru-44](https://github.com/kthiru-44)) — Contributor

See [`CONTRIBUTORS.md`](CONTRIBUTORS.md) and [`CONTRIBUTING.md`](CONTRIBUTING.md).

## License

MIT License — see [`LICENSE`](LICENSE).
