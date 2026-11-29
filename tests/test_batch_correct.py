"""Tests for batch correction."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from share_organizer.web import WebApp


class BatchCorrectTest(unittest.TestCase):
    def setUp(self):
        # batch_correct only touches store.correct, no need for a real DB/app
        self.app = WebApp.__new__(WebApp)
        self.app.store = mock.Mock()
        self.app.store.correct.side_effect = lambda rid, **kw: mock.Mock(id=rid)

    def test_merge_mode_applies_identity_to_every_record(self):
        result = self.app.batch_correct([1, 2, 3], {
            "mode": "merge", "tmdb_id": "12345", "media_type": "tv",
            "season_number": 2, "episode_number": None,
            "new_dir": "/tv/Show", "status": "success", "reason": "批量纠正",
        })
        self.assertTrue(result["ok"])
        self.assertEqual(result["updated"], 3)
        self.assertEqual(result["mode"], "merge")
        self.assertEqual(result["failed"], [])
        self.assertEqual(self.app.store.correct.call_count, 3)
        kwargs = self.app.store.correct.call_args_list[0].kwargs
        self.assertEqual(kwargs["tmdb_id"], "12345")
        self.assertEqual(kwargs["media_type"], "tv")
        self.assertEqual(kwargs["season_number"], 2)
        self.assertEqual(kwargs["status"], "success")
        self.assertEqual(kwargs["reason"], "批量纠正")

    def test_keep_mode_preserves_each_identity(self):
        result = self.app.batch_correct([4, 5], {
            "mode": "keep", "tmdb_id": "999", "media_type": "movie",
            "status": "success", "reason": "人工确认",
        })
        self.assertEqual(result["updated"], 2)
        self.assertEqual(result["mode"], "keep")
        kwargs = self.app.store.correct.call_args_list[0].kwargs
        self.assertNotIn("tmdb_id", kwargs)
        self.assertNotIn("media_type", kwargs)
        self.assertNotIn("season_number", kwargs)
        self.assertEqual(kwargs["reason"], "人工确认")
        self.assertEqual(kwargs["status"], "success")

    def test_invalid_ids_and_missing_records_are_reported(self):
        self.app.store.correct.side_effect = [mock.Mock(id=1), None]
        result = self.app.batch_correct([1, "bad", 99], {
            "mode": "merge", "tmdb_id": "1",
        })
        self.assertFalse(result["ok"])
        self.assertEqual(result["updated"], 1)
        self.assertEqual(len(result["failed"]), 2)
        self.assertEqual(result["failed"][0]["id"], "bad")
        self.assertEqual(result["failed"][1]["id"], 99)


if __name__ == "__main__":
    unittest.main()
