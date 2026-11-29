"""Bulk share-link checking and deletion with strm cleanup."""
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

from share_organizer import share_check  # noqa: E402
from share_organizer.config import AppConfig, ShareConfig  # noqa: E402
from share_organizer.db import RecordStore  # noqa: E402
from share_organizer.models import OrganizeRecord, STATUS_SUCCESS  # noqa: E402
from share_organizer.web import WebApp, make_handler  # noqa: E402

LINK_E = "https://115.com/s/dead1"
LINK_V = "https://115.com/s/alive1"


class TestSyncBulk(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.strm_root = os.path.join(self.tmp, "strm")
        os.makedirs(self.strm_root, exist_ok=True)
        self.config = AppConfig(
            db_path=os.path.join(self.tmp, "bulk.db"),
            dry_run=False,
            share=ShareConfig(local_path=self.strm_root),
        )
        self.config.recognize.mode = "none"
        self.store = RecordStore(self.config.db_path)
        self.app = WebApp(self.store, self.config)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.app, require_auth=False))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.server.server_address[1]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.store.close()
        self.app.settings.close()

    def _sync(self, url: str) -> int:
        sid = self.store.add_sync(url, True)
        self.store.finish_sync(sid, "done", {"total": 1, "success": 1, "strm_created": 1})
        return sid

    def _record(self, file_id: str, share_url: str) -> tuple[int, str]:
        path = os.path.join(self.strm_root, file_id + ".strm")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("# strm\n")
        rec = OrganizeRecord(
            external_file_id=file_id, status=STATUS_SUCCESS,
            original_name=file_id + ".mp4", strm_path=path,
            source_snapshot={"share_url": share_url},
            result_snapshot={"created": True, "target": path},
        )
        return self.store.upsert(rec), path

    def _post(self, path: str, payload: dict) -> dict:
        req = Request(
            "http://127.0.0.1:%d%s" % (self.port, path),
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST",
        )
        with urlopen(req, timeout=5) as response:
            return json.loads(response.read().decode("utf-8"))

    def test_delete_syncs_cleans_strm_for_full_and_bare_links(self):
        sid_full = self._sync(LINK_E)
        rid_full, path_full = self._record("full", LINK_E)
        sid_bare = self._sync("alive1")
        rid_bare, path_bare = self._record("bare", LINK_V)

        result = self.app.delete_syncs([sid_full, sid_bare])
        self.assertTrue(result["ok"])
        self.assertEqual(result["deleted"], 2)
        self.assertEqual(result["files_removed"], 2)
        self.assertEqual(result["strm_records"], 2)
        self.assertEqual(result["dirs_removed"], 0)
        self.assertFalse(os.path.exists(path_full))
        self.assertFalse(os.path.exists(path_bare))
        for rid in (rid_full, rid_bare):
            rec = self.store.get(rid)
            self.assertEqual(rec.status, "unqualified")
            self.assertEqual(rec.strm_path, "")
            self.assertTrue(any(e["event_type"] == "share_expired" for e in self.store.events(rid)))
        items, total = self.store.list_syncs()
        self.assertEqual(total, 0)
        self.assertEqual(items, [])

    def test_batch_delete_route(self):
        sid = self._sync(LINK_E)
        _, path = self._record("api", LINK_E)
        data = self._post("/api/sync/history/batch-delete", {"ids": [sid]})
        self.assertTrue(data["ok"])
        self.assertEqual(data["files_removed"], 1)
        self.assertFalse(os.path.exists(path))
        with self.assertRaises(HTTPError) as ctx:
            self._post("/api/sync/history/batch-delete", {"ids": []})
        self.assertEqual(ctx.exception.code, 400)

    def test_single_delete_route_also_cleans_strm(self):
        sid = self._sync(LINK_V)
        _, path = self._record("single", LINK_V)
        data = self._post("/api/sync/history/" + str(sid), {})
        self.assertEqual(data["files_removed"], 1)
        self.assertFalse(os.path.exists(path))

    def test_check_all_dedupes_and_deletes_expired(self):
        sid_expired = self._sync(LINK_E)
        sid_valid = self._sync(LINK_V)
        sid_dup = self._sync(LINK_V)
        rid, path = self._record("dead", LINK_E)

        def fake_check(_self, url):
            if url == LINK_E:
                return share_check.ShareCheckResult(share_check.EXPIRED, "分享不存在")
            return share_check.ShareCheckResult(share_check.VALID, "分享有效")

        with mock.patch.object(share_check.ShareChecker, "check", new=fake_check):
            check_id = self.app.start_check_all()
            deadline = time.time() + 5
            while time.time() < deadline:
                job = self.app.check_job(check_id)
                if job["status"] != "running":
                    break
                time.sleep(0.02)

        self.assertEqual(job["status"], "done")
        self.assertEqual(job["total"], 2)  # duplicate valid link checked once
        self.assertEqual(job["expired"], 1)
        self.assertEqual(job["valid"], 1)
        self.assertEqual(job["deleted"], 1)
        self.assertFalse(os.path.exists(path))
        self.assertEqual(self.store.get(rid).status, "unqualified")
        self.assertEqual(self.store.get_sync(sid_expired)["check_status"], "expired")
        self.assertEqual(self.store.get_sync(sid_valid)["check_status"], "valid")
        # Duplicate history row inherits the result without a second network call.
        self.assertEqual(self.store.get_sync(sid_dup)["check_status"], "valid")

    def test_check_all_only_unchecked(self):
        sid_checked = self._sync(LINK_V)
        self.store.set_sync_check(sid_checked, "valid", "已检测")
        self._sync(LINK_E)

        def fake_check(_self, url):
            return share_check.ShareCheckResult(share_check.VALID, "分享有效")

        with mock.patch.object(share_check.ShareChecker, "check", new=fake_check):
            check_id = self.app.start_check_all(only_unchecked=True)
            deadline = time.time() + 5
            while time.time() < deadline:
                job = self.app.check_job(check_id)
                if job["status"] != "running":
                    break
                time.sleep(0.02)

        self.assertEqual(job["total"], 1)
        self.assertEqual(job["done"], 1)
        self.assertEqual(self.store.get_sync(sid_checked)["check_note"], "已检测")

    def test_check_all_routes_and_page_controls(self):
        check_id = self.app.start_check_all()
        with urlopen("http://127.0.0.1:%d/api/sync/check/%s" % (self.port, check_id), timeout=5) as response:
            state = json.loads(response.read().decode("utf-8"))
        self.assertIn("status", state)
        # Give the background pass time to finish before shutting down.
        deadline = time.time() + 5
        while time.time() < deadline and self.app.check_job(check_id)["status"] == "running":
            time.sleep(0.02)

        with urlopen("http://127.0.0.1:%d/" % self.port, timeout=5) as response:
            page = response.read().decode("utf-8")
        for needle in ("checkAllSyncBtn", "syncCheckFilter", "deleteSelectedSyncs",
                       "deleteExpiredSyncs", "/check-all", "batch-delete"):
            self.assertIn(needle, page)


if __name__ == "__main__":
    unittest.main()
