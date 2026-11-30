"""跨批次洗版：新分享与历史已生成 strm 的版本按优先级比较。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from dataclasses import replace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from share_organizer.config import AppConfig, ShareConfig  # noqa: E402
from share_organizer.db import RecordStore  # noqa: E402
from share_organizer.models import (  # noqa: E402
    STATUS_SUCCESS, STATUS_UNQUALIFIED, OrganizeRecord, ShareFile,
)
from share_organizer.organizer import Organizer  # noqa: E402


MOVIE_POLICY = """\
洗版:
  mode: replace
  scope: all
  media_type: movie
  priority_level:
    - resolution: "2160p"
    - resolution: "1080p"
"""

TV_POLICY = """\
洗版:
  mode: replace
  scope: all
  media_type: tv
  priority_level:
    - resolution: "2160p"
    - resolution: "1080p"
"""


class TestCrossBatchWash(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = AppConfig(
            db_path=os.path.join(self.tmp, "wash.db"),
            dry_run=False,
            share=ShareConfig(
                local_path=os.path.join(self.tmp, "strm"),
                code="abc123", password="1234", strm_route="/s",
            ),
        )
        self.cfg.recognize.mode = "none"
        self.cfg.tidy_yaml = MOVIE_POLICY
        self.store = RecordStore(self.cfg.db_path)

    def tearDown(self):
        self.store.close()

    def _file(self, fid: str, name: str, size: int = 1000) -> ShareFile:
        return ShareFile(
            file_id=fid, name=name, size=size,
            path="分享/" + name, share_code="abc123", receive_code="1234",
        )

    def _history(
        self, *, fid: str, name: str, resolution: str, relpath: str,
        size: int = 1000, wash_info: bool = True, media_type: str = "movie",
        season: int | None = None, episode: int | None = None,
    ) -> tuple[int, str]:
        """写一条历史成功记录，并把它的 strm 文件放在临时目录里。"""
        old_path = os.path.join(self.tmp, relpath)
        os.makedirs(os.path.dirname(old_path), exist_ok=True)
        with open(old_path, "w", encoding="utf-8") as handle:
            handle.write("old strm\n")
        snapshot = {"created": True, "url": "http://old"}
        if wash_info:
            snapshot["wash_info"] = {
                "title": "Movie", "year": "2024", "tmdb_id": "",
                "media_type": media_type, "season_num": season,
                "episode_num": episode, "resolution": resolution,
                "video_format": "WEB-DL",
            }
        record = OrganizeRecord(
            external_file_id=fid, status=STATUS_SUCCESS,
            original_name=name, current_name=name, new_name=name,
            media_type=media_type, season_number=season, episode_number=episode,
            source_snapshot={"size": size, "path": "分享/" + name},
            result_snapshot=snapshot, strm_path=old_path,
        )
        return int(self.store.upsert(record)), old_path

    def test_better_version_washes_history(self):
        rid, old_path = self._history(
            fid="old-1", name="Movie.2024.1080p.WEB-DL.mkv",
            resolution="1080p", relpath="old/1080p.strm",
        )
        files = [self._file("new-1", "Movie.2024.2160p.WEB-DL.mkv", 2000)]

        report = Organizer(self.cfg, self.store).run(files)

        self.assertEqual(report.success, 1)
        self.assertIn("已洗掉 1 个旧版本", report.records[0]["reason"])
        self.assertFalse(os.path.exists(old_path), "旧 strm 应被删除")
        old = self.store.get(rid)
        self.assertEqual(old.status, STATUS_UNQUALIFIED)
        self.assertTrue(old.result_snapshot.get("washed_out"))
        self.assertEqual(old.strm_path, "")

    def test_worse_version_not_generated(self):
        rid, old_path = self._history(
            fid="old-2", name="Movie.2024.2160p.WEB-DL.mkv",
            resolution="2160p", relpath="old/2160p.strm",
        )
        files = [self._file("new-2", "Movie.2024.1080p.WEB-DL.mkv", 5000)]

        report = Organizer(self.cfg, self.store).run(files)

        self.assertEqual(report.success, 0)
        self.assertEqual(report.unqualified, 1)
        self.assertIn("被历史版本洗掉", report.records[0]["reason"])
        self.assertTrue(os.path.exists(old_path), "更高优先级的历史 strm 不应被改动")
        old = self.store.get(rid)
        self.assertEqual(old.status, STATUS_SUCCESS)

    def test_same_level_larger_file_wins(self):
        rid, old_path = self._history(
            fid="old-3", name="Movie.2024.1080p.WEB-DL.mkv",
            resolution="1080p", relpath="old/1080p-b.strm", size=1000,
        )
        files = [self._file("new-3", "Movie.2024.1080p.BluRay.mkv", 4000)]

        report = Organizer(self.cfg, self.store).run(files)

        self.assertEqual(report.success, 1)
        self.assertFalse(os.path.exists(old_path))
        self.assertEqual(self.store.get(rid).status, STATUS_UNQUALIFIED)

    def test_dry_run_keeps_history_untouched(self):
        rid, old_path = self._history(
            fid="old-4", name="Movie.2024.1080p.WEB-DL.mkv",
            resolution="1080p", relpath="old/1080p-dry.strm",
        )
        cfg = replace(self.cfg, dry_run=True)

        report = Organizer(cfg, self.store).run(
            [self._file("new-4", "Movie.2024.2160p.WEB-DL.mkv")]
        )

        self.assertEqual(report.success, 1)
        self.assertIn("预览将洗掉 1 个旧版本", report.records[0]["reason"])
        self.assertTrue(os.path.exists(old_path), "dry-run 不能删除旧 strm")
        old = self.store.get(rid)
        self.assertEqual(old.status, STATUS_SUCCESS)
        self.assertNotIn("washed_out", old.result_snapshot)

    def test_legacy_history_rebuilt_from_filename(self):
        """旧记录没有 wash_info 快照时，仍能从文件名还原优先级。"""
        rid, old_path = self._history(
            fid="old-5", name="Movie.2024.1080p.WEB-DL.mkv",
            resolution="1080p", relpath="old/1080p-legacy.strm",
            wash_info=False,
        )
        report = Organizer(self.cfg, self.store).run(
            [self._file("new-5", "Movie.2024.2160p.WEB-DL.mkv")]
        )
        self.assertEqual(report.success, 1)
        self.assertFalse(os.path.exists(old_path))
        self.assertEqual(self.store.get(rid).status, STATUS_UNQUALIFIED)

    def test_different_episodes_do_not_compete(self):
        """S01E02 的低优先级版本不应被 S01E01 的历史版本洗掉。"""
        self.cfg.tidy_yaml = TV_POLICY
        rid, old_path = self._history(
            fid="old-6", name="Show.2024.S01E01.2160p.WEB-DL.mkv",
            resolution="2160p", relpath="old/e01.strm",
            wash_info=False, media_type="tv", season=1, episode=1,
        )
        report = Organizer(self.cfg, self.store).run(
            [self._file("new-6", "Show.2024.S01E02.1080p.WEB-DL.mkv")]
        )
        self.assertEqual(report.success, 1)
        self.assertTrue(os.path.exists(old_path))
        self.assertEqual(self.store.get(rid).status, STATUS_SUCCESS)

    def test_force_rerun_same_file_id_not_washed_by_itself(self):
        """强制重跑同一 file_id 时，历史里的自己不能参与洗版比较。"""
        rid, old_path = self._history(
            fid="same-8", name="Movie.2024.1080p.WEB-DL.mkv",
            resolution="1080p", relpath="old/same.strm",
        )
        report = Organizer(self.cfg, self.store, skip_existing=False).run(
            [self._file("same-8", "Movie.2024.1080p.WEB-DL.mkv", 1000)]
        )
        self.assertEqual(report.success, 1)
        self.assertNotIn("被历史版本洗掉", report.records[0]["reason"])
        self.assertEqual(self.store.get(rid).status, STATUS_SUCCESS)

    def test_same_path_overwrite_does_not_delete_new_strm(self):
        """新旧 strm 路径一致时只覆盖，不能把刚写好的新文件删掉。"""
        # 新版本命名规则不含画质标签，新旧会落到同一个 strm 路径
        self.cfg.movie_file_rule = "{title}.{year}"
        probe = Organizer(
            replace(self.cfg, dry_run=True), self.store
        ).run(
            [self._file("probe", "Movie.2024.2160p.WEB-DL.mkv", 2000)],
            persist=False,
        )
        target = probe.records[0]["strm_path"]
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "w", encoding="utf-8") as handle:
            handle.write("old strm\n")
        record = OrganizeRecord(
            external_file_id="old-7", status=STATUS_SUCCESS,
            original_name="Movie.2024.1080p.WEB-DL.mkv",
            new_name="Movie.2024.1080p.WEB-DL",
            media_type="movie",
            source_snapshot={
                "size": 1000, "path": "分享/Movie.2024.1080p.WEB-DL.mkv",
            },
            result_snapshot={
                "created": True,
                "wash_info": {
                    "title": "Movie", "year": "2024", "media_type": "movie",
                    "resolution": "1080p", "video_format": "WEB-DL",
                },
            },
            strm_path=target,
        )
        rid = self.store.upsert(record)
        report = Organizer(self.cfg, self.store).run(
            [self._file("new-7", "Movie.2024.2160p.WEB-DL.mkv", 2000)]
        )
        self.assertEqual(report.success, 1)
        with open(target, encoding="utf-8") as handle:
            self.assertIn("/s/", handle.read(), "新 strm 不应被旧记录删除")
        self.assertEqual(self.store.get(rid).status, STATUS_UNQUALIFIED)


if __name__ == "__main__":
    unittest.main()
