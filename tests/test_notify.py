"""Telegram notification config and message construction."""
import json
import os
import sys
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from share_organizer import notify  # noqa: E402
from share_organizer.config import (  # noqa: E402
    NotifyConfig, ProxyConfig, config_from_dict, config_to_dict,
)


class FakeResponse:
    def __init__(self, payload):
        self._payload = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FakeOpener:
    def __init__(self, captured=None):
        self.captured = captured if captured is not None else {}

    def open(self, request, timeout=0):
        self.captured["url"] = request.full_url
        self.captured["body"] = json.loads(request.data.decode("utf-8"))
        self.captured["timeout"] = timeout
        return FakeResponse({"ok": True, "result": {"message_id": 7}})


class TestNotify(unittest.TestCase):
    def test_config_roundtrip(self):
        raw = {"notify": {
            "tg_bot_status": True,
            "tg_bot_token": "123:abc",
            "tg_bot_chat_id": "456",
            "tg_bot_control": True,
            "emby_notify_status": True,
            "emby_webhook_token": "webhook-token",
            "emby_events": ["play_start", "play_stop", "ingest"],
            "emby_ingest_window": 15,
        },
        "emby_proxies": [{
            "enabled": True, "port": 9121,
            "upstream": "http://192.0.2.1:8096", "api_key": "key123",
        }],
        }
        cfg = config_from_dict(raw)
        self.assertEqual(cfg.notify.tg_bot_token, "123:abc")
        self.assertEqual(cfg.notify.tg_bot_chat_id, "456")
        self.assertTrue(cfg.notify.tg_bot_status)
        self.assertTrue(cfg.notify.tg_bot_control)
        self.assertTrue(cfg.notify.emby_notify_status)
        self.assertEqual(cfg.notify.emby_webhook_token, "webhook-token")
        self.assertEqual(cfg.notify.emby_events, ["play_start", "play_stop", "ingest"])
        self.assertEqual(cfg.notify.emby_ingest_window, 15)
        self.assertEqual(config_to_dict(cfg)["notify"], raw["notify"])
        self.assertEqual(cfg.emby_proxies[0].api_key, "key123")
        self.assertEqual(config_to_dict(cfg)["emby_proxies"][0]["api_key"], "key123")

    def test_disabled_is_skipped(self):
        result = notify.send_message(NotifyConfig(), "hello")
        self.assertFalse(result["ok"])
        self.assertTrue(result["skipped"])

    def test_job_summary_counts_and_escapes(self):
        text = notify.job_summary_text(
            {"id": "job-1", "apply": True, "log": ["  错误：<bad>"]},
            {"total": 2, "success": 1, "failed": 1, "strm_created": 3},
        )
        self.assertIn("整理完成", text)
        self.assertIn("链接：2 条", text)
        self.assertIn("生成 strm：3", text)
        self.assertIn("&lt;bad&gt;", text)
        self.assertNotIn("<bad>", text)

    def test_emby_webhook_text(self):
        text = notify.emby_webhook_text({
            "Event": "item.added",
            "Item": {
                "Name": " pilot ", "SeriesName": "Test Show", "Type": "Episode",
                "SeasonNumber": 2, "IndexNumber": 3, "Path": "/data/<x>.mkv",
            },
            "Server": {"Name": "Emby"},
        })
        self.assertIn("Emby 入库通知", text)
        self.assertIn("Test Show S02E03", text)
        self.assertIn("&lt;x&gt;", text)
        self.assertNotIn("<x>", text)
        self.assertIsNone(notify.emby_webhook_text({"Event": "video.playback"}))

    def test_send_message_posts_json_directly(self):
        cfg = NotifyConfig(
            tg_bot_status=True, tg_bot_token="123:abc", tg_bot_chat_id="456"
        )
        captured = {}
        fake = FakeOpener(captured)

        with mock.patch.object(notify, "_opener", return_value=fake) as opener:
            os.environ["HTTPS_PROXY"] = "http://leak.invalid:3128"
            try:
                result = notify.send_message(cfg, "你好")
            finally:
                os.environ.pop("HTTPS_PROXY", None)
            opener.assert_called_once_with(None)
        self.assertTrue(result["ok"])
        self.assertEqual(result["message_id"], 7)
        self.assertTrue(captured["url"].startswith(notify.API_BASE + "/bot123:abc/"))
        self.assertEqual(captured["body"]["chat_id"], "456")
        self.assertEqual(captured["body"]["text"], "你好")
        self.assertEqual(captured["body"]["parse_mode"], "HTML")
        self.assertIn("timeout", captured)

    def test_send_message_uses_configured_proxy(self):
        cfg = NotifyConfig(
            tg_bot_status=True, tg_bot_token="123:abc", tg_bot_chat_id="456"
        )
        proxy = ProxyConfig(
            enabled=True, https_proxy="http://proxy.lan:3128", no_proxy="localhost"
        )
        with mock.patch.object(notify, "_opener", return_value=FakeOpener()) as opener:
            result = notify.send_message(cfg, "你好", proxy=proxy)
        opener.assert_called_once_with(proxy)
        self.assertTrue(result["ok"])

    def test_send_message_retries_transient_ssl_error(self):
        cfg = NotifyConfig(
            tg_bot_status=True, tg_bot_token="123:abc", tg_bot_chat_id="456"
        )
        calls = []

        class FlakyOpener:
            def open(self, request, timeout=0):
                calls.append(request.full_url)
                if len(calls) == 1:
                    raise OSError("SSL: UNEXPECTED_EOF_WHILE_READING")
                return FakeResponse({"ok": True, "result": {"message_id": 9}})

        with mock.patch.object(notify, "_opener", return_value=FlakyOpener()), \
             mock.patch.object(notify.time, "sleep"):
            result = notify.send_message(cfg, "你好")
        self.assertTrue(result["ok"])
        self.assertEqual(result["message_id"], 9)
        self.assertEqual(len(calls), 2)

    def test_send_message_returns_error_after_all_retries(self):
        cfg = NotifyConfig(
            tg_bot_status=True, tg_bot_token="123:abc", tg_bot_chat_id="456"
        )
        calls = []

        class AlwaysFail:
            def open(self, request, timeout=0):
                calls.append(1)
                raise OSError("SSL EOF")

        with mock.patch.object(notify, "_opener", return_value=AlwaysFail()), \
             mock.patch.object(notify.time, "sleep"):
            result = notify.send_message(cfg, "你好", retries=3)
        self.assertFalse(result["ok"])
        self.assertEqual(result["attempts"], 3)
        self.assertIn("SSL EOF", result["error"])
        self.assertEqual(len(calls), 3)

    def test_actual_opener_blocks_environment_proxy_when_disabled(self):
        with mock.patch.dict(os.environ, {"HTTPS_PROXY": "http://leak.invalid:3128"}):
            opener = notify._opener(ProxyConfig(enabled=False))
        active = [
            h.proxies for h in opener.handlers
            if isinstance(h, urllib.request.ProxyHandler) and getattr(h, "proxies", None)
        ]
        self.assertEqual(active, [])

    def test_actual_opener_uses_configured_https_proxy(self):
        opener = notify._opener(
            ProxyConfig(enabled=True, https_proxy="http://proxy.lan:3128")
        )
        proxies = [h for h in opener.handlers if isinstance(h, urllib.request.ProxyHandler)]
        self.assertEqual(proxies[0].proxies.get("https"), "http://proxy.lan:3128")


if __name__ == "__main__":
    unittest.main()
