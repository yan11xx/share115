"""Emby webhook notifications: six event types and grouped ingest messages."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from share_organizer import notify, playback  # noqa: E402
from share_organizer.config import AppConfig, config_from_dict  # noqa: E402
from share_organizer.db import RecordStore  # noqa: E402
from share_organizer.web import WebApp  # noqa: E402


def episode_payload(event="library.new", episode=1, name="pilot", **extra):
    payload = {
        "Event": event,
        "Item": {
            "Name": name, "SeriesName": "Test Show", "Type": "Episode",
            "SeasonNumber": 1, "IndexNumber": episode,
            "ProductionYear": 2026, "Path": f"/data/<show>/E{episode}.mkv",
        },
        "Server": {"Name": "Emby"},
        "User": {"Name": "alice"},
        "Session": {
            "Client": "Emby Web", "DeviceName": "Chrome",
            "RemoteEndPoint": "192.0.2.10",
        },
    }
    payload.update(extra)
    return payload


class TestEmbyEventFormatting(unittest.TestCase):
    def test_event_aliases_cover_old_and_new_emby_names(self):
        expected = {
            "playback.start": notify.EMBY_PLAY_START,
            "playback.stop": notify.EMBY_PLAY_STOP,
            "library.new": notify.EMBY_INGEST,
            "item.added": notify.EMBY_INGEST,
            "library.deleted": notify.EMBY_DELETE,
            "item.deleted": notify.EMBY_DELETE,
            "user.authenticated": notify.EMBY_AUTH_OK,
            "user.authenticationfailed": notify.EMBY_AUTH_FAIL,
            "system.notificationtest": notify.EMBY_TEST,
        }
        for raw, key in expected.items():
            self.assertEqual(notify.emby_event_key({"Event": raw}), key, raw)
        self.assertIsNone(notify.emby_event_key({"Event": "playback.pause"}))

    def test_play_start_and_stop(self):
        start = notify.emby_event_text(episode_payload("playback.start"))
        self.assertIn("Emby 开始播放", start)
        self.assertIn("用户：alice", start)
        self.assertIn("设备：Chrome · Emby Web", start)
        self.assertIn("IP：192.0.2.10", start)
        self.assertIn("Test Show S01E01", start)

        stop = notify.emby_event_text(episode_payload(
            "playback.stop",
            PlaybackInfo={"PositionTicks": 500},
            Item={"Name": "pilot", "SeriesName": "Test Show", "Type": "Episode",
                  "SeasonNumber": 1, "IndexNumber": 1, "RunTimeTicks": 1000,
                  "Overview": "<great> show"},
        ))
        self.assertIn("Emby 停止播放", stop)
        self.assertIn("播放进度：50.00%", stop)
        self.assertIn("简介：&lt;great&gt; show", stop)
        self.assertNotIn("<great>", stop)

    def test_delete_and_auth_events(self):
        deleted = notify.emby_event_text(episode_payload("library.deleted"))
        self.assertIn("Emby 媒体删除", deleted)
        self.assertIn("Test Show S01E01", deleted)

        ok = notify.emby_event_text({
            "Event": "user.authenticated",
            "User": {"Name": "alice"},
            "Session": {"Client": "Emby Web", "RemoteEndPoint": "192.0.2.11"},
            "Server": {"Name": "Emby"},
        })
        self.assertIn("Emby 用户认证成功", ok)
        self.assertIn("IP：192.0.2.11", ok)

        failed = notify.emby_event_text({
            "Event": "user.authenticationfailed",
            "UserName": "bob", "IP": "192.0.2.12",
        })
        self.assertIn("Emby 用户认证失败", failed)
        self.assertIn("用户：bob", failed)
        self.assertIn("IP：192.0.2.12", failed)

    def test_ingest_events_group_episodes_of_same_season(self):
        items = [
            notify.emby_ingest_item(episode_payload(episode=n, name=f"E{n}"))
            for n in (1, 2, 3)
        ]
        self.assertTrue(all(items))
        text = notify.emby_ingest_text(items)
        self.assertIn("Emby 入库通知", text)
        self.assertIn("Test Show S01 新增 3 集", text)
        for n in (1, 2, 3):
            self.assertIn(f"E{n:02d}", text)
        self.assertIn("共 3 项", text)

    def test_ingest_keeps_movies_and_other_shows_separate(self):
        items = [
            notify.emby_ingest_item(episode_payload(episode=1)),
            notify.emby_ingest_item({
                "Event": "library.new",
                "Item": {"Name": "A Movie", "Type": "Movie", "ProductionYear": 2025},
            }),
        ]
        text = notify.emby_ingest_text(items)
        self.assertIn("标题：Test Show S01E01 · pilot", text)
        self.assertIn("标题：A Movie", text)
        self.assertIn("年份：2025", text)

    def test_legacy_single_ingest_helper_still_works(self):
        text = notify.emby_webhook_text(episode_payload("item.added"))
        self.assertIn("Emby 入库通知", text)
        self.assertIn("Test Show S01E01", text)
        self.assertIn("&lt;show&gt;", text)
        self.assertNotIn("<show>", text)
        self.assertIsNone(notify.emby_webhook_text({"Event": "video.playback"}))

    def test_default_event_config_enables_every_requested_event(self):
        cfg = config_from_dict({})
        self.assertEqual(
            cfg.notify.emby_events,
            ["play_start", "play_stop", "ingest", "delete", "auth_ok", "auth_fail"],
        )
        self.assertEqual(cfg.notify.emby_ingest_window, 10)
        filtered = config_from_dict({"notify": {"emby_events": ["ingest", "bogus"]}})
        self.assertEqual(filtered.notify.emby_events, ["ingest"])
        self.assertEqual(
            config_from_dict({"notify": {"emby_events": []}}).notify.emby_events, []
        )


class TestEmbyWebhookDispatch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        cfg = AppConfig(db_path=os.path.join(self.tmp, "webhook.db"))
        cfg.notify.tg_bot_status = True
        cfg.notify.tg_bot_token = "123:abc"
        cfg.notify.tg_bot_chat_id = "456"
        cfg.notify.emby_notify_status = True
        cfg.notify.emby_webhook_token = "token123"
        self.store = RecordStore(cfg.db_path)
        self.app = WebApp(self.store, cfg)
        self.timers = []

    def tearDown(self):
        for timer in self.timers:
            timer.cancel()
        self.app.settings.close()
        self.store.close()

    def _track_timer(self):
        original = self.app.queue_emby_ingest

        def wrapped(item):
            result = original(item)
            timer = self.app._ingest_timer
            if timer is not None and timer not in self.timers:
                self.timers.append(timer)
            return result

        return mock.patch.object(self.app, "queue_emby_ingest", side_effect=wrapped)

    def test_invalid_token_is_rejected(self):
        with mock.patch.object(notify, "send_message") as send:
            result = self.app.handle_emby_webhook("wrong", episode_payload())
        self.assertFalse(result["ok"])
        send.assert_not_called()

    def test_playback_event_is_sent_immediately(self):
        with mock.patch.object(
            notify, "send_message", return_value={"ok": True, "message_id": 1}
        ) as send:
            result = self.app.handle_emby_webhook(
                "token123", episode_payload("playback.start")
            )
        self.assertTrue(result["notified"])
        self.assertEqual(result["event"], notify.EMBY_PLAY_START)
        self.assertIn("开始播放剧集", send.call_args.args[1])

    def test_unselected_event_is_skipped(self):
        self.app.config.notify.emby_events = ["ingest", "delete"]
        with mock.patch.object(notify, "send_message") as send:
            result = self.app.handle_emby_webhook(
                "token123", episode_payload("user.authenticated")
            )
        self.assertTrue(result["ok"])
        self.assertTrue(result["skipped"])
        send.assert_not_called()

    def test_no_events_selected_skips_everything(self):
        self.app.config.notify.emby_events = []
        with mock.patch.object(notify, "send_message") as send:
            result = self.app.handle_emby_webhook(
                "token123", episode_payload("library.new")
            )
        self.assertTrue(result["ok"])
        self.assertTrue(result["skipped"])
        self.assertEqual(self.app._ingest_items, [])
        send.assert_not_called()

    def test_ingest_waits_for_quiet_window_and_groups_episodes(self):
        self.app.config.notify.emby_ingest_window = 10
        with self._track_timer(), mock.patch.object(
            notify, "send_message", return_value={"ok": True, "message_id": 2}
        ) as send:
            first = self.app.handle_emby_webhook(
                "token123", episode_payload(episode=1, name="one")
            )
            second = self.app.handle_emby_webhook(
                "token123", episode_payload(episode=2, name="two")
            )
            self.assertFalse(first["notified"])
            self.assertFalse(second["notified"])
            send.assert_not_called()
            self.app._flush_emby_ingest()
        self.assertEqual(send.call_count, 1)
        self.assertIn("集数：S01 E01-E02，共 2 集", send.call_args.args[1])
        self.assertEqual(self.app._ingest_items, [])

    def test_zero_window_flushes_immediately(self):
        self.app.config.notify.emby_ingest_window = 0
        with mock.patch.object(
            notify, "send_message", return_value={"ok": True, "message_id": 3}
        ) as send:
            result = self.app.handle_emby_webhook("token123", episode_payload())
        self.assertFalse(result["notified"])  # ingest is acknowledged, then sent
        self.assertEqual(send.call_count, 1)
        self.assertIn("入库成功", send.call_args.args[1])

    def test_webhook_test_event_is_sent_without_event_filter(self):
        self.app.config.notify.emby_events = []
        with mock.patch.object(
            notify, "send_message", return_value={"ok": True, "message_id": 4}
        ) as send:
            result = self.app.handle_emby_webhook("token123", {
                "Event": "system.notificationtest", "Server": {"Name": "Emby"},
            })
        self.assertTrue(result["notified"])
        self.assertIn("Emby Webhook 测试", send.call_args.args[1])


class FakeJsonResponse:
    def read(self):
        return json.dumps({"ok": True, "result": {"message_id": 1}}).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FakeImageResponse:
    def __init__(self, data=b"JPEG", content_type="image/jpeg"):
        self.headers = {"Content-Type": content_type}
        self._data = data

    def read(self, size=-1):
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class CapturingOpener:
    def __init__(self, response):
        self.response = response
        self.captured = []

    def open(self, request, timeout=0):
        self.captured.append(request)
        return self.response


class TestEmbyPhotoNotifications(unittest.TestCase):
    def test_send_photo_posts_multipart_with_caption(self):
        cfg = config_from_dict({"notify": {
            "tg_bot_status": True, "tg_bot_token": "123:abc",
            "tg_bot_chat_id": "456",
        }}).notify
        opener = CapturingOpener(FakeJsonResponse())
        with mock.patch.object(notify, "_opener", return_value=opener):
            result = notify.send_photo(cfg, b"JPEG", "<b>开始播放剧集</b>")
        self.assertTrue(result["ok"])
        request = opener.captured[0]
        self.assertIn("/sendPhoto", request.full_url)
        self.assertIn("multipart/form-data", request.headers["Content-type"])
        body = request.data
        self.assertIn(b"chat_id", body)
        self.assertIn("<b>开始播放剧集</b>".encode("utf-8"), body)
        self.assertIn(b"JPEG", body)

    def test_fetch_image_uses_backdrop_tag_and_direct_connection(self):
        opener = CapturingOpener(FakeImageResponse())
        with mock.patch.object(notify, "_opener", return_value=opener) as factory:
            data = notify.fetch_emby_image({
                "Item": {
                    "Id": "item1", "BackdropImageTags": ["TAG1"],
                    "ImageTags": {"Primary": "TAG2"},
                }
            }, "http://192.0.2.1:8096/", "KEY")
        self.assertEqual(data, b"JPEG")
        factory.assert_called_once_with(None)
        url = opener.captured[0].full_url
        self.assertIn("/emby/Items/item1/Images/Backdrop", url)
        self.assertIn("tag=TAG1", url)
        self.assertIn("api_key=KEY", url)

    def test_play_caption_matches_reference_layout(self):
        payload = episode_payload(
            "playback.start", episode=1, name="铜郎中跟急惊风",
            PlaybackInfo={"PositionTicks": 1348},
        )
        payload["Item"]["RunTimeTicks"] = 10000
        payload["Item"]["Overview"] = "在家里滑轮滑的大雄被妈妈赶到街上去玩。"
        caption = notify.emby_play_caption(payload)
        self.assertIn("<b>开始播放剧集 Test Show S1E1 铜郎中跟急惊风</b>", caption)
        self.assertIn("用户：alice", caption)
        self.assertIn("设备：Emby Web Chrome", caption)
        self.assertIn("IP地址：192.0.2.10 本地局域网", caption)
        self.assertIn("进度：13.48%", caption)
        self.assertIn("剧情：在家里滑轮滑的大雄", caption)
        self.assertTrue(caption.endswith("时间：" + caption.split("时间：")[-1]))
        stopped = notify.emby_play_caption(payload, stopped=True)
        self.assertIn("停止播放剧集", stopped)

    def test_ingest_caption_matches_reference_layout(self):
        payloads = []
        for n in (169, 170, 171):
            item_payload = episode_payload(episode=n)
            item_payload["Item"]["Overview"] = "改编自同名小说。"
            payloads.append(item_payload)
        items = [notify.emby_ingest_item(p) for p in payloads]
        caption = notify.emby_ingest_caption(items)
        self.assertIn("<b>Test Show (2026) 入库成功</b>", caption)
        self.assertIn("集数：S01 E169-E171，共 3 集", caption)
        self.assertIn("剧情：改编自同名小说。", caption)
        self.assertIn("时间：", caption)

    def test_webhook_sends_photo_then_falls_back_to_text(self):
        tmp = tempfile.mkdtemp()
        cfg = AppConfig(db_path=os.path.join(tmp, "photo.db"))
        cfg.notify.tg_bot_status = True
        cfg.notify.tg_bot_token = "123:abc"
        cfg.notify.tg_bot_chat_id = "456"
        cfg.notify.emby_notify_status = True
        cfg.notify.emby_webhook_token = "token123"
        from share_organizer.config import EmbyProxyConfig
        cfg.emby_proxies = [
            EmbyProxyConfig(enabled=True, port=9121, upstream="http://192.0.2.1:8096")
        ]
        store = RecordStore(cfg.db_path)
        app = WebApp(store, cfg)
        try:
            payload = episode_payload("playback.start")
            with mock.patch.object(notify, "fetch_emby_image", return_value=b"IMG"), \
                 mock.patch.object(notify, "send_photo", return_value={"ok": True}) as photo, \
                 mock.patch.object(notify, "send_message") as text:
                result = app.handle_emby_webhook("token123", payload)
            self.assertTrue(result["notified"])
            self.assertEqual(photo.call_count, 1)
            text.assert_not_called()
            self.assertIn("开始播放剧集", photo.call_args.args[2])

            with mock.patch.object(notify, "fetch_emby_image", return_value=None), \
                 mock.patch.object(notify, "send_photo") as photo, \
                 mock.patch.object(notify, "send_message", return_value={"ok": True}) as text:
                result = app.handle_emby_webhook("token123", payload)
            self.assertTrue(result["notified"])
            photo.assert_not_called()
            self.assertIn("开始播放剧集", text.call_args.args[1])
        finally:
            app.settings.close()
            store.close()

    def test_photo_uses_source_ip_to_pick_exact_upstream(self):
        tmp = tempfile.mkdtemp()
        cfg = AppConfig(db_path=os.path.join(tmp, "photo2.db"))
        cfg.notify.tg_bot_status = True
        cfg.notify.tg_bot_token = "123:abc"
        cfg.notify.tg_bot_chat_id = "456"
        cfg.notify.emby_notify_status = True
        cfg.notify.emby_webhook_token = "token123"
        from share_organizer.config import EmbyProxyConfig
        cfg.emby_proxies = [
            EmbyProxyConfig(enabled=True, port=9121, upstream="http://192.0.2.1:8096"),
            EmbyProxyConfig(enabled=True, port=9122, upstream="http://192.0.2.2:8096"),
        ]
        store = RecordStore(cfg.db_path)
        app = WebApp(store, cfg)
        try:
            payload = episode_payload("playback.start")
            tried = []

            def fetch(_payload, base, key=""):
                tried.append((base, key))
                return b"IMG"

            # Webhook from the 2nd Emby: only that upstream is used.
            with mock.patch.object(notify, "fetch_emby_image", side_effect=fetch), \
                 mock.patch.object(notify, "send_photo", return_value={"ok": True}) as photo:
                result = app.handle_emby_webhook(
                    "token123", payload, source_ip="192.0.2.2"
                )
            self.assertTrue(result["notified"])
            self.assertEqual(tried, [("http://192.0.2.2:8096", "")])
            self.assertEqual(photo.call_count, 1)

            # API Key comes from that Emby's proxy entry, not a global notify field.
            tried.clear()
            cfg.emby_proxies[1].api_key = "key-2"
            with mock.patch.object(notify, "fetch_emby_image", side_effect=fetch), \
                 mock.patch.object(notify, "send_photo", return_value={"ok": True}):
                app.handle_emby_webhook(
                    "token123", payload, source_ip="192.0.2.2"
                )
            self.assertEqual(tried, [("http://192.0.2.2:8096", "key-2")])
        finally:
            app.settings.close()
            store.close()

    def test_photo_shared_ip_different_ports_uses_server_id(self):
        """桥接/NAT 下多个上游同 IP 不同端口，不能用来源 IP 猜第一个。"""
        tmp = tempfile.mkdtemp()
        cfg = AppConfig(db_path=os.path.join(tmp, "photo_shared_ip.db"))
        cfg.notify.tg_bot_status = True
        cfg.notify.tg_bot_token = "123:abc"
        cfg.notify.tg_bot_chat_id = "456"
        cfg.notify.emby_notify_status = True
        cfg.notify.emby_webhook_token = "token123"
        from share_organizer.config import EmbyProxyConfig
        cfg.emby_proxies = [
            EmbyProxyConfig(enabled=True, port=9121, upstream="http://192.0.2.1:8091"),
            EmbyProxyConfig(enabled=True, port=9122, upstream="http://192.0.2.1:8092"),
        ]
        store = RecordStore(cfg.db_path)
        app = WebApp(store, cfg)
        try:
            payload = episode_payload("playback.start")
            payload["Server"] = {"Id": "srv-second"}
            tried = []

            def fetch(_payload, base, _key=""):
                tried.append(base)
                return b"IMG"

            with mock.patch.object(app, "_emby_server_id_map",
                                   return_value={"srv-second": "http://192.0.2.1:8092"}), \
                 mock.patch.object(notify, "fetch_emby_image", side_effect=fetch), \
                 mock.patch.object(notify, "send_photo", return_value={"ok": True}):
                app.handle_emby_webhook("token123", payload, source_ip="192.0.2.1")
            self.assertEqual(tried, ["http://192.0.2.1:8092"])

            # 同 IP 且没有 Server.Id 时宁可回退纯文本，也不猜第一个上游。
            tried.clear()
            payload.pop("Server", None)
            with mock.patch.object(app, "_emby_server_id_map", return_value={}), \
                 mock.patch.object(notify, "fetch_emby_image", side_effect=fetch) as fetch_mock, \
                 mock.patch.object(notify, "send_photo") as photo, \
                 mock.patch.object(notify, "send_message", return_value={"ok": True}) as text:
                result = app.handle_emby_webhook(
                    "token123", payload, source_ip="192.0.2.1"
                )
            self.assertTrue(result["notified"])
            fetch_mock.assert_not_called()
            photo.assert_not_called()
            self.assertEqual(text.call_count, 1)
        finally:
            app.settings.close()
            store.close()

    def test_photo_uses_server_id_map_when_source_ip_unknown(self):
        tmp = tempfile.mkdtemp()
        cfg = AppConfig(db_path=os.path.join(tmp, "photo3.db"))
        cfg.notify.tg_bot_status = True
        cfg.notify.tg_bot_token = "123:abc"
        cfg.notify.tg_bot_chat_id = "456"
        cfg.notify.emby_notify_status = True
        cfg.notify.emby_webhook_token = "token123"
        from share_organizer.config import EmbyProxyConfig
        cfg.emby_proxies = [
            EmbyProxyConfig(enabled=True, port=9121, upstream="http://192.0.2.1:8096"),
            EmbyProxyConfig(enabled=True, port=9122, upstream="http://192.0.2.2:8096"),
        ]
        store = RecordStore(cfg.db_path)
        app = WebApp(store, cfg)
        try:
            payload = episode_payload("playback.start")
            payload["Server"] = {"Id": "srv-151"}
            tried = []

            def fetch(_payload, base, _key=""):
                tried.append(base)
                return b"IMG"

            with mock.patch.object(app, "_emby_server_id_map",
                                   return_value={"srv-151": "http://192.0.2.2:8096"}), \
                 mock.patch.object(notify, "fetch_emby_image", side_effect=fetch), \
                 mock.patch.object(notify, "send_photo", return_value={"ok": True}):
                app.handle_emby_webhook("token123", payload, source_ip="")
            self.assertEqual(tried, ["http://192.0.2.2:8096"])
        finally:
            app.settings.close()
            store.close()

    def test_photo_no_signal_with_multiple_upstreams_falls_back_to_text(self):
        tmp = tempfile.mkdtemp()
        cfg = AppConfig(db_path=os.path.join(tmp, "photo4.db"))
        cfg.notify.tg_bot_status = True
        cfg.notify.tg_bot_token = "123:abc"
        cfg.notify.tg_bot_chat_id = "456"
        cfg.notify.emby_notify_status = True
        cfg.notify.emby_webhook_token = "token123"
        from share_organizer.config import EmbyProxyConfig
        cfg.emby_proxies = [
            EmbyProxyConfig(enabled=True, port=9121, upstream="http://192.0.2.1:8096"),
            EmbyProxyConfig(enabled=True, port=9122, upstream="http://192.0.2.2:8096"),
        ]
        store = RecordStore(cfg.db_path)
        app = WebApp(store, cfg)
        try:
            payload = episode_payload("playback.start")
            with mock.patch.object(app, "_emby_server_id_map", return_value={}), \
                 mock.patch.object(notify, "fetch_emby_image") as fetch, \
                 mock.patch.object(notify, "send_photo") as photo, \
                 mock.patch.object(notify, "send_message", return_value={"ok": True}) as text:
                result = app.handle_emby_webhook("token123", payload, source_ip="")
            self.assertTrue(result["notified"])
            fetch.assert_not_called()
            photo.assert_not_called()
            self.assertEqual(text.call_count, 1)
        finally:
            app.settings.close()
            store.close()


class FakeBodyResponse:
    def __init__(self, body):
        self._body = json.dumps(body, ensure_ascii=False).encode("utf-8")

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class TestIpLocation(unittest.TestCase):
    def setUp(self):
        notify._IP_LOCATION_CACHE.clear()

    def test_lan_ip_is_labelled_without_lookup(self):
        opener = CapturingOpener(FakeBodyResponse({}))
        with mock.patch.object(notify, "_opener", return_value=opener) as factory:
            self.assertEqual(notify._ip_display("192.168.50.18"), "192.168.50.18 本地局域网")
            self.assertEqual(notify._ip_display("127.0.0.1"), "127.0.0.1 本地局域网")
            self.assertEqual(notify._ip_display("10.8.0.3"), "10.8.0.3 本地局域网")
            factory.assert_not_called()
        self.assertEqual(opener.captured, [])

    def test_public_ip_uses_pconline_and_caches(self):
        body = {"pro": "浙江省", "city": "杭州市", "addr": "浙江省杭州市 电信"}
        opener = CapturingOpener(FakeBodyResponse(body))
        with mock.patch.object(notify, "_opener", return_value=opener) as factory:
            self.assertEqual(
                notify._ip_display("1.2.3.4"), "1.2.3.4 浙江省杭州市 电信"
            )
            self.assertEqual(notify._ip_display("1.2.3.4"), "1.2.3.4 浙江省杭州市 电信")
            factory.assert_called_once_with(None)
        self.assertEqual(len(opener.captured), 1)
        self.assertIn("whois.pconline.com.cn", opener.captured[0].full_url)

    def test_public_ip_falls_back_to_baidu_then_ip9(self):
        opener = CapturingOpener(FakeBodyResponse({
            "data": [{"location": "广东省深圳市 联通"}]
        }))
        with mock.patch.object(notify, "_opener", return_value=opener) as factory, \
             mock.patch.object(notify, "_ip_lookup", side_effect=[
                 {"err": "no data"},
                 {"data": [{"location": "广东省深圳市 联通"}]},
             ]):
            label = notify._ip_location("8.8.8.8")
            self.assertEqual(label, "广东省深圳市 联通")
            self.assertEqual(factory.call_count, 0)
        self.assertEqual(notify._ip_location("8.8.8.8"), "广东省深圳市 联通")

    def test_ip9_provider_parses_country_prov_city_isp(self):
        with mock.patch.object(notify, "_ip_lookup", side_effect=[
            {}, {}, {"ret": 200, "data": {
                "country": "中国", "prov": "北京", "city": "北京", "isp": "中国移动"
            }}
        ]):
            self.assertEqual(notify._ip_location("9.9.9.9"), "中国 北京 中国移动")

    def test_failed_lookup_shows_plain_ip(self):
        with mock.patch.object(notify, "_ip_lookup", return_value=None):
            self.assertEqual(notify._ip_display("5.6.7.8"), "5.6.7.8")
        self.assertNotIn("5.6.7.8", notify._IP_LOCATION_CACHE)

    def test_port_is_stripped_and_caption_uses_location(self):
        payload = episode_payload(
            "playback.start",
            Session={"Client": "Emby Web", "DeviceName": "Chrome",
                     "RemoteEndPoint": "1.2.3.4:12345"},
        )
        with mock.patch.object(notify, "_ip_lookup", return_value={
            "addr": "浙江省杭州市 电信"
        }):
            caption = notify.emby_play_caption(payload)
        self.assertIn("IP地址：1.2.3.4 浙江省杭州市 电信", caption)
        self.assertNotIn("12345", caption)

    def test_gbk_response_is_decoded_correctly(self):
        class GbkResponse:
            def __init__(self, raw):
                self._raw = raw

            def read(self):
                return self._raw

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        raw = json.dumps({"addr": "江苏省南京市 电信"}, ensure_ascii=False).encode("gbk")
        opener = CapturingOpener(GbkResponse(raw))
        with mock.patch.object(notify, "_opener", return_value=opener):
            self.assertEqual(notify._ip_location("114.114.114.114"), "江苏省南京市 电信")

    def test_non_ip_hostname_is_not_looked_up(self):
        opener = CapturingOpener(FakeBodyResponse({}))
        with mock.patch.object(notify, "_opener", return_value=opener):
            self.assertEqual(notify._ip_display("client.example"), "client.example")
            self.assertEqual(opener.captured, [])


class TestWebResolveEmbyStream(unittest.TestCase):
    """web.resolve_emby_stream: Emby Path -> 115 URL, using the player UA."""

    def _app(self):
        app = WebApp.__new__(WebApp)
        app.config = config_from_dict({
            "share": {"cookie": "UID=1; CID=c; SEID=s"}
        })
        app.log = mock.Mock()
        return app

    @staticmethod
    def _fake_open(payload):
        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps(payload).encode("utf-8")
        return Resp()

    def test_resolves_d_pickcode_with_player_ua(self):
        app = self._app()
        payload = {"Items": [{"MediaSources": [{
            "Id": "SRC1",
            "Path": "http://172.17.0.1:19527/d/pick123?/NAME.mp4",
        }]}]}
        with mock.patch("share_organizer.web.urllib.request.build_opener") as opener, \
             mock.patch("share_organizer.web.playback.resolve_route",
                        return_value=playback.Resolved(
                            url="https://cdn/115", state=playback.PLAYABLE)) as resolve:
            opener.return_value.open.return_value = self._fake_open(payload)
            url = app.resolve_emby_stream(
                "http://emby.lan:8096", "202231", "SRC1", "KEY", "PlayerUA/3"
            )
        self.assertEqual(url, "https://cdn/115")
        self.assertEqual(resolve.call_args.args[1:], ("d", "pick123"))
        self.assertEqual(resolve.call_args.kwargs["user_agent"], "PlayerUA/3")

    def test_non_strm_path_is_ignored(self):
        app = self._app()
        payload = {"Items": [{"MediaSources": [{"Id": "S", "Path": "/data/movie.mkv"}]}]}
        with mock.patch("share_organizer.web.urllib.request.build_opener") as opener:
            opener.return_value.open.return_value = self._fake_open(payload)
            self.assertIsNone(app.resolve_emby_stream(
                "http://emby.lan:8096", "1", "S", "KEY", "UA"
            ))

    def test_api_failure_returns_none(self):
        app = self._app()
        with mock.patch("share_organizer.web.urllib.request.build_opener") as opener:
            opener.return_value.open.side_effect = OSError("boom")
            self.assertIsNone(app.resolve_emby_stream(
                "http://emby.lan:8096", "1", "S", "KEY", "UA"
            ))


if __name__ == "__main__":
    unittest.main()
