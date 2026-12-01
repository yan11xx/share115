"""Progress callback during the (potentially long) TMDB recognition pass."""
from __future__ import annotations

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from share_organizer.config import AppConfig, RecognizeConfig  # noqa: E402
from share_organizer.models import ShareFile  # noqa: E402
from share_organizer.organizer import Organizer  # noqa: E402


def make_files(count: int) -> list[ShareFile]:
    return [
        ShareFile(
            file_id=str(1000 + i), name="Movie%03d.2024.1080p.mkv" % i,
            size=1_000_000, path="/share", pick_code="pc", sha1="",
            share_code="abc123", receive_code="", suffix_group="video",
        )
        for i in range(count)
    ]


class TestPlanProgress(unittest.TestCase):
    def test_progress_reported_every_100_and_at_end(self):
        cfg = AppConfig(recognize=RecognizeConfig(tmdb_api_key=""))
        messages: list[str] = []
        recognizer = mock.MagicMock()
        recognizer.recognize.return_value = mock.MagicMock()
        recognizer.is_recognized.return_value = True
        org = Organizer(
            cfg, store=mock.MagicMock(), recognizer=recognizer,
            skip_existing=False, progress=messages.append,
        )
        org.plan(make_files(250))

        self.assertEqual(len(messages), 3)
        self.assertIn("100/250", messages[0])
        self.assertIn("200/250", messages[1])
        self.assertIn("250/250", messages[2])
        self.assertIn("命中 250", messages[-1])

    def test_no_progress_callback_is_safe(self):
        cfg = AppConfig(recognize=RecognizeConfig(tmdb_api_key=""))
        recognizer = mock.MagicMock()
        recognizer.recognize.return_value = mock.MagicMock()
        recognizer.is_recognized.return_value = False
        org = Organizer(cfg, store=mock.MagicMock(), recognizer=recognizer,
                        skip_existing=False)
        org.plan(make_files(3))  # must not raise


if __name__ == "__main__":
    unittest.main()
