"""Tests for P115ShareSource using a fake share_iterdir (no network / no p115client)."""
from __future__ import annotations

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from share_organizer.config import ShareConfig  # noqa: E402
from share_organizer.share_source import P115ShareSource  # noqa: E402


class TestP115ShareSource(unittest.TestCase):
    def setUp(self):
        self.cfg = ShareConfig(
            code="https://115.com/s/abc123?password=f7ak",
            password="",
            api_interval=0,
            min_video_size_mb=0,
        )
        # A fake share tree: root has one dir + one video; dir has one video + one srt.
        self.tree = {
            0: [
                {"id": 100, "name": "Season 01", "is_dir": True, "size": 0},
                {"id": 1, "name": "Movie.2024.1080p.mp4", "is_dir": False,
                 "size": 1000, "pickcode": "pc1", "sha1": "s1"},
            ],
            100: [
                {"id": 2, "name": "Show.S01E01.mkv", "is_dir": False,
                 "size": 2000, "pick_code": "pc2", "sha1": "s2"},
                {"id": 3, "name": "Show.S01E01.srt", "is_dir": False,
                 "size": 10, "pickcode": "pc3", "sha1": "s3"},
            ],
        }

    def fake_iterdir(self, client, share_code, receive_code, cid=0, app="web"):
        self.assertIsNone(client)
        self.assertEqual(share_code, "abc123")
        self.assertEqual(receive_code, "f7ak")
        for node in self.tree.get(cid, []):
            yield dict(node)

    def test_enumerate_recursive_and_filter(self):
        src = P115ShareSource(self.cfg)
        fake_tool = mock.MagicMock()
        fake_tool.share_iterdir.side_effect = self.fake_iterdir
        fake_util = mock.MagicMock()
        fake_util.share_extract_payload.return_value = {
            "share_code": "abc123", "receive_code": "f7ak",
        }
        with mock.patch.dict(
            sys.modules,
            {"p115client": mock.MagicMock(), "p115client.tool": fake_tool,
             "p115client.util": fake_util},
        ):
            files = src.enumerate()

        names = [f.name for f in files]
        self.assertEqual(names, ["Movie.2024.1080p.mp4", "Show.S01E01.mkv"])
        self.assertTrue(all(f.pick_code for f in files))
        self.assertEqual(files[1].path, "/Season 01")

    def test_logged_in_enumeration_computes_pickcode_from_id(self):
        """115 share API omits pick_code; login client derives it from file id."""
        cfg = ShareConfig(
            code="https://115.com/s/abc123?password=f7ak",
            password="", api_interval=0, min_video_size_mb=0, cookie="fake-cookie",
        )
        src = P115ShareSource(cfg)
        # Node has no pick_code / pickcode / pc field at all (real 115 behavior).
        tree = {0: [{"id": 9876543210, "name": "Show.S01E01.mkv", "is_dir": False,
                     "size": 2000, "sha1": "s9"}]}

        def iterdir(client, share_code, receive_code, cid=0, app="web"):
            for node in tree.get(cid, []):
                yield dict(node)

        fake_tool = mock.MagicMock()
        fake_tool.share_iterdir.side_effect = iterdir
        fake_util = mock.MagicMock()
        fake_util.share_extract_payload.return_value = {
            "share_code": "abc123", "receive_code": "f7ak",
        }
        fake_client_cls = mock.MagicMock()
        fake_client_cls.return_value.to_pickcode.return_value = "derived_pc"

        with mock.patch.dict(
            sys.modules,
            {"p115client": mock.MagicMock(P115Client=fake_client_cls),
             "p115client.tool": fake_tool, "p115client.util": fake_util},
        ):
            files = src.enumerate()

        self.assertEqual(len(files), 1)
        self.assertEqual(files[0].pick_code, "derived_pc")
        fake_client_cls.return_value.to_pickcode.assert_called_with("9876543210")

    def test_empty_code_raises_clear_error(self):
        src = P115ShareSource(ShareConfig(code=""))
        with self.assertRaises(ValueError) as ctx:
            src._payload()
        self.assertIn("分享", str(ctx.exception))

    def test_bare_code_with_password(self):
        src = P115ShareSource(ShareConfig(code="abc123", password="pw123", api_interval=0))
        fake_util = mock.MagicMock()
        fake_util.share_extract_payload.return_value = {"share_code": "abc123"}
        with mock.patch.dict(
            sys.modules,
            {"p115client": mock.MagicMock(), "p115client.tool": mock.MagicMock(),
             "p115client.util": fake_util},
        ):
            payload = src._payload()
        self.assertEqual(payload["receive_code"], "pw123")


if __name__ == "__main__":
    unittest.main()
