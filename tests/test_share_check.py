"""Share validity checks: only an explicit expiry removes generated strm."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock
from urllib.request import Request, urlopen

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from share_organizer import share_check  # noqa: E402
from share_organizer.config import AppConfig, ShareConfig  # noqa: E402
from share_organizer.db import RecordStore  # noqa: E402
from share_organizer.models import OrganizeRecord, ShareFile, STATUS_SUCCESS  # noqa: E402
from share_organizer.web import WebApp, make_handler  # noqa: E402

LINK = "https://115.com/s/abc123?password=1234"


class TestShareCheck(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.strm_root = os.path.join(self.tmp, "strm")
        os.makedirs(self.strm_root, exist_ok=True)
        self.config = AppConfig(
            db_path=os.path.join(self.tmp, "check.db"),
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

    def _record(self, file_id: str, inside: bool = True) -> tuple[int, str]:
        folder = self.strm_root if inside else self.tmp
        path = os.path.join(folder, file_id + ".strm")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("# strm\n")
        rec = OrganizeRecord(
            external_file_id=file_id, status=STATUS_SUCCESS,
            original_name=file_id + ".mp4", strm_path=path,
            source_snapshot={"share_url": LINK},
            result_snapshot={"created": True, "target": path},
        )
        return self.store.upsert(rec), path

    def _sync(self) -> int:
        sid = self.store.add_sync(LINK, True)
        self.store.finish_sync(sid, "done", {"total": 1, "success": 1, "strm_created": 1})
        return sid

    def test_error_classification_is_conservative(self):
        self.assertEqual(share_check.classify_error("分享不存在或已被删除"), share_check.EXPIRED)
        self.assertEqual(share_check.classify_error("分享已失效 4100026"), share_check.EXPIRED)
        self.assertEqual(share_check.classify_error("提取码错误"), share_check.NEED_PASSWORD)
        self.assertEqual(share_check.classify_error("该文件提取码不存在"), share_check.NEED_PASSWORD)
        self.assertEqual(share_check.classify_error("connection timeout"), share_check.UNKNOWN)

    def test_checker_enumerates_or_classifies_failure(self):
        ok = share_check.ShareChecker(
            self.config, enumerator=lambda url: ["f1"],
            verifier=lambda files: (share_check.PLAYABLE, "HTTP 302"),
        ).check(LINK)
        self.assertEqual(ok.status, share_check.VALID)
        self.assertEqual(ok.file_count, 1)

        def dead(url):
            raise RuntimeError("枚举分享文件失败：分享不存在或已被删除")

        bad = share_check.ShareChecker(self.config, enumerator=dead).check(LINK)
        self.assertEqual(bad.status, share_check.EXPIRED)
        self.assertTrue(bad.expired)

    def test_enumerated_but_dead_link_is_expired(self):
        """115 enumeration still lists files for dead shares; 302 must decide."""
        dead = share_check.ShareChecker(
            self.config,
            enumerator=lambda url: ["f1", "f2"],
            verifier=lambda files: (share_check.DEAD, "HTTP 500"),
        ).check(LINK)
        self.assertEqual(dead.status, share_check.EXPIRED)
        self.assertTrue(dead.expired)
        self.assertIn("302 播放链路返回 HTTP 500", dead.message)
        self.assertEqual(dead.file_count, 2)

        unknown = share_check.ShareChecker(
            self.config,
            enumerator=lambda url: ["f1"],
            verifier=lambda files: (share_check.UNKNOWN, "探测失败：timeout"),
        ).check(LINK)
        self.assertEqual(unknown.status, share_check.UNKNOWN)
        self.assertFalse(unknown.expired)

    def test_probe_playback_distinguishes_302_from_500(self):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path.startswith("/dead"):
                    self.send_response(500)
                    self.end_headers()
                    return
                self.send_response(302)
                self.send_header("Location", "https://cdn.example/file.mkv")
                self.end_headers()

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = "http://127.0.0.1:%d" % server.server_address[1]
            state, detail = share_check.probe_playback(base + "/ok/a.mkv?/a.mkv")
            self.assertEqual(state, share_check.PLAYABLE)
            self.assertIn("302", detail)
            state, detail = share_check.probe_playback(base + "/dead/a.mkv?/a.mkv")
            self.assertEqual(state, share_check.DEAD)
            self.assertIn("500", detail)
        finally:
            server.shutdown()
            server.server_close()

    def test_detection_uses_115_api_without_external_dependency(self):
        from share_organizer import playback
        cfg = ShareConfig(cookie="UID=1; CID=c")
        file = ShareFile(file_id="f1", name="a.mkv", share_code="abc", receive_code="pwd")
        with mock.patch("share_organizer.share_check.playback.resolve_share",
                        return_value=playback.Resolved(
                            url="https://cdn.example/a.mkv", state=playback.PLAYABLE,
                            message="HTTP 302")) as resolve:
            state, _ = share_check.verify_files_playable(cfg, [file])
        self.assertEqual(state, share_check.PLAYABLE)
        self.assertEqual(resolve.call_args.args, ("UID=1; CID=c", "abc", "pwd", "f1"))

        with mock.patch("share_organizer.share_check.playback.resolve_share",
                        return_value=playback.Resolved(
                            state=playback.EXPIRED, message="链接已过期")):
            state, detail = share_check.verify_files_playable(cfg, [file])
        self.assertEqual(state, share_check.DEAD)
        self.assertIn("链接已过期", detail)

    def test_records_for_share_and_safe_file_deletion(self):
        rid_inside, path_inside = self._record("inside")
        rid_outside, path_outside = self._record("outside", inside=False)
        records = self.store.records_for_share(LINK)
        self.assertEqual({r.id for r in records}, {rid_inside, rid_outside})

        deleted, skipped = share_check.delete_share_strms(self.config, records)
        self.assertEqual(deleted, [rid_inside])
        self.assertEqual(skipped, 1)
        self.assertFalse(os.path.exists(path_inside))
        self.assertTrue(os.path.exists(path_outside))

    def test_delete_strm_prunes_empty_parent_dirs(self):
        nested = os.path.join(self.strm_root, "分类", "剧集名", "Season 01")
        os.makedirs(nested, exist_ok=True)
        strm_path = os.path.join(nested, "E01.strm")
        with open(strm_path, "w", encoding="utf-8") as handle:
            handle.write("# strm\n")
        rec = OrganizeRecord(
            external_file_id="nested", status=STATUS_SUCCESS,
            original_name="nested.mp4", strm_path=strm_path,
            source_snapshot={"share_url": LINK},
            result_snapshot={"created": True, "target": strm_path},
        )
        rid = self.store.upsert(rec)
        # A stray file keeps the upper directory non-empty and therefore safe.
        keep_file = os.path.join(self.strm_root, "分类", "keep.txt")
        with open(keep_file, "w", encoding="utf-8") as handle:
            handle.write("keep\n")

        cleanup = share_check.delete_share_strms(self.config, [self.store.get(rid)])
        self.assertEqual(cleanup.record_ids, [rid])
        self.assertEqual(cleanup.dirs_removed, 2)
        self.assertFalse(os.path.exists(nested))
        self.assertFalse(os.path.exists(os.path.join(self.strm_root, "分类", "剧集名")))
        self.assertTrue(os.path.exists(os.path.join(self.strm_root, "分类")))
        self.assertTrue(os.path.exists(self.strm_root))

        os.remove(keep_file)
        self.assertEqual(share_check.prune_empty_dirs(self.strm_root, [keep_file]), 1)
        self.assertFalse(os.path.exists(os.path.join(self.strm_root, "分类")))
        self.assertTrue(os.path.exists(self.strm_root))

    def test_organize_refuses_dead_share_before_writing_strm(self):
        job = {
            "id": "deadjob", "status": "running", "apply": True, "force": True,
            "links": [LINK], "log": [], "report": None, "error": "",
            "created": 0,
        }
        with mock.patch("share_organizer.web.P115ShareSource") as source, \
                mock.patch("share_organizer.web.Organizer") as organizer, \
                mock.patch("share_organizer.share_check.share_is_dead",
                           return_value=(True, "HTTP 500")):
            source.return_value.enumerate.return_value = ["f1"]
            self.app._run_job(job, "", [LINK])

        organizer.assert_not_called()
        self.assertIn("未写入任何 strm", "".join(job["log"]))
        items, _ = self.store.list_syncs(limit=100)
        failed = [i for i in items if i["status"] == "failed"]
        self.assertEqual(len(failed), 1)
        self.assertIn("分享已失效", failed[0]["error"])

    def test_expired_check_removes_strm_and_marks_record(self):
        sid = self._sync()
        rid, path = self._record("f1")
        with mock.patch.object(share_check.ShareChecker, "check",
                               return_value=share_check.ShareCheckResult(
                                   share_check.EXPIRED, "分享不存在")):
            result = self.app.check_sync(sid)
        self.assertEqual(result["status"], "expired")
        self.assertEqual(result["deleted"], 1)
        self.assertFalse(os.path.exists(path))

        rec = self.store.get(rid)
        self.assertEqual(rec.status, "unqualified")
        self.assertEqual(rec.strm_path, "")
        self.assertFalse(rec.result_snapshot["created"])
        self.assertTrue(any(e["event_type"] == "share_expired" for e in self.store.events(rid)))
        sync = self.store.get_sync(sid)
        self.assertEqual(sync["check_status"], "expired")
        self.assertIn("已删除 1 个 strm", sync["check_note"])
        # Once removed, the file id can be synced again from a fresh link.
        self.assertNotIn("f1", self.store.synced_file_ids())

    def test_valid_or_password_check_keeps_strm(self):
        for status, message in ((share_check.VALID, "分享有效"),
                                (share_check.NEED_PASSWORD, "需要提取码")):
            with self.subTest(status=status):
                sid = self._sync()
                rid, path = self._record(status)
                with mock.patch.object(share_check.ShareChecker, "check",
                                       return_value=share_check.ShareCheckResult(status, message)):
                    result = self.app.check_sync(sid)
                self.assertEqual(result["deleted"], 0)
                self.assertTrue(os.path.exists(path))
                self.assertEqual(self.store.get(rid).status, STATUS_SUCCESS)
                self.assertEqual(self.store.get_sync(sid)["check_status"], status)

    def test_check_api_route(self):
        sid = self._sync()
        with mock.patch.object(share_check.ShareChecker, "check",
                               return_value=share_check.ShareCheckResult(
                                   share_check.VALID, "分享有效")):
            req = Request(
                "http://127.0.0.1:%d/api/sync/history/%d/check" % (self.port, sid),
                data=b"{}", headers={"Content-Type": "application/json"}, method="POST",
            )
            with urlopen(req, timeout=5) as response:
                data = json.loads(response.read().decode("utf-8"))
        self.assertTrue(data["ok"])
        self.assertEqual(data["status"], "valid")
        self.assertEqual(data["deleted"], 0)

    def test_page_has_check_button(self):
        with urlopen("http://127.0.0.1:%d/" % self.port, timeout=5) as response:
            page = response.read().decode("utf-8")
        self.assertIn("checkSyncBtn", page)
        self.assertIn("function checkSync", page)
        self.assertIn("/check", page)


if __name__ == "__main__":
    unittest.main()
