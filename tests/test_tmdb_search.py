"""Tests for the paginated TMDb search used by the correction dialog."""
import unittest
from unittest import mock

from share_organizer.config import ProxyConfig, RecognizeConfig
from share_organizer.tmdb import TmdbClient


class TmdbSearchTest(unittest.TestCase):
    def setUp(self):
        cfg = RecognizeConfig()
        cfg.tmdb_api_key = "test-key"
        cfg.tmdb_cache_path = ""
        self.client = TmdbClient(cfg, proxy=ProxyConfig())

    def test_search_maps_candidates_and_pagination(self):
        payload = {
            "page": 2,
            "total_pages": 5,
            "total_results": 42,
            "results": [
                {
                    "id": 1721, "title": "Iron Man", "original_title": "Iron Man",
                    "release_date": "2008-05-02", "poster_path": "/p.jpg",
                    "overview": "A hero.", "media_type": "movie",
                },
                {
                    "id": 999, "name": "庆余年", "first_air_date": "2019-11-26",
                    "poster_path": None, "media_type": "tv",
                },
            ],
        }
        with mock.patch.object(self.client, "_request", return_value=payload) as req:
            result = self.client.search("Iron Man", "2008", "movie", 2)

        self.assertEqual(result["page"], 2)
        self.assertEqual(result["total_pages"], 5)
        self.assertEqual(result["total_results"], 42)
        self.assertEqual(len(result["items"]), 2)
        self.assertEqual(result["items"][0]["title"], "Iron Man")
        self.assertEqual(result["items"][0]["media_type"], "movie")
        self.assertEqual(result["items"][0]["release_date"], "2008-05-02")
        self.assertEqual(result["items"][1]["title"], "庆余年")
        self.assertEqual(result["items"][1]["release_date"], "2019-11-26")
        # typed search uses the dedicated endpoint and year parameter
        self.assertEqual(req.call_args.args[0], "/3/search/movie")
        self.assertEqual(req.call_args.args[1]["year"], "2008")
        self.assertEqual(req.call_args.args[1]["page"], 2)

    def test_multi_search_ignores_year_and_keeps_type(self):
        payload = {"page": 1, "total_pages": 1, "total_results": 1,
                   "results": [{"id": 7, "name": "Show", "media_type": "tv"}]}
        with mock.patch.object(self.client, "_request", return_value=payload) as req:
            result = self.client.search("Show", "2020", "", 1)
        self.assertEqual(result["items"][0]["media_type"], "tv")
        self.assertEqual(req.call_args.args[0], "/3/search/multi")
        self.assertNotIn("year", req.call_args.args[1])

    def test_empty_query_does_not_call_api(self):
        with mock.patch.object(self.client, "_request") as req:
            result = self.client.search("")
        self.assertEqual(result["items"], [])
        req.assert_not_called()


if __name__ == "__main__":
    unittest.main()
