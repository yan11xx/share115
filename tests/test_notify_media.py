"""Notification regressions: safe captions, one photo per movie, delete photos."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from share_organizer import notify  # noqa: E402
from share_organizer.config import AppConfig, EmbyProxyConfig  # noqa: E402
from share_organizer.db import RecordStore  # noqa: E402
from share_organizer.web import WebApp  # noqa: E402


class TestCaptionSafety(unittest.TestCase):
    def test_truncate_html_never_ends_inside_entity_or_tag(self):
        text = "<b>标题</b>\n剧情：abc &amp; def " + "很长的内容" * 100
        cut = notify.truncate_html(text, 40)
        self.assertLessEqual(len(cut), 40)
        self.assertNotIn("&amp", cut.replace("&amp;", ""))
        self.assertTrue(cut.endswith("…"))

    def test_movies_are_grouped_individually(self):
        items = [
            {"title": "电影甲", "type": "Movie", "year": 2024, "path": "/a.mkv"},
            {"title": "电影乙", "type": "Movie", "year": 2023, "path": "/b.mkv"},
            {"title": "电影甲", "type": "Movie", "year": 2024, "path": "/a.mkv"},
        ]
        groups = notify.group_ingest_items(items)
        self.assertEqual(len(groups), 2)
        self.assertEqual(len(groups[0]), 2)

    def test_delete_caption_uses_media_title_layout(self):
        payload = {
            "Event": "item.deleted",
            "Date": "2026-12-01T10:00:00Z",
            "User": {"Name": "Lewis"},
            "Server": {"Name": "主 Emby", "Id": "srv-1"},
            "Item": {
                "Id": "item-1", "Name": "美国派", "Type": "Movie",
                "ProductionYear": 1999, "Path": "/movie/美国派.mkv",
            },
        }
        caption = notify.emby_delete_caption(payload)
        self.assertIn("<b>美国派 (1999) 已删除</b>", caption)
        self.assertIn("用户：Lewis", caption)
        self.assertIn("服务器：主 Emby", caption)


class TestWebhookPhotoDispatch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        cfg = AppConfig(db_path=os.path.join(self.tmp, "notify.db"))
        cfg.notify.tg_bot_status = True
        cfg.notify.tg_bot_token = "123:abc"
        cfg.notify.tg_bot_chat_id = "456"
        cfg.notify.emby_notify_status = True
        cfg.notify.emby_webhook_token = "token123"
        cfg.notify.emby_ingest_window = 0
        cfg.emby_proxies = [EmbyProxyConfig(
            name="主 Emby", enabled=True, upstream="http://192.168.50.139:8096",
        )]
        self.store = RecordStore(cfg.db_path)
        self.app = WebApp(self.store, cfg)

    def tearDown(self):
        self.app.settings.close()
        self.store.close()

    def test_delete_event_sends_photo(self):
        payload = {
            "Event": "item.deleted",
            "Item": {"Id": "1", "Name": "美国派", "Type": "Movie", "ProductionYear": 1999},
        }
        with mock.patch.object(notify, "fetch_emby_image", return_value=b"image"), \
             mock.patch.object(self.app, "_tmdb_photo", return_value=None), \
             mock.patch.object(notify, "send_photo", return_value={"ok": True}) as photo, \
             mock.patch.object(notify, "send_message") as text:
            result = self.app.handle_emby_webhook("token123", payload, source_ip="192.168.50.139")
        self.assertTrue(result["notified"])
        self.assertEqual(photo.call_count, 1)
        self.assertIn("美国派 (1999) 已删除", photo.call_args.args[2])
        text.assert_not_called()

    def test_multi_movie_ingest_sends_one_photo_each(self):
        items = [
            {"title": "电影甲", "type": "Movie", "year": 2024,
             "item_id": "1", "path": "/a.mkv", "date": "2026-12-01 10:00:00"},
            {"title": "电影乙", "type": "Movie", "year": 2023,
             "item_id": "2", "path": "/b.mkv", "date": "2026-12-01 10:00:05"},
        ]
        self.app._ingest_items = items
        with mock.patch.object(notify, "fetch_emby_image", return_value=b"image"), \
             mock.patch.object(self.app, "_tmdb_photo", return_value=None), \
             mock.patch.object(notify, "send_photo", return_value={"ok": True}) as photo, \
             mock.patch.object(notify, "send_message") as text:
            self.app._flush_emby_ingest()
        self.assertEqual(photo.call_count, 2)
        self.assertIn("电影甲", photo.call_args_list[0].args[2])
        self.assertIn("电影乙", photo.call_args_list[1].args[2])
        text.assert_not_called()


if __name__ == "__main__":
    unittest.main()
