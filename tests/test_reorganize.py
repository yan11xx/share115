"""Post-correction re-naming / strm regeneration tests."""
import os
import unittest
from unittest import mock

from share_organizer.config import AppConfig
from share_organizer.db import RecordStore
from share_organizer.models import STATUS_SUCCESS, OrganizeRecord
from share_organizer.organizer import Organizer


class ReorganizeTest(unittest.TestCase):
    def setUp(self):
        self.cfg = AppConfig()
        self.cfg.db_path = ":memory:"
        self.cfg.share.local_path = "/data/strm"
        self.cfg.share.strm_route = "/d"  # 本文件测账号直连路径
        self.cfg.movie_dir_rule = "{title} ({year})"
        self.cfg.movie_file_rule = "{title}.{year}.{resource_pix}"
        self.cfg.tv_dir_rule = "{title} ({year})"
        self.cfg.tv_season_rule = "Season {season_num:02d}"
        self.cfg.tv_file_rule = "{title}.{year}.{season_episode}"
        self.store = RecordStore(":memory:")
        self.org = Organizer(self.cfg, self.store)
        self.org.recognizer.tmdb = mock.Mock()

    def _details(self, **kw):
        base = {
            "id": 123, "title": "Iron Man",
            "media_type": "movie", "genre_ids": [28],
            "origin_country": ["US"], "original_language": "en",
        }
        base.update(kw)
        return base

    def test_movie_correction_renders_new_name_and_strm(self):
        self.org.recognizer.tmdb.details.return_value = self._details(
            release_date="2008-05-02"
        )
        rec = OrganizeRecord(
            external_file_id="f1", original_name="Wrong.Name.2020.1080p.mkv",
            tmdb_id="123", media_type="movie", status="unrecognized",
            source_snapshot={"pick_code": "abc"},
        )
        rec.id = self.store.upsert(rec)
        with mock.patch("share_organizer.organizer.write_strm") as ws:
            ws.return_value = mock.Mock(
                path="/data/strm/Iron Man (2008)/Iron.Man.2008.1080p.strm",
                content="http://example/strm", created=True,
            )
            result = self.org.reorganize(rec)

        self.assertEqual(result["new_name"], "Iron Man.2008.1080p")
        self.assertTrue(result["strm_path"].replace("\\", "/").endswith(
            "/Iron Man (2008)/Iron Man.2008.1080p.strm"))
        saved = self.store.get(rec.id)
        self.assertEqual(saved.new_name, "Iron Man.2008.1080p")
        self.assertEqual(saved.strm_path, result["strm_path"])
        self.assertEqual(saved.status, STATUS_SUCCESS)
        self.assertTrue(os.path.dirname(saved.strm_path))

    def test_tv_correction_uses_corrected_season_episode(self):
        self.org.recognizer.tmdb.details.return_value = self._details(
            id=99, title=None, name="Some Show", first_air_date="2020-01-01",
            media_type="tv",
        )
        rec = OrganizeRecord(
            external_file_id="f2", original_name="Unknown.Show.2020.mkv",
            tmdb_id="99", media_type="tv", season_number=2, episode_number=5,
            status="unrecognized",
            source_snapshot={"pick_code": "pc-f2"},
        )
        rec.id = self.store.upsert(rec)
        with mock.patch("share_organizer.organizer.write_strm") as ws:
            ws.return_value = mock.Mock(
                path="/data/strm/Some Show (2020)/Season 02/Some.Show.2020.S02E05.strm",
                content="http://example/strm", created=True,
            )
            result = self.org.reorganize(rec)
        self.assertEqual(result["new_name"], "Some Show.2020.S02E05")

    def test_missing_pickcode_backfilled_from_file_id(self):
        """Old records with no pick_code/share_url regenerate via login-derived pickcode."""
        self.cfg.share.cookie = "fake-cookie"
        self.org.recognizer.tmdb.details.return_value = self._details(
            release_date="2008-05-02"
        )
        rec = OrganizeRecord(
            external_file_id="3370638501757320376",
            original_name="Iron.Man.2008.1080p.mkv",
            tmdb_id="123", media_type="movie", status="unrecognized",
            source_snapshot={},  # no pick_code, no share_url
        )
        rec.id = self.store.upsert(rec)
        with mock.patch.object(self.org, "_pickcode_from_id", return_value="derived_pc") as pc, \
             mock.patch("share_organizer.organizer.write_strm") as ws:
            ws.return_value = mock.Mock(
                path="/data/strm/Iron Man (2008)/Iron.Man.2008.1080p.strm",
                content="http://example/d/derived_pc.mkv", created=True,
            )
            result = self.org.reorganize(rec)

        pc.assert_called_with("3370638501757320376")
        saved = self.store.get(rec.id)
        self.assertEqual((saved.source_snapshot or {}).get("pick_code"), "derived_pc")
        self.assertEqual(saved.status, STATUS_SUCCESS)

    def test_missing_pickcode_no_cookie_raises_clear_error(self):
        self.cfg.share.cookie = ""
        self.org.recognizer.tmdb.details.return_value = self._details(
            release_date="2008-05-02"
        )
        rec = OrganizeRecord(
            external_file_id="f3", original_name="X.mkv",
            tmdb_id="1", media_type="movie", source_snapshot={},
        )
        with self.assertRaises(RuntimeError) as ctx:
            self.org.reorganize(rec)
        self.assertIn("115 登录态不可用", str(ctx.exception))

    def test_missing_tmdb_details_raises(self):
        self.org.recognizer.tmdb.details.return_value = None
        rec = OrganizeRecord(
            external_file_id="f3", original_name="X.mkv",
            tmdb_id="1", media_type="movie",
        )
        with self.assertRaises(RuntimeError):
            self.org.reorganize(rec)


if __name__ == "__main__":
    unittest.main()
