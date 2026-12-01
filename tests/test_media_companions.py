"""Companion picture/subtitle sync, CMS-style naming and config normalization."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from share_organizer.config import AppConfig, ShareConfig, config_from_dict  # noqa: E402
from share_organizer.db import RecordStore  # noqa: E402
from share_organizer.media_file import companion_files, companion_target  # noqa: E402
from share_organizer.models import ShareFile  # noqa: E402
from share_organizer.organizer import Organizer  # noqa: E402
from share_organizer.recognizer import RecognizeConfig, Recognizer  # noqa: E402


def _file(fid, name, group="video"):
    return ShareFile(
        file_id=fid, name=name, size=100, path="/",
        pick_code="pc-" + fid, share_code="abc", receive_code="1234",
        suffix_group=group,
    )


class TestSuffixConfig(unittest.TestCase):
    def test_suffixes_are_normalized_and_empty_disables_group(self):
        cfg = config_from_dict({"share": {
            "video_suffix": ".MP4, MKV",
            "image_suffix": [],
            "data_suffix": " .SRT , ass ",
        }})
        self.assertEqual(cfg.share.video_suffix, ["mp4", "mkv"])
        self.assertEqual(cfg.share.image_suffix, [])
        self.assertEqual(cfg.share.data_suffix, ["srt", "ass"])


class TestCompanionNaming(unittest.TestCase):
    def setUp(self):
        self.video = _file("1", "Movie.2024.1080p.mkv")
        self.poster = _file("2", "poster.jpg", "image")
        self.subtitle = _file("3", "Movie.2024.1080p.zh.srt", "data")
        self.nfo = _file("4", "Movie.2024.1080p.nfo", "data")
        self.strm = os.path.join("tmp", "Movie", "Movie.2024.1080p.strm")

    def test_matches_only_same_folder_and_stem(self):
        unrelated = _file("5", "Other.2024.srt", "data")
        nested = _file("6", "Movie.2024.1080p.en.srt", "data")
        nested.path = "/subs"
        found = companion_files(
            [self.video, self.poster, self.subtitle, self.nfo, unrelated, nested],
            self.video,
        )
        self.assertEqual(found, [self.poster, self.subtitle, self.nfo])

    def test_images_keep_name_data_follows_strm_stem(self):
        self.assertEqual(
            os.path.basename(companion_target(self.poster, self.video, self.strm)),
            "poster.jpg",
        )
        self.assertEqual(
            os.path.basename(companion_target(self.subtitle, self.video, self.strm)),
            "Movie.2024.1080p.zh.srt",
        )
        self.assertEqual(
            os.path.basename(companion_target(self.nfo, self.video, self.strm)),
            "Movie.2024.1080p.nfo",
        )

    def test_data_file_without_matching_still_uses_strm_stem_and_ext(self):
        other = _file("7", "external.eng.ass", "data")
        self.assertEqual(
            os.path.basename(companion_target(other, self.video, self.strm)),
            "Movie.2024.1080p.ass",
        )


class TestOrganizerDownloadsCompanions(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = AppConfig(
            db_path=os.path.join(self.tmp, "media.db"),
            dry_run=False,
            share=ShareConfig(
                local_path=os.path.join(self.tmp, "strm"),
                code="abc", password="1234", strm_route="/s",
                image_suffix=["jpg"], data_suffix=["srt"],
            ),
        )
        self.cfg.recognize.mode = "none"
        self.store = RecordStore(self.cfg.db_path)

    def tearDown(self):
        self.store.close()

    def test_companions_are_downloaded_beside_strm(self):
        video = _file("1", "Movie.2024.1080p.mkv")
        poster = _file("2", "poster.jpg", "image")
        subtitle = _file("3", "Movie.2024.1080p.zh.srt", "data")
        app = Organizer(
            self.cfg, self.store,
            recognizer=Recognizer(RecognizeConfig(mode="none")),
            skip_existing=False,
        )
        saved = []

        def fake_download(config, file, target):
            with open(target, "wb") as handle:
                handle.write(b"data")
            saved.append(os.path.basename(target))

        with mock.patch(
            "share_organizer.media_file.download_media_file",
            side_effect=fake_download,
        ):
            report = app.run([video, poster, subtitle])

        self.assertEqual(report.success, 1)
        self.assertEqual(report.strm_created, 1)
        self.assertEqual(report.media_downloaded, 2)
        self.assertEqual(report.media_failed, 0)
        self.assertEqual(saved, ["poster.jpg", "Movie.2024.1080p.zh.srt"])
        record = self.store.get(report.records[0]["id"])
        self.assertIn("伴生文件已下载 2 个", record.reason)

    def test_dry_run_does_not_download(self):
        self.cfg.dry_run = True
        app = Organizer(
            self.cfg, self.store,
            recognizer=Recognizer(RecognizeConfig(mode="none")),
            skip_existing=False,
        )
        with mock.patch(
            "share_organizer.media_file.download_media_file"
        ) as download:
            report = app.run([
                _file("1", "Movie.2024.1080p.mkv"),
                _file("2", "poster.jpg", "image"),
            ])
        download.assert_not_called()
        self.assertEqual(report.media_downloaded, 0)


if __name__ == "__main__":
    unittest.main()
