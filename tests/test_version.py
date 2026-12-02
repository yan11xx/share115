"""Version badge: semver parsing, comparison and update payload."""
from __future__ import annotations

import io
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from share_organizer import __version__  # noqa: E402
from share_organizer import version as version_mod  # noqa: E402


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


class FakeOpener:
    def __init__(self, payload):
        self.payload = payload

    def open(self, request, timeout=None):
        return FakeResponse(json.dumps(self.payload).encode("utf-8"))


class TestVersionHelpers(unittest.TestCase):
    def test_parse_tags_keeps_only_semver(self):
        payload = {"results": [
            {"name": "1.0.0"}, {"name": "latest"}, {"name": "1.0.1"},
            {"name": "v2.0.0"}, {"name": "1.0.0-beta"}, {"name": None},
        ]}
        self.assertEqual(version_mod.parse_tags(payload), ["1.0.0", "1.0.1"])

    def test_pick_latest_numeric_not_lexical(self):
        self.assertEqual(version_mod.pick_latest(["1.0.9", "1.0.10", "1.0.2"]), "1.0.10")
        self.assertEqual(version_mod.pick_latest(["2.0.0", "1.9.9"]), "2.0.0")
        self.assertEqual(version_mod.pick_latest([]), "")

    def test_compare(self):
        self.assertEqual(version_mod.compare("1.0.2", "1.0.1"), 1)
        self.assertEqual(version_mod.compare("1.0.1", "1.0.1"), 0)
        self.assertEqual(version_mod.compare("1.0.1", "1.0.2"), -1)

    def test_check_latest_uses_opener(self):
        version_mod._cache.update({"latest": "", "checked_at": 0.0})
        opener = FakeOpener({"results": [{"name": "1.0.0"}, {"name": "9.8.7"}]})
        latest = version_mod.check_latest(opener, force=True)
        self.assertEqual(latest, "9.8.7")
        # cached on second call even if opener would fail
        self.assertEqual(version_mod.check_latest(FakeOpener({}), force=False), "9.8.7")

    def test_check_latest_failure_is_safe(self):
        version_mod._cache.update({"latest": "", "checked_at": 0.0})
        class Broken:
            def open(self, *args, **kwargs):
                raise OSError("offline")
        self.assertEqual(version_mod.check_latest(Broken(), force=True), "")

    def test_version_info_payload(self):
        info = version_mod.version_info("1.0.1")
        self.assertEqual(info["current"], __version__)
        self.assertFalse(info["update_available"])
        info = version_mod.version_info("2.0.0")
        self.assertTrue(info["update_available"])
        self.assertEqual(info["latest"], "2.0.0")
        self.assertIn("hub.docker.com", info["url"])


if __name__ == "__main__":
    unittest.main()
