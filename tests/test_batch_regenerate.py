"""批量重生成历史记录：按当前规则生成 strm、清理旧路径与空目录。"""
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

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from share_organizer.config import AppConfig  # noqa: E402
from share_organizer.db import RecordStore  # noqa: E402
from share_organizer.models import OrganizeRecord  # noqa: E402
from share_organizer.web import WebApp, make_handler  # noqa: E402

CATEGORY = """\
movie:
  华语电影:
    path: 电影/华语
    original_language: zh
  其它:
    path: 电影/其它
tv:
  国产剧:
    path: 电视剧/国产剧
    origin_country: CN
  其它:
    path: 电视剧/其它
"""


class TestBatchRegenerate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.strm_root = os.path.join(self.tmp, "strm")
        os.makedirs(self.strm_root, exist_ok=True)
        self.cfg = AppConfig(db_path=os.path.join(self.tmp, "regen.db"))
        self.cfg.share.local_path = self.strm_root
        self.cfg.share.strm_route = "/d"  # 账号直连 fixture
        self.cfg.category_yaml = CATEGORY
        self.cfg.movie_dir_rule = "{title} ({year})"
        self.cfg.movie_file_rule = "{title}.{year}"
        self.cfg.tv_dir_rule = "{title} ({year})"
        self.cfg.tv_season_rule = "Season {season_num:02d}"
        self.cfg.tv_file_rule = "{title}.{year}.{season_episode}"
        self.store = RecordStore(self.cfg.db_path)
        # 门禁：写 strm 前必须已登录；这里模拟已授权的有效登录态
        self.cfg.share.cookie = "UID=1; CID=c; SEID=s"
        self.app = WebApp(self.store, self.cfg)
        from unittest import mock
        gate = mock.patch.object(
            self.app, "check_115", return_value={"ok": True, "uid": "1"}
        )
        gate.start()
        self.addCleanup(gate.stop)
        # 让 TMDB 详情返回可用于命名的数据
        from share_organizer.organizer import Organizer
        self.org = Organizer(self.app.config, self.store)
        self.app._test_org = self.org  # 便于 patch 使用

        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.app, require_auth=False))
        self.thread = threading.Thread(target=server.serve_forever, daemon=True)
        self.thread.start()
        self.base = "http://127.0.0.1:%d" % server.server_address[1]
        self.server = server

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _add_record(self, rid_key, title, tmdb_id, media_type, old_rel, snap=None):
        rec = OrganizeRecord(
            external_file_id=rid_key,
            original_name=title + ".2019.mkv",
            tmdb_id=tmdb_id, media_type=media_type, status="unrecognized",
            source_snapshot=(
                {"pick_code": "pc" + rid_key} if snap is None else snap
            ),
        )
        rec.id = self.store.upsert(rec)
        old = os.path.join(self.strm_root, old_rel)
        os.makedirs(os.path.dirname(old), exist_ok=True)
        with open(old, "w", encoding="utf-8") as f:
            f.write("http://old/strm\n")
        rec.strm_path = old
        self.store.upsert(rec)
        return rec, old

    def _post(self, path, payload):
        req = Request(
            path, data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST",
        )
        try:
            with urlopen(req, timeout=30) as res:
                return res.status, json.loads(res.read().decode("utf-8"))
        except HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def test_batch_regenerate_moves_strm_and_removes_old(self):
        rec1, old1 = self._add_record("f1", "旧剧名", "111", "tv", "旧分类/旧剧.strm")
        rec2, old2 = self._add_record("f2", "旧电影", "222", "movie", "旧分类/旧电影.strm")
        self.assertTrue(os.path.isfile(old1))
        self.assertTrue(os.path.isfile(old2))

        from unittest import mock

        details = {
            "tv": {"id": 111, "name": "新剧名", "first_air_date": "2020-01-01",
                   "media_type": "tv", "genre_ids": [18],
                   "origin_country": ["CN"], "original_language": "zh"},
            "movie": {"id": 222, "title": "新电影", "release_date": "2021-05-01",
                      "media_type": "movie", "genre_ids": [18],
                      "origin_country": ["CN"], "original_language": "zh"},
        }
        # patch Organizer 实例上的 recognizer.tmdb 和 write_strm 真实写文件
        tmdb_mock = mock.Mock()
        tmdb_mock.details.side_effect = lambda tid, mtype=None: (
            details["tv"] if mtype == "tv" else details["movie"]
        )
        with mock.patch.object(self.org.recognizer, "tmdb", tmdb_mock):
            with mock.patch(
                "share_organizer.web.Organizer", return_value=self.org
            ):
                status, data = self._post(
                    self.base + "/api/records/batch-regenerate",
                    {"ids": [rec1.id, rec2.id]},
                )

        self.assertEqual(status, 200)
        self.assertEqual(data["total"], 2)
        self.assertEqual(data["success"], 2, data)
        self.assertEqual(data["failed"], 0)
        self.assertEqual(data["old_removed"], 2, data)

        # 旧文件已删除
        self.assertFalse(os.path.exists(old1))
        self.assertFalse(os.path.exists(old2))
        # 新的 strm 落在多级目录
        saved1 = self.store.get(rec1.id)
        saved2 = self.store.get(rec2.id)
        self.assertIn("电视剧", saved1.strm_path.replace("\\", "/"))
        self.assertIn("国产剧", saved1.strm_path.replace("\\", "/"))
        self.assertIn("电影", saved2.strm_path.replace("\\", "/"))
        self.assertIn("华语", saved2.strm_path.replace("\\", "/"))
        self.assertTrue(os.path.isfile(saved1.strm_path))
        self.assertTrue(os.path.isfile(saved2.strm_path))

    def test_batch_regenerate_backfills_missing_pick_code(self):
        """授权前的旧记录没有 pick_code，可用分享链接按文件 ID 补回。"""
        from unittest import mock

        from share_organizer.models import ShareFile

        self.cfg.share.cookie = "UID=1; CID=c; SEID=s; KID=k"
        rec, old = self._add_record(
            "f4", "旧剧名3", "444", "tv", "旧分类/旧剧3.strm",
            snap={"file_id": "f4", "name": "旧剧名3.2019.mkv", "path": "/剧集/旧剧名3"},
        )
        tmdb_mock = mock.Mock()
        tmdb_mock.details.return_value = {
            "id": 444, "name": "新剧名3", "first_air_date": "2023-01-01",
            "media_type": "tv", "genre_ids": [18],
            "origin_country": ["CN"], "original_language": "zh",
        }
        share_mock = mock.Mock()
        share_mock.enumerate.return_value = [
            ShareFile(
                file_id="f4", name="旧剧名3.2019.mkv",
                pick_code="realpickcode123", path="/剧集/旧剧名3",
            )
        ]
        with mock.patch.object(self.org.recognizer, "tmdb", tmdb_mock), \
                mock.patch("share_organizer.web.Organizer", return_value=self.org), \
                mock.patch(
                    "share_organizer.share_source.P115ShareSource",
                    return_value=share_mock,
                ):
            status, data = self._post(
                self.base + "/api/records/batch-regenerate",
                {"ids": [rec.id], "share_url": "https://115.com/s/abc?password=xyz"},
            )

        self.assertEqual(status, 200)
        self.assertEqual(data["success"], 1, data)
        saved = self.store.get(rec.id)
        self.assertEqual(
            (saved.source_snapshot or {}).get("pick_code"), "realpickcode123"
        )
        with open(saved.strm_path, encoding="utf-8") as handle:
            self.assertIn("/d/realpickcode123", handle.read())

    def test_batch_regenerate_all(self):
        rec, old = self._add_record("f3", "旧剧名2", "333", "tv", "旧分类/旧剧2.strm")
        from unittest import mock

        tmdb_mock = mock.Mock()
        tmdb_mock.details.return_value = {
            "id": 333, "name": "新剧名2", "first_air_date": "2022-01-01",
            "media_type": "tv", "genre_ids": [18],
            "origin_country": ["CN"], "original_language": "zh",
        }
        with mock.patch.object(self.org.recognizer, "tmdb", tmdb_mock):
            with mock.patch("share_organizer.web.Organizer", return_value=self.org):
                status, data = self._post(
                    self.base + "/api/records/batch-regenerate", {"all": True}
                )
        self.assertEqual(status, 200)
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["success"], 1, data)
        self.assertFalse(os.path.exists(old))

    def test_batch_regenerate_requires_ids_or_all(self):
        status, data = self._post(self.base + "/api/records/batch-regenerate", {})
        self.assertEqual(status, 400)
        self.assertIn("ids", str(data.get("error")))

    def test_remove_stale_strm_same_path_noop(self):
        path = os.path.join(self.strm_root, "同一路径.strm")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write("x")
        dirs = self.app._remove_stale_strm(path, path)
        self.assertEqual(dirs, 0)
        self.assertTrue(os.path.isfile(path))


if __name__ == "__main__":
    unittest.main()
