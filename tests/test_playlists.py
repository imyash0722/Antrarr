import json
import pathlib
import subprocess
import tempfile
import unittest

from antrarr import playlists as plmod


class TestPlaylists(unittest.TestCase):
    def test_xspf_roundtrip_and_extensions(self):
        with tempfile.TemporaryDirectory() as td:
            p = pathlib.Path(td) / "Discover.xspf"
            pl = plmod.Playlist(
                title="Discover",
                creator="Antrarr",
                annotation="ListenBrainz picks",
                tracks=[
                    plmod.PlaylistTrack(
                        location="Discover/01 - Test Track.flac",
                        title="Test Track",
                        creator="Test Artist",
                        album="Test Album",
                        duration_ms=213000,
                        track_num=1,
                        recording_mbid="6f33dc05-cdc0-4a2f-8039-e8fed082eec6",
                        isrc="USRC12345678",
                        spotify_uri="spotify:track:68lbSrXDORS51pmyjZv712",
                        flac_md5="01dec9613a06898e2e5aa15466008204",
                        sample_rate=48000,
                        bit_depth=24,
                        source="antra+listenbrainz",
                    )
                ],
            )
            plmod.write_xspf(pl, p)
            parsed = plmod.parse_xspf(p)
            self.assertEqual(parsed.title, "Discover")
            self.assertEqual(len(parsed.tracks), 1)
            tr = parsed.tracks[0]
            self.assertEqual(tr.location, "Discover/01 - Test Track.flac")
            self.assertEqual(tr.recording_mbid, "6f33dc05-cdc0-4a2f-8039-e8fed082eec6")
            self.assertEqual(tr.isrc, "USRC12345678")
            self.assertEqual(tr.spotify_uri, "spotify:track:68lbSrXDORS51pmyjZv712")
            self.assertEqual(tr.flac_md5, "01dec9613a06898e2e5aa15466008204")
            self.assertEqual(tr.sample_rate, 48000)
            self.assertEqual(tr.bit_depth, 24)

    def test_import_legacy_formats_and_m3u8_projection(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = pathlib.Path(td)
            m3u = tdp / "mix.m3u"
            m3u.write_text("#EXTM3U\n#PLAYLIST:Roadtrip\n#EXTINF:180,Artist A - Track A\nSub/Track A.flac\n", encoding="utf-8")
            pls = tdp / "radio.pls"
            pls.write_text("[playlist]\nFile1=Sub/Track A.flac\nTitle1=Artist A - Track A\nLength1=180\n", encoding="utf-8")
            cue = tdp / "album.cue"
            cue.write_text('TITLE "My Album"\nPERFORMER "Artist A"\nFILE "Track A.flac" FLAC\n  TRACK 01 AUDIO\n    TITLE "Track A"\n', encoding="utf-8")
            jspf = tdp / "lb.jspf"
            jspf.write_text(json.dumps({
                "playlist": {
                    "title": "Weekly Exploration",
                    "track": [{
                        "title": "Singularity",
                        "creator": "Jon Hopkins",
                        "album": "Singularity",
                        "duration": 336000,
                        "identifier": ["https://musicbrainz.org/recording/6f33dc05-cdc0-4a2f-8039-e8fed082eec6"],
                    }],
                }
            }), encoding="utf-8")

            self.assertEqual(plmod.parse_playlist(m3u).title, "Roadtrip")
            self.assertEqual(plmod.parse_playlist(pls).tracks[0].location, "Sub/Track A.flac")
            self.assertEqual(plmod.parse_playlist(cue).tracks[0].title, "Track A")
            self.assertEqual(plmod.parse_playlist(jspf).tracks[0].recording_mbid, "6f33dc05-cdc0-4a2f-8039-e8fed082eec6")

            xspf_p, m3u8_p, pl = plmod.standardize_playlist_file(m3u, write_projection=True, enrich_flac=False)
            self.assertTrue(xspf_p.exists() and m3u8_p.exists())
            self.assertIn("#PLAYLIST:Roadtrip", m3u8_p.read_text(encoding="utf-8"))
            self.assertIn("Sub/Track A.flac", m3u8_p.read_text(encoding="utf-8"))
            self.assertEqual(len(pl.tracks), 1)

    def test_update_on_rename_prefix_safe(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = pathlib.Path(td)
            m3u8 = tdp / "list.m3u8"
            m3u8.write_text("#EXTM3U\nSong.m4a\nMy Song.m4a\nSub/Song.m4a\n", encoding="utf-8")
            xspf = tdp / "list.xspf"
            xspf.write_text('<playlist xmlns="http://xspf.org/ns/0/" version="1"><trackList><track><location>Sub/Song.m4a</location></track></trackList></playlist>', encoding="utf-8")
            updated = plmod.update_all_playlists_on_rename([m3u8, xspf], [(tdp / "Sub/Song.m4a", tdp / "Sub/Song.flac")])
            self.assertEqual(len(updated), 2)
            self.assertIn("Sub/Song.flac", m3u8.read_text(encoding="utf-8"))
            self.assertIn("My Song.m4a", m3u8.read_text(encoding="utf-8"))
            self.assertIn("Sub/Song.flac", xspf.read_text(encoding="utf-8"))

    def test_enrich_local_flac(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = pathlib.Path(td)
            flac = tdp / "tone.flac"
            subprocess.run([
                "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=0.3",
                "-metadata", "title=Tone", "-metadata", "artist=Synth", "-metadata", "ISRC=ZZAAA0000001",
                "-c:a", "flac", "-compression_level", "8", str(flac),
            ], check=True)
            pl = plmod.Playlist(title="Local", tracks=[plmod.PlaylistTrack(location="tone.flac")])
            plmod.enrich_local_tracks(pl, tdp)
            self.assertEqual(pl.tracks[0].title, "Tone")
            self.assertEqual(pl.tracks[0].creator, "Synth")
            self.assertEqual(pl.tracks[0].isrc, "ZZAAA0000001")
            self.assertEqual(len(pl.tracks[0].flac_md5), 32)
            self.assertGreater(pl.tracks[0].duration_ms, 200)


if __name__ == "__main__":
    unittest.main()
