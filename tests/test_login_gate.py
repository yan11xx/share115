"""115 登录门禁：仅 /d 账号直连需要登录；/s 分享直连免登录。

这些门禁用例显式使用 /d 路由。默认 /s 分享直连的放行行为见
test_strm_share_route.py。
"""
from __future__ import annotations

import json
import os
import shutil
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
from share_organizer.strm import write_strm  # noqa: E402
from share_organizer.web import WebApp, make_handler  # noqa: E402

COOKIE = "UID=1; CID=c; SEID=s"
SHARE_JSON = os.path.join(os.path.dirname(__file__), "share_files.json")


class TestLoginGate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = AppConfig(
            db_path=os.path.join(self.tmp, "gate.db"),
            dry_run=True,
            share=AppConfig().share,
        )
        self.cfg.share.local_path = os.path.join(self.tmp, "strm")
        self.cfg.share.strm_route = "/d"  # 门禁只作用于账号直连路由
        self.store = RecordStore(self.cfg.db_path)
        self.app = WebApp(self.store, self.cfg)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.app, require_auth=False))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = "http://127.0.0.1:%d" % self.server.server_address[1]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.store.close()
        self.app.settings.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _post(self, path, payload):
        req = Request(
            self.base + path,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urlopen(req, timeout=15) as res:
                return res.status, json.loads(res.read().decode("utf-8"))
        except HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def test_write_strm_blocked_without_login(self):
        self.cfg.share.cookie = ""
        target = os.path.join(self.tmp, "should-not-exist.strm")
        with self.assertRaises(ValueError) as ctx:
            write_strm(
                self.cfg.share, ShareFile("f1", "S01E01.mkv", pick_code="abc"),
                mock.Mock(), target, dry_run=False,
            )
        self.assertIn("未登录", str(ctx.exception))
        self.assertFalse(os.path.exists(target))

    def test_dry_run_does_not_require_login(self):
        self.cfg.share.cookie = ""
        result = write_strm(
            self.cfg.share, ShareFile("f1", "S01E01.mkv", pick_code=""),
            mock.Mock(), os.path.join(self.tmp, "preview.strm"), dry_run=True,
        )
        self.assertFalse(result.created)

    def test_gate_reason_without_cookie(self):
        error = self.app.require_115_login()
        self.assertIn("未登录", error)
        self.assertIn("115 账号", error)

    def test_gate_reason_with_invalid_cookie(self):
        self.cfg.share.cookie = COOKIE
        with mock.patch.object(
            self.app, "check_115", return_value={"ok": False, "error": "Cookie 无效"}
        ):
            error = self.app.require_115_login()
        self.assertIn("登录态无效", error)

    def test_gate_passes_with_valid_login(self):
        self.cfg.share.cookie = COOKIE
        with mock.patch.object(
            self.app, "check_115", return_value={"ok": True, "uid": "1"}
        ):
            self.assertEqual(self.app.require_115_login(), "")

    def test_organize_apply_blocked(self):
        status, data = self._post(
            "/api/organize", {"apply": True, "links": ["https://115.com/s/abc"]}
        )
        self.assertEqual(status, 403)
        self.assertTrue(data.get("login_required"))
        self.assertIn("未登录", data.get("error", ""))

    def test_organize_preview_allowed(self):
        status, data = self._post(
            "/api/organize", {"apply": False, "json_path": SHARE_JSON}
        )
        self.assertEqual(status, 200)
        self.assertTrue(data.get("job_id"))

    def test_regenerate_and_correct_blocked(self):
        cases = [
            ("/api/records/batch-regenerate", {"ids": [1]}),
            ("/api/records/batch-correct", {"ids": [1]}),
            ("/api/records/1/correct", {"tmdb_id": "1"}),
        ]
        for path, payload in cases:
            with self.subTest(path=path):
                status, data = self._post(path, payload)
                self.assertEqual(status, 403)
                self.assertTrue(data.get("login_required"))

    def test_apply_allowed_after_login(self):
        self.cfg.share.cookie = COOKIE
        with mock.patch.object(
            self.app, "check_115", return_value={"ok": True, "uid": "1"}
        ):
            status, data = self._post(
                "/api/organize", {"apply": True, "links": ["https://115.com/s/abc"]}
            )
        self.assertEqual(status, 200)
        self.assertTrue(data.get("job_id"))


if __name__ == "__main__":
    unittest.main()
