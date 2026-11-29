"""/s 分享直连 strm：无需 115 登录、无需 pick_code。

/s/<分享码>_<提取码>_<文件ID>.<ext>?/<name> 是分享直连格式。
实测（192.0.2.10:19527 与 192.0.2.14:9527）三段齐全返回 302，
任意一段缺失或错误返回 500；不使用 pick_code。
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from share_organizer.config import AppConfig  # noqa: E402
from share_organizer.db import RecordStore  # noqa: E402
from share_organizer.models import OrganizeRecord, ShareFile  # noqa: E402
from share_organizer.organizer import Organizer  # noqa: E402
from share_organizer.share_source import P115ShareSource  # noqa: E402
from share_organizer.strm import build_url, write_strm  # noqa: E402
from share_organizer.web import WebApp, make_handler  # noqa: E402

SHARE = "https://115.com/s/swftg3z33tk?password=heb7"


def _file(**kw):
    base = dict(
        file_id="3399537769623468046", name="飞龙再生.2003.mkv",
        share_code="swftg3z33tk", receive_code="heb7",
    )
    base.update(kw)
    return ShareFile(**base)


class TestShareDirectUrl(unittest.TestCase):
    def test_url_matches_share_format(self):
        cfg = AppConfig().share
        cfg.strm_base_url = "http://192.0.2.10:19527"
        cfg.strm_route = "/s"
        self.assertEqual(
            build_url(cfg, _file()),
            "http://192.0.2.10:19527/s/swftg3z33tk_heb7_3399537769623468046.mkv"
            "?/%E9%A3%9E%E9%BE%99%E5%86%8D%E7%94%9F.2003.mkv",
        )

    def test_default_route_is_share_direct(self):
        self.assertEqual(AppConfig().share.strm_route, "/s")

    def test_suffix_and_name_are_url_encoded(self):
        cfg = AppConfig().share
        cfg.strm_base_url = "http://192.0.2.10:19527"
        url = build_url(cfg, _file(name="S01E01.mkv", file_id="123"))
        self.assertIn("/s/swftg3z33tk_heb7_123.mkv?/S01E01.mkv", url)

    def test_write_without_cookie_or_pickcode(self):
        cfg = AppConfig().share
        cfg.strm_base_url = "http://192.0.2.10:19527"
        cfg.strm_route = "/s"
        cfg.cookie = ""
        with tempfile.TemporaryDirectory() as tmp:
            target = os.path.join(tmp, "a.strm")
            result = write_strm(cfg, _file(), mock.Mock(), target, dry_run=False)
            self.assertTrue(result.created)
            with open(target, encoding="utf-8") as handle:
                self.assertIn("/s/swftg3z33tk_heb7_3399537769623468046.mkv?/", handle.read())

    def test_write_rejects_incomplete_triplet(self):
        cfg = AppConfig().share
        cfg.strm_route = "/s"
        with self.assertRaises(ValueError) as ctx:
            write_strm(cfg, _file(receive_code=""), mock.Mock(), "/tmp/x.strm", dry_run=False)
        self.assertIn("提取码", str(ctx.exception))

    def test_d_route_still_requires_login(self):
        cfg = AppConfig().share
        cfg.strm_route = "/d"
        cfg.cookie = ""
        with self.assertRaises(ValueError) as ctx:
            write_strm(cfg, _file(pick_code="abc"), mock.Mock(), "/tmp/x.strm", dry_run=False)
        self.assertIn("未登录", str(ctx.exception))


class TestShareEnumerationIdentity(unittest.TestCase):
    """分享枚举时把分享码/提取码写入 ShareFile，供 /s 使用。"""

    def test_identity_from_full_link(self):
        cfg = AppConfig().share
        cfg.code = SHARE
        cfg.password = ""
        self.assertEqual(
            P115ShareSource(cfg)._identity(), ("swftg3z33tk", "heb7")
        )

    def test_bare_code_uses_configured_password(self):
        cfg = AppConfig().share
        cfg.code = "swftg3z33tk"
        cfg.password = "heb7"
        self.assertEqual(
            P115ShareSource(cfg)._identity(), ("swftg3z33tk", "heb7")
        )


class TestShareRouteGate(unittest.TestCase):
    """Web API 在 /s 路由下不拦截写操作。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = AppConfig(db_path=os.path.join(self.tmp, "g.db"))
        self.cfg.share.strm_route = "/s"
        self.cfg.share.cookie = ""
        self.store = RecordStore(self.cfg.db_path)
        self.app = WebApp(self.store, self.cfg)
        self.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), make_handler(self.app, require_auth=False)
        )
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = "http://127.0.0.1:%d" % self.server.server_address[1]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.store.close()
        self.app.settings.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _post(self, path, payload):
        req = Request(
            self.base + path,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urlopen(req, timeout=15) as res:
                return res.status, json.loads(res.read().decode("utf-8"))
        except HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def test_require_login_passes_on_share_route(self):
        self.assertEqual(self.app.require_115_login(), "")

    def test_organize_apply_allowed_without_login(self):
        status, data = self._post(
            "/api/organize", {"apply": True, "json_path": "nonexistent.json"}
        )
        # 门禁放行后会进入任务执行；文件不存在只会导致任务 error，不应是 403
        self.assertNotEqual(status, 403)
        self.assertFalse(data.get("login_required"))


class TestRegenerateOnShareRoute(unittest.TestCase):
    """历史记录走 /s 重生成：无需登录、无需 pick_code。"""

    def setUp(self):
        self.cfg = AppConfig()
        self.cfg.db_path = ":memory:"
        self.cfg.share.local_path = "/data/strm"
        self.cfg.share.strm_route = "/s"
        self.cfg.share.code = SHARE
        self.cfg.movie_dir_rule = "{title} ({year})"
        self.cfg.movie_file_rule = "{title}.{year}"
        self.store = RecordStore(":memory:")
        self.org = Organizer(self.cfg, self.store)
        self.org.recognizer.tmdb = mock.Mock()
        self.org.recognizer.tmdb.details.return_value = {
            "id": 123, "title": "飞龙再生", "media_type": "movie",
            "release_date": "2003-01-01", "genre_ids": [],
            "origin_country": [], "original_language": "zh",
        }

    def test_regen_uses_share_triplet_without_login(self):
        rec = OrganizeRecord(
            external_file_id="3399537769623468046",
            original_name="飞龙再生.2003.mkv",
            tmdb_id="123", media_type="movie", status="unrecognized",
            source_snapshot={
                "share_code": "swftg3z33tk", "receive_code": "heb7",
            },
        )
        rec.id = self.store.upsert(rec)
        with mock.patch("share_organizer.organizer.write_strm") as ws:
            ws.return_value = mock.Mock(
                path="/data/strm/a.strm", content="http://example/s/x", created=True,
            )
            result = self.org.reorganize(rec)
        self.assertTrue(result["created"])
        file_arg = ws.call_args.args[1]
        self.assertEqual(file_arg.share_code, "swftg3z33tk")
        self.assertEqual(file_arg.receive_code, "heb7")
        self.assertEqual(file_arg.pick_code, "")

    def test_regen_parses_share_link_when_snapshot_missing(self):
        rec = OrganizeRecord(
            external_file_id="3399537769623468046",
            original_name="飞龙再生.2003.mkv",
            tmdb_id="123", media_type="movie", status="unrecognized",
            source_snapshot={},
        )
        rec.id = self.store.upsert(rec)
        with mock.patch("share_organizer.organizer.write_strm") as ws:
            ws.return_value = mock.Mock(
                path="/data/strm/a.strm", content="http://example/s/x", created=True,
            )
            self.org.reorganize(rec, share_override=SHARE)
        file_arg = ws.call_args.args[1]
        self.assertEqual(file_arg.share_code, "swftg3z33tk")
        self.assertEqual(file_arg.receive_code, "heb7")

    def test_regen_raises_clear_error_when_triplet_incomplete(self):
        rec = OrganizeRecord(
            external_file_id="3399537769623468046",
            original_name="飞龙再生.2003.mkv",
            tmdb_id="123", media_type="movie", status="unrecognized",
            source_snapshot={},
        )
        rec.id = self.store.upsert(rec)
        self.cfg.share.code = ""
        with self.assertRaises(RuntimeError) as ctx:
            self.org.reorganize(rec)
        self.assertIn("提取码", str(ctx.exception))
        self.assertIn("无需 115 登录", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
