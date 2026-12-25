<div align="center">

<!-- logo goes here -->
<img alt="Antrarr: ListenBrainz to Antra to FLAC-8 to Navidrome" src="docs/banner.svg" width="850">

**Self-hosted music discovery and lossless downloading for your Navidrome server.**

<a href="https://github.com/imyash0722/Antrarr/actions/workflows/ci.yml"><img alt="CI" src="https://img.shields.io/github/actions/workflow/status/imyash0722/Antrarr/ci.yml?branch=main&style=flat-square&label=CI&labelColor=10131b"></a>
<a href="CHANGELOG.md"><img alt="Release" src="https://img.shields.io/badge/release-v1.0.0-6c63ff?style=flat-square&labelColor=10131b"></a>
<a href="https://www.python.org/"><img alt="Python 3.9+" src="https://img.shields.io/badge/python-3.9%2B-19b89e?style=flat-square&labelColor=10131b&logo=python&logoColor=white"></a>
<a href="#flac-engine"><img alt="FLAC level 8" src="https://img.shields.io/badge/FLAC-level%208-6c63ff?style=flat-square&labelColor=10131b"></a>
<a href="LICENSE"><img alt="MIT license" src="https://img.shields.io/badge/license-MIT-19b89e?style=flat-square&labelColor=10131b"></a>

[**Quick start**](#quick-start) · [**Architecture**](#architecture) · [**Configuration**](#configuration) · [**CLI**](#cli) · [**API**](#http-api)

<img alt="Antrarr recommendations panel inside Navidrome" src="docs/discover.png" width="850">

</div>

---

## Features

| Module | What it does |
| :--- | :--- |
| `discover` | Weekly and Daily Jams, CF recommendations, fresh releases, trending |
| `approve` | Recommendations download only when you click |
| `route` | Pick the library and folder for each download |
| `dedupe` | Owned tracks are marked, queued tracks aren't queued twice |
| `flac` | FLAC level 8 with audio verification |
| `playlists` | Canonical XSPF 1.0 with a synced M3U8 copy |
| `auth` | Navidrome sign-in, each user limited to their libraries |

## Architecture

```mermaid
%%{init: {'theme':'base','themeVariables':{'primaryColor':'#181c28','primaryTextColor':'#eef0f8','primaryBorderColor':'#6c63ff','lineColor':'#19b89e','secondaryColor':'#10131b','tertiaryColor':'#10131b','tertiaryTextColor':'#eef0f8','clusterBorder':'#19b89e','actorBkg':'#181c28','actorTextColor':'#eef0f8','actorBorder':'#6c63ff','signalColor':'#19b89e','signalTextColor':'#8b93a8','labelBoxBkgColor':'#181c28'}}}%%
flowchart TB
    U([Browser]) -->|":4533"| C[Caddy]
    C -->|"/antrarr, /app"| A
    C -->|everything else| N[Navidrome :4535]

    subgraph A[Antrarr :4536]
        UI[Web UI + API] --> Q[Queue worker]
        F[FLAC watcher]
    end

    UI <-->|recommendations| LB[(ListenBrainz)]
    Q <-->|"HTTP + WebSocket"| AN[(Antra)]
    Q --> L[(Music libraries)]
    F <--> L
    N --> L
```

<details>
<summary><b>What happens when you click Download</b></summary>

```mermaid
%%{init: {'theme':'base','themeVariables':{'primaryColor':'#181c28','primaryTextColor':'#eef0f8','primaryBorderColor':'#6c63ff','lineColor':'#19b89e','secondaryColor':'#10131b','tertiaryColor':'#10131b','tertiaryTextColor':'#eef0f8','clusterBorder':'#19b89e','actorBkg':'#181c28','actorTextColor':'#eef0f8','actorBorder':'#6c63ff','signalColor':'#19b89e','signalTextColor':'#8b93a8','labelBoxBkgColor':'#181c28'}}}%%
sequenceDiagram
    actor You
    participant A as Antrarr
    participant R as Link resolver
    participant D as Antra
    participant N as Navidrome
    You->>A: Download (library, folder)
    A->>R: recording MBID
    R-->>A: Spotify or Apple Music URL
    A->>D: queue download
    D-->>A: progress and audio
    A->>A: convert to FLAC-8, write playlist
    A->>N: targeted rescan
```

</details>

## Quick start

**Requirements:** Linux, Navidrome, Python 3.9+, `ffmpeg`, `flac`, `sqlite`, `aiohttp`, `requests`, `websockets` 14+, an Antra account, and a ListenBrainz account for personal recommendations.

> [!WARNING]
> The FLAC engine **deletes the original files** in watched libraries after converting them, including MP3s. Back up your music first.

```bash
# 1. Install (installs Python packages on Arch only; elsewhere add them for /usr/bin/python3)
git clone https://github.com/imyash0722/Antrarr.git && cd Antrarr
sudo ./install.sh

# 2. Add Antra credentials and check flac.roots
sudoedit /etc/antrarr/config.json

# 3. Preview what would be converted
sudo antrarr flac dry-run

# 4. Start
sudo systemctl enable --now antrarr.service
curl http://127.0.0.1:4536/antrarr/health
```

Then set up the reverse proxy below, open `http://<your-server>:4533/antrarr/`, sign in with Navidrome and save your ListenBrainz username.

<details>
<summary><b>Reverse proxy (Caddy)</b></summary>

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

</details>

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

## FLAC engine

| Input | Output | Verification |
| --- | --- | --- |
| `.flac` | Re-encoded at level 8, kept only if smaller | PCM MD5 match |
| ALAC, WAV, AIFF, APE, WV, TTA, TAK | Exact 16 or 24-bit FLAC | Decoded PCM MD5 match |
| MP3, AAC, Opus, Vorbis, WMA, AC3, DTS | 24-bit FLAC (no quality is gained back) | — |

- Keeps cover art, ReplayGain, lyrics and tags.
- Preserves Navidrome play counts, ratings, stars and manual playlists when file extensions change.
- Skips partial, hidden and empty files and real video.
- Pauses heavy scans while `minecraft-server.service` is running.

## Playlists

`.xspf` is the source of truth, with `recording_mbid`, `isrc`, `spotify_uri`, `flac_md5` and more in an Antrarr extension. A UTF-8 `.m3u8` is written alongside it for Navidrome.

**Import:** XSPF, JSPF, M3U, M3U8, PLS, CUE, ASX, WPL  
**Export:** XSPF, JSPF, M3U8

## CLI

| Command | Does |
| --- | --- |
| `antrarr serve` | Run the server, queue worker and FLAC watcher |
| `antrarr discover --user <name> --feed createdfor` | Show your Weekly and Daily Jams |
| `antrarr download <url\|mbid> --library Music --folder Discover` | Queue one item |
| `antrarr queue status\|list\|errors\|retry\|remove <id>` | Manage the queue |
| `antrarr flac status\|dry-run\|scan\|convert <file>` | Run the FLAC engine |
| `antrarr playlist list\|standardize <file>\|export <file>` | Manage playlists |

## HTTP API

All routes are under `/antrarr`. Everything under `/api` except login needs `X-ND-Authorization: Bearer <jwt>` and `X-ND-User-Id`.

| Method | Route | Purpose |
| --- | --- | --- |
| `GET` | `/health` | Public health check |
| `POST` | `/api/auth/login` | Sign in through Navidrome |
| `GET` | `/api/me` | Current user |
| `POST` | `/api/me/listenbrainz` | Save ListenBrainz profile |
| `GET` | `/api/discover?feed=` | `createdfor`, `recommendations`, `fresh`, `trending` |
| `POST` | `/api/discover/resolve` | Find a streaming link |
| `POST` | `/api/discover/download` | Queue approved tracks |
| `GET` | `/api/folders?library_id=` | List library folders |
| `POST` | `/api/queue/add` | Queue a URL |
| `GET` | `/api/jobs` | List jobs |
| `POST` | `/api/jobs/{id}/retry` | Retry a job |
| `DELETE` | `/api/jobs/{id}` | Remove a job |
| `GET` | `/api/flac/status` | Engine stats |
| `POST` | `/api/flac/scan` | Start a scan (admin) |
| `GET` | `/api/playlists` | List playlists |
| `GET` | `/api/playlists/export` | Download a playlist |
| `POST` | `/api/playlists/standardize` | Convert to XSPF |

## Development

```bash
pip install -r requirements.txt
python3 -m unittest discover -s tests -v
```

```text
antrarr/
├── stage1_listenbrainz.py   # feeds and link resolution
├── stage2_antra.py          # download queue
├── stage3_flac.py           # FLAC engine
├── playlists.py             # XSPF and friends
├── navidrome.py             # auth, libraries, database
├── server.py · cli.py       # entry points
└── web/                     # standalone UI and Navidrome panel
```

See [`CONTRIBUTING.md`](CONTRIBUTING.md) and [`CHANGELOG.md`](CHANGELOG.md).

## Contributors

- **Yashwanth Karthik** ([@imyash0722](https://github.com/imyash0722)) — Creator & Maintainer
- **Thirukumaran** ([@kthiru-44](https://github.com/kthiru-44)) — Contributor

See [`CONTRIBUTORS.md`](CONTRIBUTORS.md) and [`CONTRIBUTING.md`](CONTRIBUTING.md).

## License

MIT License — see [`LICENSE`](LICENSE).
