"""可播放 strm：/d/<pickcode> 格式 + 115 登录授权 API。"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from share_organizer.config import AppConfig  # noqa: E402
from share_organizer.db import RecordStore  # noqa: E402
from share_organizer.models import ShareFile  # noqa: E402
from share_organizer.strm import build_url, write_strm  # noqa: E402
from share_organizer.web import WebApp, make_handler  # noqa: E402


class TestStrmUrl(unittest.TestCase):
    def setUp(self):
        self.cfg = AppConfig()
        self.cfg.share.strm_base_url = "http://192.0.2.10:19527"
        self.cfg.share.strm_route = "/d"
        self.file = ShareFile("fid", "S01E01.mkv", pick_code="cv5dr41mbm4akdbi0")

    def test_url_format(self):
        url = build_url(self.cfg.share, self.file)
        self.assertEqual(
            url,
            "http://192.0.2.10:19527/d/cv5dr41mbm4akdbi0.mkv?/S01E01.mkv",
        )

    def test_url_quotes_unicode_name(self):
        f = ShareFile("fid", "七王国.mkv", pick_code="abc")
        self.assertEqual(
            build_url(self.cfg.share, f),
            "http://192.0.2.10:19527/d/abc.mkv?/%E4%B8%83%E7%8E%8B%E5%9B%BD.mkv",
        )

    def test_write_rejects_when_not_logged_in(self):
        """门禁：未登录时即使有提取码也绝不写 strm。"""
        self.cfg.share.cookie = ""
        with self.assertRaises(ValueError) as ctx:
            write_strm(self.cfg.share, self.file, mock.Mock(), "/tmp/x.strm", dry_run=False)
        self.assertIn("未登录", str(ctx.exception))

    def test_write_rejects_missing_pickcode(self):
        self.cfg.share.cookie = "UID=1; CID=c; SEID=s"
        f = ShareFile("fid", "S01E01.mkv", pick_code="")
        with self.assertRaises(ValueError) as ctx:
            write_strm(self.cfg.share, f, mock.Mock(), "/tmp/x.strm", dry_run=False)
        self.assertIn("提取码", str(ctx.exception))

    def test_dry_run_allows_missing_pickcode(self):
        f = ShareFile("fid", "S01E01.mkv", pick_code="")
        result = write_strm(self.cfg.share, f, mock.Mock(), "/tmp/x.strm", dry_run=True)
        self.assertFalse(result.created)


class Test115Api(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = AppConfig(db_path=os.path.join(self.tmp, "a.db"))
        self.store = RecordStore(self.cfg.db_path)
        self.app = WebApp(self.store, self.cfg)
        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.app, require_auth=False))
        self.thread = threading.Thread(target=server.serve_forever, daemon=True)
        self.thread.start()
        self.base = "http://127.0.0.1:%d" % server.server_address[1]
        self.server = server

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def _post(self, path, payload=None):
        data = json.dumps(payload or {}).encode()
        req = Request(path, data=data, headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urlopen(req, timeout=10) as res:
                return res.status, json.loads(res.read())
        except HTTPError as e:
            return e.code, json.loads(e.read())

    def _get(self, path):
        with urlopen(path, timeout=10) as res:
            return json.loads(res.read())

    def test_qrcode_and_confirm_saves_cookie(self):
        token = {"uid": "u1", "time": 123, "sign": "s", "qrcode": "https://115.com/scan/dg-u1"}
        with mock.patch.object(self.app.share_login, "start", return_value={
            "session_id": "u1", "qrcode_url": token["qrcode"], "qrcode_png": "AAA", "app": "alipaymini"
        }):
            status, data = self._post(self.base + "/api/115/qrcode")
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(data["session_id"], "u1")

        with mock.patch.object(self.app.share_login, "status", return_value={"status": 2, "message": "登录成功"}):
            data = self._get(self.base + "/api/115/qrcode/status/u1")
        self.assertEqual(data["status"], 2)

        with mock.patch.object(self.app.share_login, "fetch_cookie", return_value={"cookie": "UID=1; CID=x"}):
            status, data = self._post(self.base + "/api/115/qrcode/confirm/u1")
        self.assertEqual(status, 200)
        self.assertTrue(data["cookie_saved"])
        self.assertEqual(self.app.config.share.cookie, "UID=1; CID=x")

    def test_status_no_cookie(self):
        data = self._get(self.base + "/api/115/status")
        self.assertFalse(data["ok"])
        self.assertIn("Cookie", data["error"])

    def test_set_cookie_via_api(self):
        status, data = self._post(self.base + "/api/115/cookie", {"cookie": "UID=9; SEID=y;"})
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(self.app.config.share.cookie, "UID=9; SEID=y")

    def test_check_115_with_mock_client(self):
        self.app.set_115_cookie("UID=1; CID=x")
        fake = mock.Mock()
        fake.login_info.return_value = {"data": {"uid": "341927938"}}
        fake_module = mock.Mock()
        fake_module.P115Client = mock.Mock(return_value=fake)
        with mock.patch.dict(sys.modules, {"p115client": fake_module}):
            result = self.app.check_115()
        self.assertTrue(result["ok"])
        self.assertEqual(result["uid"], "341927938")


if __name__ == "__main__":
    unittest.main()
