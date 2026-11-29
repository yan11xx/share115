"""Tests for technical variable extraction (resolution / codec / source).

Covers two sources of quality tags:
1. filename (fully tagged release)
2. parent folder name (bare S01E02.mkv inside a tagged folder) -- the common
   case for 115 shares, which previously produced empty technical variables.
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from share_organizer.config import AppConfig, RecognizeConfig, ShareConfig  # noqa: E402
from share_organizer.db import RecordStore  # noqa: E402
from share_organizer.models import ShareFile  # noqa: E402
from share_organizer.naming import render  # noqa: E402
from share_organizer.organizer import Organizer  # noqa: E402
from share_organizer.recognizer import Recognizer  # noqa: E402


class TestFilenameTechnical(unittest.TestCase):
    def setUp(self):
        self.rec = Recognizer(RecognizeConfig(mode="none"))

    def test_full_tag_filename(self):
        info = self.rec.recognize(ShareFile(
            "1",
            "不为人知的故事.2026.S01E08.2160p.DV.HDR10.WEB-DL.H265.10bit.Atmos.7.1-WiKi.mkv",
        ))
        self.assertEqual(info.resolution, "2160p")
        self.assertEqual(info.video_codec, "HEVC 10bit")
        self.assertEqual(info.video_format, "WEB-DL")
        self.assertEqual(info.audio_codec, "Atmos 7.1")
        self.assertEqual(info.resource_effect, "HDR10 DV")
        self.assertEqual(info.group, "WiKi")
        v = info.as_vars()
        self.assertEqual(v["resolution"], "2160p")
        self.assertEqual(v["videoCodec"], "HEVC 10bit")
        self.assertEqual(v["videoFormat"], "WEB-DL")
        self.assertEqual(v["audioCodec"], "Atmos 7.1")

    def test_4k_alias_and_platform(self):
        info = self.rec.recognize(ShareFile("2", "庆余年.2019.S01E02.4K.NF.DDP5.1.mkv"))
        self.assertEqual(info.resolution, "2160p")
        self.assertEqual(info.as_vars()["resolution"], "2160p")
        self.assertIn("NF", info.group)


class TestFolderTechnical(unittest.TestCase):
    """Bare episode file: all quality tags live in the parent folder."""

    def setUp(self):
        self.rec = Recognizer(RecognizeConfig(mode="none"))

    def test_folder_fills_empty_fields(self):
        info = self.rec.recognize(ShareFile(
            "3", "S01E08.mkv",
            path="/不为人知的故事（2026）【2160p DV HDR10 原盘 REMUX】/Season 01",
        ))
        self.assertEqual(info.resolution, "2160p")
        self.assertEqual(info.video_format, "Remux")
        self.assertEqual(info.resource_effect, "HDR10 DV")

    def test_filename_wins_over_folder(self):
        # filename says 1080p/WEB-DL; folder says 2160p/Remux -> filename kept
        info = self.rec.recognize(ShareFile(
            "4", "Show.2020.S01E01.1080p.WEB-DL.mkv",
            path="/Show.2020.2160p.原盘.REMUX/Season 01",
        ))
        self.assertEqual(info.resolution, "1080p")
        self.assertEqual(info.video_format, "WEB-DL")


class TestTechnicalNaming(unittest.TestCase):
    def test_template_renders_technical_variables(self):
        info = Recognizer(RecognizeConfig(mode="none")).recognize(ShareFile(
            "5", "Movie.2024.2160p.HDR10.HEVC.Atmos.mkv"
        ))
        rule = "{title}.{year}<.{resolution}><.{videoCodec}><.{effect}>"
        name = render(rule, info.as_vars())
        self.assertIn("2160p", name)
        self.assertIn("HEVC", name)
        self.assertIn("HDR10", name)

    def test_organizer_uses_folder_tags_in_new_name(self):
        tmp = tempfile.mkdtemp()
        cfg = AppConfig(
            db_path=os.path.join(tmp, "t.db"), dry_run=True,
            share=ShareConfig(local_path=os.path.join(tmp, "strm")),
        )
        cfg.recognize.mode = "none"
        cfg.recognize.tmdb_require = False
        cfg.movie_file_rule = "{title}.{year}<.{resolution}><.{videoFormat}>"
        cfg.tv_file_rule = "{title}.{year}.{season_episode}<.{resolution}><.{videoFormat}>"
        store = RecordStore(cfg.db_path)
        files = [ShareFile(
            "6", "Some.Show.2020.S01E01.mkv",
            path="/Some.Show.2020.1080p.WEB-DL/Season 01",
        )]
        report = Organizer(cfg, store).run(files)
        success = [r for r in report.records if r["status"] == "success"]
        self.assertEqual(len(success), 1)
        self.assertIn("1080p", success[0]["new_name"])
        self.assertIn("WEB-DL", success[0]["new_name"])
        store.close()


if __name__ == "__main__":
    unittest.main()
