import pathlib
import subprocess
import tempfile
import unittest

from antrarr import stage3_flac as s3


class TestFlacEngine(unittest.TestCase):
    def test_wav_16bit_lossless_pcm_exact(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = pathlib.Path(td)
            wav = tdp / "sine.wav"
            dst = tdp / "sine.flac"
            staging = tdp / "stage.flac"
            subprocess.run([
                "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=0.4",
                "-ar", "44100", "-c:a", "pcm_s16le", str(wav),
            ], check=True)
            ok, status, meta = s3.encode_non_flac(wav, dst, staging, "8")
            self.assertTrue(ok, status)
            self.assertEqual(status, "converted")
            self.assertTrue(meta["lossless_verified_pcm"])
            self.assertEqual(meta["bit_depth"], 16)
            self.assertTrue(s3.flac_test(dst))

    def test_ogg_vorbis_float_converts_to_24bit_flac8(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = pathlib.Path(td)
            ogg = tdp / "sine.ogg"
            dst = tdp / "sine.flac"
            staging = tdp / "stage.flac"
            subprocess.run([
                "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=0.4",
                "-c:a", "libvorbis", str(ogg),
            ], check=True)
            ok, status, meta = s3.encode_non_flac(ogg, dst, staging, "8")
            self.assertTrue(ok, status)
            self.assertEqual(meta["bit_depth"], 24)
            self.assertTrue(s3.flac_test(dst))

    def test_partial_and_video_guards(self):
        self.assertTrue(s3.is_partial_or_hidden(pathlib.Path("song.flac.part")))
        self.assertTrue(s3.is_partial_or_hidden(pathlib.Path(".hidden.flac")))
        self.assertFalse(s3.is_partial_or_hidden(pathlib.Path("song.flac")))
        info_video = {"streams": [
            {"codec_type": "audio", "codec_name": "aac"},
            {"codec_type": "video", "codec_name": "h264", "disposition": {"attached_pic": 0}, "nb_frames": "120"},
        ]}
        ok, reason, _, _ = s3.analyze_streams(info_video, ".mp4")
        self.assertFalse(ok)
        self.assertIn("has_video_stream", reason)


if __name__ == "__main__":
    unittest.main()
