"""Stage 3 — Lossless FLAC Level 8 Standardization, Library Watcher & Playlist Sync.

- Existing `.flac`: `flac -8 --verify` (keeps strictly `<= original` size with matching PCM MD5).
- Integer lossless non-FLAC (ALAC `.m4a`, WAV, AIFF, WV, APE, TTA, TAK, etc.):
  exact `s16` or `s32` (24-bit) FLAC level 8, verified via decoded PCM MD5 equality.
- Lossy/float non-FLAC (MP3, AAC, Opus, Vorbis, WMA, AC3, DTS, etc.):
  24-bit integer FLAC level 8 (`s32`, avoiding 16-bit quantization loss), verified via `flac --test`.
- Preserves tags, ReplayGain, lyrics, and embedded cover art (converts exotic image codecs to PNG),
  normalizes `lyrics-*` -> `LYRICS`, `TSRC` -> `ISRC`, `comment-*` -> `COMMENT`.
- Auto-discovers all library paths from Navidrome's `library` table (merged with config roots).
- Updates `.xspf`, `.m3u8`, `.m3u`, `.pls`, `.cue`, `.jspf`, `.asx`, `.wpl` on extension changes.
- Snapshots & restores Navidrome `annotation` rows and manual `playlist_tracks` when extensions change.
- Standardizes uploaded legacy playlist files (`.m3u`, `.pls`, `.jspf`, `.cue`, etc.) into
  canonical XSPF 1.0 (`.xspf`) + synced `.m3u8` projection for Navidrome.
"""

from __future__ import annotations

import concurrent.futures
import fcntl
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import state_paths
from .navidrome import get_libraries, map_path_to_library, trigger_navidrome_scan
from .playlists import (
    SUPPORTED_PLAYLIST_EXTS,
    standardize_playlist_file,
    update_all_playlists_on_rename,
)

AUDIO_EXTS = {
    ".flac", ".wav", ".wave", ".aiff", ".aif", ".aifc", ".alac",
    ".ape", ".wv", ".tta", ".tak", ".shn", ".mka", ".caf", ".w64", ".rf64",
    ".dsf", ".dff", ".mlp", ".thd",
    ".m4a", ".m4b", ".m4p", ".mp4",
    ".mp3", ".mp2", ".mp1", ".aac",
    ".ogg", ".oga", ".opus", ".spx",
    ".wma", ".asf", ".mpc", ".ac3", ".eac3", ".dts",
    ".amr", ".awb", ".ra", ".rm", ".gsm", ".vox", ".webm",
}
VIDEO_CONTAINER_EXTS = {".mp4", ".m4v", ".mkv", ".mka", ".mov", ".webm", ".asf", ".rm", ".avi"}
PARTIAL_EXTS = {
    ".part", ".tmp", ".temp", ".crdownload", ".aria2", ".downloading",
    ".partial", ".filepart", ".swp", ".bak",
}
INTEGER_LOSSLESS_CODECS = {
    "flac", "alac", "wavpack", "ape", "tta", "tak", "shorten", "mlp", "truehd",
    "wmalossless", "als",
}
IMAGE_CODECS_DIRECT = {"mjpeg", "png", "bmp"}
IMAGE_CODECS_TRANSCODE = {"webp", "gif", "tiff", "jpeg2000"}

LOCK_STATE = threading.Lock()
LEGACY_STATE_PATH = Path("/var/lib/tinapple-flac/state.json")


def _log(msg: str) -> None:
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"[{ts}] [stage3] {msg}", flush=True)


def atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp.{os.getpid()}")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        _log(f"[warn] failed reading {path}: {exc}")
        return default


def maybe_migrate_legacy_state(cfg: dict[str, Any]) -> None:
    if os.path.realpath(str(cfg["state_dir"])) != os.path.realpath("/var/lib/antrarr"):
        return
    paths = state_paths(cfg)
    if not paths["flac_state"].exists() and LEGACY_STATE_PATH.exists():
        paths["state_dir"].mkdir(parents=True, exist_ok=True)
        shutil.copy2(LEGACY_STATE_PATH, paths["flac_state"])
        _log(f"migrated legacy FLAC state from {LEGACY_STATE_PATH} -> {paths['flac_state']}")


def file_sig(st: os.stat_result) -> str:
    return f"{st.st_size}:{st.st_mtime_ns}"


def effective_roots(cfg: dict[str, Any]) -> list[Path]:
    raw_roots = [Path(p) for p in cfg["flac"].get("roots", [])]
    if cfg["flac"].get("auto_discover_navidrome_libraries", True):
        for lib in get_libraries(cfg["navidrome"]["db_path"]):
            raw_roots.append(Path(lib["path"]))
    seen: set[str] = set()
    out: list[Path] = []
    for r in raw_roots:
        if not r.exists():
            continue
        rp = os.path.realpath(r)
        if rp not in seen:
            seen.add(rp)
            out.append(r)
    return out


def is_partial_or_hidden(path: Path) -> bool:
    name = path.name
    if name.startswith(".") or name.startswith("~") or name.endswith("~"):
        return True
    low = name.lower()
    if any(low.endswith(ext) for ext in PARTIAL_EXTS):
        return True
    if ".syncthing." in low:
        return True
    return False


def walk_candidates(roots: list[Path]) -> tuple[list[Path], list[Path]]:
    seen_dirs: set[str] = set()
    seen_files: set[str] = set()
    audio: list[Path] = []
    playlists: list[Path] = []
    for root in roots:
        if not root.exists():
            continue
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            rd = os.path.realpath(dirpath)
            if rd in seen_dirs:
                dirnames[:] = []
                continue
            seen_dirs.add(rd)
            dirnames[:] = [d for d in sorted(dirnames) if not d.startswith(".") and not d.startswith(".syncthing")]
            for fn in sorted(filenames):
                p = Path(dirpath) / fn
                if p.is_symlink() or is_partial_or_hidden(p):
                    continue
                rp = os.path.realpath(p)
                if rp in seen_files:
                    continue
                ext = p.suffix.lower()
                if ext in AUDIO_EXTS:
                    seen_files.add(rp)
                    audio.append(p)
                elif ext in SUPPORTED_PLAYLIST_EXTS:
                    seen_files.add(rp)
                    playlists.append(p)
    return audio, playlists


def minecraft_active(cfg: dict[str, Any]) -> bool:
    if not cfg["flac"].get("pause_on_minecraft", True):
        return False
    r = subprocess.run(["systemctl", "is-active", "--quiet", "minecraft-server.service"], check=False)
    return r.returncode == 0


def probe(path: Path) -> dict[str, Any] | None:
    r = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-show_entries",
            "format=format_name,duration,size,bit_rate:format_tags:stream=index,codec_type,codec_name,sample_fmt,sample_rate,bits_per_raw_sample,bits_per_sample,channels,nb_frames,disposition",
            "-of", "json", str(path),
        ],
        capture_output=True, text=True, check=False,
    )
    if r.returncode != 0:
        return None
    try:
        return json.loads(r.stdout)
    except Exception:
        return None


def analyze_streams(info: dict[str, Any], ext: str) -> tuple[bool, str, dict[str, Any] | None, dict[str, Any] | None]:
    streams = info.get("streams") or []
    audio_streams = [s for s in streams if s.get("codec_type") == "audio"]
    video_streams = [s for s in streams if s.get("codec_type") == "video"]
    if not audio_streams:
        return False, "no_audio_stream", None, None

    cover_stream: dict[str, Any] | None = None
    for vs in video_streams:
        disp = vs.get("disposition") or {}
        codec = (vs.get("codec_name") or "").lower()
        nb_frames = vs.get("nb_frames")
        is_pic = disp.get("attached_pic") == 1 or (
            codec in (IMAGE_CODECS_DIRECT | IMAGE_CODECS_TRANSCODE)
            and (nb_frames in (None, "1", 1, "N/A"))
        )
        if not is_pic and ext in VIDEO_CONTAINER_EXTS:
            return False, f"has_video_stream:{codec}", None, None
        if is_pic and cover_stream is None:
            cover_stream = vs

    return True, "ok", audio_streams[0], cover_stream


def is_integer_lossless(codec_name: str) -> bool:
    c = (codec_name or "").lower()
    if c in INTEGER_LOSSLESS_CODECS:
        return True
    if c.startswith("pcm_") and not any(x in c for x in ("f32", "f64", "mulaw", "alaw")):
        return True
    return False


def choose_sample_fmt(audio_stream: dict[str, Any]) -> tuple[str, int]:
    sfmt = (audio_stream.get("sample_fmt") or "").lower()
    bits = 0
    for val in (audio_stream.get("bits_per_raw_sample"), audio_stream.get("bits_per_sample")):
        if val not in (None, "", "N/A", 0, "0"):
            try:
                bits = int(val)
                break
            except ValueError:
                pass
    if sfmt in ("u8", "s16", "s16p") and bits <= 16:
        return "s16", 16
    if sfmt in ("flt", "fltp", "dbl", "dblp"):
        return "s32", 24
    if 0 < bits <= 16:
        return "s16", 16
    return "s32", 24


def pcm_md5(path: Path) -> str | None:
    r = subprocess.run(
        [
            "ffmpeg", "-v", "error", "-i", str(path),
            "-map", "0:a:0", "-f", "hash", "-hash", "md5",
            "-c:a", "pcm_s32le", "-",
        ],
        capture_output=True, text=True, check=False,
    )
    if r.returncode != 0:
        return None
    for line in r.stdout.splitlines():
        if line.startswith("MD5="):
            return line.split("=", 1)[1].strip().lower()
    return None


def flac_md5(path: Path) -> str | None:
    r = subprocess.run(["metaflac", "--show-md5sum", str(path)], capture_output=True, text=True, check=False)
    if r.returncode != 0:
        return None
    val = r.stdout.strip().lower()
    return val if len(val) == 32 else None


def flac_test(path: Path) -> bool:
    r = subprocess.run(["flac", "--test", "--silent", str(path)], capture_output=True, text=True, check=False)
    return r.returncode == 0


def parse_duration(info: dict[str, Any] | None) -> float | None:
    if not info:
        return None
    d = (info.get("format") or {}).get("duration")
    if d in (None, "", "N/A"):
        return None
    try:
        return float(d)
    except ValueError:
        return None


def preserve_ownership_and_perms(dst: Path, orig_st: os.stat_result | None) -> None:
    if orig_st is not None:
        try:
            os.chown(dst, orig_st.st_uid, orig_st.st_gid)
        except PermissionError:
            pass
        os.chmod(dst, (orig_st.st_mode & 0o7777) | 0o440)
    else:
        os.chmod(dst, 0o644)


def safe_atomic_replace(src: Path, dst: Path, orig_st: os.stat_result | None) -> None:
    preserve_ownership_and_perms(src, orig_st)
    try:
        os.replace(src, dst)
    except OSError as exc:
        if exc.errno != 18:
            raise
        tmp = dst.parent / f".{dst.name}.flac_tmp.{os.getpid()}"
        shutil.copy2(src, tmp)
        preserve_ownership_and_perms(tmp, orig_st)
        os.replace(tmp, dst)
        src.unlink(missing_ok=True)


def normalize_flac_tags(flac_path: Path) -> None:
    r = subprocess.run(
        ["metaflac", "--list", "--block-type=VORBIS_COMMENT", str(flac_path)],
        capture_output=True, text=True, check=False,
    )
    if r.returncode != 0:
        return
    tags: dict[str, str] = {}
    cur_key: str | None = None
    cur_val: list[str] = []
    entry_re = re.compile(r"^\s*comment\[\d+\]:\s*([^=]+)=(.*)$")
    for line in r.stdout.splitlines():
        if line.startswith("METADATA block") or line.strip().startswith("vendor string:") or line.strip().startswith("comments:"):
            if cur_key is not None:
                tags.setdefault(cur_key, "\n".join(cur_val))
                cur_key = None
                cur_val = []
            continue
        m = entry_re.match(line)
        if m:
            if cur_key is not None:
                tags.setdefault(cur_key, "\n".join(cur_val))
            cur_key = m.group(1).strip().upper()
            cur_val = [m.group(2)]
        elif cur_key is not None:
            cur_val.append(line)
    if cur_key is not None:
        tags.setdefault(cur_key, "\n".join(cur_val))

    additions: list[tuple[str, str]] = []
    if "LYRICS" not in tags:
        for k, v in tags.items():
            if (k.startswith("LYRICS-") or k in ("USLT", "UNSYNCEDLYRICS")) and v.strip():
                additions.append(("LYRICS", v))
                break
    if "ISRC" not in tags and tags.get("TSRC", "").strip():
        additions.append(("ISRC", tags["TSRC"].strip()))
    if "COMMENT" not in tags:
        for k, v in tags.items():
            if k.startswith("COMMENT-") and v.strip():
                additions.append(("COMMENT", v))
                break

    for key, val in additions:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False) as tf:
            tf.write(val)
            tf_path = tf.name
        try:
            subprocess.run(
                ["metaflac", f"--set-tag-from-file={key}={tf_path}", str(flac_path)],
                capture_output=True, text=True, check=False,
            )
        finally:
            if os.path.exists(tf_path):
                os.unlink(tf_path)


def encode_existing_flac(src: Path, staging_path: Path, level: str) -> tuple[bool, str, dict[str, Any]]:
    orig_st = src.stat()
    orig_info = probe(src)
    if not orig_info:
        return False, "ffprobe_failed", {}
    ok, reason, a0, _ = analyze_streams(orig_info, ".flac")
    if not ok or a0 is None:
        return False, reason, {}

    orig_flac_md5 = flac_md5(src)
    orig_dur = parse_duration(orig_info)
    r = subprocess.run(
        ["flac", f"-{level}", "--verify", "--silent", "--force", "-o", str(staging_path), str(src)],
        capture_output=True, text=True, check=False,
    )
    used_engine = f"libflac-{level}"
    if r.returncode != 0:
        staging_path.unlink(missing_ok=True)
        sfmt, _ = choose_sample_fmt(a0)
        cmd_ff = [
            "ffmpeg", "-v", "error", "-y", "-i", str(src),
            "-map", "0:a:0", "-map", "0:v:0?", "-map_metadata", "0",
            "-c:v", "copy", "-disposition:v:0", "attached_pic",
            "-c:a", "flac", "-compression_level", str(level), "-sample_fmt", sfmt,
            str(staging_path),
        ]
        rf = subprocess.run(cmd_ff, capture_output=True, text=True, check=False)
        if rf.returncode != 0:
            return False, f"flac_and_ffmpeg_failed:{r.stderr.strip()[:100]}|{rf.stderr.strip()[:100]}", {}
        used_engine = f"ffmpeg-flac-{level}"
        p1, p2 = pcm_md5(src), pcm_md5(staging_path)
        if not p1 or not p2 or p1 != p2:
            return False, f"pcm_md5_mismatch:{p1}!={p2}", {}

    if not staging_path.exists() or staging_path.stat().st_size == 0:
        return False, "empty_output", {}
    if not flac_test(staging_path):
        return False, "flac_test_failed", {}

    new_flac_md5 = flac_md5(staging_path)
    if orig_flac_md5 and orig_flac_md5 != "0" * 32 and new_flac_md5 != orig_flac_md5:
        p1, p2 = pcm_md5(src), pcm_md5(staging_path)
        if not p1 or not p2 or p1 != p2:
            return False, f"md5_mismatch:{orig_flac_md5}!={new_flac_md5}", {}

    new_info = probe(staging_path)
    new_dur = parse_duration(new_info)
    if orig_dur is not None and new_dur is not None and abs(new_dur - orig_dur) > 0.05:
        return False, f"duration_mismatch:{orig_dur:.3f}!={new_dur:.3f}", {}

    orig_size = orig_st.st_size
    new_size = staging_path.stat().st_size
    meta = {
        "engine": used_engine,
        "orig_codec": "flac",
        "orig_size": orig_size,
        "new_size": min(orig_size, new_size),
        "md5": new_flac_md5 or orig_flac_md5 or "",
        "sample_rate": int(a0.get("sample_rate") or 0),
        "bit_depth": int(a0.get("bits_per_raw_sample") or 0),
        "duration": round(new_dur or orig_dur or 0.0, 3),
    }

    if new_size < orig_size:
        safe_atomic_replace(staging_path, src, orig_st)
        final_st = src.stat()
        meta["status"] = "recompressed"
        meta["sig"] = file_sig(final_st)
        meta["new_size"] = final_st.st_size
    else:
        staging_path.unlink(missing_ok=True)
        cur_mode = orig_st.st_mode & 0o7777
        if (cur_mode & 0o440) != 0o440:
            os.chmod(src, cur_mode | 0o440)
            orig_st = src.stat()
        meta["status"] = "already_optimal"
        meta["sig"] = file_sig(orig_st)
        meta["new_size"] = orig_size
    return True, meta["status"], meta


def encode_non_flac(
    src: Path,
    dst: Path,
    staging_path: Path,
    level: str,
    *,
    owner_ref_st: os.stat_result | None = None,
) -> tuple[bool, str, dict[str, Any]]:
    orig_st = src.stat()
    ext = src.suffix.lower()
    orig_info = probe(src)
    if not orig_info:
        return False, "ffprobe_failed", {}
    ok, reason, a0, cover = analyze_streams(orig_info, ext)
    if not ok or a0 is None:
        return False, reason, {}

    orig_codec = (a0.get("codec_name") or "").lower()
    orig_dur = parse_duration(orig_info)
    lossless_src = is_integer_lossless(orig_codec)
    sfmt, nominal_bits = choose_sample_fmt(a0)

    cmd = ["ffmpeg", "-v", "error", "-y", "-i", str(src), "-map", "0:a:0"]
    if cover is not None:
        c_idx = cover.get("index")
        c_codec = (cover.get("codec_name") or "").lower()
        cmd += ["-map", f"0:{c_idx}"]
        cmd += ["-c:v", "copy" if c_codec in IMAGE_CODECS_DIRECT else "png"]
        cmd += ["-disposition:v:0", "attached_pic", "-metadata:s:v:0", "comment=Cover (front)"]
    cmd += [
        "-map_metadata", "0",
        "-metadata", "major_brand=",
        "-metadata", "minor_version=",
        "-metadata", "compatible_brands=",
        "-c:a", "flac",
        "-compression_level", str(level),
        "-sample_fmt", sfmt,
        str(staging_path),
    ]

    r = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if r.returncode != 0:
        return False, f"ffmpeg_failed:{r.stderr.strip()[:200]}", {}
    if not staging_path.exists() or staging_path.stat().st_size == 0:
        return False, "empty_output", {}

    normalize_flac_tags(staging_path)
    if not flac_test(staging_path):
        return False, "flac_test_failed", {}

    md5_val = flac_md5(staging_path)
    if not md5_val or md5_val == "0" * 32:
        return False, "invalid_streaminfo_md5", {}

    new_info = probe(staging_path)
    if not new_info:
        return False, "output_probe_failed", {}
    _, _, na0, _ = analyze_streams(new_info, ".flac")
    if not na0 or na0.get("codec_name") != "flac":
        return False, "output_not_flac", {}

    new_dur = parse_duration(new_info)
    tol = 0.05 if lossless_src else 0.25
    if orig_dur is not None and new_dur is not None and abs(new_dur - orig_dur) > tol:
        return False, f"duration_mismatch:{orig_dur:.3f}!={new_dur:.3f}", {}

    if lossless_src:
        p1, p2 = pcm_md5(src), pcm_md5(staging_path)
        if not p1 or not p2 or p1 != p2:
            return False, f"pcm_md5_mismatch:{p1}!={p2}", {}

    safe_atomic_replace(staging_path, dst, owner_ref_st or orig_st)
    final_st = dst.stat()
    meta = {
        "engine": f"ffmpeg-flac-{level}",
        "orig_codec": orig_codec,
        "orig_ext": ext,
        "orig_size": orig_st.st_size,
        "new_size": final_st.st_size,
        "lossless_verified_pcm": lossless_src,
        "md5": md5_val,
        "sample_rate": int(na0.get("sample_rate") or 0),
        "bit_depth": int(na0.get("bits_per_raw_sample") or nominal_bits),
        "duration": round(new_dur or orig_dur or 0.0, 3),
        "status": "converted",
        "sig": file_sig(final_st),
    }
    return True, "converted", meta


def standardize_downloaded_audio(
    src_path: Path,
    dest_path: Path,
    cfg: dict[str, Any],
    *,
    owner_ref_dir: Path | None = None,
) -> tuple[bool, str, dict[str, Any]]:
    """Optimize a freshly downloaded audio file (from Antra) to FLAC-8 and place at `dest_path`."""
    paths = state_paths(cfg)
    paths["staging"].mkdir(parents=True, exist_ok=True)
    ref_st = owner_ref_dir.stat() if owner_ref_dir and owner_ref_dir.exists() else None
    final_dst = dest_path.with_suffix(".flac")
    staging = paths["staging"] / f"dl_{os.getpid()}_{threading.get_ident()}_{int(time.time()*1000)}.flac"
    level = str(cfg["flac"].get("compression_level", "8"))

    try:
        if src_path.suffix.lower() == ".flac":
            ok, status, meta = encode_existing_flac(src_path, staging, level)
            if not ok:
                return False, status, {}
            normalize_flac_tags(src_path)
            safe_atomic_replace(src_path, final_dst, ref_st or src_path.stat())
            final_st = final_dst.stat()
            meta["sig"] = file_sig(final_st)
            meta["new_size"] = final_st.st_size
            meta["level"] = level
            meta["converted_at"] = datetime.now(timezone.utc).isoformat()
        else:
            ok, status, meta = encode_non_flac(src_path, final_dst, staging, level, owner_ref_st=ref_st)
            if not ok:
                return False, status, {}
            src_path.unlink(missing_ok=True)
            meta["level"] = level
            meta["converted_at"] = datetime.now(timezone.utc).isoformat()

        # Record in FLAC state ledger so watcher doesn't re-encode
        with LOCK_STATE:
            state = load_json(paths["flac_state"], {"files": {}, "summary": {}})
            state.setdefault("files", {})[os.path.realpath(final_dst)] = meta
            atomic_write_json(paths["flac_state"], state)
        return True, meta.get("status", "converted"), meta
    finally:
        staging.unlink(missing_ok=True)


def snapshot_db_for_file(
    db_path: Path,
    old_abs: Path,
    new_abs: Path,
    libs: list[dict[str, Any]],
) -> dict[str, Any] | None:
    m_old = map_path_to_library(old_abs, libs)
    m_new = map_path_to_library(new_abs, libs)
    if not m_old or not m_new or not db_path.exists():
        return None
    lib_id, old_rel = m_old
    _, new_rel = m_new
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        mf = conn.execute(
            "SELECT id, path, library_id FROM media_file WHERE library_id = ? AND path = ?",
            (lib_id, old_rel),
        ).fetchone()
        if not mf:
            return None
        old_id = mf["id"]
        anns = [
            dict(r)
            for r in conn.execute(
                "SELECT user_id, item_id, item_type, play_count, play_date, rating, starred, starred_at, rated_at "
                "FROM annotation WHERE item_id = ? AND item_type = 'media_file'",
                (old_id,),
            ).fetchall()
        ]
        pt_rows = [
            dict(r)
            for r in conn.execute(
                "SELECT id, playlist_id, media_file_id FROM playlist_tracks WHERE media_file_id = ?",
                (old_id,),
            ).fetchall()
        ]
        if not anns and not pt_rows:
            return None
        return {
            "library_id": lib_id,
            "old_id": old_id,
            "old_rel": old_rel,
            "new_rel": new_rel,
            "annotations": anns,
            "playlist_tracks": pt_rows,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
    finally:
        conn.close()


def apply_pending_migrations(cfg: dict[str, Any], restart_if_changed: bool = True) -> tuple[int, int]:
    paths = state_paths(cfg)
    pending: list[dict[str, Any]] = load_json(paths["pending_migrations"], [])
    db_path = Path(cfg["navidrome"]["db_path"])
    if not pending or not db_path.exists():
        return 0, 0

    conn = sqlite3.connect(str(db_path), timeout=30)
    conn.execute("PRAGMA busy_timeout = 30000")
    remaining: list[dict[str, Any]] = []
    migrated_anns = 0
    migrated_pts = 0
    touched_playlists: set[str] = set()
    try:
        conn.execute("BEGIN IMMEDIATE")
        for item in pending:
            lib_id = item["library_id"]
            new_rel = item["new_rel"]
            old_id = item["old_id"]
            row = conn.execute(
                "SELECT id FROM media_file WHERE library_id = ? AND path = ?",
                (lib_id, new_rel),
            ).fetchone()
            if not row:
                remaining.append(item)
                continue
            new_id = row[0]
            for ann in item.get("annotations", []):
                uid = ann["user_id"]
                existing = conn.execute(
                    "SELECT play_count, play_date, rating, starred, starred_at, rated_at "
                    "FROM annotation WHERE user_id = ? AND item_id = ? AND item_type = 'media_file'",
                    (uid, new_id),
                ).fetchone()
                if existing:
                    pc = max(int(existing[0] or 0), int(ann.get("play_count") or 0))
                    pd = max(filter(None, [existing[1], ann.get("play_date")]), default=None)
                    rt = max(int(existing[2] or 0), int(ann.get("rating") or 0))
                    st = max(int(existing[3] or 0), int(ann.get("starred") or 0))
                    sa = max(filter(None, [existing[4], ann.get("starred_at")]), default=None)
                    ra = max(filter(None, [existing[5], ann.get("rated_at")]), default=None)
                    conn.execute(
                        "UPDATE annotation SET play_count=?, play_date=?, rating=?, starred=?, starred_at=?, rated_at=? "
                        "WHERE user_id=? AND item_id=? AND item_type='media_file'",
                        (pc, pd, rt, st, sa, ra, uid, new_id),
                    )
                else:
                    conn.execute(
                        "INSERT INTO annotation (user_id, item_id, item_type, play_count, play_date, rating, starred, starred_at, rated_at) "
                        "VALUES (?, ?, 'media_file', ?, ?, ?, ?, ?, ?)",
                        (
                            uid, new_id, ann.get("play_count") or 0, ann.get("play_date"),
                            ann.get("rating") or 0, ann.get("starred") or 0,
                            ann.get("starred_at"), ann.get("rated_at"),
                        ),
                    )
                if old_id != new_id:
                    conn.execute(
                        "DELETE FROM annotation WHERE user_id = ? AND item_id = ? AND item_type = 'media_file'",
                        (uid, old_id),
                    )
                migrated_anns += 1

            for pt in item.get("playlist_tracks", []):
                pid = pt["playlist_id"]
                pos = pt["id"]
                if conn.execute("SELECT 1 FROM playlist_tracks WHERE playlist_id = ? AND media_file_id = ?", (pid, new_id)).fetchone():
                    if old_id != new_id:
                        conn.execute("DELETE FROM playlist_tracks WHERE playlist_id = ? AND media_file_id = ?", (pid, old_id))
                    touched_playlists.add(pid)
                    continue
                exists_old = conn.execute("SELECT id FROM playlist_tracks WHERE playlist_id = ? AND media_file_id = ?", (pid, old_id)).fetchone()
                if exists_old:
                    conn.execute("UPDATE playlist_tracks SET media_file_id = ? WHERE playlist_id = ? AND id = ?", (new_id, pid, exists_old[0]))
                else:
                    if conn.execute("SELECT 1 FROM playlist_tracks WHERE playlist_id = ? AND id = ?", (pid, pos)).fetchone():
                        max_id = conn.execute("SELECT COALESCE(MAX(id), 0) FROM playlist_tracks WHERE playlist_id = ?", (pid,)).fetchone()[0]
                        pos = int(max_id) + 1
                    conn.execute("INSERT INTO playlist_tracks (id, playlist_id, media_file_id) VALUES (?, ?, ?)", (pos, pid, new_id))
                touched_playlists.add(pid)
                migrated_pts += 1

        for pid in touched_playlists:
            stats = conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(mf.duration), 0), COALESCE(SUM(mf.size), 0) "
                "FROM playlist_tracks pt JOIN media_file mf ON mf.id = pt.media_file_id WHERE pt.playlist_id = ?",
                (pid,),
            ).fetchone()
            conn.execute(
                "UPDATE playlist SET song_count = ?, duration = ?, size = ?, updated_at = ? WHERE id = ?",
                (stats[0], stats[1], stats[2], datetime.now(timezone.utc).isoformat(), pid),
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    atomic_write_json(paths["pending_migrations"], remaining)
    if migrated_anns or migrated_pts:
        _log(f"restored {migrated_anns} annotations & {migrated_pts} playlist_tracks; remaining={len(remaining)}")
        if restart_if_changed:
            subprocess.run(["systemctl", "restart", "navidrome.service"], check=False)
    return migrated_anns, migrated_pts


def process_one(
    src: Path,
    cfg: dict[str, Any],
    state_files: dict[str, Any],
    libs: list[dict[str, Any]],
    force: bool = False,
) -> dict[str, Any]:
    if not src.exists():
        return {"path": str(src), "status": "missing"}
    st = src.stat()
    if st.st_size == 0:
        return {"path": str(src), "status": "skipped_empty"}

    paths = state_paths(cfg)
    ext = src.suffix.lower()
    rp = os.path.realpath(src)
    sig = file_sig(st)
    level = str(cfg["flac"].get("compression_level", "8"))

    if ext == ".flac" and not force:
        with LOCK_STATE:
            prev = state_files.get(rp)
        if prev and prev.get("sig") == sig and prev.get("level") == level and prev.get("status") in ("recompressed", "already_optimal", "converted"):
            return {"path": str(src), "status": "cached_skip"}

    paths["staging"].mkdir(parents=True, exist_ok=True)
    staging = paths["staging"] / f"work_{os.getpid()}_{threading.get_ident()}_{int(time.time()*1000)}.flac"
    try:
        if ext == ".flac":
            ok, status, meta = encode_existing_flac(src, staging, level)
            if not ok:
                _log(f"[skip/err] {src}: {status}")
                return {"path": str(src), "status": "error", "reason": status}
            meta["level"] = level
            meta["converted_at"] = datetime.now(timezone.utc).isoformat()
            with LOCK_STATE:
                state_files[rp] = meta
            if status == "recompressed":
                _log(f"[flac-8] {src.name}: {meta['orig_size']/1e6:.2f}MB -> {meta['new_size']/1e6:.2f}MB")
            return {"path": str(src), "status": status, "meta": meta, "old_path": src, "new_path": src}

        dst = src.with_suffix(".flac")
        if dst.exists():
            _log(f"[collision] skipping {src} because {dst} already exists")
            return {"path": str(src), "status": "skipped_collision", "reason": f"target_exists:{dst}"}

        snap = snapshot_db_for_file(Path(cfg["navidrome"]["db_path"]), src, dst, libs)
        ok, status, meta = encode_non_flac(src, dst, staging, level)
        if not ok:
            _log(f"[skip/err] {src}: {status}")
            return {"path": str(src), "status": "error", "reason": status}
        if snap:
            with LOCK_STATE:
                pending = load_json(paths["pending_migrations"], [])
                pending.append(snap)
                atomic_write_json(paths["pending_migrations"], pending)

        src.unlink()
        meta["level"] = level
        meta["converted_at"] = datetime.now(timezone.utc).isoformat()
        with LOCK_STATE:
            state_files[os.path.realpath(dst)] = meta
            state_files.pop(rp, None)
        _log(f"[convert] {src.name} ({meta['orig_codec']}, {meta['bit_depth']}-bit) -> {dst.name}")
        return {"path": str(src), "status": "converted", "meta": meta, "old_path": src, "new_path": dst}
    except Exception as exc:
        _log(f"[exception] {src}: {exc}")
        return {"path": str(src), "status": "error", "reason": str(exc)}
    finally:
        staging.unlink(missing_ok=True)


def _sync_playlists_pass(cfg: dict[str, Any], all_playlists: list[Path]) -> list[str]:
    if not cfg["playlists"].get("auto_sync_library_playlists", True):
        return []
    synced: list[str] = []
    project_m3u8 = bool(cfg["playlists"].get("project_m3u8", True))
    for pf in all_playlists:
        ext = pf.suffix.lower()
        if ext == ".xspf":
            if project_m3u8:
                m3u8_p = pf.with_suffix(".m3u8")
                if not m3u8_p.exists() or pf.stat().st_mtime > m3u8_p.stat().st_mtime:
                    try:
                        standardize_playlist_file(pf, write_projection=True, enrich_flac=False)
                        synced.append(str(m3u8_p))
                    except Exception as exc:
                        _log(f"[playlist-err] {pf}: {exc}")
        elif ext in (".m3u8", ".m3u", ".pls", ".jspf", ".cue", ".asx", ".wpl"):
            xspf_p = pf.with_suffix(".xspf")
            if not xspf_p.exists() or pf.stat().st_mtime > xspf_p.stat().st_mtime:
                # Only auto-create .m3u8 if source isn't already .m3u8 (and skip .m3u when .m3u8 already exists to avoid dupes!)
                if ext == ".m3u" and pf.with_suffix(".m3u8").exists():
                    continue
                try:
                    standardize_playlist_file(pf, write_projection=(project_m3u8 and ext != ".m3u8"), enrich_flac=True)
                    synced.append(str(xspf_p))
                except Exception as exc:
                    _log(f"[playlist-err] {pf}: {exc}")
    return synced


def run_pass(
    cfg: dict[str, Any],
    *,
    dry_run: bool = False,
    force: bool = False,
    stability_tracker: dict[str, tuple[str, float]] | None = None,
) -> dict[str, Any]:
    maybe_migrate_legacy_state(cfg)
    paths = state_paths(cfg)
    state = load_json(paths["flac_state"], {"files": {}, "summary": {}})
    state_files: dict[str, Any] = state.setdefault("files", {})
    libs = get_libraries(cfg["navidrome"]["db_path"])
    roots = effective_roots(cfg)

    audio_files, playlist_files = walk_candidates(roots)
    extra_dirs = [Path(p) for p in cfg["flac"].get("extra_playlist_dirs", [])]
    extra_pls: list[Path] = []
    for d in extra_dirs:
        if d.exists():
            _, pl = walk_candidates([d])
            extra_pls.extend(pl)
    all_playlists = list({os.path.realpath(p): p for p in (playlist_files + extra_pls)}.values())

    now = time.time()
    level = str(cfg["flac"].get("compression_level", "8"))
    min_age = float(cfg["flac"].get("min_age_seconds", 30))
    stability_sec = float(cfg["flac"].get("stability_seconds", 10))
    work: list[Path] = []
    cached = 0
    empty = 0
    waiting = 0

    for p in audio_files:
        try:
            st = p.stat()
        except FileNotFoundError:
            continue
        if st.st_size == 0:
            empty += 1
            continue
        ext = p.suffix.lower()
        rp = os.path.realpath(p)
        sig = file_sig(st)
        if ext == ".flac" and not force:
            prev = state_files.get(rp)
            if prev and prev.get("sig") == sig and prev.get("level") == level and prev.get("status") in ("recompressed", "already_optimal", "converted"):
                cached += 1
                continue
        if stability_tracker is not None:
            if (now - st.st_mtime) < min_age:
                waiting += 1
                continue
            prev_trk = stability_tracker.get(rp)
            if prev_trk is None or prev_trk[0] != sig:
                stability_tracker[rp] = (sig, now)
                waiting += 1
                continue
            if (now - prev_trk[1]) < stability_sec:
                waiting += 1
                continue
        work.append(p)

    if stability_tracker is not None:
        live = {os.path.realpath(p) for p in audio_files}
        for k in list(stability_tracker.keys()):
            if k not in live:
                stability_tracker.pop(k, None)

    work.sort(key=lambda p: (0 if p.suffix.lower() != ".flac" else 1, str(p)))

    if dry_run:
        non_flac = [str(p) for p in work if p.suffix.lower() != ".flac"]
        flacs = [str(p) for p in work if p.suffix.lower() == ".flac"]
        return {
            "roots": [str(r) for r in roots],
            "total_audio": len(audio_files),
            "cached_already_lvl8": cached,
            "empty_skipped": empty,
            "pending_non_flac": len(non_flac),
            "pending_flac_recheck": len(flacs),
            "playlists_found": [str(p) for p in all_playlists],
            "non_flac_samples": non_flac[:50],
        }

    synced_pls = _sync_playlists_pass(cfg, all_playlists) if stability_tracker is None or not work else []
    if not work:
        apply_pending_migrations(cfg, restart_if_changed=True)
        return {"processed": 0, "cached": cached, "empty": empty, "waiting": waiting, "synced_playlists": synced_pls}

    workers = max(1, int(cfg["flac"].get("workers", 3)))
    replacements: list[tuple[Path, Path]] = []
    scan_targets: list[tuple[int, str]] = []
    counts: dict[str, int] = {}

    done_n = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(process_one, p, cfg, state_files, libs, force): p for p in work}
        for fut in concurrent.futures.as_completed(futs):
            res = fut.result()
            sk = res["status"]
            counts[sk] = counts.get(sk, 0) + 1
            if sk in ("converted", "recompressed"):
                if sk == "converted":
                    replacements.append((res["old_path"], res["new_path"]))
                m = map_path_to_library(res["new_path"], libs)
                if m:
                    scan_targets.append((m[0], os.path.dirname(m[1]) or "."))
            done_n += 1
            if done_n % 25 == 0 or done_n == len(work):
                with LOCK_STATE:
                    atomic_write_json(paths["flac_state"], state)

    updated_pls = update_all_playlists_on_rename(all_playlists, replacements)
    synced_pls.extend(_sync_playlists_pass(cfg, all_playlists))

    orig_total = sum(v.get("orig_size", 0) for v in state_files.values())
    new_total = sum(v.get("new_size", 0) for v in state_files.values())
    state["summary"] = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "tracked_files": len(state_files),
        "converted_from_non_flac": sum(1 for v in state_files.values() if v.get("status") == "converted"),
        "recompressed_flac": sum(1 for v in state_files.values() if v.get("status") == "recompressed"),
        "already_optimal_flac": sum(1 for v in state_files.values() if v.get("status") == "already_optimal"),
        "total_orig_bytes": orig_total,
        "total_new_bytes": new_total,
        "net_delta_bytes": new_total - orig_total,
        "last_run_counts": counts,
        "last_updated_playlists": updated_pls,
        "last_synced_playlists": synced_pls,
    }
    atomic_write_json(paths["flac_state"], state)

    if scan_targets:
        trigger_navidrome_scan(cfg, targets=scan_targets)
    if replacements or paths["pending_migrations"].exists():
        apply_pending_migrations(cfg, restart_if_changed=True)
    return {
        "processed": len(work),
        "counts": counts,
        "updated_playlists": updated_pls,
        "synced_playlists": synced_pls,
        "summary": state["summary"],
    }


def get_status(cfg: dict[str, Any]) -> dict[str, Any]:
    maybe_migrate_legacy_state(cfg)
    paths = state_paths(cfg)
    state = load_json(paths["flac_state"], {})
    pending = load_json(paths["pending_migrations"], [])
    return {
        "roots": [str(r) for r in effective_roots(cfg)],
        "state_file": str(paths["flac_state"]),
        "pending_db_migrations": len(pending),
        "paused_for_minecraft": minecraft_active(cfg),
        "summary": state.get("summary", {}),
    }


def acquire_lock(cfg: dict[str, Any]):
    paths = state_paths(cfg)
    paths["state_dir"].mkdir(parents=True, exist_ok=True)
    fh = open(paths["lock"], "w")
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        fh.close()
        return None
    return fh
