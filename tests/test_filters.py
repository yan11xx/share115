"""Tests for record type/category filters and the categories endpoint."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.request import urlopen

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from share_organizer.config import AppConfig, ShareConfig  # noqa: E402
from share_organizer.db import RecordStore  # noqa: E402
from share_organizer.models import OrganizeRecord  # noqa: E402
from share_organizer.web import WebApp, make_handler  # noqa: E402


class TestFilters(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.db = os.path.join(self.tmp, "f.db")
        self.store = RecordStore(self.db)
        for i, (name, mt, cat) in enumerate([
            ("A.mkv", "tv", "国产剧"),
            ("B.mkv", "tv", "欧美剧"),
            ("C.mkv", "movie", "欧美电影"),
            ("D.mkv", "movie", ""),
        ]):
            rec = OrganizeRecord(
                external_file_id="file%d" % i, original_name=name,
                media_type=mt, category_name=cat,
            )
            self.store.upsert(rec)
        cfg = AppConfig(db_path=self.db, share=ShareConfig(local_path=os.path.join(self.tmp, "strm")))
        self.app = WebApp(self.store, cfg)
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.app, require_auth=False))
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.store.close()
        self.app.settings.close()

    def get(self, path):
        with urlopen("http://127.0.0.1:%d%s" % (self.port, path), timeout=5) as r:
            return json.loads(r.read().decode())

    def test_store_list_type_and_category(self):
        items, total = self.store.list(media_type="tv")
        self.assertEqual(total, 2)
        self.assertEqual(sorted(r.original_name for r in items), ["A.mkv", "B.mkv"])
        items, total = self.store.list(category_name="国产剧")
        self.assertEqual(total, 1)
        self.assertEqual(items[0].original_name, "A.mkv")
        items, total = self.store.list(media_type="movie", category_name="欧美电影")
        self.assertEqual(total, 1)
        self.assertEqual(items[0].original_name, "C.mkv")
        items, total = self.store.list(media_type="TV")
        self.assertEqual(total, 2)  # case-insensitive

    def test_categories_store_and_endpoint(self):
        self.assertEqual(self.store.categories(), ["国产剧", "欧美剧", "欧美电影"])
        data = self.get("/api/categories")
        self.assertEqual(data["items"], ["国产剧", "欧美剧", "欧美电影"])

    def test_records_endpoint_filters(self):
        data = self.get("/api/records?type=movie&limit=100")
        self.assertEqual(data["total"], 2)
        self.assertEqual(sorted(r["original_name"] for r in data["items"]), ["C.mkv", "D.mkv"])
        data = self.get("/api/records?category=%E5%9B%BD%E4%BA%A7%E5%89%A7&limit=100")  # 国产剧
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["items"][0]["original_name"], "A.mkv")
        data = self.get("/api/records?status=unrecognized&type=tv&limit=100")
        self.assertEqual(data["total"], 2)

    def test_records_endpoint_pagination(self):
        first = self.get("/api/records?limit=2&offset=0")
        second = self.get("/api/records?limit=2&offset=2")
        beyond = self.get("/api/records?limit=2&offset=4")
        self.assertEqual(first["total"], 4)
        self.assertEqual(second["total"], 4)
        self.assertEqual(beyond["total"], 4)
        self.assertEqual(len(first["items"]), 2)
        self.assertEqual(len(second["items"]), 2)
        self.assertEqual(beyond["items"], [])
        names = {r["original_name"] for r in first["items"] + second["items"]}
        self.assertEqual(names, {"A.mkv", "B.mkv", "C.mkv", "D.mkv"})


if __name__ == "__main__":
    unittest.main()
