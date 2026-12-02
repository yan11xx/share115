"""来源列应显示分享根目录名，而不是电影目录或文件名。"""
from __future__ import annotations

import os
import sys
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from share_organizer.web import _record_view  # noqa: E402


def make_record(snapshot: dict) -> SimpleNamespace:
    return SimpleNamespace(
        id=1,
        original_name=snapshot.get("name", ""),
        source_snapshot=snapshot,
    )


class TestRecordSourceView(unittest.TestCase):
    def test_root_folder_from_two_level_path(self):
        rec = make_record({
            "name": "Aladdin.2019.2160p.BluRay.mkv",
            "path": "/2026.12.1分享电影/Aladdin.2019.2160p.BluRay-FGT",
            "parent_folder": "Aladdin.2019.2160p.BluRay-FGT",
        })
        self.assertEqual(_record_view(rec)["parent_folder"], "2026.12.1分享电影")

    def test_root_folder_from_deep_path(self):
        rec = make_record({
            "name": "Movie.2024.S01E01.mkv",
            "path": "/分享根目录/剧集包/Season 01/Movie.2024.S01E01.mkv",
            "parent_folder": "Season 01",
        })
        self.assertEqual(_record_view(rec)["parent_folder"], "分享根目录")

    def test_share_url_is_preserved(self):
        rec = make_record({
            "name": "Movie.mkv",
            "path": "/根文件夹/电影目录/Movie.mkv",
            "share_url": "https://115.com/s/abc123?password=1128",
        })
        view = _record_view(rec)
        self.assertEqual(view["parent_folder"], "根文件夹")
        self.assertEqual(view["share_url"], "https://115.com/s/abc123?password=1128")

    def test_empty_path_falls_back_to_snapshot_folder(self):
        rec = make_record({
            "name": "Movie.mkv",
            "path": "/",
            "parent_folder": "旧目录",
        })
        self.assertEqual(_record_view(rec)["parent_folder"], "旧目录")

    def test_no_folder_yields_empty(self):
        rec = make_record({"name": "Movie.mkv", "path": ""})
        self.assertEqual(_record_view(rec)["parent_folder"], "")


if __name__ == "__main__":
    unittest.main()
