"""Deleting organize records: single, batch, and events cleanup.

Only records are removed; strm/share files must be left untouched.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.request import Request, urlopen

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from share_organizer.config import AppConfig, ShareConfig  # noqa: E402
from share_organizer.db import RecordStore  # noqa: E402
from share_organizer.models import OrganizeRecord  # noqa: E402
from share_organizer.web import WebApp, make_handler  # noqa: E402


class TestDeleteRecords(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.db = os.path.join(self.tmp, "d.db")
        self.store = RecordStore(self.db)
        self.recs = []
        for i in range(3):
            rec = OrganizeRecord(
                external_file_id="f%d" % i,
                original_name="%d.mkv" % i,
                status="success",
                strm_path=os.path.join(self.tmp, "%d.strm" % i),
                result_snapshot={"created": True},
            )
            rec.id = self.store.upsert(rec)
            self.recs.append(rec)
        self.strm_path = os.path.join(self.tmp, "0.strm")
        with open(self.strm_path, "w", encoding="utf-8") as handle:
            handle.write("http://example/s/f0")

        cfg = AppConfig(
            db_path=self.db,
            share=ShareConfig(local_path=os.path.join(self.tmp, "strm")),
        )
        self.app = WebApp(self.store, cfg)
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.app, require_auth=False))
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.store.close()
        self.app.settings.close()

    def post(self, path: str, body: dict) -> dict:
        req = Request(
            "http://127.0.0.1:%d%s" % (self.port, path),
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(req, timeout=5) as response:
            return json.loads(response.read().decode("utf-8"))

    def test_store_delete_records_removes_events(self):
        self.store.add_event(self.recs[0].id, "correct", "人工纠正")
        events = self.store.events(self.recs[0].id)
        self.assertTrue(any(e["event_type"] == "correct" for e in events))
        self.assertEqual(self.store.delete_records([self.recs[0].id]), 1)
        self.assertIsNone(self.store.get(self.recs[0].id))
        self.assertEqual(self.store.events(self.recs[0].id), [])

    def test_batch_delete_endpoint(self):
        result = self.post(
            "/api/records/batch-delete",
            {"ids": [self.recs[0].id, self.recs[1].id]},
        )
        self.assertEqual(result["deleted"], 2)
        items, total = self.store.list()
        self.assertEqual(total, 1)
        self.assertEqual(items[0].id, self.recs[2].id)
        self.assertTrue(os.path.exists(self.strm_path))  # 记录删除不动 strm

    def test_single_delete_endpoint(self):
        result = self.post("/api/records/%d/delete" % self.recs[0].id, {})
        self.assertTrue(result["ok"])
        self.assertEqual(result["deleted"], 1)
        self.assertIsNone(self.store.get(self.recs[0].id))
        self.assertTrue(os.path.exists(self.strm_path))

    def test_delete_frees_duplicate_guard(self):
        self.assertEqual(self.store.synced_file_ids(), {"f0", "f1", "f2"})
        self.store.delete_records([self.recs[0].id])
        self.assertEqual(self.store.synced_file_ids(), {"f1", "f2"})

    def test_empty_ids_rejected(self):
        with self.assertRaises(Exception) as context:
            self.post("/api/records/batch-delete", {"ids": []})
        self.assertIn("400", str(context.exception))


if __name__ == "__main__":
    unittest.main()
