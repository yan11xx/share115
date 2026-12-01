"""TMDB-first recognition tests. No network access required."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from share_organizer.config import AppConfig, RecognizeConfig  # noqa: E402
from share_organizer.db import RecordStore  # noqa: E402
from share_organizer.models import ShareFile, STATUS_UNRECOGNIZED  # noqa: E402
from share_organizer.organizer import Organizer  # noqa: E402
from share_organizer.recognizer import Recognizer  # noqa: E402
from share_organizer.tmdb import TmdbClient, pick_best  # noqa: E402


class FakeTmdbClient:
    """Minimal stand-in with the same interface used by Recognizer."""

    def __init__(self, details=None, searches=None):
        self.details_data = details
        self.search_data = searches
        self.detail_calls: list[tuple] = []
        self.search_calls: list[tuple] = []

    def details(self, tmdb_id, media_type=None):
        self.detail_calls.append((tmdb_id, media_type))
        return self.details_data

    def search_best(self, title, year=None, media_type=None):
        self.search_calls.append((title, year, media_type))
        return self.search_data


def movie_details():
    return {
        "id": 1726,
        "title": "钢铁侠",
        "media_type": "movie",
        "release_date": "2008-04-30",
        "genre_ids": [28, 12],
        "origin_country": ["US"],
        "original_language": "en",
    }


class TestPickBest(unittest.TestCase):
    def test_year_and_type_break_ties(self):
        results = [
            {"id": 1, "title": "流浪地球", "release_date": "2008-01-01", "media_type": "movie", "popularity": 500},
            {"id": 2, "name": "流浪地球", "first_air_date": "2019-02-05", "media_type": "tv", "popularity": 20},
        ]
        hit = pick_best(results, "流浪地球", "2019", "tv")
        self.assertEqual(hit["id"], 2)

    def test_no_match_returns_none(self):
        self.assertIsNone(pick_best([{"id": 9, "title": "完全无关", "media_type": "movie"}], "流浪地球", "2019", None))

    def test_exact_original_title_beats_extended_title(self):
        # Chinese TMDB result for The Matrix is 黑客帝国; a same-year making-of
        # whose title contains the query must not win over the real film.
        results = [
            {"id": 684431, "title": 'Making "The Matrix"',
             "original_title": 'Making "The Matrix"',
             "release_date": "1999-09-21", "media_type": "movie",
             "popularity": 300},
            {"id": 603, "title": "黑客帝国", "original_title": "The Matrix",
             "release_date": "1999-03-31", "media_type": "movie",
             "popularity": 250},
        ]
        hit = pick_best(results, "The Matrix", "1999", "movie")
        self.assertEqual(hit["id"], 603)


class TestTmdbRecognition(unittest.TestCase):
    def setUp(self):
        self.config = RecognizeConfig(mode="tmdb", tmdb_api_key="dummy", tmdb_require=True)
        self.file = ShareFile("1", "Iron.Man.2008.1080p.WEB-DL.mkv", 1024)

    def test_search_result_enriches_metadata(self):
        fake = FakeTmdbClient(searches=movie_details())
        info = Recognizer(self.config, fake).recognize(self.file)
        self.assertTrue(info.tmdb_verified)
        self.assertEqual(info.tmdb_id, "1726")
        self.assertEqual(info.title, "钢铁侠")
        self.assertEqual(info.year, "2008")
        self.assertEqual(info.genre_ids, [28, 12])
        self.assertEqual(info.origin_country, ["US"])
        self.assertEqual(info.original_language, "en")
        self.assertEqual(info.resource_pix, "1080p")
        self.assertTrue(Recognizer(self.config, fake).is_recognized(info))
        self.assertEqual(fake.search_calls[0][0], "Iron Man")

    def test_explicit_tmdb_id_uses_details(self):
        file = ShareFile("2", "Iron.Man.2008.tmdb=1726.1080p.mkv")
        fake = FakeTmdbClient(details=movie_details())
        info = Recognizer(self.config, fake).recognize(file)
        self.assertEqual(fake.detail_calls[0][0], "1726")
        self.assertTrue(info.tmdb_verified)

    def test_no_match_is_unrecognized(self):
        fake = FakeTmdbClient()
        rec = Recognizer(self.config, fake)
        info = rec.recognize(ShareFile("3", "随机文件.不明来源.mp4"))
        self.assertFalse(info.tmdb_verified)
        self.assertFalse(rec.is_recognized(info))
        self.assertIn("TMDB", info.recognize_error)

    def test_unmatched_file_never_creates_strm(self):
        tmp = tempfile.mkdtemp()
        cfg = AppConfig(db_path=os.path.join(tmp, "db.sqlite"), dry_run=False)
        cfg.recognize = self.config
        cfg.share.local_path = os.path.join(tmp, "strm")
        cfg.category_file = os.path.join(os.path.dirname(__file__), "..", "config", "category.yaml.example")
        cfg.tidy_file = os.path.join(os.path.dirname(__file__), "..", "config", "tidy.yaml.example")
        fake = FakeTmdbClient()
        store = RecordStore(cfg.db_path)
        rec = Recognizer(cfg.recognize, fake)
        report = Organizer(cfg, store, rec).run([self.file])
        self.assertEqual(report.success, 0)
        self.assertEqual(report.strm_created, 0)
        self.assertEqual(report.unrecognized, 1)
        self.assertIn("TMDB", report.records[0]["reason"])
        self.assertEqual(report.records[0]["strm_path"], "")
        self.assertEqual(store.list(status=STATUS_UNRECOGNIZED)[1], 1)
        store.close()


class TestTmdbClientCache(unittest.TestCase):
    def test_details_are_cached(self):
        cfg = RecognizeConfig(mode="tmdb", tmdb_api_key="dummy", tmdb_cache_path="")
        client = TmdbClient(cfg)
        payload = {"id": 1726, "title": "钢铁侠", "media_type": "movie"}
        with patch.object(client, "_request", return_value=payload) as mocked:
            self.assertEqual(client.details("1726", "movie")["id"], 1726)
            self.assertEqual(client.details("1726", "movie")["id"], 1726)
        self.assertEqual(mocked.call_count, 1)

    def test_search_negative_result_is_cached(self):
        cfg = RecognizeConfig(mode="tmdb", tmdb_api_key="dummy", tmdb_cache_path="")
        client = TmdbClient(cfg)
        with patch.object(client, "_request", return_value={"results": []}) as mocked:
            self.assertIsNone(client.search_best("不存在的片子", "1999", "movie"))
            self.assertIsNone(client.search_best("不存在的片子", "1999", "movie"))
        # first call probes movie + multi, second call is served from cache
        self.assertEqual(mocked.call_count, 2)

    def test_disk_cache_roundtrip(self):
        path = os.path.join(tempfile.mkdtemp(), "tmdb.json")
        cfg = RecognizeConfig(mode="tmdb", tmdb_api_key="dummy", tmdb_cache_path=path)
        first = TmdbClient(cfg)
        first._cache["movie:1726:zh-CN"] = {"id": 1726, "_ts": 1}
        first._save_cache()
        second = TmdbClient(cfg)
        self.assertEqual(second._cache["movie:1726:zh-CN"]["id"], 1726)

    def test_cache_save_is_atomic(self):
        """Target file must always be a complete JSON; no leftover tmp files."""
        directory = tempfile.mkdtemp()
        path = os.path.join(directory, "tmdb.json")
        cfg = RecognizeConfig(mode="tmdb", tmdb_api_key="dummy", tmdb_cache_path=path)
        client = TmdbClient(cfg)
        for i in range(20):
            client._cache["movie:%d:zh-CN" % i] = {"id": i, "_ts": i}
            client._save_cache()
            with open(path, encoding="utf-8") as handle:
                self.assertEqual(len(json.load(handle)), i + 1)
        leftovers = [n for n in os.listdir(directory) if n.startswith(".tmdb_cache_")]
        self.assertEqual(leftovers, [])


if __name__ == "__main__":
    unittest.main()
