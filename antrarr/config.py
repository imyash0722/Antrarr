"""Configuration loader for Antrarr.

Loads JSON config from `/etc/antrarr/config.json` (or `~/.config/antrarr/config.json`),
with optional `ANTRARR_*` environment variable overrides. Never embeds credentials.
"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any

DEFAULT_CONFIG: dict[str, Any] = {
    "server": {
        "host": "127.0.0.1",
        "port": 4536,
        "navidrome_upstream": "http://127.0.0.1:4535",
        "public_prefix": "/antrarr",
    },
    "navidrome": {
        "db_path": "/var/lib/navidrome/navidrome.db",
        "config_path": "/etc/navidrome/navidrome.toml",
        "user": "navidrome",
    },
    "antra": {
        "base_url": "https://antra.hoshi.cfd",
        "username": "",
        "password": "",
        "format": "lossless-16",
        "max_batch_size": 100,
        "user_agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        ),
    },
    "flac": {
        "roots": [
            "/home/storage/Music",
            "/home/storage/TinMusic",
            "/srv/media/music",
            "/srv/media/youtube-music",
        ],
        "extra_playlist_dirs": ["/srv/media/music/Playlists"],
        "auto_discover_navidrome_libraries": True,
        "compression_level": "8",
        "workers": 3,
        "poll_seconds": 15,
        "min_age_seconds": 30,
        "stability_seconds": 10,
        "pause_on_minecraft": True,
    },
    "playlists": {
        "canonical_format": "xspf",
        "project_m3u8": True,
        "auto_sync_library_playlists": True,
        "discover_playlist_name": "ListenBrainz Discover",
    },
    "listenbrainz": {
        "api_base": "https://api.listenbrainz.org",
        "labs_base": "https://labs.api.listenbrainz.org",
        "musicbrainz_base": "https://musicbrainz.org",
        "cache_ttl_seconds": 900,
    },
    "state_dir": "/var/lib/antrarr",
}


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def find_config_path(explicit: str | Path | None = None) -> Path | None:
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit))
    env_p = os.environ.get("ANTRARR_CONFIG")
    if env_p:
        candidates.append(Path(env_p))
    candidates.extend([
        Path("/etc/antrarr/config.json"),
        Path.home() / ".config" / "antrarr" / "config.json",
    ])
    for p in candidates:
        if p.exists() and os.access(p, os.R_OK):
            return p
    return None


def load_config(explicit: str | Path | None = None) -> dict[str, Any]:
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    cfg_path = find_config_path(explicit)
    if cfg_path is not None:
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            cfg = _deep_merge(cfg, raw)

    # Environment variable overrides
    env_map = [
        ("ANTRARR_HOST", ("server", "host"), str),
        ("ANTRARR_PORT", ("server", "port"), int),
        ("ANTRARR_NAVIDROME_UPSTREAM", ("server", "navidrome_upstream"), str),
        ("ANTRARR_PUBLIC_PREFIX", ("server", "public_prefix"), str),
        ("ANTRARR_NAVIDROME_DB", ("navidrome", "db_path"), str),
        ("ANTRARR_NAVIDROME_CONFIG", ("navidrome", "config_path"), str),
        ("ANTRARR_NAVIDROME_USER", ("navidrome", "user"), str),
        ("ANTRARR_ANTRA_URL", ("antra", "base_url"), str),
        ("ANTRARR_ANTRA_USER", ("antra", "username"), str),
        ("ANTRARR_ANTRA_PASSWORD", ("antra", "password"), str),
        ("ANTRARR_ANTRA_FORMAT", ("antra", "format"), str),
        ("ANTRARR_WORKERS", ("flac", "workers"), int),
        ("ANTRARR_POLL_SECONDS", ("flac", "poll_seconds"), int),
        ("ANTRARR_MIN_AGE_SECONDS", ("flac", "min_age_seconds"), int),
        ("ANTRARR_STABILITY_SECONDS", ("flac", "stability_seconds"), int),
        ("ANTRARR_COMPRESSION_LEVEL", ("flac", "compression_level"), str),
        ("ANTRARR_STATE_DIR", ("state_dir",), str),
    ]
    for env_key, keys, cast in env_map:
        val = os.environ.get(env_key)
        if val is None or val == "":
            continue
        target = cfg
        for k in keys[:-1]:
            target = target[k]
        target[keys[-1]] = cast(val)

    roots_env = os.environ.get("ANTRARR_FLAC_ROOTS")
    if roots_env:
        cfg["flac"]["roots"] = [p.strip() for p in roots_env.split(":") if p.strip()]

    cfg["server"]["public_prefix"] = "/" + cfg["server"]["public_prefix"].strip("/")
    cfg["server"]["navidrome_upstream"] = cfg["server"]["navidrome_upstream"].rstrip("/")
    cfg["antra"]["base_url"] = cfg["antra"]["base_url"].rstrip("/")
    cfg["config_path_loaded"] = str(cfg_path) if cfg_path else None
    return cfg


def state_paths(cfg: dict[str, Any]) -> dict[str, Path]:
    sd = Path(cfg["state_dir"])
    return {
        "state_dir": sd,
        "flac_state": sd / "flac_state.json",
        "queue": sd / "queue.json",
        "users": sd / "users.json",
        "mbid_cache": sd / "mbid_cache.json",
        "pending_migrations": sd / "pending_migrations.json",
        "lock": sd / "engine.lock",
        "staging": sd / "staging",
        "download_staging": sd / "staging" / "downloads",
        "backups": sd / "backups",
    }
