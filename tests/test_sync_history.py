"""Tests for share-link sync history and batch organize links."""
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
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from share_organizer.config import AppConfig, ShareConfig  # noqa: E402
from share_organizer.db import RecordStore  # noqa: E402
from share_organizer.web import WebApp, make_handler  # noqa: E402


class TestSyncHistoryStore(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.store = RecordStore(os.path.join(self.tmp, "sync.db"))

    def tearDown(self):
        self.store.close()

    def test_add_finish_list_delete(self):
        sid = self.store.add_sync("https://115.com/s/abc?password=x", True, "job1")
        items, total = self.store.list_syncs()
        self.assertEqual(total, 1)
        self.assertEqual(items[0]["share_url"], "https://115.com/s/abc?password=x")
        self.assertTrue(items[0]["apply"])
        self.assertEqual(items[0]["status"], "running")

        self.store.finish_sync(sid, "done", {
            "total": 5, "success": 3, "unrecognized": 1,
            "unqualified": 1, "failed": 0, "strm_created": 3,
        })
        items, _ = self.store.list_syncs()
        self.assertEqual(items[0]["status"], "done")
        self.assertEqual(items[0]["success"], 3)
        self.assertEqual(items[0]["strm_created"], 3)
        self.assertTrue(items[0]["finished_at"])

        error_id = self.store.add_sync("badcode", False)
        self.store.finish_sync(error_id, "error", error="分享需要提取码")
        items, total = self.store.list_syncs()
        self.assertEqual(total, 2)
        self.assertEqual(items[0]["error"], "分享需要提取码")  # newest first
        self.assertFalse(items[0]["apply"])

        self.assertTrue(self.store.delete_sync(sid))
        items, total = self.store.list_syncs()
        self.assertEqual(total, 1)
        self.assertEqual(items[0]["id"], error_id)

    def test_abandon_running_syncs_marks_zombies(self):
        zombie = self.store.add_sync("stale-link", True, "old-job")
        done = self.store.add_sync("done-link", True, "ok-job")
        self.store.finish_sync(done, "done", {"total": 1, "success": 1})
        n = self.store.abandon_running_syncs("服务重启，任务已中断")
        self.assertEqual(n, 1)
        items, _ = self.store.list_syncs()
        by_id = {i["id"]: i for i in items}
        self.assertEqual(by_id[zombie]["status"], "error")
        self.assertIn("服务重启", by_id[zombie]["error"])
        self.assertTrue(by_id[zombie]["finished_at"])
        self.assertEqual(by_id[done]["status"], "done")
        # Idempotent: a second call finds nothing left to clean.
        self.assertEqual(self.store.abandon_running_syncs(), 0)

    def test_folder_name_and_actual_status(self):
        from share_organizer.web import WebApp
        sid = self.store.add_sync("code-x", True, "job-1", folder_name="数码宝贝")
        self.store.finish_sync(sid, WebApp._derive_sync_status({
            "total": 3, "success": 1, "unrecognized": 2,
        }), {"total": 3, "success": 1, "unrecognized": 2})
        items, _ = self.store.list_syncs()
        self.assertEqual(items[0]["folder_name"], "数码宝贝")
        self.assertEqual(items[0]["status"], "unrecognized")
        self.assertEqual(items[0]["unrecognized"], 2)

    def test_derive_status_precedence(self):
        from share_organizer.web import WebApp
        derive = WebApp._derive_sync_status
        self.assertEqual(derive({"success": 5}), "done")
        self.assertEqual(derive({"success": 3, "unrecognized": 2}), "unrecognized")
        self.assertEqual(derive({"unrecognized": 1, "failed": 1}), "failed")
        self.assertEqual(derive({"unqualified": 2}), "unqualified")

        class F:
            def __init__(self, path):
                self.path = path
        self.assertEqual(
            WebApp._first_folder([F("/剧名/Season 01/a.mkv"), F("/剧名/b.mkv")]), "剧名"
        )
        self.assertEqual(WebApp._first_folder([F("/")]), "")


class TestSyncHistoryWeb(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = AppConfig(
            db_path=os.path.join(self.tmp, "web.db"),
            dry_run=True,
            share=ShareConfig(local_path=os.path.join(self.tmp, "strm")),
        )
        self.cfg.recognize.mode = "none"
        self.cfg.recognize.tmdb_require = False
        self.store = RecordStore(self.cfg.db_path)
        self.app = WebApp(self.store, self.cfg)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.app, require_auth=False))
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.store.close()
        self.app.settings.close()

    def _get_json(self, path):
        with urlopen("http://127.0.0.1:%d%s" % (self.port, path), timeout=5) as r:
            return r.status, json.loads(r.read().decode("utf-8"))

    def _post(self, path, payload):
        req = Request(
            "http://127.0.0.1:%d%s" % (self.port, path),
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read().decode("utf-8"))

    def test_history_endpoints(self):
        status, data = self._get_json("/api/sync/history?limit=10")
        self.assertEqual(status, 200)
        self.assertEqual(data["total"], 0)

        sid = self.store.add_sync("code-a", True, "job-x")
        status, data = self._get_json("/api/sync/history")
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["items"][0]["share_url"], "code-a")

        status, result = self._post("/api/sync/history/%d" % sid, {})
        self.assertEqual(status, 200)
        self.assertTrue(result["ok"])
        _, data = self._get_json("/api/sync/history")
        self.assertEqual(data["total"], 0)

    def test_batch_links_create_history_per_link(self):
        fixture = os.path.join(os.path.dirname(__file__), "share_files.json")
        links = [fixture]  # use JSON path as the single "link" label; mock source below
        calls = []

        from share_organizer.share_source import JsonShareSource

        class FakeSource:
            def __init__(self, config, path="", progress=None):
                calls.append(path)

            def enumerate(self):
                return JsonShareSource(ShareConfig(), fixture).enumerate()

        with mock.patch("share_organizer.web.P115ShareSource", FakeSource):
            status, started = self._post(
                "/api/organize",
                {"apply": False, "links": ["abc123", "def456"]},
            )
            self.assertEqual(status, 200)
            job_id = started["job_id"]
            for _ in range(60):
                _, job = self._get_json("/api/organize/" + job_id)
                if job["status"] != "running":
                    break
                time.sleep(0.05)
            self.assertEqual(job["status"], "done")
            self.assertEqual(len(calls), 2)  # enumerated once per link

        _, history = self._get_json("/api/sync/history")
        self.assertEqual(history["total"], 2)
        urls = {row["share_url"] for row in history["items"]}
        self.assertEqual(urls, {"abc123", "def456"})
        from share_organizer.web import WebApp
        for row in history["items"]:
            expected = WebApp._derive_sync_status({
                "success": row["success"],
                "unrecognized": row["unrecognized"],
                "unqualified": row["unqualified"],
                "failed": row["failed"],
            })
            self.assertEqual(row["status"], expected)
        self.assertTrue(all(row["total"] == 5 for row in history["items"]))


if __name__ == "__main__":
    unittest.main()
