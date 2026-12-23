"""Stage 2 — Antra Lossless Downloader & Async Batch Queue Manager.

Refactored from `tinapple-music-queuer` with zero hardcoded credentials:
- Resolves single tracks, albums, and playlists via Antra (`https://antra.hoshi.cfd`).
- Auto-chunks large playlists into `<= max_batch_size` (100) batches.
- Streams live WebSocket progress updates into `/var/lib/antrarr/queue.json`.
- Extracts downloads into staging outside Navidrome watch paths, immediately runs
  Stage 3 FLAC Level 8 standardization + tag normalization, places verified `.flac`
  files into the authenticated user's assigned Navidrome library, updates canonical
  `.xspf` + synced `.m3u8` playlists, and triggers targeted `navidrome scan`.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import threading
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests
import websockets

from .config import state_paths
from .navidrome import sanitize_name, trigger_navidrome_scan
from .playlists import (
    PlaylistTrack,
    append_track_to_playlist,
    enrich_local_tracks,
    Playlist,
    write_xspf,
    write_m3u8,
)
from .stage3_flac import atomic_write_json, load_json, standardize_downloaded_audio, AUDIO_EXTS

_QUEUE_LOCK = threading.Lock()


def _log(msg: str) -> None:
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"[{ts}] [stage2] {msg}", flush=True)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class AntraSession:
    def __init__(self, cfg: dict[str, Any]) -> None:
        a = cfg["antra"]
        self.base_url = a["base_url"].rstrip("/")
        self.username = a.get("username", "")
        self.password = a.get("password", "")
        self.format = a.get("format", "lossless-16")
        self.max_batch_size = int(a.get("max_batch_size", 100))
        self.user_agent = a.get("user_agent", "Antrarr/1.0")
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": self.user_agent})
        self.logged_in = False
        self.last_quota: dict[str, Any] = {}

    def login(self) -> dict[str, Any]:
        if not self.username or not self.password:
            raise RuntimeError("Antra credentials not configured in config.json (antra.username / antra.password)")
        res = self.session.post(
            f"{self.base_url}/api/auth/login",
            json={"username": self.username, "password": self.password},
            timeout=20,
        )
        if res.status_code != 200:
            raise RuntimeError(f"Antra login failed: HTTP {res.status_code} {res.text[:200]}")
        data = res.json()
        self.logged_in = True
        self.last_quota = {
            k: data.get(k)
            for k in ("username", "tracks_left", "tracks_limit", "albums_today", "albums_limit", "playlists_today", "playlists_limit")
            if k in data
        }
        return data

    def ensure_login(self) -> None:
        if not self.logged_in:
            self.login()

    def get_account_quota(self) -> dict[str, Any]:
        try:
            self.login()
            return self.last_quota
        except Exception as exc:
            return {"error": str(exc)}

    def resolve(self, url: str) -> dict[str, Any]:
        self.ensure_login()
        res = self.session.post(
            f"{self.base_url}/api/resolve",
            json={"url": url, "format": self.format},
            timeout=45,
        )
        if res.status_code == 401:
            self.login()
            res = self.session.post(
                f"{self.base_url}/api/resolve",
                json={"url": url, "format": self.format},
                timeout=45,
            )
        if res.status_code != 200:
            raise RuntimeError(f"Failed to resolve {url}: HTTP {res.status_code} {res.text[:240]}")
        return res.json()

    def create_job(
        self,
        url: str,
        start_idx: int,
        end_idx: int,
        *,
        max_retries: int = 12,
        retry_delay: int = 30,
    ) -> dict[str, Any]:
        self.ensure_login()
        payload = {
            "url": url,
            "format": self.format,
            "start_index": start_idx,
            "end_index": end_idx,
            "client_packaging": False,
        }
        for attempt in range(1, max_retries + 1):
            res = self.session.post(f"{self.base_url}/api/jobs", json=payload, timeout=30)
            if res.status_code in (200, 201):
                return res.json()
            if res.status_code == 429:
                _log(f"Antra busy (429), attempt {attempt}/{max_retries}, sleeping {retry_delay}s")
                time.sleep(retry_delay)
                continue
            if res.status_code == 401:
                self.login()
                continue
            raise RuntimeError(f"Failed to create Antra job: HTTP {res.status_code} {res.text[:240]}")
        raise RuntimeError(f"Antra stayed busy after {max_retries} attempts")

    async def stream_job(
        self,
        job_id: str,
        ws_token: str,
        on_progress=None,
        on_track_failed=None,
    ) -> dict[str, Any]:
        cookie_header = "; ".join(f"{c.name}={c.value}" for c in self.session.cookies)
        host = self.base_url.replace("https://", "").replace("http://", "")
        scheme = "wss" if self.base_url.startswith("https://") else "ws"
        ws_url = f"{scheme}://{host}/api/jobs/{job_id}/ws?ws_token={ws_token}"
        headers = {"User-Agent": self.user_agent, "Cookie": cookie_header}
        async with websockets.connect(ws_url, additional_headers=headers, ping_interval=20, ping_timeout=60) as ws:
            async for raw in ws:
                try:
                    evt = json.loads(raw)
                except Exception:
                    continue
                et = evt.get("type")
                if et == "track_done" and on_progress:
                    on_progress(int(evt.get("done") or 0), int(evt.get("total") or 0), str(evt.get("title") or ""))
                elif et == "track_failed" and on_track_failed:
                    on_track_failed(str(evt.get("title") or ""), str(evt.get("error") or "Unknown error"))
                elif et == "complete":
                    return evt
                elif et == "error":
                    raise RuntimeError(str(evt.get("message") or "Antra job error"))
        raise RuntimeError("WebSocket closed before completion event")

    def download_to_staging(self, job_id: str, filename: str, staging_dir: Path) -> list[Path]:
        staging_dir.mkdir(parents=True, exist_ok=True)
        dl_url = f"{self.base_url}/api/jobs/{job_id}/download"
        safe_fn = sanitize_name(filename, f"{job_id}.zip")
        tmp_pkg = staging_dir / f"pkg_{job_id}_{safe_fn}"
        with self.session.get(dl_url, stream=True, timeout=240) as r:
            r.raise_for_status()
            with open(tmp_pkg, "wb") as fh:
                for chunk in r.iter_content(chunk_size=1024 * 1024):
                    if chunk:
                        fh.write(chunk)

        extracted: list[Path] = []
        extract_dir = staging_dir / f"ext_{job_id}"
        extract_dir.mkdir(parents=True, exist_ok=True)
        if zipfile.is_zipfile(tmp_pkg):
            with zipfile.ZipFile(tmp_pkg, "r") as zf:
                for member in zf.infolist():
                    if member.is_dir():
                        continue
                    bn = os.path.basename(member.filename)
                    if not bn or bn.startswith("."):
                        continue
                    if Path(bn).suffix.lower() not in AUDIO_EXTS:
                        continue
                    out = extract_dir / bn
                    with zf.open(member) as src, open(out, "wb") as dst:
                        shutil.copyfileobj(src, dst)
                    extracted.append(out)
            tmp_pkg.unlink(missing_ok=True)
        else:
            clean_name = os.path.basename(safe_fn) or "track.flac"
            if Path(clean_name).suffix.lower() not in AUDIO_EXTS:
                clean_name += ".flac"
            out = extract_dir / clean_name
            shutil.move(str(tmp_pkg), str(out))
            extracted.append(out)
        return extracted


class QueueManager:
    def __init__(self, cfg: dict[str, Any]) -> None:
        self.cfg = cfg
        self.paths = state_paths(cfg)
        self.client = AntraSession(cfg)

    def load_queue(self) -> dict[str, Any]:
        with _QUEUE_LOCK:
            data = load_json(self.paths["queue"], {"items": []})
            if not isinstance(data, dict) or "items" not in data:
                return {"items": []}
            return data

    def save_queue(self, q: dict[str, Any]) -> None:
        with _QUEUE_LOCK:
            atomic_write_json(self.paths["queue"], q)

    def heal_interrupted(self) -> None:
        q = self.load_queue()
        changed = False
        for it in q.get("items", []):
            if it.get("status") in ("in_progress", "downloading", "extracting", "compressing_flac8", "scanning_navidrome"):
                it["status"] = "pending"
                it["stage"] = "queued"
                changed = True
            for b in it.get("batches", []):
                if b.get("status") == "in_progress":
                    b["status"] = "pending"
                    changed = True
        if changed:
            self.save_queue(q)
            _log("healed interrupted queue items back to pending")

    def enqueue(
        self,
        url: str,
        *,
        library_id: int,
        lib_root: str,
        dest_dir: str,
        title: str = "",
        artist: str = "",
        album: str = "",
        playlist_name: str = "",
        recording_mbid: str = "",
        spotify_uri: str = "",
        apple_music_url: str = "",
        requested_by: str = "",
        cover_url: str = "",
        resolve_now: bool = True,
    ) -> dict[str, Any]:
        total_tracks = 1
        release_name = title or "Download"
        release_type = "track"
        if resolve_now:
            try:
                info = self.client.resolve(url)
                tracks = info.get("tracks") or []
                total_tracks = max(1, len(tracks))
                release_type = str(info.get("release_type") or ("track" if total_tracks == 1 else "playlist"))
                if not title:
                    release_name = str(tracks[0].get("title") if total_tracks == 1 and tracks else info.get("release_name") or "Download")
                if not artist:
                    artist = str(info.get("artist") or (tracks[0].get("artist") if tracks else "") or "")
                if not album:
                    album = str(info.get("release_name") or "")
                if not cover_url:
                    cover_url = str(info.get("artwork_url") or "")
            except Exception as exc:
                _log(f"[warn] pre-resolve failed for {url}: {exc}")

        max_batch = int(self.cfg["antra"].get("max_batch_size", 100))
        batches = []
        for start in range(0, total_tracks, max_batch):
            end = min(start + max_batch, total_tracks)
            batches.append({
                "start": start,
                "end": end,
                "status": "pending",
                "done": 0,
                "total": end - start,
                "failed_tracks": [],
            })

        item = {
            "id": f"q_{int(time.time() * 1000)}_{os.getpid()}",
            "url": url,
            "name": release_name,
            "title": title or release_name,
            "artist": artist,
            "album": album,
            "release_type": release_type,
            "cover_url": cover_url,
            "recording_mbid": recording_mbid,
            "spotify_uri": spotify_uri,
            "apple_music_url": apple_music_url,
            "library_id": int(library_id),
            "lib_root": str(lib_root),
            "dest_dir": str(dest_dir),
            "playlist_name": playlist_name or self.cfg["playlists"].get("discover_playlist_name", "ListenBrainz Discover"),
            "requested_by": requested_by,
            "total_tracks": total_tracks,
            "batches": batches,
            "status": "pending",
            "stage": "queued",
            "current_track": "",
            "downloaded_files": [],
            "added_at": _now_iso(),
            "completed_at": None,
            "error": None,
        }
        q = self.load_queue()
        q["items"].append(item)
        self.save_queue(q)
        _log(f"enqueued '{release_name}' ({total_tracks} tracks) -> {dest_dir}")
        return item

    def list_items(self, allowed_library_ids: set[int] | None = None) -> list[dict[str, Any]]:
        q = self.load_queue()
        items = q.get("items", [])
        if allowed_library_ids is None:
            return items
        return [it for it in items if int(it.get("library_id", -1)) in allowed_library_ids]

    def retry(self, target_id: str | None = None) -> int:
        q = self.load_queue()
        count = 0
        for idx, it in enumerate(q.get("items", []), 1):
            if target_id and it.get("id") != target_id and str(target_id) != str(idx):
                continue
            had = False
            for b in it.get("batches", []):
                if b.get("status") == "failed":
                    b["status"] = "pending"
                    b["error"] = None
                    count += 1
                    had = True
            if had or it.get("status") in ("failed", "partial"):
                it["status"] = "pending"
                it["stage"] = "queued"
                it["error"] = None
        self.save_queue(q)
        return count

    def remove(self, target_id: str) -> bool:
        q = self.load_queue()
        orig = len(q.get("items", []))
        q["items"] = [
            it for idx, it in enumerate(q.get("items", []), 1)
            if not (it.get("id") == target_id or str(target_id) == str(idx))
        ]
        self.save_queue(q)
        return len(q["items"]) < orig

    def clear_errors(self) -> int:
        q = self.load_queue()
        cleared = 0
        for it in q.get("items", []):
            if it.get("error"):
                it["error"] = None
                cleared += 1
            for b in it.get("batches", []):
                if b.get("failed_tracks"):
                    b["failed_tracks"] = []
                    cleared += 1
                if b.get("error"):
                    b["error"] = None
                    cleared += 1
        self.save_queue(q)
        return cleared

    def _update_item(self, item_id: str, mutator) -> None:
        q = self.load_queue()
        for it in q.get("items", []):
            if it.get("id") == item_id:
                mutator(it)
                break
        self.save_queue(q)

    def _record_playlist_entry(self, item: dict[str, Any], flac_path: Path, meta: dict[str, Any]) -> None:
        lib_root = Path(item["lib_root"])
        pls_name = sanitize_name(item.get("playlist_name") or "ListenBrainz Discover", "ListenBrainz Discover")
        xspf_path = lib_root / f"{pls_name}.xspf"
        m3u8_path = lib_root / f"{pls_name}.m3u8" if self.cfg["playlists"].get("project_m3u8", True) else None
        rel = os.path.relpath(flac_path, lib_root).replace("\\", "/")
        tr = PlaylistTrack(
            location=rel,
            title=item.get("title") or flac_path.stem,
            creator=item.get("artist") or "",
            album=item.get("album") or "",
            duration_ms=int(round(float(meta.get("duration") or 0) * 1000)),
            image=item.get("cover_url") or "",
            recording_mbid=item.get("recording_mbid") or "",
            spotify_uri=item.get("spotify_uri") or "",
            apple_music_url=item.get("apple_music_url") or "",
            flac_md5=meta.get("md5") or "",
            sample_rate=int(meta.get("sample_rate") or 0),
            bit_depth=int(meta.get("bit_depth") or 0),
            source="antra+listenbrainz" if item.get("recording_mbid") else "antra",
        )
        append_track_to_playlist(xspf_path, m3u8_path, tr, title=pls_name, ref_path=lib_root)
        # Enrich the newly appended entry from the actual FLAC tags on disk
        if xspf_path.exists():
            from .playlists import parse_xspf
            pl = parse_xspf(xspf_path)
            enrich_local_tracks(pl, lib_root)
            write_xspf(pl, xspf_path, ref_path=lib_root)
            if m3u8_path is not None:
                write_m3u8(pl, m3u8_path, ref_path=lib_root)

    def process_next_batch(self) -> bool:
        """Process one pending batch synchronously. Returns True if work was processed."""
        q = self.load_queue()
        target_item = None
        target_b_idx = None
        for it in q.get("items", []):
            if it.get("status") in ("pending", "in_progress", "partial"):
                for bi, b in enumerate(it.get("batches", [])):
                    if b.get("status") == "pending":
                        target_item = it
                        target_b_idx = bi
                        break
            if target_item is not None:
                break

        if target_item is None or target_b_idx is None:
            return False

        item_id = target_item["id"]
        batch = target_item["batches"][target_b_idx]
        dest_dir = Path(target_item["dest_dir"])
        lib_root = Path(target_item["lib_root"])
        dest_dir.mkdir(parents=True, exist_ok=True)
        # Match library root ownership when creating new subfolder
        if lib_root.exists():
            lst = lib_root.stat()
            try:
                os.chown(dest_dir, lst.st_uid, lst.st_gid)
            except PermissionError:
                pass
            os.chmod(dest_dir, (lst.st_mode & 0o7777) | 0o755)

        def _mark_start(it):
            it["status"] = "in_progress"
            it["stage"] = "resolving"
            it["batches"][target_b_idx]["status"] = "in_progress"

        self._update_item(item_id, _mark_start)

        try:
            job_info = self.client.create_job(target_item["url"], batch["start"], batch["end"])
            job_id = str(job_info["job_id"])
            ws_token = str(job_info["ws_token"])

            def _on_prog(done: int, total: int, cur_title: str):
                def _m(it):
                    it["stage"] = "downloading"
                    it["current_track"] = cur_title
                    it["batches"][target_b_idx]["done"] = done
                    it["batches"][target_b_idx]["total"] = total or it["batches"][target_b_idx]["total"]
                self._update_item(item_id, _m)

            def _on_fail(t_title: str, t_err: str):
                def _m(it):
                    it["batches"][target_b_idx].setdefault("failed_tracks", []).append(
                        {"title": t_title, "error": t_err, "time": _now_iso()}
                    )
                self._update_item(item_id, _m)

            evt = asyncio.run(self.client.stream_job(job_id, ws_token, on_progress=_on_prog, on_track_failed=_on_fail))
            filename = str(evt.get("filename") or f"{sanitize_name(target_item['name'])}.zip")

            self._update_item(item_id, lambda it: it.__setitem__("stage", "extracting"))
            staged_files = self.client.download_to_staging(job_id, filename, self.paths["download_staging"] / job_id)

            self._update_item(item_id, lambda it: it.__setitem__("stage", "compressing_flac8"))
            final_paths: list[str] = []
            for sf in staged_files:
                dst = dest_dir / (sf.stem + ".flac")
                ok, status, meta = standardize_downloaded_audio(sf, dst, self.cfg, owner_ref_dir=lib_root)
                if ok:
                    final_paths.append(str(dst))
                    if target_item.get("playlist_name"):
                        try:
                            self._record_playlist_entry(target_item, dst, meta)
                        except Exception as pe:
                            _log(f"[warn] playlist update failed for {dst}: {pe}")
                else:
                    _log(f"[warn] Stage 3 failed for {sf}: {status}")

            shutil.rmtree(self.paths["download_staging"] / job_id, ignore_errors=True)

            self._update_item(item_id, lambda it: it.__setitem__("stage", "scanning_navidrome"))
            rel_folder = os.path.relpath(dest_dir, lib_root).replace("\\", "/")
            trigger_navidrome_scan(self.cfg, targets=[(int(target_item["library_id"]), rel_folder)])

            def _mark_done(it):
                b = it["batches"][target_b_idx]
                b["status"] = "completed"
                b["done"] = b["total"]
                it.setdefault("downloaded_files", []).extend(final_paths)
                all_done = all(x["status"] == "completed" for x in it["batches"])
                any_fail = any(x["status"] == "failed" for x in it["batches"])
                if all_done:
                    it["status"] = "completed"
                    it["stage"] = "completed"
                    it["completed_at"] = _now_iso()
                elif any_fail and not any(x["status"] == "pending" for x in it["batches"]):
                    it["status"] = "partial"
                    it["stage"] = "partial"
                else:
                    it["stage"] = "queued"

            self._update_item(item_id, _mark_done)
            _log(f"completed batch [{batch['start']}:{batch['end']}] for '{target_item['name']}' ({len(final_paths)} FLAC-8 tracks)")
        except Exception as exc:
            err_msg = str(exc)
            _log(f"[err] batch failed for '{target_item['name']}': {err_msg}")

            def _mark_err(it):
                it["batches"][target_b_idx]["status"] = "failed"
                it["batches"][target_b_idx]["error"] = err_msg
                it["error"] = err_msg
                if not any(x["status"] == "pending" for x in it["batches"]):
                    it["status"] = "failed"
                    it["stage"] = "failed"

            self._update_item(item_id, _mark_err)
        return True
