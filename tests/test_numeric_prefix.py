"""Numeric batch prefixes must not break TMDB recognition."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from share_organizer.config import ProxyConfig, RecognizeConfig  # noqa: E402
from share_organizer.models import ShareFile  # noqa: E402
from share_organizer.recognizer import Recognizer  # noqa: E402
from share_organizer.tmdb import TmdbClient  # noqa: E402


class NumericPrefixRecognitionTest(unittest.TestCase):
    def setUp(self):
        cfg = RecognizeConfig(
            mode="tmdb", tmdb_api_key="test-key", tmdb_cache_path="",
        )
        self.client = TmdbClient(cfg, proxy=ProxyConfig())
        self.recognizer = Recognizer(cfg, tmdb_client=self.client)

    def _recognize(self, name: str, answers: dict):
        calls = []

        def fake_search(title, year=None, media_type=None):
            calls.append((title, year, media_type))
            return answers.get(title)

        with mock.patch.object(self.client, "search_best", side_effect=fake_search), \
                mock.patch.object(self.client, "details", return_value=None):
            info = self.recognizer.recognize(
                ShareFile(file_id="f", name=name, path="")
            )
        return info, calls

    def test_batch_prefix_falls_back_to_stripped_title(self):
        hit = {
            "id": 603, "title": "The Matrix", "release_date": "1999-03-30",
            "media_type": "movie",
        }
        info, calls = self._recognize(
            "01.The.Matrix.1999.1080p.BluRay.mkv", {"The Matrix": hit}
        )
        self.assertTrue(info.tmdb_verified)
        self.assertEqual(info.tmdb_id, "603")
        self.assertEqual(info.year, "1999")
        self.assertEqual(info.recognize_hint, "stripped_numeric_prefix")
        self.assertEqual([c[0] for c in calls], ["01 The Matrix", "The Matrix"])
        self.assertTrue(all(c[1] == "1999" for c in calls))

    def test_real_numeric_title_is_queried_unchanged_first(self):
        hit = {
            "id": 429351, "title": "12勇士", "release_date": "2018-01-19",
            "media_type": "movie",
        }
        info, calls = self._recognize(
            "12.Strong.2018.2160p.BluRay.REMUX.HEVC.mkv",
            {"12 Strong": hit, "Strong": {"id": 999}},
        )
        self.assertEqual(info.tmdb_id, "429351")
        self.assertEqual(info.title, "12勇士")
        self.assertEqual(calls[0][0], "12 Strong")
        self.assertEqual(len(calls), 1)  # original title matched: no fallback
        self.assertEqual(info.recognize_hint, "")

    def test_year_like_title_uses_later_release_year(self):
        hit = {
            "id": 329865, "title": "1917", "release_date": "2019-12-25",
            "media_type": "movie",
        }
        info, calls = self._recognize(
            "12.1917.2019.1080p.mkv", {"1917": hit}
        )
        self.assertEqual(info.tmdb_id, "329865")
        self.assertEqual(calls[0][1], "2019")
        self.assertEqual([c[0] for c in calls], ["12 1917", "1917"])

    def test_bare_year_title_is_not_a_release_year(self):
        parsed = self.recognizer._parse_hints("1917.1080p.BluRay.mkv", "")
        self.assertEqual(parsed.title, "1917")
        self.assertEqual(parsed.year, "")

        hit = {
            "id": 329865, "title": "1917", "release_date": "2019-12-25",
            "media_type": "movie",
        }
        info, calls = self._recognize("1917.1080p.BluRay.mkv", {"1917": hit})
        self.assertEqual(info.tmdb_id, "329865")
        self.assertEqual(calls[0][1], "")

    def test_candidates_keep_plain_numeric_titles(self):
        self.assertEqual(self.recognizer._title_candidates("300"), ["300"])
        self.assertEqual(self.recognizer._title_candidates("1917"), ["1917"])
        self.assertEqual(
            self.recognizer._title_candidates("127 Hours"), ["127 Hours", "Hours"]
        )
        self.assertEqual(
            self.recognizer._title_candidates("12 Strong"), ["12 Strong", "Strong"]
        )
        self.assertEqual(
            self.recognizer._title_candidates("12 张三"), ["12 张三", "张三"]
        )


if __name__ == "__main__":
    unittest.main()
