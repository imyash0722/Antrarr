# Changelog

All notable changes to **Antrarr** *(formerly `tinapple-music-queuer`)* are documented here.

## [Unreleased]

### Changed
- New logo and a red-to-yellow theme for the standalone UI, the Navidrome panel and the README.

### Added
- "Save to folder" field in both Discover views, with suggestions from the library's existing folders (`GET /antrarr/api/folders`).

### Fixed
- Discover downloads no longer queue a track that is already waiting or downloading in the same library.
- Bulk downloads now report how many tracks were queued, already queued, or had no streaming link.

## [1.0.0] - 2026-12-23

### Added
- **Unified 3-Stage Architecture** under `antrarr/`:
  - **Stage 1 (`stage1_listenbrainz.py`)**: ListenBrainz integration (*Weekly/Daily Jams*, *CF Recommendations*, *Fresh Releases*, *Trending*) with multi-stage Spotify/Apple link resolution (`spotify-id-from-mbid` → MusicBrainz URL rels → iTunes Search fallback) and disk caching.
  - **Stage 2 (`stage2_antra.py`)**: Refactored Antra downloader supporting single tracks, albums, and ≤100-track batched playlists with live WebSocket progress tracking, isolated staging, and per-user Navidrome library routing.
  - **Stage 3 (`stage3_flac.py`)**: Lossless FLAC Level 8 engine covering existing `.flac`, integer lossless non-FLAC (PCM MD5 verified), and lossy/float formats (24-bit integer FLAC-8), metadata/cover preservation, tag alias normalization (`LYRICS`, `ISRC`, `COMMENT`), Navidrome DB annotation/playlist migration, auto-discovery of Navidrome libraries, and Minecraft-aware pausing.
- **Canonical XSPF 1.0 Playlist Engine (`playlists.py`)**: Xiph.Org XSPF 1.0 canonical format with MusicBrainz/Spotify/ISRC/FLAC MD5 extension metadata, universal importer (`.xspf`, `.jspf`, `.m3u`, `.m3u8`, `.pls`, `.cue`, `.asx`, `.wpl`), FLAC metadata enrichment, and auto-synced `.m3u8` projection for Navidrome.
- **Navidrome WebUI Integration (`server.py`, `web/navidrome-inject.js`)**: Reverse-proxy HTML injection adding a native **Discover (LB)** panel inside Navidrome plus standalone Web UI at `/antrarr/`.
- **Unified CLI (`antrarr`)**, unit test suite (`tests/`), GitHub Actions CI workflow (`.github/workflows/ci.yml`), `config.example.json`, `CONTRIBUTING.md`, and `CONTRIBUTORS.md`.

### Changed
- Renamed project from `tinapple-music-queuer` to **Antrarr**.
- Removed hardcoded credentials from source code; all secrets now live in `/etc/antrarr/config.json` or `ANTRARR_*` environment variables.
- Credited Thirukumaran (`@kthiru-44`) as contributor.

### Security
- Enforced Navidrome JWT verification (`X-ND-Authorization` + `X-ND-User-Id`) on all `/antrarr/api/*` routes.
- Enforced strict per-user library authorization and path-traversal guards on download destinations and playlist operations.

## [0.0.1] - 2026-11-06
- Initial release of `tinapple-music-queuer` with Antra batch chunking, WebSocket streaming, and systemd units.
