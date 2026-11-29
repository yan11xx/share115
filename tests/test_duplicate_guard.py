"""Cross-batch duplicate guard: links/files that already produced strm are skipped.

A force flag bypasses both guards when the user intentionally wants to refresh
or re-wash versions.
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from share_organizer.config import AppConfig  # noqa: E402
from share_organizer.db import RecordStore  # noqa: E402
from share_organizer.models import OrganizeRecord, ShareFile, STATUS_SUCCESS  # noqa: E402
from share_organizer.organizer import Organizer  # noqa: E402
from share_organizer.web import WebApp  # noqa: E402


LINK = "https://115.com/s/abc123?password=1234"


class TestDuplicateGuard(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.db_path = os.path.join(self.tmp, "db.sqlite")
        self.store = RecordStore(self.db_path)
        self.config = AppConfig(db_path=self.db_path, dry_run=False)
        self.config.recognize.mode = "none"
        self.config.recognize.tmdb_require = False
        self.config.share.local_path = os.path.join(self.tmp, "strm")
        self.config.share.strm_route = "/d"  # 账号直连 fixture
        # 门禁：写 strm 需要已登录（底层只检查 Cookie 已配置）
        self.config.share.cookie = "UID=1; CID=c; SEID=s"
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.config.category_file = os.path.join(root, "config", "category.yaml.example")
        self.config.tidy_file = os.path.join(root, "config", "tidy.yaml.example")

    def tearDown(self):
        self.store.close()

    def _sync(self, status: str, strm_created: int, apply: bool = True, link: str = LINK) -> None:
        sid = self.store.add_sync(link, apply)
        self.store.finish_sync(
            sid, status,
            {"total": 1, "success": strm_created, "strm_created": strm_created},
        )

    def _success_record(self, file_id: str = "f1", created: bool = True) -> OrganizeRecord:
        return OrganizeRecord(
            external_file_id=file_id,
            status=STATUS_SUCCESS,
            original_name="流浪地球.2019.mp4",
            strm_path=os.path.join(self.tmp, file_id + ".strm"),
            result_snapshot={"created": created},
        )

    def test_link_that_produced_strm_is_blocked(self):
        self._sync("done", 3)
        self.assertTrue(self.store.is_link_synced(LINK))
        self.assertFalse(self.store.is_link_synced("https://115.com/s/other"))

    def test_preview_and_failed_links_are_not_blocked(self):
        self._sync("done", 0, apply=False)
        self._sync("error", 0)
        self._sync("unrecognized", 0)
        self.assertFalse(self.store.is_link_synced(LINK))

    def test_synced_file_ids_excludes_dry_run(self):
        self.store.upsert(self._success_record("f1", created=True))
        self.store.upsert(self._success_record("f2", created=False))
        self.assertEqual(self.store.synced_file_ids(), {"f1"})

    def test_organizer_skips_existing_file_and_force_restores(self):
        self.store.upsert(self._success_record("f1"))
        files = [ShareFile("f1", "流浪地球.2019.mp4", path="/流浪地球（2019）/", pick_code="pickf1")]

        report = Organizer(self.config, self.store).run(files)
        self.assertEqual(report.unqualified, 1)
        self.assertEqual(report.strm_created, 0)
        self.assertIn("重复文件", report.records[0]["reason"])

        forced = Organizer(self.config, self.store, skip_existing=False).run(files)
        self.assertEqual(forced.success, 1)
        self.assertEqual(forced.strm_created, 1)

    def test_dry_run_does_not_mark_file_as_synced(self):
        files = [ShareFile("f9", "流浪地球.2019.mp4", path="/流浪地球（2019）/")]
        Organizer(replace(self.config, dry_run=True), self.store).run(files)
        self.assertFalse(self.store.synced_file_ids())

    def _make_app(self) -> WebApp:
        app = WebApp.__new__(WebApp)
        app.config = self.config
        app.store = self.store
        app._lock = threading.Lock()
        return app

    @staticmethod
    def _job(force: bool = False) -> dict:
        return {
            "id": "testjob", "status": "running", "apply": True, "force": force,
            "links": [LINK], "log": [], "report": None, "error": "",
            "created": time.time(),
        }

    def test_web_job_skips_duplicate_link(self):
        self._sync("done", 3)
        job = self._job()
        self._make_app()._run_job(job, "", [LINK])

        items, _ = self.store.list_syncs(limit=100)
        dups = [i for i in items if i["status"] == "duplicate"]
        self.assertEqual(len(dups), 1)
        self.assertIn("已生成过 strm", dups[0]["error"])
        self.assertIn("跳过", "".join(job["log"]))
        self.assertEqual(job["status"], "done")

    def test_web_force_job_runs_again(self):
        self._sync("done", 3)
        job = self._job(force=True)
        app = self._make_app()
        with mock.patch("share_organizer.web.P115ShareSource") as source, \
                mock.patch("share_organizer.web.Organizer") as organizer, \
                mock.patch("share_organizer.share_check.share_is_dead",
                           return_value=(False, "test")):
            source.return_value.enumerate.return_value = [
                ShareFile("f1", "流浪地球.2019.mp4", path="/流浪地球（2019）/")
            ]
            organizer.return_value.run.return_value.as_dict.return_value = {
                "total": 1, "success": 1, "unrecognized": 0,
                "unqualified": 0, "failed": 0, "strm_created": 1,
            }
            app._run_job(job, "", [LINK])

        self.assertFalse(organizer.call_args.kwargs["skip_existing"])
        items, _ = self.store.list_syncs(limit=100)
        self.assertFalse(any(i["status"] == "duplicate" for i in items))
        self.assertTrue(any(i["status"] == "done" for i in items))


if __name__ == "__main__":
    unittest.main()
