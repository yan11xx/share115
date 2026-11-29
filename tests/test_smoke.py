"""Smoke tests: no third-party dependencies required."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from share_organizer.config import AppConfig, ShareConfig  # noqa: E402
from share_organizer.db import RecordStore  # noqa: E402
from share_organizer.models import MediaInfo, ShareFile, STATUS_SUCCESS, STATUS_UNRECOGNIZED  # noqa: E402
from share_organizer.naming import render, sanitize  # noqa: E402
from share_organizer.organizer import Organizer  # noqa: E402
from share_organizer.recognizer import Recognizer, RecognizeConfig  # noqa: E402
from share_organizer.share_source import JsonShareSource  # noqa: E402
from share_organizer.washing import select_winners  # noqa: E402
from share_organizer.yaml_lite import loads  # noqa: E402


class TestYamlLite(unittest.TestCase):
    def test_parse(self):
        text = """
movie:
  动画:
    path: 动画电影
    genre_ids: "16"
  华语:
    path: 华语电影
    original_language: "zh,cn"
tv:
  其它:
    path: 其它
"""
        data = loads(text)
        self.assertEqual(data["movie"]["动画"]["path"], "动画电影")
        self.assertEqual(data["movie"]["动画"]["genre_ids"], "16")


class TestNaming(unittest.TestCase):
    def test_blocks(self):
        variables = {
            "title": "流浪地球", "year": "2019", "tmdb_id": "12345",
            "resource_pix": "1080p", "resource_team": "", "season_num": 1,
            "episode_num": 2,
        }
        self.assertEqual(
            render("{title}.{year}<.{resource_pix}><.{resource_team}>", variables),
            "流浪地球.2019.1080p",
        )
        self.assertEqual(render("Season {season_num:02d}", variables), "Season 01")
        self.assertEqual(render("S{season_num:02d}E{episode_num:02d}", variables), "S01E02")
        self.assertEqual(sanitize("a/b:c*d?"), "a-b：cd")

    def test_replace_method(self):
        v = {"title": "Test", "resource_effect": "Dolby Vision"}
        self.assertEqual(
            render("{title}<.{resource_effect.replace(' ', '.')}>", v),
            "Test.Dolby.Vision",
        )


class TestRecognizer(unittest.TestCase):
    def test_movie(self):
        rec = Recognizer(RecognizeConfig(mode="none"))
        info = rec.recognize(ShareFile("1", "流浪地球.2019.1080p.WEB-DL.H264.AAC-WiKi.mp4"))
        self.assertEqual(info.media_type, "movie")
        self.assertEqual(info.year, "2019")
        self.assertIn("流浪", info.title)
        self.assertEqual(info.resource_pix, "1080p")
        self.assertEqual(info.video_encode, "H.264")

    def test_tv(self):
        rec = Recognizer(RecognizeConfig(mode="none"))
        info = rec.recognize(ShareFile("2", "庆余年.2019.S01E02.1080p.WEB-DL.mkv"))
        self.assertEqual(info.media_type, "tv")
        self.assertEqual(info.season_num, 1)
        self.assertEqual(info.episode_num, 2)

    def test_words_replace(self):
        rec = Recognizer(RecognizeConfig(mode="none", words_replace=["Iron Man => tmdb=1726"]))
        info = rec.recognize(ShareFile("3", "Iron Man.2008.1080p.mp4"))
        self.assertEqual(info.tmdb_id, "1726")


class TestOrganizer(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.config = AppConfig(
            db_path=os.path.join(self.tmp, "test.db"),
            dry_run=True,
            share=ShareConfig(
                local_path=os.path.join(self.tmp, "strm"),
                cookie="UID=1; CID=c; SEID=s",  # 门禁：写 strm 需要已登录
                strm_route="/d",  # 本 fixture 用账号直连，验证 /d/<pickcode>
            ),
        )
        # offline smoke flow: TMDB behavior is covered in test_tmdb.py
        self.config.recognize.mode = "none"
        self.config.recognize.tmdb_require = False
        self.config.category_file = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "config", "category.yaml.example",
        )
        self.config.tidy_file = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "config", "tidy.yaml.example",
        )

    def test_full_flow_dry_run(self):
        files = JsonShareSource(self.config.share, os.path.join(os.path.dirname(__file__), "share_files.json")).enumerate()
        self.assertEqual(len(files), 5)
        store = RecordStore(self.config.db_path)
        report = Organizer(self.config, store).run(files)
        self.assertEqual(report.total, 5)
        self.assertGreater(report.success, 0)
        self.assertGreater(report.unrecognized, 0)
        # unrecognized file must not produce a strm record
        bad = [r for r in report.records if "随机" in r["original_name"]]
        self.assertEqual(bad[0]["status"], STATUS_UNRECOGNIZED)
        self.assertEqual(bad[0]["strm_path"], "")
        # stats persisted
        stats = store.stats()
        self.assertTrue(stats.get(STATUS_UNRECOGNIZED, 0) >= 1)
        store.close()

    def test_apply_writes_strm(self):
        self.config.dry_run = False
        files = JsonShareSource(self.config.share, os.path.join(os.path.dirname(__file__), "share_files.json")).enumerate()
        store = RecordStore(self.config.db_path)
        report = Organizer(self.config, store).run(files)
        self.assertGreater(report.strm_created, 0)
        # read one generated strm and verify it points to /d/<pickcode>.<ext>
        created = [r for r in report.records if r["status"] == STATUS_SUCCESS]
        path = created[0]["strm_path"]
        self.assertTrue(os.path.exists(path))
        with open(path, encoding="utf-8") as handle:
            content = handle.read()
        self.assertIn("/d/abc123pick.mp4?/", content)
        store.close()


if __name__ == "__main__":
    unittest.main()
