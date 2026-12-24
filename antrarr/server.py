"""Unified Antrarr HTTP/API Server, Navidrome UI Injector & Background Pipeline Daemon."""

from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from aiohttp import ClientSession, ClientTimeout, web

from . import __version__
from .config import state_paths
from .navidrome import (
    find_existing_tracks,
    get_libraries,
    get_listenbrainz_prop,
    match_track_in_library,
    resolve_user_download_dir,
    verify_navidrome_token,
)
from .playlists import (
    SUPPORTED_PLAYLIST_EXTS,
    build_xspf_xml,
    export_jspf,
    export_m3u8_text,
    parse_playlist,
    standardize_playlist_file,
)
from .stage1_listenbrainz import ListenBrainzClient
from .stage2_antra import QueueManager
from .stage3_flac import (
    acquire_lock,
    atomic_write_json,
    effective_roots,
    get_status as flac_get_status,
    load_json,
    minecraft_active,
    run_pass as flac_run_pass,
    walk_candidates,
)

WEB_DIR = Path(__file__).parent / "web"
_USERS_LOCK = threading.Lock()


def _log(msg: str) -> None:
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"[{ts}] [server] {msg}", flush=True)


def _load_users(cfg: dict[str, Any]) -> dict[str, Any]:
    return load_json(state_paths(cfg)["users"], {})


def _save_users(cfg: dict[str, Any], users: dict[str, Any]) -> None:
    with _USERS_LOCK:
        atomic_write_json(state_paths(cfg)["users"], users)


def _get_user_lb_username(cfg: dict[str, Any], user_id: str) -> str:
    users = _load_users(cfg)
    entry = users.get(user_id) or {}
    if entry.get("listenbrainz_username"):
        return str(entry["listenbrainz_username"])
    return ""


def _inject_script_into_html(html: str, prefix: str) -> str:
    tag = f'<script defer src="{prefix}/navidrome-inject.js?v={__version__}"></script>'
    if "navidrome-inject.js" in html:
        return html
    if "</body>" in html:
        return html.replace("</body>", f"  {tag}\n  </body>", 1)
    return html + "\n" + tag


def _annotate_tracks_with_library_and_jobs(
    tracks: list[dict[str, Any]],
    lib_index: dict[str, Any],
    sp_map: dict[str, dict[str, str]],
    jobs: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    job_by_mbid = {}
    job_by_url = {}
    for j in jobs:
        if j.get("recording_mbid"):
            job_by_mbid[j["recording_mbid"]] = j
        if j.get("url"):
            job_by_url[j["url"]] = j

    out = []
    for tr in tracks:
        t = dict(tr)
        mbid = t.get("recording_mbid") or ""
        hit = match_track_in_library(
            lib_index,
            recording_mbid=mbid,
            artist=t.get("artist") or "",
            title=t.get("title") or "",
        )
        t["in_library"] = bool(hit)
        t["media_file_id"] = hit["media_file_id"] if hit else None
        sp = sp_map.get(mbid) if mbid else None
        if sp:
            t["spotify_url"] = sp.get("url")
            t["spotify_uri"] = sp.get("spotify_uri")
            t["provider"] = sp.get("provider")
        active_job = job_by_mbid.get(mbid) if mbid else None
        if not active_job and t.get("spotify_url"):
            active_job = job_by_url.get(t["spotify_url"])
        t["job_id"] = active_job["id"] if active_job else None
        t["job_status"] = active_job["status"] if active_job else None
        t["job_stage"] = active_job.get("stage") if active_job else None
        out.append(t)
    return out


def create_app(cfg: dict[str, Any], *, start_workers: bool = True) -> web.Application:
    app = web.Application()
    prefix = cfg["server"]["public_prefix"]
    upstream = cfg["server"]["navidrome_upstream"]
    lb = ListenBrainzClient(cfg)
    qm = QueueManager(cfg)
    qm.heal_interrupted()

    app["cfg"] = cfg
    app["lb"] = lb
    app["qm"] = qm
    app["http_client"] = None
    app["lock_fh"] = None

    async def require_auth(request: web.Request) -> dict[str, Any]:
        auth_hdr = request.headers.get("X-ND-Authorization", "")
        user_id = request.headers.get("X-ND-User-Id", "")
        if not auth_hdr or not user_id:
            raise web.HTTPUnauthorized(text=json.dumps({"error": "Missing Navidrome auth headers"}), content_type="application/json")
        user = await asyncio.to_thread(
            verify_navidrome_token,
            upstream,
            cfg["navidrome"]["db_path"],
            user_id,
            auth_hdr,
        )
        if not user:
            raise web.HTTPUnauthorized(text=json.dumps({"error": "Invalid or expired Navidrome session"}), content_type="application/json")
        return user

    # ---------- Proxy Navidrome WebUI shell with injected ListenBrainz Discover script ----------
    async def handle_navidrome_shell(request: web.Request) -> web.Response:
        client: ClientSession = app["http_client"]
        url = f"{upstream}/app/"
        try:
            async with client.get(url, headers={"Accept-Encoding": "identity"}) as resp:
                body = await resp.text(encoding="utf-8", errors="replace")
                injected = _inject_script_into_html(body, prefix)
                return web.Response(
                    status=resp.status,
                    text=injected,
                    content_type="text/html",
                    charset="utf-8",
                    headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
                )
        except Exception as exc:
            return web.Response(status=502, text=f"Upstream Navidrome unreachable: {exc}")

    # ---------- Static Web UI ----------
    async def handle_prefix_redirect(_request: web.Request) -> web.Response:
        raise web.HTTPFound(f"{prefix}/")

    async def handle_ui_file(filename: str, content_type: str) -> web.Response:
        fp = WEB_DIR / filename
        if not fp.exists():
            raise web.HTTPNotFound()
        return web.Response(
            body=fp.read_bytes(),
            content_type=content_type,
            headers={"Cache-Control": "no-cache"},
        )

    async def handle_index(_request: web.Request) -> web.Response:
        return await handle_ui_file("index.html", "text/html")

    async def handle_inject_js(_request: web.Request) -> web.Response:
        return await handle_ui_file("navidrome-inject.js", "application/javascript")

    async def handle_app_js(_request: web.Request) -> web.Response:
        return await handle_ui_file("app.js", "application/javascript")

    async def handle_logo(_request: web.Request) -> web.Response:
        return await handle_ui_file("logo.svg", "image/svg+xml")

    async def handle_style_css(_request: web.Request) -> web.Response:
        return await handle_ui_file("style.css", "text/css")

    # ---------- Health ----------
    async def handle_health(_request: web.Request) -> web.Response:
        nd_ok = False
        try:
            client: ClientSession = app["http_client"]
            async with client.get(f"{upstream}/ping", timeout=ClientTimeout(total=3)) as resp:
                nd_ok = resp.status == 200
        except Exception:
            nd_ok = False
        fst = flac_get_status(cfg)
        return web.json_response({
            "ok": True,
            "version": __version__,
            "navidrome_upstream": "ok" if nd_ok else "unreachable",
            "flac_tracked": fst.get("summary", {}).get("tracked_files", 0),
            "paused_for_minecraft": fst.get("paused_for_minecraft", False),
        })

    # ---------- Auth proxy for standalone UI ----------
    async def handle_login(request: web.Request) -> web.Response:
        payload = await request.json()
        client: ClientSession = app["http_client"]
        async with client.post(f"{upstream}/auth/login", json=payload) as resp:
            data = await resp.read()
            return web.Response(status=resp.status, body=data, content_type="application/json")

    async def _resolve_user_lb_username(user: dict[str, Any]) -> tuple[str, bool]:
        lb_user = _get_user_lb_username(cfg, user["id"])
        nd_lb_prop = await asyncio.to_thread(get_listenbrainz_prop, cfg["navidrome"]["db_path"], user["id"])
        if not lb_user and nd_lb_prop:
            tok = nd_lb_prop
            if tok.startswith("{"):
                try:
                    tok = str(json.loads(tok).get("token") or "")
                except Exception:
                    tok = ""
            if tok:
                resolved = await asyncio.to_thread(lb.validate_token, tok)
                if resolved:
                    lb_user = resolved
                    users = _load_users(cfg)
                    users[user["id"]] = {
                        "navidrome_user": user["user_name"],
                        "listenbrainz_username": lb_user,
                        "has_token": True,
                        "updated_at": datetime.now(timezone.utc).isoformat(),
                    }
                    _save_users(cfg, users)
        return lb_user, bool(nd_lb_prop)

    # ---------- User profile & ListenBrainz settings ----------
    async def handle_me(request: web.Request) -> web.Response:
        user = await require_auth(request)
        lb_user, nd_linked = await _resolve_user_lb_username(user)
        quota = await asyncio.to_thread(qm.client.get_account_quota)
        return web.json_response({
            "user": user,
            "listenbrainz_username": lb_user,
            "navidrome_listenbrainz_linked": nd_linked,
            "antra_quota": quota,
            "canonical_playlist_format": cfg["playlists"].get("canonical_format", "xspf"),
        })

    async def handle_save_lb(request: web.Request) -> web.Response:
        user = await require_auth(request)
        body = await request.json()
        username = str(body.get("username") or "").strip()
        token = str(body.get("token") or "").strip()
        if token and not username:
            resolved_user = await asyncio.to_thread(lb.validate_token, token)
            if not resolved_user:
                return web.json_response({"error": "Invalid ListenBrainz user token"}, status=400)
            username = resolved_user
        users = _load_users(cfg)
        users[user["id"]] = {
            "navidrome_user": user["user_name"],
            "listenbrainz_username": username,
            "has_token": bool(token or (users.get(user["id"]) or {}).get("has_token")),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        if token:
            users[user["id"]]["listenbrainz_token"] = token
        _save_users(cfg, users)
        return web.json_response({"ok": True, "listenbrainz_username": username})

    # ---------- Stage 1: ListenBrainz Discover ----------
    async def handle_discover(request: web.Request) -> web.Response:
        user = await require_auth(request)
        feed = request.query.get("feed", "createdfor").lower()
        q_user = (request.query.get("username") or "").strip()
        if q_user:
            lb_user = q_user
        else:
            lb_user, _ = await _resolve_user_lb_username(user)
        req_lib = request.query.get("library_id")
        if req_lib:
            try:
                lib_id, _, _ = resolve_user_download_dir(user["libraries"], req_lib)
                lib_ids = [lib_id]
            except PermissionError as exc:
                return web.json_response({"error": str(exc)}, status=403)
        else:
            lib_ids = [int(l["id"]) for l in user["libraries"]]

        lib_index = await asyncio.to_thread(find_existing_tracks, cfg["navidrome"]["db_path"], lib_ids)
        jobs = qm.list_items({int(l["id"]) for l in user["libraries"]})

        try:
            if feed == "createdfor":
                if not lb_user:
                    return web.json_response({
                        "feed": feed,
                        "needs_listenbrainz_username": True,
                        "playlists": [],
                        "tracks": [],
                    })
                pls = await asyncio.to_thread(lb.get_created_for_playlists, lb_user, 6)
                all_mbids = [t.get("recording_mbid", "") for pl in pls for t in pl["tracks"] if t.get("recording_mbid")]
                sp_map = await asyncio.to_thread(lb.batch_spotify_ids_from_mbids, all_mbids)
                for pl in pls:
                    pl["tracks"] = _annotate_tracks_with_library_and_jobs(pl["tracks"], lib_index, sp_map, jobs)
                return web.json_response({"feed": feed, "username": lb_user, "playlists": pls, "tracks": []})

            if feed == "recommendations":
                if not lb_user:
                    return web.json_response({"feed": feed, "needs_listenbrainz_username": True, "tracks": []})
                tracks = await asyncio.to_thread(lb.get_cf_recommendations, lb_user, 30)
            elif feed == "fresh":
                tracks = await asyncio.to_thread(lb.get_fresh_releases, lb_user or None, 25)
            else:
                feed = "trending"
                tracks = await asyncio.to_thread(lb.get_sitewide_trending, 25)

            mbids = [t.get("recording_mbid", "") for t in tracks if t.get("recording_mbid")]
            sp_map = await asyncio.to_thread(lb.batch_spotify_ids_from_mbids, mbids)
            annotated = _annotate_tracks_with_library_and_jobs(tracks, lib_index, sp_map, jobs)
            return web.json_response({"feed": feed, "username": lb_user, "tracks": annotated, "playlists": []})
        except Exception as exc:
            return web.json_response({"error": f"ListenBrainz fetch failed: {exc}"}, status=502)

    async def handle_discover_resolve(request: web.Request) -> web.Response:
        await require_auth(request)
        body = await request.json()
        res = await asyncio.to_thread(
            lb.resolve_track_url,
            recording_mbid=str(body.get("recording_mbid") or ""),
            artist=str(body.get("artist") or ""),
            title=str(body.get("title") or ""),
            album=str(body.get("album") or ""),
        )
        if not res:
            return web.json_response({"error": "Could not resolve a Spotify or Apple Music link for this track"}, status=404)
        return web.json_response(res)

    async def handle_discover_download(request: web.Request) -> web.Response:
        user = await require_auth(request)
        body = await request.json()
        req_lib = body.get("library_id")
        subfolder = str(body.get("folder") or "Discover")
        playlist_name = str(body.get("playlist_name") or cfg["playlists"].get("discover_playlist_name", "ListenBrainz Discover"))
        try:
            lib_id, lib_root, dest_dir = resolve_user_download_dir(user["libraries"], req_lib, subfolder)
        except PermissionError as exc:
            return web.json_response({"error": str(exc)}, status=403)

        items_in = body.get("tracks") if isinstance(body.get("tracks"), list) else [body]
        queued = []
        skipped = []
        unfinished = [
            j for j in qm.list_items({lib_id})
            if j.get("status") not in ("completed", "failed", "partial")
        ]
        busy_mbids = {j["recording_mbid"] for j in unfinished if j.get("recording_mbid")}
        busy_urls = {j["url"] for j in unfinished if j.get("url")}
        for entry in items_in:
            url = str(entry.get("url") or entry.get("spotify_url") or "").strip()
            mbid = str(entry.get("recording_mbid") or "").strip()
            title = str(entry.get("title") or "").strip()
            artist = str(entry.get("artist") or "").strip()
            album = str(entry.get("album") or "").strip()
            cover_url = str(entry.get("cover_url") or "").strip()
            sp_uri = str(entry.get("spotify_uri") or "").strip()
            am_url = ""
            if (mbid and mbid in busy_mbids) or (url and url in busy_urls):
                skipped.append({"title": title, "artist": artist, "reason": "already_queued"})
                continue
            if not url:
                resolved = await asyncio.to_thread(
                    lb.resolve_track_url,
                    recording_mbid=mbid,
                    artist=artist,
                    title=title,
                    album=album,
                )
                if not resolved or not resolved.get("url"):
                    skipped.append({"title": title, "artist": artist, "reason": "no_streaming_link"})
                    continue
                url = resolved["url"]
                sp_uri = resolved.get("spotify_uri", sp_uri)
                am_url = resolved.get("apple_music_url", "")
            if url in busy_urls:
                skipped.append({"title": title, "artist": artist, "reason": "already_queued"})
                continue
            busy_urls.add(url)
            if mbid:
                busy_mbids.add(mbid)
            job = await asyncio.to_thread(
                qm.enqueue,
                url,
                library_id=lib_id,
                lib_root=str(lib_root),
                dest_dir=str(dest_dir),
                title=title,
                artist=artist,
                album=album,
                playlist_name=playlist_name,
                recording_mbid=mbid,
                spotify_uri=sp_uri,
                apple_music_url=am_url,
                requested_by=user["user_name"],
                cover_url=cover_url,
                resolve_now=False,
            )
            queued.append(job)

        if not queued and any(s["reason"] != "already_queued" for s in skipped):
            return web.json_response({"error": "No tracks could be resolved", "skipped": skipped}, status=404)
        return web.json_response({"ok": True, "queued": queued, "skipped": skipped}, status=202)

    async def handle_folders(request: web.Request) -> web.Response:
        user = await require_auth(request)
        try:
            _, lib_root, _ = resolve_user_download_dir(user["libraries"], request.query.get("library_id"))
        except PermissionError as exc:
            return web.json_response({"error": str(exc)}, status=403)

        def _list() -> list[str]:
            if not lib_root.is_dir():
                return []
            return sorted(
                (p.name for p in lib_root.iterdir() if p.is_dir() and not p.name.startswith(".")),
                key=str.lower,
            )

        return web.json_response({"folders": await asyncio.to_thread(_list)})

    # ---------- Stage 2: Queue ----------
    async def handle_queue_add(request: web.Request) -> web.Response:
        user = await require_auth(request)
        body = await request.json()
        url = str(body.get("url") or "").strip()
        if not url or not (url.startswith("https://") or url.startswith("http://")):
            return web.json_response({"error": "Valid Spotify or Apple Music URL required"}, status=400)
        try:
            lib_id, lib_root, dest_dir = resolve_user_download_dir(
                user["libraries"],
                body.get("library_id"),
                str(body.get("folder") or "Antra"),
            )
        except PermissionError as exc:
            return web.json_response({"error": str(exc)}, status=403)
        item = await asyncio.to_thread(
            qm.enqueue,
            url,
            library_id=lib_id,
            lib_root=str(lib_root),
            dest_dir=str(dest_dir),
            playlist_name=str(body.get("playlist_name") or ""),
            requested_by=user["user_name"],
            resolve_now=True,
        )
        return web.json_response({"ok": True, "job": item}, status=202)

    async def handle_jobs(request: web.Request) -> web.Response:
        user = await require_auth(request)
        allowed = None if user["is_admin"] else {int(l["id"]) for l in user["libraries"]}
        items = qm.list_items(allowed)
        return web.json_response({"jobs": list(reversed(items[-100:]))})

    async def handle_job_retry(request: web.Request) -> web.Response:
        user = await require_auth(request)
        jid = request.match_info["id"]
        allowed = None if user["is_admin"] else {int(l["id"]) for l in user["libraries"]}
        if allowed is not None and not any(it.get("id") == jid for it in qm.list_items(allowed)):
            return web.json_response({"error": "Job not found"}, status=404)
        cnt = qm.retry(jid)
        return web.json_response({"ok": True, "retried_batches": cnt})

    async def handle_job_delete(request: web.Request) -> web.Response:
        user = await require_auth(request)
        jid = request.match_info["id"]
        allowed = None if user["is_admin"] else {int(l["id"]) for l in user["libraries"]}
        if allowed is not None and not any(it.get("id") == jid for it in qm.list_items(allowed)):
            return web.json_response({"error": "Job not found"}, status=404)
        ok = qm.remove(jid)
        return web.json_response({"ok": ok})

    # ---------- Stage 3: FLAC Engine ----------
    async def handle_flac_status(request: web.Request) -> web.Response:
        await require_auth(request)
        return web.json_response(flac_get_status(cfg))

    async def handle_flac_scan(request: web.Request) -> web.Response:
        user = await require_auth(request)
        if not user["is_admin"]:
            return web.json_response({"error": "Admin only"}, status=403)
        res = await asyncio.to_thread(flac_run_pass, cfg)
        return web.json_response(res)

    # ---------- Unified Playlists (XSPF 1.0 + M3U8) ----------
    def _authorized_playlists(user: dict[str, Any]) -> list[dict[str, Any]]:
        out = []
        seen: set[str] = set()
        for lib in user["libraries"]:
            root = Path(lib["real_path"])
            if not root.exists():
                continue
            _, pls = walk_candidates([root])
            for pf in pls:
                rp = os.path.realpath(pf)
                if rp in seen:
                    continue
                seen.add(rp)
                st = pf.stat()
                out.append({
                    "name": pf.stem,
                    "format": pf.suffix.lstrip(".").lower(),
                    "path": str(pf),
                    "library_id": int(lib["id"]),
                    "library_name": lib["name"],
                    "size": st.st_size,
                    "has_xspf": pf.with_suffix(".xspf").exists(),
                    "has_m3u8": pf.with_suffix(".m3u8").exists(),
                })
        return out

    async def handle_playlists(request: web.Request) -> web.Response:
        user = await require_auth(request)
        return web.json_response({"playlists": await asyncio.to_thread(_authorized_playlists, user)})

    async def handle_playlist_export(request: web.Request) -> web.Response:
        user = await require_auth(request)
        raw_path = request.query.get("path", "")
        fmt = request.query.get("format", "xspf").lower()
        target = Path(os.path.realpath(raw_path))
        allowed_roots = [Path(l["real_path"]) for l in user["libraries"]]
        if not any(r in target.parents for r in allowed_roots) or not target.exists():
            return web.json_response({"error": "Playlist not found or unauthorized"}, status=404)
        pl = await asyncio.to_thread(parse_playlist, target)
        if fmt == "jspf":
            return web.json_response(
                export_jspf(pl),
                headers={"Content-Disposition": f'attachment; filename="{target.stem}.jspf"'},
            )
        if fmt == "m3u8":
            return web.Response(
                text=export_m3u8_text(pl),
                content_type="application/vnd.apple.mpegurl",
                headers={"Content-Disposition": f'attachment; filename="{target.stem}.m3u8"'},
            )
        return web.Response(
            body=build_xspf_xml(pl),
            content_type="application/xspf+xml",
            headers={"Content-Disposition": f'attachment; filename="{target.stem}.xspf"'},
        )

    async def handle_playlist_standardize(request: web.Request) -> web.Response:
        user = await require_auth(request)
        body = await request.json()
        raw_path = str(body.get("path") or "")
        target = Path(os.path.realpath(raw_path))
        allowed_roots = [Path(l["real_path"]) for l in user["libraries"]]
        if not any(r in target.parents for r in allowed_roots) or not target.exists():
            return web.json_response({"error": "Playlist not found or unauthorized"}, status=404)
        if target.suffix.lower() not in SUPPORTED_PLAYLIST_EXTS:
            return web.json_response({"error": "Unsupported playlist format"}, status=400)
        xspf_p, m3u8_p, pl = await asyncio.to_thread(
            standardize_playlist_file,
            target,
            write_projection=bool(cfg["playlists"].get("project_m3u8", True)),
            enrich_flac=True,
        )
        return web.json_response({
            "ok": True,
            "xspf": str(xspf_p),
            "m3u8": str(m3u8_p) if m3u8_p else None,
            "track_count": len(pl.tracks),
        })

    # ---------- Routes ----------
    app.router.add_get("/app", handle_navidrome_shell)
    app.router.add_get("/app/", handle_navidrome_shell)
    app.router.add_get("/app/index.html", handle_navidrome_shell)

    app.router.add_get(prefix, handle_prefix_redirect)
    app.router.add_get(f"{prefix}/", handle_index)
    app.router.add_get(f"{prefix}/navidrome-inject.js", handle_inject_js)
    app.router.add_get(f"{prefix}/app.js", handle_app_js)
    app.router.add_get(f"{prefix}/style.css", handle_style_css)
    app.router.add_get(f"{prefix}/logo.svg", handle_logo)
    app.router.add_get(f"{prefix}/health", handle_health)

    app.router.add_post(f"{prefix}/api/auth/login", handle_login)
    app.router.add_get(f"{prefix}/api/me", handle_me)
    app.router.add_post(f"{prefix}/api/me/listenbrainz", handle_save_lb)
    app.router.add_get(f"{prefix}/api/discover", handle_discover)
    app.router.add_post(f"{prefix}/api/discover/resolve", handle_discover_resolve)
    app.router.add_post(f"{prefix}/api/discover/download", handle_discover_download)
    app.router.add_get(f"{prefix}/api/folders", handle_folders)
    app.router.add_post(f"{prefix}/api/queue/add", handle_queue_add)
    app.router.add_get(f"{prefix}/api/jobs", handle_jobs)
    app.router.add_post(f"{prefix}/api/jobs/{{id}}/retry", handle_job_retry)
    app.router.add_delete(f"{prefix}/api/jobs/{{id}}", handle_job_delete)
    app.router.add_get(f"{prefix}/api/flac/status", handle_flac_status)
    app.router.add_post(f"{prefix}/api/flac/scan", handle_flac_scan)
    app.router.add_get(f"{prefix}/api/playlists", handle_playlists)
    app.router.add_get(f"{prefix}/api/playlists/export", handle_playlist_export)
    app.router.add_post(f"{prefix}/api/playlists/standardize", handle_playlist_standardize)

    async def queue_worker_loop() -> None:
        _log("Stage 2 Antra queue worker started")
        while True:
            try:
                worked = await asyncio.to_thread(qm.process_next_batch)
                await asyncio.sleep(1 if worked else 3)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                _log(f"[queue-loop-err] {exc}")
                await asyncio.sleep(5)

    async def flac_watcher_loop() -> None:
        poll = max(5, int(cfg["flac"].get("poll_seconds", 15)))
        _log(f"Stage 3 FLAC-8 watcher started (poll={poll}s, roots={[str(r) for r in effective_roots(cfg)]})")
        tracker: dict[str, tuple[str, float]] = {}
        while True:
            try:
                if not minecraft_active(cfg):
                    await asyncio.to_thread(flac_run_pass, cfg, stability_tracker=tracker)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                _log(f"[flac-loop-err] {exc}")
            await asyncio.sleep(poll)

    async def on_startup(application: web.Application) -> None:
        application["http_client"] = ClientSession(timeout=ClientTimeout(total=15))
        if start_workers:
            fh = acquire_lock(cfg)
            application["lock_fh"] = fh
            if fh is None:
                _log("[warn] FLAC engine lock held by another process; Stage 3 watcher disabled in this instance")
            else:
                application["flac_task"] = asyncio.create_task(flac_watcher_loop())
            application["queue_task"] = asyncio.create_task(queue_worker_loop())

    async def on_cleanup(application: web.Application) -> None:
        for key in ("queue_task", "flac_task"):
            task = application.get(key)
            if task:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        client = application.get("http_client")
        if client:
            await client.close()
        fh = application.get("lock_fh")
        if fh:
            fh.close()

    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)
    return app


def run_server(cfg: dict[str, Any]) -> None:
    host = cfg["server"]["host"]
    port = int(cfg["server"]["port"])
    _log(f"Starting Antrarr v{__version__} on http://{host}:{port} (upstream={cfg['server']['navidrome_upstream']})")
    web.run_app(create_app(cfg, start_workers=True), host=host, port=port, print=None)
