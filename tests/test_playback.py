"""Self-contained 302 playback: 115 resolver and web routes."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from share_organizer import playback  # noqa: E402
from share_organizer.config import AppConfig, ShareConfig  # noqa: E402
from share_organizer.db import RecordStore  # noqa: E402
from share_organizer.web import WebApp, make_handler  # noqa: E402

CDN = "https://cdnfhnfile.115cdn.net/file.mkv?t=1&k=abc"
LINK = "https://115.com/s/abc?password=pw"


class TestPlaybackResolver(unittest.TestCase):
    def test_resolve_share_returns_cdn_url(self):
        client = mock.MagicMock()
        client.share_download_url.return_value = CDN
        with mock.patch.object(playback, "_client", return_value=client):
            result = playback.resolve_share("UID=1", "abc", "pw", "f1")
        self.assertEqual(result.state, playback.PLAYABLE)
        self.assertEqual(result.url, CDN)
        self.assertEqual(
            client.share_download_url.call_args.args[0],
            {"share_code": "abc", "receive_code": "pw", "file_id": "f1"},
        )
        self.assertEqual(client.share_download_url.call_args.kwargs["app"], "chrome")

    def test_expired_share_is_detected(self):
        client = mock.MagicMock()
        client.share_download_url.side_effect = RuntimeError(
            "P115OSError {'msg': '链接已过期', 'errno': 4100018}"
        )
        with mock.patch.object(playback, "_client", return_value=client):
            result = playback.resolve_share("UID=1", "abc", "pw", "f1")
        self.assertEqual(result.state, playback.EXPIRED)
        self.assertFalse(result.url)

    def test_missing_cookie_is_need_login(self):
        result = playback.resolve_share("", "abc", "pw", "f1")
        self.assertEqual(result.state, playback.NEED_LOGIN)
        self.assertIn("未登录", result.message)

    def test_classify_error_priority(self):
        self.assertEqual(
            playback.classify_error("errno 990001 登录超时"), playback.NEED_LOGIN
        )
        self.assertEqual(
            playback.classify_error("errno 4100018 链接已过期"), playback.EXPIRED
        )
        self.assertEqual(
            playback.classify_error("提取码错误"), playback.NEED_PASSWORD
        )
        self.assertEqual(playback.classify_error("connection timeout"), playback.UNKNOWN)

    def test_resolve_pickcode_passes_player_ua(self):
        """115 signs CDN URL with UA; must resolve using the player's UA."""
        client = mock.MagicMock()
        client.download_url.return_value = CDN
        with mock.patch.object(playback, "_client", return_value=client):
            result = playback.resolve_pickcode("UID=1", "pick123", user_agent="MyPlayer/1.0")
        self.assertEqual(result.state, playback.PLAYABLE)
        self.assertEqual(client.download_url.call_args.args[0], "pick123")
        self.assertEqual(client.download_url.call_args.kwargs["user_agent"], "MyPlayer/1.0")

    def test_resolve_pickcode_default_ua(self):
        client = mock.MagicMock()
        client.download_url.return_value = CDN
        with mock.patch.object(playback, "_client", return_value=client):
            playback.resolve_pickcode("UID=1", "pick123")
        self.assertEqual(
            client.download_url.call_args.kwargs["user_agent"],
            playback.DEFAULT_PLAYER_UA,
        )


class TestPlaybackRoute(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.config = AppConfig(
            db_path=os.path.join(self.tmp, "web.db"),
            share=ShareConfig(cookie="UID=1; CID=c", local_path=self.tmp),
        )
        self.store = RecordStore(self.config.db_path)
        self.app = WebApp(self.store, self.config)
        # require_auth=True proves players can use /s/ without console login.
        self.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), make_handler(self.app, require_auth=True)
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = "http://127.0.0.1:%d" % self.server.server_address[1]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.store.close()
        self.app.settings.close()

    def _get(self, path, follow=False, headers=None):
        opener = build_opener() if follow else build_opener(NoRedirect)
        req = Request(self.base + path, headers=headers or {})
        try:
            with opener.open(req, timeout=5) as response:
                return response.status, response.headers.get("Location"), response.read()
        except HTTPError as exc:
            return exc.code, exc.headers.get("Location"), exc.read()

    def test_share_route_302_without_console_login(self):
        with mock.patch("share_organizer.web.playback.resolve_share",
                        return_value=playback.Resolved(
                            url=CDN, state=playback.PLAYABLE)):
            status, location, _ = self._get(
                "/s/abc_pw_f1.mkv?/%E5%BD%B1%E7%89%87.mkv"
            )
        self.assertEqual(status, 302)
        self.assertEqual(location, CDN)

    def test_expired_share_route_returns_410(self):
        with mock.patch("share_organizer.web.playback.resolve_share",
                        return_value=playback.Resolved(
                            state=playback.EXPIRED, message="链接已过期")):
            status, _, body = self._get("/s/abc_pw_f1.mkv?/a.mkv")
        self.assertEqual(status, 410)
        self.assertIn("链接已过期", json.loads(body.decode("utf-8"))["error"])

    def test_pickcode_route_uses_player_ua(self):
        with mock.patch("share_organizer.web.playback.resolve_pickcode",
                        return_value=playback.Resolved(
                            url=CDN, state=playback.PLAYABLE)) as resolve:
            self._get("/d/batrei54mb01x841r.mkv?/a.mkv",
                      headers={"User-Agent": "EmbyClient/3.7"})
        self.assertEqual(resolve.call_args.kwargs["user_agent"], "EmbyClient/3.7")

    def test_console_api_still_requires_login(self):
        status, _, _ = self._get("/api/config")
        self.assertEqual(status, 401)

    def test_resolve_route_d_uses_player_ua(self):
        with mock.patch("share_organizer.playback.resolve_pickcode",
                        return_value=playback.Resolved(
                            url=CDN, state=playback.PLAYABLE)) as resolve:
            result = playback.resolve_route(
                "cookie", "d", "pick123", user_agent="PlayerUA/9"
            )
        self.assertEqual(result.url, CDN)
        self.assertEqual(resolve.call_args.kwargs["user_agent"], "PlayerUA/9")

    def test_resolve_route_s_splits_share_params(self):
        with mock.patch("share_organizer.playback.resolve_share",
                        return_value=playback.Resolved(
                            url=CDN, state=playback.PLAYABLE)) as resolve:
            playback.resolve_route("cookie", "s", "sh_code_recv_file1")
        self.assertEqual(resolve.call_args.args[1:], ("sh_code", "recv", "file1"))

    def test_resolve_route_unknown(self):
        result = playback.resolve_route("cookie", "", "x")
        self.assertEqual(result.state, playback.UNKNOWN)


if __name__ == "__main__":
    unittest.main()
