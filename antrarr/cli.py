"""Unified CLI for Antrarr (`serve`, `discover`, `download`, `queue`, `flac`, `playlist`)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .config import load_config
from .navidrome import get_libraries, resolve_user_download_dir
from .playlists import export_jspf, export_m3u8_text, parse_playlist, standardize_playlist_file, build_xspf_xml
from .server import run_server
from .stage1_listenbrainz import ListenBrainzClient
from .stage2_antra import QueueManager
from .stage3_flac import (
    acquire_lock,
    apply_pending_migrations,
    atomic_write_json,
    effective_roots,
    get_status as flac_get_status,
    load_json,
    process_one,
    run_pass as flac_run_pass,
    walk_candidates,
)


def _print_json(data) -> None:
    print(json.dumps(data, indent=2, ensure_ascii=False))


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="antrarr",
        description="Antrarr — Unified ListenBrainz -> Antra -> FLAC-8 & XSPF Music Engine",
    )
    parser.add_argument("--config", help="Explicit path to config.json")
    sub = parser.add_subparsers(dest="cmd")

    sub.add_parser("serve", help="Run unified HTTP/API/UI + Antra queue + FLAC-8 watcher daemon")

    # discover
    p_disc = sub.add_parser("discover", help="Browse ListenBrainz recommendations & resolve Spotify links")
    p_disc.add_argument("--user", default="", help="ListenBrainz username")
    p_disc.add_argument("--feed", choices=("createdfor", "recommendations", "fresh", "trending"), default="trending")
    p_disc.add_argument("--no-resolve", action="store_true")

    # download
    p_dl = sub.add_parser("download", help="Queue a Spotify/Apple URL or MusicBrainz recording MBID")
    p_dl.add_argument("target", help="Spotify/Apple URL or MusicBrainz recording MBID")
    p_dl.add_argument("--library", default="", help="Library ID or name (default: first library)")
    p_dl.add_argument("--folder", default="Discover", help="Subfolder inside library")
    p_dl.add_argument("--playlist", default="ListenBrainz Discover", help="Canonical XSPF playlist name")
    p_dl.add_argument("--run-now", action="store_true", help="Process immediately instead of waiting for daemon")

    # queue
    p_q = sub.add_parser("queue", help="Manage Stage 2 Antra download queue")
    q_sub = p_q.add_subparsers(dest="q_cmd")
    q_add = q_sub.add_parser("add", help="Add Spotify/Apple URLs to queue")
    q_add.add_argument("urls", nargs="+")
    q_add.add_argument("--library", default="")
    q_add.add_argument("--folder", default="Antra")
    q_add.add_argument("--playlist", default="")
    q_sub.add_parser("status", help="Show queue status")
    q_sub.add_parser("list", help="List queued items")
    q_sub.add_parser("errors", help="Show failed tracks/batches")
    q_ret = q_sub.add_parser("retry", help="Retry failed batches")
    q_ret.add_argument("--id", default=None)
    q_rm = q_sub.add_parser("remove", help="Remove queued item by ID or index")
    q_rm.add_argument("id")
    q_sub.add_parser("clear-errors", help="Clear error logs")
    q_sub.add_parser("run", help="Process pending queue batches in foreground")

    # flac
    p_f = sub.add_parser("flac", help="Manage Stage 3 FLAC Level 8 engine")
    f_sub = p_f.add_subparsers(dest="f_cmd")
    f_sub.add_parser("status", help="Show FLAC-8 ledger summary")
    f_dry = f_sub.add_parser("dry-run", help="Show pending conversions without modifying files")
    f_dry.add_argument("--force", action="store_true")
    f_scan = f_sub.add_parser("scan", help="Run one-shot FLAC-8 standardization pass")
    f_scan.add_argument("--force", action="store_true")
    f_conv = f_sub.add_parser("convert", help="Convert a single audio file to FLAC-8")
    f_conv.add_argument("path")
    f_conv.add_argument("--force", action="store_true")
    f_mig = f_sub.add_parser("migrate-db", help="Restore pending Navidrome DB migrations")
    f_mig.add_argument("--no-restart", action="store_true")

    # playlist
    p_pl = sub.add_parser("playlist", help="Manage canonical XSPF 1.0 playlists & M3U8 projections")
    pl_sub = p_pl.add_subparsers(dest="pl_cmd")
    pl_sub.add_parser("list", help="List playlist files across all libraries")
    pl_std = pl_sub.add_parser("standardize", help="Convert playlist file to canonical .xspf (+ synced .m3u8)")
    pl_std.add_argument("path")
    pl_std.add_argument("--no-m3u8", action="store_true")
    pl_std.add_argument("--no-enrich", action="store_true")
    pl_exp = pl_sub.add_parser("export", help="Export playlist to stdout in xspf, m3u8, or jspf")
    pl_exp.add_argument("path")
    pl_exp.add_argument("--format", choices=("xspf", "m3u8", "jspf"), default="xspf")

    args = parser.parse_args()
    cfg = load_config(args.config)

    if args.cmd == "serve" or not args.cmd:
        run_server(cfg)
        return 0

    if args.cmd == "discover":
        lb = ListenBrainzClient(cfg)
        if args.feed == "createdfor":
            if not args.user:
                print("error: --user required for createdfor feed", file=sys.stderr)
                return 2
            pls = lb.get_created_for_playlists(args.user, 6)
            if not args.no_resolve:
                mbids = [t["recording_mbid"] for pl in pls for t in pl["tracks"] if t.get("recording_mbid")]
                sp = lb.batch_spotify_ids_from_mbids(mbids)
                for pl in pls:
                    for t in pl["tracks"]:
                        if t.get("recording_mbid") in sp:
                            t["spotify_url"] = sp[t["recording_mbid"]]["url"]
            _print_json({"feed": args.feed, "user": args.user, "playlists": pls})
            return 0
        if args.feed == "recommendations":
            if not args.user:
                print("error: --user required for recommendations feed", file=sys.stderr)
                return 2
            tracks = lb.get_cf_recommendations(args.user, 30)
        elif args.feed == "fresh":
            tracks = lb.get_fresh_releases(args.user or None, 25)
        else:
            tracks = lb.get_sitewide_trending(25)
        if not args.no_resolve:
            mbids = [t["recording_mbid"] for t in tracks if t.get("recording_mbid")]
            sp = lb.batch_spotify_ids_from_mbids(mbids)
            for t in tracks:
                if t.get("recording_mbid") in sp:
                    t["spotify_url"] = sp[t["recording_mbid"]]["url"]
        _print_json({"feed": args.feed, "tracks": tracks})
        return 0

    if args.cmd == "download":
        libs = get_libraries(cfg["navidrome"]["db_path"])
        lib_id, lib_root, dest_dir = resolve_user_download_dir(libs, args.library or None, args.folder)
        target = args.target.strip()
        meta = {}
        if not target.startswith("http://") and not target.startswith("https://"):
            lb = ListenBrainzClient(cfg)
            res = lb.resolve_track_url(recording_mbid=target)
            if not res or not res.get("url"):
                print(f"error: could not resolve streaming URL for MBID {target}", file=sys.stderr)
                return 1
            meta = res
            target = res["url"]
        qm = QueueManager(cfg)
        job = qm.enqueue(
            target,
            library_id=lib_id,
            lib_root=str(lib_root),
            dest_dir=str(dest_dir),
            playlist_name=args.playlist,
            recording_mbid="" if args.target.startswith("http") else args.target.strip(),
            spotify_uri=meta.get("spotify_uri", ""),
            apple_music_url=meta.get("apple_music_url", ""),
        )
        if args.run_now:
            qm.process_next_batch()
            job = next((it for it in qm.list_items() if it["id"] == job["id"]), job)
        _print_json(job)
        return 0

    if args.cmd == "queue":
        qm = QueueManager(cfg)
        qcmd = args.q_cmd or "status"
        if qcmd == "add":
            libs = get_libraries(cfg["navidrome"]["db_path"])
            lib_id, lib_root, dest_dir = resolve_user_download_dir(libs, args.library or None, args.folder)
            added = [
                qm.enqueue(u.strip(), library_id=lib_id, lib_root=str(lib_root), dest_dir=str(dest_dir), playlist_name=args.playlist)
                for u in args.urls
            ]
            _print_json({"added": added})
            return 0
        if qcmd in ("status", "list"):
            _print_json(qm.list_items())
            return 0
        if qcmd == "errors":
            errs = [
                it for it in qm.list_items()
                if it.get("error") or any(b.get("error") or b.get("failed_tracks") for b in it.get("batches", []))
            ]
            _print_json({"errors": errs})
            return 0
        if qcmd == "retry":
            _print_json({"retried_batches": qm.retry(args.id)})
            return 0
        if qcmd == "remove":
            _print_json({"removed": qm.remove(args.id)})
            return 0
        if qcmd == "clear-errors":
            _print_json({"cleared": qm.clear_errors()})
            return 0
        if qcmd == "run":
            qm.heal_interrupted()
            while qm.process_next_batch():
                pass
            return 0

    if args.cmd == "flac":
        fcmd = args.f_cmd or "status"
        if fcmd == "status":
            _print_json(flac_get_status(cfg))
            return 0
        if fcmd == "dry-run":
            _print_json(flac_run_pass(cfg, dry_run=True, force=args.force))
            return 0
        fh = acquire_lock(cfg)
        if fh is None:
            print("another Antrarr FLAC engine holds the lock; exiting", file=sys.stderr)
            return 1
        try:
            if fcmd == "migrate-db":
                a, p = apply_pending_migrations(cfg, restart_if_changed=not args.no_restart)
                _print_json({"annotations_restored": a, "playlist_tracks_restored": p})
                return 0
            if fcmd == "convert":
                from .config import state_paths
                paths = state_paths(cfg)
                st = load_json(paths["flac_state"], {"files": {}, "summary": {}})
                libs = get_libraries(cfg["navidrome"]["db_path"])
                res = process_one(Path(args.path), cfg, st.setdefault("files", {}), libs, force=args.force)
                atomic_write_json(paths["flac_state"], st)
                _print_json({k: str(v) if isinstance(v, Path) else v for k, v in res.items()})
                return 0 if res.get("status") != "error" else 1
            res = flac_run_pass(cfg, force=args.force)
            _print_json(res)
            return 0
        finally:
            fh.close()

    if args.cmd == "playlist":
        pcmd = args.pl_cmd or "list"
        if pcmd == "list":
            _, pls = walk_candidates(effective_roots(cfg))
            _print_json([str(p) for p in pls])
            return 0
        if pcmd == "standardize":
            xspf_p, m3u8_p, pl = standardize_playlist_file(
                Path(args.path),
                write_projection=not args.no_m3u8,
                enrich_flac=not args.no_enrich,
            )
            _print_json({"xspf": str(xspf_p), "m3u8": str(m3u8_p) if m3u8_p else None, "track_count": len(pl.tracks)})
            return 0
        if pcmd == "export":
            pl = parse_playlist(Path(args.path))
            if args.format == "jspf":
                _print_json(export_jspf(pl))
            elif args.format == "m3u8":
                sys.stdout.write(export_m3u8_text(pl))
            else:
                sys.stdout.buffer.write(build_xspf_xml(pl))
            return 0

    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
