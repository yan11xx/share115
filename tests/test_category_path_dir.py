"""分类目标目录（path）：优先取 path，支持多级目录，规则名仅作显示/回退。"""
from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from share_organizer.classifier import category_dir, classify  # noqa: E402
from share_organizer.models import MediaInfo  # noqa: E402
from share_organizer.strm import build_strm_path  # noqa: E402
from share_organizer.yaml_lite import loads as yaml_loads  # noqa: E402


class TestCategoryDir(unittest.TestCase):
    def test_path_takes_priority_over_name(self):
        cat = {"name": "国产剧", "path": "电视剧/国产剧"}
        self.assertEqual(category_dir(cat), "电视剧/国产剧")

    def test_name_fallback_when_path_empty(self):
        cat = {"name": "国产剧", "path": ""}
        self.assertEqual(category_dir(cat), "国产剧")
        self.assertEqual(category_dir({"name": "国产剧"}), "国产剧")

    def test_none_category(self):
        self.assertEqual(category_dir(None), "")

    def test_whitespace_path_falls_back_to_name(self):
        cat = {"name": "国产剧", "path": "   "}
        self.assertEqual(category_dir(cat), "国产剧")


class TestBuildStrmPathMultiLevel(unittest.TestCase):
    def test_multi_level_category(self):
        info = MediaInfo(media_type="tv", title="测试剧")
        path = build_strm_path(
            "/data/strm", info, "测试剧 S01E01.mkv",
            category_dir({"name": "国产剧", "path": "电视剧/国产剧"}),
            show_dir="测试剧", season_dir="Season 01",
        )
        parts = path.replace("\\", "/").split("/")
        self.assertIn("电视剧", parts)
        self.assertIn("国产剧", parts)
        # 两级目录顺序正确
        self.assertLess(parts.index("电视剧"), parts.index("国产剧"))
        self.assertTrue(path.replace("\\", "/").endswith("测试剧 S01E01.strm"))

    def test_backslash_separator_also_splits(self):
        info = MediaInfo(media_type="tv", title="测试剧")
        path = build_strm_path(
            "/data/strm", info, "测试剧.mkv",
            category_dir({"name": "国产剧", "path": "电视剧\\国产剧"}),
            show_dir="测试剧",
        )
        parts = path.replace("\\", "/").split("/")
        self.assertIn("电视剧", parts)
        self.assertIn("国产剧", parts)


class TestClassifyWithMultiLevelPath(unittest.TestCase):
    YAML = """\
tv:
  国产剧:
    path: 电视剧/国产剧
    origin_country: CN
  其它:
    path: 其它
"""

    def test_classified_category_carries_path(self):
        policy = yaml_loads(self.YAML)
        info = MediaInfo(
            media_type="tv", title="测试剧",
            origin_country=["CN"], original_language="zh", genre_ids=[18],
        )
        cat = classify(policy, info)
        self.assertIsNotNone(cat)
        self.assertEqual(cat["name"], "国产剧")
        self.assertEqual(cat["path"], "电视剧/国产剧")
        self.assertEqual(category_dir(cat), "电视剧/国产剧")


if __name__ == "__main__":
    unittest.main()
