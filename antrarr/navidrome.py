"""Read-only Navidrome database helpers, token verification, and library routing."""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

_TOKEN_CACHE: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}
_TOKEN_CACHE_LOCK = threading.Lock()
_TOKEN_TTL_SECONDS = 60.0

_NORM_RE = re.compile(r"[^a-z0-9]+")


def normalize_text(value: str | None) -> str:
    if not value:
        return ""
    return _NORM_RE.sub(" ", value.lower()).strip()


def _connect_ro(db_path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=15)
    conn.row_factory = sqlite3.Row
    return conn


def get_libraries(db_path: str | Path) -> list[dict[str, Any]]:
    p = Path(db_path)
    if not p.exists():
        return []
    try:
        conn = _connect_ro(p)
    except sqlite3.OperationalError:
        return []
    try:
        rows = conn.execute("SELECT id, name, path FROM library ORDER BY id").fetchall()
        return [
            {
                "id": int(r["id"]),
                "name": str(r["name"]),
                "path": str(r["path"]),
                "real_path": os.path.realpath(str(r["path"])),
            }
            for r in rows
        ]
    finally:
        conn.close()


def get_user_by_id(db_path: str | Path, user_id: str) -> dict[str, Any] | None:
    p = Path(db_path)
    if not p.exists() or not user_id:
        return None
    conn = _connect_ro(p)
    try:
        r = conn.execute(
            "SELECT id, user_name, name, is_admin FROM user WHERE id = ?",
            (user_id,),
        ).fetchone()
        if not r:
            return None
        return {
            "id": str(r["id"]),
            "user_name": str(r["user_name"]),
            "name": str(r["name"]),
            "is_admin": bool(r["is_admin"]),
        }
    finally:
        conn.close()


def get_user_libraries(db_path: str | Path, user_id: str) -> list[dict[str, Any]]:
    p = Path(db_path)
    if not p.exists() or not user_id:
        return []
    user = get_user_by_id(p, user_id)
    if not user:
        return []
    if user["is_admin"]:
        return get_libraries(p)
    conn = _connect_ro(p)
    try:
        rows = conn.execute(
            "SELECT l.id, l.name, l.path FROM library l "
            "JOIN user_library ul ON ul.library_id = l.id "
            "WHERE ul.user_id = ? ORDER BY l.id",
            (user_id,),
        ).fetchall()
        return [
            {
                "id": int(r["id"]),
                "name": str(r["name"]),
                "path": str(r["path"]),
                "real_path": os.path.realpath(str(r["path"])),
            }
            for r in rows
        ]
    finally:
        conn.close()


def get_listenbrainz_prop(db_path: str | Path, user_id: str) -> str | None:
    """Return any ListenBrainz user token/value configured in Navidrome user_props."""
    p = Path(db_path)
    if not p.exists() or not user_id:
        return None
    conn = _connect_ro(p)
    try:
        rows = conn.execute(
            "SELECT key, value FROM user_props WHERE user_id = ?",
            (user_id,),
        ).fetchall()
        for r in rows:
            k = str(r["key"] or "").lower()
            v = str(r["value"] or "").strip()
            if "listenbrainz" in k and v:
                return v
        return None
    finally:
        conn.close()


def find_existing_tracks(db_path: str | Path, library_ids: list[int]) -> dict[str, Any]:
    """Index existing tracks in given libraries for fast in-library detection."""
    result: dict[str, Any] = {"by_mbid": {}, "by_artist_title": {}, "by_title": {}}
    p = Path(db_path)
    if not p.exists() or not library_ids:
        return result
    placeholders = ",".join("?" for _ in library_ids)
    conn = _connect_ro(p)
    try:
        rows = conn.execute(
            f"SELECT id, title, artist, mbz_recording_id, library_id, path FROM media_file "
            f"WHERE missing = 0 AND library_id IN ({placeholders})",
            tuple(library_ids),
        ).fetchall()
        for r in rows:
            entry = {
                "media_file_id": str(r["id"]),
                "library_id": int(r["library_id"]),
                "title": str(r["title"]),
                "artist": str(r["artist"]),
                "path": str(r["path"]),
            }
            mbid = str(r["mbz_recording_id"] or "").strip().lower()
            if mbid:
                result["by_mbid"].setdefault(mbid, entry)
            tn = normalize_text(r["title"])
            an = normalize_text(r["artist"])
            if tn and an:
                result["by_artist_title"].setdefault((an, tn), entry)
                # Also index primary artist (before ; , / feat)
                primary = normalize_text(re.split(r"[;,&/]| feat\.? | ft\.? ", str(r["artist"]), maxsplit=1, flags=re.IGNORECASE)[0])
                if primary and primary != an:
                    result["by_artist_title"].setdefault((primary, tn), entry)
            if tn:
                result["by_title"].setdefault(tn, []).append(entry)
        return result
    finally:
        conn.close()


def match_track_in_library(
    index: dict[str, Any],
    *,
    recording_mbid: str | None = None,
    artist: str = "",
    title: str = "",
) -> dict[str, Any] | None:
    if recording_mbid:
        hit = index["by_mbid"].get(recording_mbid.strip().lower())
        if hit:
            return hit
    tn = normalize_text(title)
    an = normalize_text(artist)
    if tn and an:
        hit = index["by_artist_title"].get((an, tn))
        if hit:
            return hit
        primary = normalize_text(re.split(r"[;,&/]| feat\.? | ft\.? ", artist, maxsplit=1, flags=re.IGNORECASE)[0])
        if primary:
            hit = index["by_artist_title"].get((primary, tn))
            if hit:
                return hit
        # Fuzzy substring match on artist within same normalized title
        for entry in index["by_title"].get(tn, []):
            ean = normalize_text(entry["artist"])
            if ean and (primary in ean or ean in an):
                return entry
    return None


def verify_navidrome_token(
    upstream: str,
    db_path: str | Path,
    user_id: str,
    auth_header: str,
) -> dict[str, Any] | None:
    """Verify a Navidrome JWT via upstream `/api/user/{user_id}` with short TTL cache."""
    if not user_id or not auth_header:
        return None
    token_hash = hashlib.sha256(auth_header.encode("utf-8")).hexdigest()
    cache_key = (user_id, token_hash)
    now = time.monotonic()
    with _TOKEN_CACHE_LOCK:
        cached = _TOKEN_CACHE.get(cache_key)
        if cached and cached[0] > now:
            return cached[1]

    url = f"{upstream.rstrip('/')}/api/user/{user_id}"
    req = urllib.request.Request(url, headers={"X-ND-Authorization": auth_header})
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            if resp.status != 200:
                return None
    except (urllib.error.URLError, TimeoutError, ValueError):
        return None

    user = get_user_by_id(db_path, user_id)
    if not user:
        return None
    user["libraries"] = get_user_libraries(db_path, user_id)
    with _TOKEN_CACHE_LOCK:
        _TOKEN_CACHE[cache_key] = (now + _TOKEN_TTL_SECONDS, user)
        if len(_TOKEN_CACHE) > 256:
            expired = [k for k, (exp, _) in _TOKEN_CACHE.items() if exp <= now]
            for k in expired:
                _TOKEN_CACHE.pop(k, None)
    return user


def sanitize_name(name: str, fallback: str = "Discover") -> str:
    cleaned = "".join(c for c in (name or "") if c not in '\\/:*?"<>|\r\n\t').strip(" .")
    return cleaned or fallback


def resolve_user_download_dir(
    user_libraries: list[dict[str, Any]],
    requested_library_id: int | str | None = None,
    subfolder: str = "Discover",
) -> tuple[int, Path, Path]:
    """Resolve an authorized `(library_id, lib_root, dest_dir)` preventing path traversal."""
    if not user_libraries:
        raise PermissionError("User has no assigned Navidrome libraries")

    chosen: dict[str, Any] | None = None
    if requested_library_id not in (None, ""):
        req_str = str(requested_library_id).strip()
        for lib in user_libraries:
            if str(lib["id"]) == req_str or lib["name"].lower() == req_str.lower():
                chosen = lib
                break
        if chosen is None:
            raise PermissionError(f"Library '{requested_library_id}' is not authorized for this user")
    else:
        chosen = user_libraries[0]

    lib_root = Path(chosen["real_path"])
    safe_sub = sanitize_name(subfolder, "Discover")
    dest = (lib_root / safe_sub).resolve()
    if dest != lib_root and lib_root not in dest.parents:
        raise PermissionError("Invalid target subfolder")
    return int(chosen["id"]), lib_root, dest


def map_path_to_library(abs_path: Path, libs: list[dict[str, Any]]) -> tuple[int, str] | None:
    rp = os.path.realpath(abs_path)
    best: tuple[int, str] | None = None
    best_len = -1
    for lib in libs:
        lib_real = lib["real_path"]
        prefix = lib_real.rstrip("/") + "/"
        if rp.startswith(prefix) and len(lib_real) > best_len:
            best = (int(lib["id"]), rp[len(prefix):])
            best_len = len(lib_real)
    return best


def trigger_navidrome_scan(
    cfg: dict[str, Any],
    targets: list[tuple[int, str]] | None = None,
    full: bool = False,
) -> tuple[bool, str]:
    nd = cfg["navidrome"]
    cmd = [
        "runuser", "-u", nd["user"], "--",
        "/usr/bin/navidrome", "scan", "--configfile", str(nd["config_path"]),
    ]
    if full:
        cmd.append("--full")
    elif targets:
        seen: set[str] = set()
        for lib_id, folder in targets:
            norm = folder.strip("/") or "."
            tok = f"{lib_id}:{norm}"
            if tok not in seen:
                seen.add(tok)
                cmd += ["-t", tok]
    r = subprocess.run(cmd, capture_output=True, text=True, check=False)
    return r.returncode == 0, (r.stdout + "\n" + r.stderr).strip()
