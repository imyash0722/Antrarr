import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase

from antrarr.config import load_config
from antrarr.server import create_app


class TestServer(AioHTTPTestCase):
    async def get_application(self):
        self._td = tempfile.TemporaryDirectory()
        # Spin up a tiny mock Navidrome upstream
        mock_nd = web.Application()

        async def mock_app_html(_req):
            return web.Response(text="<html><body><div id='root'></div></body></html>", content_type="text/html")

        async def mock_ping(_req):
            return web.Response(text="ok")

        mock_nd.router.add_get("/app/", mock_app_html)
        mock_nd.router.add_get("/ping", mock_ping)
        self._runner = web.AppRunner(mock_nd)
        await self._runner.setup()
        self._site = web.TCPSite(self._runner, "127.0.0.1", 0)
        await self._site.start()
        port = self._site._server.sockets[0].getsockname()[1]

        cfg = load_config(f"{self._td.name}/nonexistent.json")
        cfg["state_dir"] = self._td.name
        cfg["server"]["navidrome_upstream"] = f"http://127.0.0.1:{port}"
        cfg["navidrome"]["db_path"] = f"{self._td.name}/missing.db"
        cfg["flac"]["auto_discover_navidrome_libraries"] = False
        cfg["flac"]["roots"] = []
        return create_app(cfg, start_workers=False)

    async def asyncTearDown(self):
        await super().asyncTearDown()
        await self._runner.cleanup()
        self._td.cleanup()

    async def test_navidrome_shell_injection(self):
        resp = await self.client.get("/app/")
        self.assertEqual(resp.status, 200)
        text = await resp.text()
        self.assertIn('/antrarr/navidrome-inject.js?v=', text)

    async def test_health_and_auth_guard(self):
        h = await self.client.get("/antrarr/health")
        self.assertEqual(h.status, 200)
        data = await h.json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["navidrome_upstream"], "ok")

        me = await self.client.get("/antrarr/api/me")
        self.assertEqual(me.status, 401)

        js = await self.client.get("/antrarr/navidrome-inject.js")
        self.assertEqual(js.status, 200)
        self.assertIn("javascript", js.content_type)

        logo = await self.client.get("/antrarr/logo.svg")
        self.assertEqual(logo.status, 200)
        self.assertEqual(logo.content_type, "image/svg+xml")

    async def test_discover_download_folder_and_duplicates(self):
        lib = Path(self._td.name) / "lib"
        (lib / "Existing").mkdir(parents=True)
        (lib / ".hidden").mkdir()
        user = {"user_name": "u", "is_admin": False,
                "libraries": [{"id": 1, "name": "Music", "real_path": str(lib.resolve())}]}
        headers = {"X-ND-Authorization": "Bearer x", "X-ND-User-Id": "1"}
        track = {"url": "https://open.spotify.com/track/abc", "title": "T"}
        with mock.patch("antrarr.server.verify_navidrome_token", return_value=user):
            folders = await self.client.get("/antrarr/api/folders", headers=headers)
            self.assertEqual((await folders.json())["folders"], ["Existing"])

            body = {"tracks": [track, track], "folder": "Existing"}
            first = await (await self.client.post("/antrarr/api/discover/download", json=body, headers=headers)).json()
            self.assertEqual(len(first["queued"]), 1)
            self.assertEqual(first["queued"][0]["dest_dir"], str(lib.resolve() / "Existing"))

            again = await self.client.post("/antrarr/api/discover/download", json=track, headers=headers)
            self.assertEqual(again.status, 202)
            data = await again.json()
            self.assertEqual(data["queued"], [])
            self.assertEqual(data["skipped"][0]["reason"], "already_queued")


if __name__ == "__main__":
    unittest.main()
