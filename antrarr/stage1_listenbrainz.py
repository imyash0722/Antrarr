"""Stage 1 — ListenBrainz discovery feeds & multi-stage Spotify / Apple Music resolver."""

from __future__ import annotations

import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from . import __repo_url__, __version__
from .config import state_paths
from .playlists import parse_jspf_dict

USER_AGENT = f"Antrarr/{__version__} (+{__repo_url__})"
_CACHE_LOCK = threading.Lock()
_FEED_CACHE: dict[str, tuple[float, Any]] = {}
_NORM_RE = re.compile(r"[^a-z0-9]+")


def _norm(s: str) -> str:
    return _NORM_RE.sub(" ", (s or "").lower()).strip()


def _http_json(
    url: str,
    *,
    method: str = "GET",
    payload: Any = None,
    headers: dict[str, str] | None = None,
    timeout: int = 12,
) -> Any:
    hdrs = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if headers:
        hdrs.update(headers)
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8")
        return json.loads(raw) if raw else {}


def _load_mbid_cache(cfg: dict[str, Any]) -> dict[str, Any]:
    p = state_paths(cfg)["mbid_cache"]
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_mbid_cache(cfg: dict[str, Any], cache: dict[str, Any]) -> None:
    p = state_paths(cfg)["mbid_cache"]
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(cache, indent=2, sort_keys=True), encoding="utf-8")
    tmp.replace(p)


class ListenBrainzClient:
    def __init__(self, cfg: dict[str, Any]) -> None:
        lb = cfg["listenbrainz"]
        self.cfg = cfg
        self.api_base = lb["api_base"].rstrip("/")
        self.labs_base = lb["labs_base"].rstrip("/")
        self.mb_base = lb["musicbrainz_base"].rstrip("/")
        self.cache_ttl = float(lb.get("cache_ttl_seconds", 900))

    def _cached_get(self, key: str, loader) -> Any:
        now = time.monotonic()
        with _CACHE_LOCK:
            hit = _FEED_CACHE.get(key)
            if hit and hit[0] > now:
                return hit[1]
        val = loader()
        with _CACHE_LOCK:
            _FEED_CACHE[key] = (now + self.cache_ttl, val)
        return val

    def validate_token(self, token: str) -> str | None:
        if not token:
            return None
        try:
            res = _http_json(
                f"{self.api_base}/1/validate-token",
                headers={"Authorization": f"Token {token.strip()}"},
                timeout=10,
            )
            if res.get("valid") and res.get("user_name"):
                return str(res["user_name"])
        except Exception:
            return None
        return None

    def get_created_for_playlists(self, username: str, count: int = 8) -> list[dict[str, Any]]:
        u = urllib.parse.quote(username.strip())
        if not u:
            return []

        def _load():
            listing = _http_json(f"{self.api_base}/1/user/{u}/playlists/createdfor?count={count}", timeout=15)
            out = []
            for item in (listing.get("playlists") or [])[:count]:
                meta = item.get("playlist") or {}
                ident = str(meta.get("identifier") or "").rstrip("/")
                pl_id = ident.rsplit("/", 1)[-1] if ident else ""
                if not pl_id:
                    continue
                try:
                    full = _http_json(f"{self.api_base}/1/playlist/{pl_id}", timeout=15)
                except Exception:
                    continue
                pl = parse_jspf_dict(full, fallback_title=str(meta.get("title") or "ListenBrainz Playlist"))
                tracks = [
                    {
                        "title": tr.title,
                        "artist": tr.creator,
                        "album": tr.album,
                        "duration_ms": tr.duration_ms,
                        "recording_mbid": tr.recording_mbid,
                        "cover_url": tr.image,
                    }
                    for tr in pl.tracks
                ]
                out.append({
                    "id": pl_id,
                    "title": pl.title,
                    "annotation": pl.annotation,
                    "date": pl.date,
                    "track_count": len(tracks),
                    "tracks": tracks,
                })
            return out

        return self._cached_get(f"createdfor:{u}:{count}", _load)

    def _enrich_mbids(self, mbids: list[str]) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        clean = [m for m in dict.fromkeys(mbids) if m]
        for i in range(0, len(clean), 25):
            chunk = clean[i:i + 25]
            q = urllib.parse.quote(",".join(chunk))
            try:
                res = _http_json(
                    f"{self.api_base}/1/metadata/recording/?recording_mbids={q}&inc=artist+release",
                    timeout=15,
                )
                if isinstance(res, dict):
                    out.update(res)
            except Exception:
                continue
        return out

    def get_cf_recommendations(self, username: str, count: int = 30) -> list[dict[str, Any]]:
        u = urllib.parse.quote(username.strip())
        if not u:
            return []

        def _load():
            raw = _http_json(
                f"{self.api_base}/1/cf/recommendation/user/{u}/recording?count={count}",
                timeout=15,
            )
            mbid_rows = (raw.get("payload") or {}).get("mbids") or []
            mbids = [r.get("recording_mbid") for r in mbid_rows if r.get("recording_mbid")]
            meta_map = self._enrich_mbids(mbids)
            tracks = []
            for r in mbid_rows:
                mbid = r.get("recording_mbid")
                if not mbid:
                    continue
                meta = meta_map.get(mbid) or {}
                rec = meta.get("recording") or {}
                art = meta.get("artist") or {}
                rel = meta.get("release") or {}
                title = rec.get("name") or ""
                artist = art.get("name") or ""
                if not title or not artist:
                    continue
                caa_rel = rel.get("mbid") if rel.get("caa_id") else None
                tracks.append({
                    "title": title,
                    "artist": artist,
                    "album": rel.get("name") or "",
                    "duration_ms": int(rec.get("length") or 0),
                    "recording_mbid": mbid,
                    "score": r.get("score"),
                    "cover_url": f"https://coverartarchive.org/release/{caa_rel}/front-250" if caa_rel else "",
                })
            return tracks

        return self._cached_get(f"cf:{u}:{count}", _load)

    def get_fresh_releases(self, username: str | None = None, count: int = 25) -> list[dict[str, Any]]:
        key = f"fresh:{(username or 'global').strip()}:{count}"

        def _load():
            if username and username.strip():
                u = urllib.parse.quote(username.strip())
                url = f"{self.api_base}/1/user/{u}/fresh_releases"
            else:
                url = f"{self.api_base}/1/explore/fresh-releases/"
            raw = _http_json(url, timeout=15)
            rels = (raw.get("payload") or {}).get("releases") or []
            out = []
            for rel in rels[:count]:
                caa_rel = rel.get("caa_release_mbid")
                out.append({
                    "title": rel.get("release_name") or "",
                    "artist": rel.get("artist_credit_name") or "",
                    "album": rel.get("release_name") or "",
                    "release_date": rel.get("release_date") or "",
                    "release_mbid": rel.get("release_mbid") or "",
                    "recording_mbid": "",
                    "cover_url": f"https://coverartarchive.org/release/{caa_rel}/front-250" if caa_rel else "",
                    "duration_ms": 0,
                    "is_release": True,
                })
            return out

        return self._cached_get(key, _load)

    def get_sitewide_trending(self, count: int = 25) -> list[dict[str, Any]]:
        def _load():
            raw = _http_json(
                f"{self.api_base}/1/stats/sitewide/recordings?count={count}&range=this_week",
                timeout=15,
            )
            recs = (raw.get("payload") or {}).get("recordings") or []
            tracks = []
            for r in recs[:count]:
                caa_rel = r.get("caa_release_mbid")
                tracks.append({
                    "title": r.get("track_name") or "",
                    "artist": r.get("artist_name") or "",
                    "album": r.get("release_name") or "",
                    "duration_ms": 0,
                    "recording_mbid": r.get("recording_mbid") or "",
                    "listen_count": r.get("listen_count"),
                    "cover_url": f"https://coverartarchive.org/release/{caa_rel}/front-250" if caa_rel else "",
                })
            return tracks

        return self._cached_get(f"trending:{count}", _load)

    def batch_spotify_ids_from_mbids(self, mbids: list[str]) -> dict[str, dict[str, str]]:
        """Batch-resolve Spotify track URLs via ListenBrainz Labs `spotify-id-from-mbid`."""
        clean = [m.strip() for m in dict.fromkeys(mbids) if m and m.strip()]
        if not clean:
            return {}
        with _CACHE_LOCK:
            cache = _load_mbid_cache(self.cfg)
        result: dict[str, dict[str, str]] = {}
        missing: list[str] = []
        for m in clean:
            hit = cache.get(m)
            if hit and hit.get("url"):
                result[m] = hit
            else:
                missing.append(m)

        changed = False
        for i in range(0, len(missing), 50):
            chunk = missing[i:i + 50]
            try:
                rows = _http_json(
                    f"{self.labs_base}/spotify-id-from-mbid/json",
                    method="POST",
                    payload=[{"recording_mbid": m} for m in chunk],
                    timeout=15,
                )
            except Exception:
                continue
            if not isinstance(rows, list):
                continue
            for row in rows:
                mbid = row.get("recording_mbid")
                ids = row.get("spotify_track_ids") or []
                if mbid and ids:
                    sid = str(ids[0])
                    entry = {
                        "url": f"https://open.spotify.com/track/{sid}",
                        "spotify_id": sid,
                        "spotify_uri": f"spotify:track:{sid}",
                        "provider": "listenbrainz_spotify",
                    }
                    result[mbid] = entry
                    cache[mbid] = entry
                    changed = True

        if changed:
            with _CACHE_LOCK:
                merged = _load_mbid_cache(self.cfg)
                merged.update(cache)
                _save_mbid_cache(self.cfg, merged)
        return result

    def _musicbrainz_lookup_url(self, mbid: str) -> dict[str, str] | None:
        if not mbid:
            return None
        try:
            url = f"{self.mb_base}/ws/2/recording/{urllib.parse.quote(mbid)}?inc=url-rels+isrcs&fmt=json"
            data = _http_json(url, timeout=12)
        except Exception:
            return None
        isrcs = data.get("isrcs") or []
        isrc = str(isrcs[0]) if isrcs else ""
        for rel in data.get("relations") or []:
            target = ((rel.get("url") or {}).get("resource") or "").strip()
            if "open.spotify.com/track/" in target:
                sid = target.split("open.spotify.com/track/", 1)[1].split("?", 1)[0].strip("/")
                return {
                    "url": f"https://open.spotify.com/track/{sid}",
                    "spotify_id": sid,
                    "spotify_uri": f"spotify:track:{sid}",
                    "provider": "musicbrainz_rel_spotify",
                    "isrc": isrc,
                }
            if "music.apple.com/" in target:
                return {
                    "url": target,
                    "provider": "musicbrainz_rel_apple",
                    "isrc": isrc,
                }
        return {"isrc": isrc} if isrc else None

    def _itunes_search_fallback(self, artist: str, title: str, album: str = "") -> dict[str, str] | None:
        term = f"{artist} {title}".strip()
        if not term:
            return None
        url = "https://itunes.apple.com/search?" + urllib.parse.urlencode(
            {"term": term, "entity": "song", "limit": "5"}
        )
        try:
            data = _http_json(url, timeout=12)
        except Exception:
            return None
        t_norm = _norm(title)
        a_norm = _norm(artist)
        alb_norm = _norm(album)
        best_score = -1
        best_row = None
        for r in data.get("results") or []:
            view = r.get("trackViewUrl")
            if not view:
                continue
            rt = _norm(r.get("trackName") or "")
            ra = _norm(r.get("artistName") or "")
            ralb = _norm(r.get("collectionName") or "")
            score = 0
            if rt == t_norm:
                score += 50
            elif t_norm and t_norm in rt:
                score += 25
            if ra == a_norm:
                score += 40
            elif a_norm and (a_norm in ra or ra in a_norm):
                score += 20
            if alb_norm and alb_norm in ralb:
                score += 10
            if score > best_score:
                best_score = score
                best_row = r
        if best_row and best_score >= 45:
            return {
                "url": str(best_row["trackViewUrl"]),
                "apple_music_url": str(best_row["trackViewUrl"]),
                "provider": "apple_music_fallback",
                "cover_url": str(best_row.get("artworkUrl100") or ""),
            }
        return None

    def resolve_track_url(
        self,
        *,
        recording_mbid: str = "",
        artist: str = "",
        title: str = "",
        album: str = "",
    ) -> dict[str, str] | None:
        """
        Multi-stage resolver:
          1) ListenBrainz Labs `spotify-id-from-mbid`
          2) MusicBrainz URL relations (Spotify or Apple Music) + ISRC
          3) iTunes Search fallback -> Apple Music URL (supported natively by Antra)
        """
        isrc = ""
        if recording_mbid:
            sp_map = self.batch_spotify_ids_from_mbids([recording_mbid])
            if recording_mbid in sp_map:
                return sp_map[recording_mbid]
            mb_res = self._musicbrainz_lookup_url(recording_mbid)
            if mb_res:
                isrc = mb_res.get("isrc", "")
                if mb_res.get("url"):
                    with _CACHE_LOCK:
                        cache = _load_mbid_cache(self.cfg)
                        cache[recording_mbid] = mb_res
                        _save_mbid_cache(self.cfg, cache)
                    return mb_res

        fb = self._itunes_search_fallback(artist, title, album)
        if fb:
            if isrc:
                fb["isrc"] = isrc
            if recording_mbid:
                with _CACHE_LOCK:
                    cache = _load_mbid_cache(self.cfg)
                    cache[recording_mbid] = fb
                    _save_mbid_cache(self.cfg, cache)
            return fb
        return None
