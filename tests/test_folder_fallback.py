"""文件名识别失败时，回退到上级文件夹名（剧名 / tmdb ID）识别。

No network access: a fake TMDB client records what search terms were used.
"""
from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from share_organizer.config import RecognizeConfig  # noqa: E402
from share_organizer.models import ShareFile  # noqa: E402
from share_organizer.recognizer import Recognizer  # noqa: E402


class FakeTmdbClient:
    def __init__(self, details=None, search=None, accept=None):
        self.details_data = details
        self.search_data = search
        self.accept = accept  # only these title fragments yield a hit
        self.detail_calls: list[tuple] = []
        self.search_calls: list[tuple] = []

    def details(self, tmdb_id, media_type=None):
        self.detail_calls.append((str(tmdb_id), media_type))
        return self.details_data

    def search_best(self, title, year=None, media_type=None):
        self.search_calls.append((title, year, media_type))
        if self.accept is not None:
            accepted = [self.accept] if isinstance(self.accept, str) else self.accept
            if not any(fragment in title for fragment in accepted):
                return None
        return self.search_data


def details(media_id=88, title="不为人知的故事", year="2026", media_type="movie"):
    date_key = "release_date" if media_type == "movie" else "first_air_date"
    name_key = "title" if media_type == "movie" else "name"
    return {
        "id": media_id,
        name_key: title,
        "media_type": media_type,
        date_key: "%s-01-01" % year,
        "genre_ids": [],
        "origin_country": ["CN"],
        "original_language": "zh",
    }


class TestFolderFallback(unittest.TestCase):
    def setUp(self):
        self.config = RecognizeConfig(mode="tmdb", tmdb_api_key="dummy", tmdb_require=True)

    def test_filename_failure_uses_parent_title_and_filters_tech_tags(self):
        fake = FakeTmdbClient(search=details(), accept="不为人知的故事")
        file = ShareFile(
            "1", "随机文件名.mkv",
            path="/不为人知的故事（2026）【4K DV 1080P 原盘 REMUX】/",
        )
        info = Recognizer(self.config, fake).recognize(file)

        self.assertTrue(info.tmdb_verified)
        self.assertEqual(info.tmdb_id, "88")
        self.assertEqual(info.title, "不为人知的故事")
        self.assertEqual(info.year, "2026")
        self.assertEqual(info.recognize_hint, "parent_folder")
        self.assertEqual(fake.search_calls[-1][0], "不为人知的故事")
        self.assertEqual(fake.search_calls[-1][1], "2026")

    def test_folder_explicit_tmdb_id_is_used(self):
        fake = FakeTmdbClient(details=details(1234, "庆余年", "2019", "tv"))
        file = ShareFile(
            "2", "EP02.mkv",
            path="/庆余年 (2019) [tmdb=1234] Season 01/",
        )
        info = Recognizer(self.config, fake).recognize(file)

        self.assertTrue(info.tmdb_verified)
        self.assertEqual(info.tmdb_id, "1234")
        self.assertEqual(info.media_type, "tv")
        self.assertEqual(info.season_num, 1)
        self.assertIn(("1234", "tv"), fake.detail_calls)

    def test_clean_folder_name_keeps_title_year_and_drops_quality_tags(self):
        rec = Recognizer(RecognizeConfig(mode="none"))
        cleaned = rec.clean_folder_name("不为人知的故事（2026）【4K DV 1080P 原盘 REMUX】")
        self.assertIn("不为人知的故事", cleaned)
        self.assertIn("2026", cleaned)
        for tag in ("4K", "DV", "1080P", "原盘", "REMUX"):
            self.assertNotIn(tag, cleaned)

        self.assertEqual(
            rec.clean_folder_name("流浪地球.2019.2160p.DV.HDR10.REMUX"),
            "流浪地球 2019",
        )

    def test_season_directory_skips_to_show_name_and_keeps_episode(self):
        fake = FakeTmdbClient(search=details(5, "庆余年", "2019", "tv"), accept="庆余年")
        file = ShareFile("3", "E02.mkv", path="/庆余年 (2019)/Season 01/")
        info = Recognizer(self.config, fake).recognize(file)

        self.assertTrue(info.tmdb_verified)
        self.assertEqual(info.media_type, "tv")
        self.assertEqual(info.season_num, 1)
        self.assertEqual(info.episode_num, 2)
        self.assertEqual(fake.search_calls[-1][0], "庆余年")

    def test_technical_fields_still_come_from_filename(self):
        fake = FakeTmdbClient(search=details(), accept="不为人知的故事")
        file = ShareFile(
            "4", "随机文件名.2026.2160p.DV.REMUX.mkv",
            path="/不为人知的故事（2026）【4K DV】/",
        )
        info = Recognizer(self.config, fake).recognize(file)

        self.assertTrue(info.tmdb_verified)
        self.assertEqual(info.resource_pix, "4k")
        self.assertEqual(info.resource_effect, "DV")
        self.assertEqual(info.resource_version, "Remux")

    def test_successful_filename_recognition_skips_folder(self):
        fake = FakeTmdbClient(search=details(7, "钢铁侠", "2008"), accept="Iron Man")
        file = ShareFile(
            "5", "Iron.Man.2008.1080p.WEB-DL.mkv",
            path="/完全无关的目录/",
        )
        info = Recognizer(self.config, fake).recognize(file)

        self.assertTrue(info.tmdb_verified)
        self.assertEqual(len(fake.search_calls), 1)
        self.assertEqual(fake.search_calls[0][0], "Iron Man")
        self.assertEqual(info.recognize_hint, "")

    def test_no_match_reports_both_attempts(self):
        fake = FakeTmdbClient()
        file = ShareFile("6", "乱码.mkv", path="/乱码目录/")
        info = Recognizer(self.config, fake).recognize(file)

        self.assertFalse(info.tmdb_verified)
        self.assertIn("TMDB", info.recognize_error)
        self.assertIn("上级文件夹", info.recognize_error)


if __name__ == "__main__":
    unittest.main()
