"""End-to-end checks for the web console: static page, settings, jobs, records."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from urllib.request import Request, urlopen

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from share_organizer.config import AppConfig, ShareConfig  # noqa: E402
from share_organizer.db import RecordStore  # noqa: E402
from share_organizer.web import WebApp, make_handler  # noqa: E402


class TestWebConsole(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = AppConfig(
            db_path=os.path.join(self.tmp, "web.db"),
            dry_run=True,
            share=ShareConfig(local_path=os.path.join(self.tmp, "strm")),
        )
        self.cfg.recognize.mode = "none"
        self.cfg.recognize.tmdb_require = False
        self.cfg.category_file = os.path.join(os.path.dirname(__file__), "..", "config", "category.yaml.example")
        self.cfg.tidy_file = os.path.join(os.path.dirname(__file__), "..", "config", "tidy.yaml.example")
        self.store = RecordStore(self.cfg.db_path)
        # 门禁：纠正会重新生成 strm，测试里模拟已授权登录态
        self.cfg.share.cookie = "UID=1; CID=c; SEID=s"
        self.app = WebApp(self.store, self.cfg)
        from unittest import mock
        gate = mock.patch.object(
            self.app, "check_115", return_value={"ok": True, "uid": "1"}
        )
        gate.start()
        self.addCleanup(gate.stop)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.app, require_auth=False))
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.store.close()
        self.app.settings.close()

    def _get(self, path):
        with urlopen("http://127.0.0.1:%d%s" % (self.port, path), timeout=5) as r:
            return r.status, r.read().decode("utf-8")

    def _get_json(self, path):
        status, text = self._get(path)
        return status, json.loads(text)

    def _post(self, path, payload):
        req = Request(
            "http://127.0.0.1:%d%s" % (self.port, path),
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read().decode("utf-8"))

    def test_static_page_and_config_api(self):
        status, html = self._get("/")
        self.assertEqual(status, 200)
        self.assertIn("保存配置", html)
        self.assertIn("/api/organize", html)
        status, cfg = self._get_json("/api/config")
        self.assertEqual(status, 200)
        self.assertEqual(cfg["recognize"]["mode"], "none")
        cfg["share"]["code"] = "abc123"
        status, saved = self._post("/api/config", cfg)
        self.assertEqual(status, 200)
        self.assertEqual(saved["config"]["share"]["code"], "abc123")
        _, again = self._get_json("/api/config")
        self.assertEqual(again["share"]["code"], "abc123")
        # persisted in SQLite, not only in memory
        self.assertEqual(self.app.settings.raw()["share"]["code"], "abc123")

    def test_proxy_and_rule_text_roundtrip(self):
        # proxy settings persist through the config API
        _, cfg = self._get_json("/api/config")
        cfg["proxy"] = {
            "enabled": True,
            "http_proxy": "http://p:1",
            "https_proxy": "http://p:2",
            "no_proxy": "localhost",
        }
        cfg["category_yaml"] = "rules:\n  - name: 测试分类\n"
        cfg["tidy_yaml"] = "groups:\n  - name: 测试洗版\n"
        status, saved = self._post("/api/config", cfg)
        self.assertEqual(status, 200)
        self.assertEqual(saved["config"]["proxy"]["https_proxy"], "http://p:2")
        _, again = self._get_json("/api/config")
        self.assertTrue(again["proxy"]["enabled"])
        self.assertEqual(again["category_yaml"], "rules:\n  - name: 测试分类\n")
        # rules API returns the web-edited text
        _, rules = self._get_json("/api/rules")
        self.assertIn("测试分类", rules["category_yaml"])
        self.assertIn("测试洗版", rules["tidy_yaml"])

    def test_background_organize_job(self):
        path = os.path.join(os.path.dirname(__file__), "share_files.json")
        _, started = self._post("/api/organize", {"apply": False, "json_path": path})
        job_id = started["job_id"]
        job = None
        for _ in range(40):
            _, job = self._get_json("/api/organize/" + job_id)
            if job["status"] != "running":
                break
            time.sleep(0.05)
        self.assertEqual(job["status"], "done")
        self.assertTrue(job["log"])
        report = job["report"]
        self.assertEqual(report["total"], 5)
        self.assertEqual(report["strm_created"], 0)
        status, records = self._get_json("/api/records?limit=10")
        self.assertEqual(status, 200)
        self.assertEqual(records["total"], 5)
        rid = records["items"][0]["id"]
        status, corrected = self._post(
            "/api/records/%d/correct" % rid,
            {"tmdb_id": "999", "status": "success", "reason": "人工确认"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(corrected["tmdb_id"], "999")
        _, events = self._get_json("/api/records/%d/events" % rid)
        self.assertTrue(any(e["event_type"] == "correct" for e in events))

    def test_organize_input_ignores_non_share_lines(self):
        from unittest import mock
        pasted = "\n".join([
            "20261128分享电影",
            "https://115.com/s/swftg3z33tk?password=1128",
            "访问码：1128",
            "复制这段内容，可在115生活App中直接打开！",
        ])
        with mock.patch.object(self.app, "start_job", return_value="testjob") as started:
            status, data = self._post("/api/organize", {
                "apply": False, "links": pasted,
            })
        self.assertEqual(status, 200)
        self.assertEqual(data["job_id"], "testjob")
        self.assertEqual(
            started.call_args.args[2],
            ["https://115.com/s/swftg3z33tk?password=1128"],
        )
        self.assertEqual(len(started.call_args.kwargs["ignored"]), 3)


if __name__ == "__main__":
    unittest.main()
