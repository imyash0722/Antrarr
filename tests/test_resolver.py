import pathlib
import tempfile
import unittest
from unittest import mock

from antrarr.config import load_config
from antrarr.navidrome import match_track_in_library, normalize_text
from antrarr.stage1_listenbrainz import ListenBrainzClient


class TestResolver(unittest.TestCase):
    def _cfg(self, tmpdir: str):
        cfg = load_config(pathlib.Path(tmpdir) / "nonexistent.json")
        cfg["state_dir"] = tmpdir
        return cfg

    def test_batch_spotify_ids_from_mbids(self):
        with tempfile.TemporaryDirectory() as td:
            client = ListenBrainzClient(self._cfg(td))
            fake = [{
                "recording_mbid": "6f33dc05-cdc0-4a2f-8039-e8fed082eec6",
                "spotify_track_ids": ["68lbSrXDORS51pmyjZv712"],
            }]
            with mock.patch("antrarr.stage1_listenbrainz._http_json", return_value=fake) as m:
                out = client.batch_spotify_ids_from_mbids(["6f33dc05-cdc0-4a2f-8039-e8fed082eec6"])
                self.assertEqual(out["6f33dc05-cdc0-4a2f-8039-e8fed082eec6"]["url"], "https://open.spotify.com/track/68lbSrXDORS51pmyjZv712")
                self.assertEqual(m.call_count, 1)
                # Second call hits disk cache
                out2 = client.batch_spotify_ids_from_mbids(["6f33dc05-cdc0-4a2f-8039-e8fed082eec6"])
                self.assertEqual(out2["6f33dc05-cdc0-4a2f-8039-e8fed082eec6"]["spotify_id"], "68lbSrXDORS51pmyjZv712")
                self.assertEqual(m.call_count, 1)

    def test_musicbrainz_url_rel_and_itunes_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            client = ListenBrainzClient(self._cfg(td))

            def fake_http(url, **kwargs):
                if "spotify-id-from-mbid" in url:
                    return []
                if "musicbrainz.org/ws/2/recording/" in url:
                    return {
                        "isrcs": ["GBAYE0000001"],
                        "relations": [{"url": {"resource": "https://open.spotify.com/track/abc123XYZ?si=1"}}],
                    }
                return {}

            with mock.patch("antrarr.stage1_listenbrainz._http_json", side_effect=fake_http):
                res = client.resolve_track_url(recording_mbid="11111111-2222-3333-4444-555555555555")
                self.assertEqual(res["url"], "https://open.spotify.com/track/abc123XYZ")
                self.assertEqual(res["provider"], "musicbrainz_rel_spotify")

            def fake_itunes(url, **kwargs):
                if "itunes.apple.com/search" in url:
                    return {"results": [{"trackName": "Singularity", "artistName": "Jon Hopkins", "collectionName": "Singularity", "trackViewUrl": "https://music.apple.com/us/album/singularity/1349736537?i=1349736986"}]}
                return [] if "spotify-id" in url else {}

            with mock.patch("antrarr.stage1_listenbrainz._http_json", side_effect=fake_itunes):
                fb = client.resolve_track_url(artist="Jon Hopkins", title="Singularity", album="Singularity")
                self.assertEqual(fb["provider"], "apple_music_fallback")
                self.assertIn("music.apple.com", fb["url"])

    def test_in_library_matching(self):
        entry = {"media_file_id": "id1", "library_id": 1, "title": "Singularity", "artist": "Jon Hopkins; Other", "path": "a.flac"}
        index = {
            "by_mbid": {"mbid-1": entry},
            "by_artist_title": {(normalize_text("Jon Hopkins"), normalize_text("Singularity")): entry},
            "by_title": {normalize_text("Singularity"): [entry]},
        }
        self.assertIsNotNone(match_track_in_library(index, recording_mbid="mbid-1"))
        self.assertIsNotNone(match_track_in_library(index, artist="Jon Hopkins", title="Singularity"))
        self.assertIsNone(match_track_in_library(index, artist="Unknown", title="Other Track"))


if __name__ == "__main__":
    unittest.main()
