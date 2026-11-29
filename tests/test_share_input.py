"""Share link input lives only in the execution panel."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from share_organizer import web as web_module  # noqa: E402
from share_organizer.config import AppConfig  # noqa: E402
from share_organizer.db import RecordStore  # noqa: E402
from share_organizer.web import WebApp, make_handler  # noqa: E402


class TestShareInput(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        config = AppConfig(db_path=os.path.join(self.tmp, "input.db"))
        config.recognize.mode = "none"
        self.store = RecordStore(config.db_path)
        self.web = WebApp(self.store, config)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.web, require_auth=False))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = "http://127.0.0.1:%d" % self.server.server_address[1]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.web.settings.close()
        self.store.close()

    def _post(self, path: str, payload: dict) -> dict:
        req = Request(
            self.base + path, data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST",
        )
        with urlopen(req, timeout=5) as response:
            return json.loads(response.read().decode("utf-8"))

    def test_page_has_one_share_input_group(self):
        with urlopen(self.base + "/", timeout=5) as response:
            page = response.read().decode("utf-8")
        self.assertNotIn('data-key="share.code"', page)
        self.assertNotIn('data-key="share.password"', page)
        self.assertIn('id="shareLinks"', page)
        self.assertIn('id="sharePassword"', page)
        self.assertNotIn("留空则用上方配置", page)

    def test_organize_requires_a_source_and_keeps_password(self):
        with self.assertRaises(HTTPError) as ctx:
            self._post("/api/organize", {"apply": False})
        self.assertEqual(ctx.exception.code, 400)

        with mock.patch.object(web_module.P115ShareSource, "enumerate", return_value=[]):
            started = self._post("/api/organize", {
                "apply": False, "links": ["abc123"], "password": "1234",
            })
        job_id = started["job_id"]
        self.assertEqual(self.web.jobs[job_id]["password"], "1234")
        deadline = time.time() + 5
        while time.time() < deadline and self.web.jobs[job_id]["status"] == "running":
            time.sleep(0.02)
        self.assertEqual(self.web.jobs[job_id]["status"], "done")


if __name__ == "__main__":
    unittest.main()
