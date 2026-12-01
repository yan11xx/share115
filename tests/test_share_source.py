"""Tests for P115ShareSource using a fake share_iterdir (no network / no p115client)."""
from __future__ import annotations

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from share_organizer.config import ShareConfig  # noqa: E402
from share_organizer.share_source import (  # noqa: E402
    P115ShareSource, extract_share_inputs,
)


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

    def fake_iterdir(self, client, share_code, receive_code, cid=0, app="web", **kwargs):
        self.assertIsNone(client)
        self.assertEqual(share_code, "abc123")
        self.assertEqual(receive_code, "f7ak")
        self.assertIn("timeout", kwargs)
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
        self.assertEqual(names, [
            "Movie.2024.1080p.mp4", "Show.S01E01.mkv", "Show.S01E01.srt",
        ])
        self.assertEqual([f.suffix_group for f in files], ["video", "video", "data"])
        self.assertTrue(all(f.pick_code for f in files))
        self.assertEqual(files[1].path, "/Season 01")

    def test_logged_in_enumeration_computes_pickcode_from_id(self):
        """Enumeration stays anonymous (cookie would make share/snap return 405);
        the cookie is used only to derive pick_code locally from the file id."""
        cfg = ShareConfig(
            code="https://115.com/s/abc123?password=f7ak",
            password="", api_interval=0, min_video_size_mb=0, cookie="fake-cookie",
        )
        src = P115ShareSource(cfg)
        # Node has no pick_code / pickcode / pc field at all (real 115 behavior).
        tree = {0: [{"id": 9876543210, "name": "Show.S01E01.mkv", "is_dir": False,
                     "size": 2000, "sha1": "s9"}]}

        def iterdir(client, share_code, receive_code, cid=0, app="web", **kwargs):
            self.assertIsNone(client, "share/snap must be called without the cookie")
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
        fake_client_cls.assert_called_once_with("fake-cookie")
        fake_client_cls.return_value.to_pickcode.assert_called_with("9876543210")

    def test_bulk_enumeration_uses_downlist_with_full_path_and_pickcode(self):
        """With a cookie, share_iter_files fetches the whole tree in one call."""
        cfg = ShareConfig(
            code="https://115.com/s/abc123?password=f7ak",
            password="", api_interval=0, min_video_size_mb=0, cookie="fake-cookie",
        )
        # Root is snapped anonymously to find the top-level directory; bulk
        # downlist then returns files with full paths (no pick_code / sha1).
        root = [{"id": 100, "name": "TopDir", "is_dir": True, "size": 0}]
        bulk = [
            {"id": 9876543210, "name": "Movie.2024.1080p.mkv",
             "size": 2000, "path": "/TopDir/Movie Dir/Movie.2024.1080p.mkv"},
            {"id": 9876543211, "name": "Movie.2024.1080p.srt",
             "size": 10, "path": "/TopDir/Movie Dir/Movie.2024.1080p.srt"},
            {"id": 9876543212, "name": "RARBG.txt",
             "size": 31, "path": "/TopDir/Movie Dir/RARBG.txt"},
        ]

        def iterdir(client, share_code, receive_code, cid=0, app="web", **kwargs):
            self.assertIsNone(client, "root snap must stay anonymous")
            for node in (root if cid == 0 else []):
                yield dict(node)

        fake_tool = mock.MagicMock()
        fake_tool.share_iterdir.side_effect = iterdir
        fake_tool.share_iter_files.return_value = bulk
        fake_util = mock.MagicMock()
        fake_util.share_extract_payload.return_value = {
            "share_code": "abc123", "receive_code": "f7ak",
        }
        fake_client_cls = mock.MagicMock()
        fake_client_cls.return_value.to_pickcode.side_effect = ["pc_movie", "pc_srt", "pc_txt"]
        cfg.strm_route = "d"  # /d route needs pick_code for images/subtitles too

        messages: list[str] = []
        src = P115ShareSource(cfg, progress=messages.append)
        with mock.patch.dict(
            sys.modules,
            {"p115client": mock.MagicMock(P115Client=fake_client_cls),
             "p115client.tool": fake_tool, "p115client.util": fake_util},
        ):
            files = src.enumerate()

        # Only video + data (srt) are kept; txt is filtered out.
        self.assertEqual([f.name for f in files],
                         ["Movie.2024.1080p.mkv", "Movie.2024.1080p.srt"])
        self.assertEqual([f.pick_code for f in files], ["pc_movie", "pc_srt"])
        # Full file path must be converted to its containing directory so
        # parent-folder recognition matches the recursive enumeration.
        self.assertEqual(files[0].path, "/TopDir/Movie Dir")
        self.assertEqual(files[1].path, "/TopDir/Movie Dir")
        fake_tool.share_iter_files.assert_called_once_with(
            fake_client_cls.return_value, "abc123", "f7ak",
            cid=100, app="android", timeout=mock.ANY,
        )
        # Only video/data need pick_code; the txt file is skipped before that.
        self.assertEqual(fake_client_cls.return_value.to_pickcode.call_count, 2)
        self.assertTrue(any("批量获取" in m for m in messages))

    def test_bulk_failure_falls_back_to_anonymous_walk(self):
        cfg = ShareConfig(
            code="https://115.com/s/abc123?password=f7ak",
            password="", api_interval=0, min_video_size_mb=0, cookie="fake-cookie",
        )
        tree = {
            0: [{"id": 100, "name": "TopDir", "is_dir": True, "size": 0}],
            100: [{"id": 1, "name": "Movie.2024.mp4", "is_dir": False,
                   "size": 1000, "pickcode": "pc1"}],
        }

        def iterdir(client, share_code, receive_code, cid=0, app="web", **kwargs):
            self.assertIsNone(client)
            for node in tree.get(cid, []):
                yield dict(node)

        fake_tool = mock.MagicMock()
        fake_tool.share_iterdir.side_effect = iterdir
        fake_tool.share_iter_files.side_effect = OSError("HTTP Error 405")
        fake_util = mock.MagicMock()
        fake_util.share_extract_payload.return_value = {
            "share_code": "abc123", "receive_code": "f7ak",
        }
        messages: list[str] = []
        src = P115ShareSource(cfg, progress=messages.append)
        with mock.patch.dict(
            sys.modules,
            {"p115client": mock.MagicMock(), "p115client.tool": fake_tool,
             "p115client.util": fake_util},
        ):
            files = src.enumerate()

        self.assertEqual([f.name for f in files], ["Movie.2024.mp4"])
        self.assertEqual(files[0].pick_code, "pc1")
        self.assertTrue(any("回退逐目录" in m for m in messages))

    def test_no_cookie_skips_bulk_entirely(self):
        """Without a cookie downlist cannot authenticate; stay anonymous."""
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
            src.enumerate()
        fake_tool.share_iter_files.assert_not_called()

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

    def test_many_directories_are_enumerated_concurrently_with_progress(self):
        """A 1000-directory share used to sleep for ~17 minutes; now it is fast."""
        import threading
        cfg = ShareConfig(
            code="https://115.com/s/abc123?password=f7ak",
            password="", api_interval=0, min_video_size_mb=0,
        )
        tree = {0: []}
        for index in range(1, 101):
            tree[0].append({"id": 1000 + index, "name": "Dir%03d" % index,
                            "is_dir": True, "size": 0})
            tree[1000 + index] = [{
                "id": 5000 + index, "name": "Movie%03d.2024.1080p.mkv" % index,
                "is_dir": False, "size": 1000, "pickcode": "pc%d" % index,
            }]
        threads: set[int] = set()

        def iterdir(client, share_code, receive_code, cid=0, app="web", **kwargs):
            threads.add(threading.get_ident())
            for node in tree.get(cid, []):
                yield dict(node)

        messages: list[str] = []
        src = P115ShareSource(cfg, progress=messages.append)
        fake_tool = mock.MagicMock()
        fake_tool.share_iterdir.side_effect = iterdir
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

        self.assertEqual(len(files), 100)
        self.assertEqual({f.name for f in files},
                         {"Movie%03d.2024.1080p.mkv" % i for i in range(1, 101)})
        self.assertGreater(len(threads), 1, "directories should be fetched in parallel")
        self.assertGreaterEqual(len(messages), 3)
        self.assertIn("已扫描", messages[-1])
        self.assertIn("个媒体文件", messages[-1])

    def test_api_interval_sleep_has_a_total_budget(self):
        """Large shares must not spend one second sleeping per directory."""
        cfg = ShareConfig(code="abc123", password="pw", api_interval=1.0,
                          min_video_size_mb=0)
        tree = {0: [
            {"id": 100 + i, "name": "D%03d" % i, "is_dir": True, "size": 0}
            for i in range(500)
        ]}
        for i in range(500):
            tree[100 + i] = []

        def iterdir(client, share_code, receive_code, cid=0, app="web", **kwargs):
            for node in tree.get(cid, []):
                yield dict(node)

        src = P115ShareSource(cfg)
        fake_tool = mock.MagicMock()
        fake_tool.share_iterdir.side_effect = iterdir
        fake_util = mock.MagicMock()
        fake_util.share_extract_payload.return_value = {
            "share_code": "abc123", "receive_code": "pw",
        }
        with mock.patch.dict(
            sys.modules,
            {"p115client": mock.MagicMock(), "p115client.tool": fake_tool,
             "p115client.util": fake_util},
        ), mock.patch("share_organizer.share_source.time.sleep") as slept:
            self.assertEqual(src.enumerate(), [])
        self.assertEqual(slept.call_count, 120)

    def test_transient_http_405_is_retried(self):
        cfg = ShareConfig(code="abc123", password="pw", api_interval=0,
                          min_video_size_mb=0)
        attempts = []

        def iterdir(client, share_code, receive_code, cid=0, app="web", **kwargs):
            attempts.append(cid)
            if len(attempts) < 3:
                raise OSError("HTTP Error 405: Method Not Allowed")
            return [{"id": 1, "name": "Movie.2024.mp4", "is_dir": False,
                     "size": 1000, "pickcode": "pc1"}]

        src = P115ShareSource(cfg)
        fake_tool = mock.MagicMock()
        fake_tool.share_iterdir.side_effect = iterdir
        fake_util = mock.MagicMock()
        fake_util.share_extract_payload.return_value = {
            "share_code": "abc123", "receive_code": "pw",
        }
        with mock.patch.dict(
            sys.modules,
            {"p115client": mock.MagicMock(), "p115client.tool": fake_tool,
             "p115client.util": fake_util},
        ), mock.patch("share_organizer.share_source.time.sleep") as slept:
            files = src.enumerate()
        self.assertEqual(len(files), 1)
        self.assertEqual(len(attempts), 3)
        self.assertEqual(slept.call_count, 2)


class TestExtractShareInputs(unittest.TestCase):
    def test_pasted_app_text_only_keeps_url(self):
        raw = [
            "20261128分享电影",
            "https://115.com/s/swftg3z33tk?password=1128",
            "访问码：1128",
            "复制这段内容，可在115生活App中直接打开！",
        ]
        links, ignored = extract_share_inputs(raw)
        self.assertEqual(links, ["https://115.com/s/swftg3z33tk?password=1128"])
        self.assertEqual(len(ignored), 3)
        self.assertIn("访问码：1128", ignored)

    def test_bare_code_labeled_code_and_pure_digits(self):
        links, ignored = extract_share_inputs([
            "swftg3z33tk", "1128", "分享码：abc123",
        ])
        self.assertEqual(links, ["swftg3z33tk", "abc123"])
        self.assertEqual(ignored, ["1128"])

    def test_url_embedded_in_text(self):
        links, ignored = extract_share_inputs(
            ["标题 https://115.com/s/abc123?password=pw 结束"]
        )
        self.assertEqual(links, ["https://115.com/s/abc123?password=pw"])
        self.assertEqual(ignored, [])


if __name__ == "__main__":
    unittest.main()
