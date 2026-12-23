"""Canonical XSPF 1.0 Playlist Engine + Universal Importer + Navidrome M3U8 Projection.

XSPF 1.0 (XML Shareable Playlist Format, Xiph.Org — the same open-source foundation as FLAC)
is Antrarr's canonical structured playlist format. Every `.xspf` keeps full portable track
metadata and an Antrarr extension block (`recording_mbid`, `isrc`, `spotify_uri`,
`apple_music_url`, `flac_md5`, `sample_rate`, `bit_depth`, `source`).

Because Navidrome 0.64.2 and legacy players natively import UTF-8 Extended `.m3u8`, Antrarr
projects an automatically synchronized `.m3u8` alongside each canonical `.xspf`.
"""

from __future__ import annotations

import dataclasses
import json
import os
import re
import subprocess
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import __extension_ns__

XSPF_NS = "http://xspf.org/ns/0/"
MB_REC_PREFIX = "https://musicbrainz.org/recording/"
MB_JSPF_EXT = "https://musicbrainz.org/doc/jspf#track"

SUPPORTED_PLAYLIST_EXTS = {".xspf", ".jspf", ".m3u", ".m3u8", ".pls", ".cue", ".asx", ".wpl"}
ET.register_namespace("", XSPF_NS)


@dataclasses.dataclass
class PlaylistTrack:
    location: str
    title: str = ""
    creator: str = ""
    album: str = ""
    duration_ms: int = 0
    track_num: int = 0
    image: str = ""
    recording_mbid: str = ""
    isrc: str = ""
    spotify_uri: str = ""
    apple_music_url: str = ""
    flac_md5: str = ""
    sample_rate: int = 0
    bit_depth: int = 0
    source: str = ""


@dataclasses.dataclass
class Playlist:
    title: str
    creator: str = "Antrarr"
    annotation: str = ""
    date: str = ""
    identifier: str = ""
    image: str = ""
    tracks: list[PlaylistTrack] = dataclasses.field(default_factory=list)


def _encode_location(loc: str) -> str:
    """URL-encode local relative paths while preserving `/` and leaving URI schemes untouched."""
    if not loc:
        return ""
    if re.match(r"^[a-zA-Z][a-zA-Z0-9+.\-]*://", loc):
        return loc
    # Avoid double-encoding if already encoded cleanly? Always unquote first for idempotence.
    clean = loc.replace("\\", "/")
    unq = urllib.parse.unquote(clean)
    return urllib.parse.quote(unq, safe="/-_.~!$&'()*+,;=:@")


def _decode_location(loc: str, base_dir: Path | None = None) -> str:
    s = (loc or "").strip()
    if s.startswith("file://"):
        parsed = urllib.parse.urlparse(s)
        s = urllib.parse.unquote(parsed.path)
    elif not re.match(r"^[a-zA-Z][a-zA-Z0-9+.\-]*://", s):
        s = urllib.parse.unquote(s.replace("\\", "/"))
    if base_dir is not None and s.startswith(str(base_dir) + "/"):
        return os.path.relpath(s, base_dir).replace("\\", "/")
    return s


def _safe_atomic_write(path: Path, data: bytes, ref_path: Path | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    tmp.write_bytes(data)
    if ref_path is not None and ref_path.exists():
        st = ref_path.stat()
        try:
            os.chown(tmp, st.st_uid, st.st_gid)
        except PermissionError:
            pass
        os.chmod(tmp, (st.st_mode & 0o7777) | 0o444)
    elif path.exists():
        st = path.stat()
        try:
            os.chown(tmp, st.st_uid, st.st_gid)
        except PermissionError:
            pass
        os.chmod(tmp, (st.st_mode & 0o7777) | 0o444)
    else:
        os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def _local_tag(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def parse_xspf(path: Path) -> Playlist:
    root = ET.parse(path).getroot()
    pl = Playlist(title=path.stem)
    for child in root:
        lt = _local_tag(child.tag)
        text = (child.text or "").strip()
        if lt == "title" and text:
            pl.title = text
        elif lt == "creator" and text:
            pl.creator = text
        elif lt == "annotation" and text:
            pl.annotation = text
        elif lt == "date" and text:
            pl.date = text
        elif lt == "identifier" and text:
            pl.identifier = text
        elif lt == "image" and text:
            pl.image = text
        elif lt == "trackList":
            for tr in child:
                if _local_tag(tr.tag) != "track":
                    continue
                t = PlaylistTrack(location="")
                for tc in tr:
                    tlt = _local_tag(tc.tag)
                    tv = (tc.text or "").strip()
                    if tlt == "location" and tv:
                        t.location = _decode_location(tv, path.parent)
                    elif tlt == "title":
                        t.title = tv
                    elif tlt == "creator":
                        t.creator = tv
                    elif tlt == "album":
                        t.album = tv
                    elif tlt == "duration" and tv.isdigit():
                        t.duration_ms = int(tv)
                    elif tlt == "trackNum" and tv.isdigit():
                        t.track_num = int(tv)
                    elif tlt == "image":
                        t.image = tv
                    elif tlt == "identifier" and MB_REC_PREFIX in tv:
                        t.recording_mbid = tv.rsplit("/", 1)[-1]
                    elif tlt == "extension":
                        for ec in tc:
                            elt = _local_tag(ec.tag)
                            ev = (ec.text or "").strip()
                            if elt == "recording_mbid" and ev:
                                t.recording_mbid = ev
                            elif elt == "isrc" and ev:
                                t.isrc = ev
                            elif elt == "spotify_uri" and ev:
                                t.spotify_uri = ev
                            elif elt == "apple_music_url" and ev:
                                t.apple_music_url = ev
                            elif elt == "flac_md5" and ev:
                                t.flac_md5 = ev
                            elif elt == "sample_rate" and ev.isdigit():
                                t.sample_rate = int(ev)
                            elif elt == "bit_depth" and ev.isdigit():
                                t.bit_depth = int(ev)
                            elif elt == "source" and ev:
                                t.source = ev
                if t.location or t.recording_mbid or t.title:
                    pl.tracks.append(t)
    return pl


def parse_jspf_dict(data: dict[str, Any], fallback_title: str = "Playlist") -> Playlist:
    pobj = data.get("playlist", data) if isinstance(data, dict) else {}
    pl = Playlist(
        title=str(pobj.get("title") or fallback_title),
        creator=str(pobj.get("creator") or "ListenBrainz"),
        annotation=str(pobj.get("annotation") or ""),
        date=str(pobj.get("date") or ""),
        identifier=str(pobj.get("identifier") or ""),
    )
    for tr in pobj.get("track") or []:
        idents = tr.get("identifier") or []
        if isinstance(idents, str):
            idents = [idents]
        mbid = ""
        for ident in idents:
            if isinstance(ident, str) and "musicbrainz.org/recording/" in ident:
                mbid = ident.rstrip("/").rsplit("/", 1)[-1]
                break
        ext = (tr.get("extension") or {}).get(MB_JSPF_EXT) or {}
        add_meta = ext.get("additional_metadata") or {}
        caa_rel = add_meta.get("caa_release_mbid")
        image = f"https://coverartarchive.org/release/{caa_rel}/front-250" if caa_rel else ""
        locs = tr.get("location") or []
        loc = locs[0] if isinstance(locs, list) and locs else (locs if isinstance(locs, str) else "")
        pl.tracks.append(
            PlaylistTrack(
                location=_decode_location(loc) if loc else "",
                title=str(tr.get("title") or ""),
                creator=str(tr.get("creator") or ""),
                album=str(tr.get("album") or ""),
                duration_ms=int(tr.get("duration") or 0),
                track_num=int(tr.get("trackNum") or 0),
                image=image,
                recording_mbid=mbid,
                source="listenbrainz" if mbid else "",
            )
        )
    return pl


def parse_m3u(path: Path) -> Playlist:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-8", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        text = raw.decode("utf-8", errors="replace")

    pl = Playlist(title=path.stem)
    cur_dur_ms = 0
    cur_artist = ""
    cur_title = ""
    cur_album = ""
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("#PLAYLIST:"):
            pl.title = line.split(":", 1)[1].strip() or pl.title
        elif line.startswith("#EXTINF:"):
            body = line.split(":", 1)[1]
            if "," in body:
                dur_part, label = body.split(",", 1)
                dur_num = dur_part.strip().split(" ", 1)[0]
                try:
                    sec = float(dur_num)
                    cur_dur_ms = int(sec * 1000) if sec > 0 else 0
                except ValueError:
                    cur_dur_ms = 0
                label = label.strip()
                if " - " in label:
                    cur_artist, cur_title = label.split(" - ", 1)
                else:
                    cur_title = label
        elif line.startswith("#EXTALB:"):
            cur_album = line.split(":", 1)[1].strip()
        elif line.startswith("#EXTART:"):
            cur_artist = line.split(":", 1)[1].strip()
        elif line.startswith("#"):
            continue
        else:
            loc = _decode_location(line, path.parent)
            pl.tracks.append(
                PlaylistTrack(
                    location=loc,
                    title=cur_title.strip(),
                    creator=cur_artist.strip(),
                    album=cur_album.strip(),
                    duration_ms=cur_dur_ms,
                )
            )
            cur_dur_ms = 0
            cur_artist = ""
            cur_title = ""
            cur_album = ""
    return pl


def parse_pls(path: Path) -> Playlist:
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    files: dict[str, str] = {}
    titles: dict[str, str] = {}
    lengths: dict[str, int] = {}
    for line in text.splitlines():
        s = line.strip()
        if "=" not in s:
            continue
        k, v = s.split("=", 1)
        kl = k.strip().lower()
        vv = v.strip()
        if kl.startswith("file"):
            files[kl[4:]] = vv
        elif kl.startswith("title"):
            titles[kl[5:]] = vv
        elif kl.startswith("length"):
            try:
                lv = int(vv)
                lengths[kl[6:]] = lv * 1000 if lv > 0 else 0
            except ValueError:
                pass
    pl = Playlist(title=path.stem)
    for idx in sorted(files.keys(), key=lambda x: int(x) if x.isdigit() else 999999):
        lbl = titles.get(idx, "")
        artist, title = ("", lbl)
        if " - " in lbl:
            artist, title = lbl.split(" - ", 1)
        pl.tracks.append(
            PlaylistTrack(
                location=_decode_location(files[idx], path.parent),
                title=title.strip(),
                creator=artist.strip(),
                duration_ms=lengths.get(idx, 0),
            )
        )
    return pl


def parse_cue(path: Path) -> Playlist:
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    pl = Playlist(title=path.stem)
    cur_file = ""
    album_title = ""
    album_perf = ""
    cur_track: PlaylistTrack | None = None
    for line in text.splitlines():
        s = line.strip()
        m_file = re.match(r'^FILE\s+"([^"]+)"', s, flags=re.IGNORECASE)
        if m_file:
            cur_file = _decode_location(m_file.group(1), path.parent)
            continue
        m_track = re.match(r"^TRACK\s+(\d+)", s, flags=re.IGNORECASE)
        if m_track:
            if cur_track is not None:
                pl.tracks.append(cur_track)
            cur_track = PlaylistTrack(location=cur_file, track_num=int(m_track.group(1)), album=album_title, creator=album_perf)
            continue
        m_title = re.match(r'^TITLE\s+"([^"]*)"', s, flags=re.IGNORECASE)
        if m_title:
            if cur_track is None:
                album_title = m_title.group(1)
                pl.title = album_title or pl.title
            else:
                cur_track.title = m_title.group(1)
            continue
        m_perf = re.match(r'^PERFORMER\s+"([^"]*)"', s, flags=re.IGNORECASE)
        if m_perf:
            if cur_track is None:
                album_perf = m_perf.group(1)
                pl.creator = album_perf or pl.creator
            else:
                cur_track.creator = m_perf.group(1)
    if cur_track is not None:
        pl.tracks.append(cur_track)
    return pl


def parse_asx_or_wpl(path: Path) -> Playlist:
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    pl = Playlist(title=path.stem)
    if path.suffix.lower() == ".asx":
        m_title = re.search(r"<title[^>]*>(.*?)</title>", text, flags=re.IGNORECASE | re.DOTALL)
        if m_title:
            pl.title = m_title.group(1).strip() or pl.title
        for m in re.finditer(r'<ref[^>]*href="([^"]+)"', text, flags=re.IGNORECASE):
            pl.tracks.append(PlaylistTrack(location=_decode_location(m.group(1), path.parent)))
    else:
        m_title = re.search(r"<title[^>]*>(.*?)</title>", text, flags=re.IGNORECASE | re.DOTALL)
        if m_title:
            pl.title = m_title.group(1).strip() or pl.title
        for m in re.finditer(r'<media[^>]*src="([^"]+)"', text, flags=re.IGNORECASE):
            pl.tracks.append(PlaylistTrack(location=_decode_location(m.group(1), path.parent)))
    return pl


def parse_playlist(path: Path) -> Playlist:
    ext = path.suffix.lower()
    if ext == ".xspf":
        return parse_xspf(path)
    if ext == ".jspf":
        return parse_jspf_dict(json.loads(path.read_text(encoding="utf-8")), fallback_title=path.stem)
    if ext in (".m3u", ".m3u8"):
        return parse_m3u(path)
    if ext == ".pls":
        return parse_pls(path)
    if ext == ".cue":
        return parse_cue(path)
    if ext in (".asx", ".wpl"):
        return parse_asx_or_wpl(path)
    raise ValueError(f"Unsupported playlist format: {ext}")


def _read_flac_meta(flac_path: Path) -> dict[str, Any]:
    r_info = subprocess.run(
        [
            "metaflac",
            "--show-total-samples",
            "--show-sample-rate",
            "--show-bps",
            "--show-md5sum",
            str(flac_path),
        ],
        capture_output=True, text=True, check=False,
    )
    meta: dict[str, Any] = {}
    if r_info.returncode == 0:
        lines = [ln.strip() for ln in r_info.stdout.splitlines() if ln.strip()]
        if len(lines) >= 4:
            try:
                total_samples = int(lines[0])
                sr = int(lines[1])
                bps = int(lines[2])
                md5 = lines[3].lower()
                meta["sample_rate"] = sr
                meta["bit_depth"] = bps
                meta["flac_md5"] = md5 if len(md5) == 32 else ""
                if sr > 0:
                    meta["duration_ms"] = int(round((total_samples / sr) * 1000))
            except ValueError:
                pass

    r_tags = subprocess.run(
        ["metaflac", "--list", "--block-type=VORBIS_COMMENT", str(flac_path)],
        capture_output=True, text=True, check=False,
    )
    if r_tags.returncode != 0 and not meta:
        return {}
    tags: dict[str, str] = {}
    entry_re = re.compile(r"^\s*comment\[\d+\]:\s*([^=]+)=(.*)$")
    for line in r_tags.stdout.splitlines():
        m = entry_re.match(line)
        if m:
            tags.setdefault(m.group(1).strip().upper(), m.group(2).strip())
    meta["title"] = tags.get("TITLE", "")
    meta["creator"] = tags.get("ARTIST", "") or tags.get("ALBUMARTIST", "")
    meta["album"] = tags.get("ALBUM", "")
    meta["isrc"] = tags.get("ISRC", "") or tags.get("TSRC", "")
    meta["recording_mbid"] = tags.get("MUSICBRAINZ_TRACKID", "") or tags.get("MUSICBRAINZ TRACK ID", "")
    tn = tags.get("TRACKNUMBER", "").split("/")[0].strip()
    if tn.isdigit():
        meta["track_num"] = int(tn)
    sp = tags.get("SPOTIFYID", "").strip()
    if sp:
        meta["spotify_uri"] = sp if sp.startswith("spotify:") else f"spotify:track:{sp}"
    return meta


def enrich_local_tracks(pl: Playlist, base_dir: Path) -> Playlist:
    """Enrich local `.flac` track entries in-place with tags, duration, MD5, SR & bit depth."""
    for tr in pl.tracks:
        if not tr.location or re.match(r"^[a-zA-Z][a-zA-Z0-9+.\-]*://", tr.location):
            continue
        p = Path(tr.location) if os.path.isabs(tr.location) else (base_dir / tr.location)
        if not p.exists() or p.suffix.lower() != ".flac":
            continue
        fm = _read_flac_meta(p)
        if not fm:
            continue
        if fm.get("title") and not tr.title:
            tr.title = fm["title"]
        if fm.get("creator") and not tr.creator:
            tr.creator = fm["creator"]
        if fm.get("album") and not tr.album:
            tr.album = fm["album"]
        if fm.get("duration_ms") and not tr.duration_ms:
            tr.duration_ms = fm["duration_ms"]
        if fm.get("track_num") and not tr.track_num:
            tr.track_num = fm["track_num"]
        if fm.get("isrc") and not tr.isrc:
            tr.isrc = fm["isrc"]
        if fm.get("recording_mbid") and not tr.recording_mbid:
            tr.recording_mbid = fm["recording_mbid"]
        if fm.get("spotify_uri") and not tr.spotify_uri:
            tr.spotify_uri = fm["spotify_uri"]
        if fm.get("flac_md5"):
            tr.flac_md5 = fm["flac_md5"]
        if fm.get("sample_rate"):
            tr.sample_rate = fm["sample_rate"]
        if fm.get("bit_depth"):
            tr.bit_depth = fm["bit_depth"]
    return pl


def build_xspf_xml(pl: Playlist) -> bytes:
    root = ET.Element(f"{{{XSPF_NS}}}playlist", attrib={"version": "1"})
    ET.SubElement(root, f"{{{XSPF_NS}}}title").text = pl.title
    if pl.creator:
        ET.SubElement(root, f"{{{XSPF_NS}}}creator").text = pl.creator
    if pl.annotation:
        ET.SubElement(root, f"{{{XSPF_NS}}}annotation").text = pl.annotation
    ET.SubElement(root, f"{{{XSPF_NS}}}date").text = pl.date or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if pl.identifier:
        ET.SubElement(root, f"{{{XSPF_NS}}}identifier").text = pl.identifier
    if pl.image:
        ET.SubElement(root, f"{{{XSPF_NS}}}image").text = pl.image

    tlist = ET.SubElement(root, f"{{{XSPF_NS}}}trackList")
    for idx, tr in enumerate(pl.tracks, 1):
        te = ET.SubElement(tlist, f"{{{XSPF_NS}}}track")
        if tr.location:
            ET.SubElement(te, f"{{{XSPF_NS}}}location").text = _encode_location(tr.location)
        if tr.recording_mbid:
            ET.SubElement(te, f"{{{XSPF_NS}}}identifier").text = f"{MB_REC_PREFIX}{tr.recording_mbid}"
        if tr.title:
            ET.SubElement(te, f"{{{XSPF_NS}}}title").text = tr.title
        if tr.creator:
            ET.SubElement(te, f"{{{XSPF_NS}}}creator").text = tr.creator
        if tr.album:
            ET.SubElement(te, f"{{{XSPF_NS}}}album").text = tr.album
        if tr.duration_ms > 0:
            ET.SubElement(te, f"{{{XSPF_NS}}}duration").text = str(int(tr.duration_ms))
        ET.SubElement(te, f"{{{XSPF_NS}}}trackNum").text = str(tr.track_num or idx)
        if tr.image:
            ET.SubElement(te, f"{{{XSPF_NS}}}image").text = tr.image

        ext_fields = [
            ("recording_mbid", tr.recording_mbid),
            ("isrc", tr.isrc),
            ("spotify_uri", tr.spotify_uri),
            ("apple_music_url", tr.apple_music_url),
            ("flac_md5", tr.flac_md5),
            ("sample_rate", str(tr.sample_rate) if tr.sample_rate else ""),
            ("bit_depth", str(tr.bit_depth) if tr.bit_depth else ""),
            ("source", tr.source),
        ]
        if any(v for _, v in ext_fields):
            ext = ET.SubElement(te, f"{{{XSPF_NS}}}extension", attrib={"application": __extension_ns__})
            for k, v in ext_fields:
                if v:
                    ET.SubElement(ext, k).text = v

    ET.indent(root, space="  ")
    return ET.tostring(root, encoding="utf-8", xml_declaration=True) + b"\n"


def write_xspf(pl: Playlist, path: Path, ref_path: Path | None = None) -> Path:
    _safe_atomic_write(path, build_xspf_xml(pl), ref_path=ref_path)
    return path


def export_m3u8_text(pl: Playlist) -> str:
    lines = ["#EXTM3U", f"#PLAYLIST:{pl.title}"]
    for tr in pl.tracks:
        if not tr.location:
            continue
        dur_s = int(round(tr.duration_ms / 1000)) if tr.duration_ms > 0 else -1
        if tr.creator and tr.title:
            label = f"{tr.creator} - {tr.title}"
        else:
            label = tr.title or Path(tr.location).stem
        lines.append(f"#EXTINF:{dur_s},{label}")
        lines.append(tr.location.replace("\\", "/"))
    return "\n".join(lines) + "\n"


def write_m3u8(pl: Playlist, path: Path, ref_path: Path | None = None) -> Path:
    _safe_atomic_write(path, export_m3u8_text(pl).encode("utf-8"), ref_path=ref_path)
    return path


def export_jspf(pl: Playlist) -> dict[str, Any]:
    tracks_out = []
    for tr in pl.tracks:
        obj: dict[str, Any] = {}
        if tr.title:
            obj["title"] = tr.title
        if tr.creator:
            obj["creator"] = tr.creator
        if tr.album:
            obj["album"] = tr.album
        if tr.duration_ms > 0:
            obj["duration"] = tr.duration_ms
        if tr.location:
            obj["location"] = [tr.location]
        if tr.recording_mbid:
            obj["identifier"] = [f"{MB_REC_PREFIX}{tr.recording_mbid}"]
        ext: dict[str, Any] = {}
        for k in ("isrc", "spotify_uri", "apple_music_url", "flac_md5", "sample_rate", "bit_depth", "source"):
            v = getattr(tr, k)
            if v:
                ext[k] = v
        if ext:
            obj["extension"] = {__extension_ns__: ext}
        tracks_out.append(obj)
    return {
        "playlist": {
            "title": pl.title,
            "creator": pl.creator,
            "annotation": pl.annotation,
            "date": pl.date or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "track": tracks_out,
        }
    }


def standardize_playlist_file(
    src_path: Path,
    *,
    write_projection: bool = True,
    enrich_flac: bool = True,
) -> tuple[Path, Path | None, Playlist]:
    """Convert any supported playlist file into canonical `.xspf` (+ synced `.m3u8`)."""
    pl = parse_playlist(src_path)
    if enrich_flac:
        enrich_local_tracks(pl, src_path.parent)
    xspf_path = src_path.with_suffix(".xspf")
    write_xspf(pl, xspf_path, ref_path=src_path)
    m3u8_path: Path | None = None
    if write_projection:
        m3u8_path = src_path.with_suffix(".m3u8")
        write_m3u8(pl, m3u8_path, ref_path=src_path)
    return xspf_path, m3u8_path, pl


def append_track_to_playlist(
    xspf_path: Path,
    m3u8_path: Path | None,
    track: PlaylistTrack,
    *,
    title: str = "ListenBrainz Discover",
    ref_path: Path | None = None,
) -> Playlist:
    if xspf_path.exists():
        pl = parse_xspf(xspf_path)
    else:
        pl = Playlist(title=title, creator="Antrarr")

    # Deduplicate by normalized location or recording_mbid
    loc_norm = _decode_location(track.location, xspf_path.parent)
    track.location = loc_norm
    existing = {t.location for t in pl.tracks if t.location}
    existing_mbids = {t.recording_mbid for t in pl.tracks if t.recording_mbid}
    if (loc_norm and loc_norm in existing) or (track.recording_mbid and track.recording_mbid in existing_mbids):
        return pl
    track.track_num = len(pl.tracks) + 1
    pl.tracks.append(track)
    write_xspf(pl, xspf_path, ref_path=ref_path)
    if m3u8_path is not None:
        write_m3u8(pl, m3u8_path, ref_path=ref_path)
    return pl


def update_all_playlists_on_rename(
    playlist_files: list[Path],
    replacements: list[tuple[Path, Path]],
) -> list[str]:
    """Update references in `.xspf`, `.m3u`, `.m3u8`, `.pls`, `.cue`, `.jspf`, `.asx`, `.wpl`."""
    if not replacements or not playlist_files:
        return []
    updated: list[str] = []
    rules: list[tuple[re.Pattern[str], str]] = []
    for old_p, new_p in replacements:
        old_name = old_p.name
        new_name = new_p.name
        old_abs = str(old_p)
        new_abs = str(new_p)
        old_real = os.path.realpath(old_p) if old_p.exists() else old_abs
        for src_tok, dst_tok in (
            (old_abs, new_abs),
            (old_real, new_abs),
            (urllib.parse.quote(old_abs), urllib.parse.quote(new_abs)),
            (old_name, new_name),
            (urllib.parse.quote(old_name, safe="/-_.~!$&'()*+,;=:@"), urllib.parse.quote(new_name, safe="/-_.~!$&'()*+,;=:@")),
            (urllib.parse.quote(old_name), urllib.parse.quote(new_name)),
        ):
            pat = re.compile(r'(^|[\r\n/\\">:=])' + re.escape(src_tok) + r'(?=$|[\r\n"<&\?])')
            rules.append((pat, dst_tok))

    for pf in playlist_files:
        if not pf.exists():
            continue
        try:
            raw_bytes = pf.read_bytes()
            text = raw_bytes.decode("utf-8")
            enc = "utf-8"
        except UnicodeDecodeError:
            try:
                text = raw_bytes.decode("utf-8-sig")
                enc = "utf-8-sig"
            except Exception:
                continue
        except Exception:
            continue

        orig_text = text
        for pat, dst_tok in rules:
            text = pat.sub(lambda m, rep=dst_tok: m.group(1) + rep, text)
        if pf.suffix.lower() == ".cue" and text != orig_text:
            for _, new_p in replacements:
                text = re.sub(
                    r'(FILE\s+"' + re.escape(new_p.name) + r'"\s+)(?:MP3|WAVE|AIFF|AAC|OGG)',
                    r"\1FLAC",
                    text,
                    flags=re.IGNORECASE,
                )
        if text != orig_text:
            _safe_atomic_write(pf, text.encode(enc), ref_path=pf)
            updated.append(str(pf))
    return updated
