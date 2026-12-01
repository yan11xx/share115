"""Inbound Telegram: share links sent to the bot must start organize jobs."""
import json
import logging
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from share_organizer import tg_poller  # noqa: E402
from share_organizer.config import AppConfig  # noqa: E402


class FakeApp:
    def __init__(self):
        self.config = AppConfig()
        n = self.config.notify
        n.tg_bot_status = True
        n.tg_bot_control = True
        n.tg_bot_token = "123:abc"
        n.tg_bot_chat_id = "42"
        self.start_job = mock.Mock(return_value="job01")
        self.require_115_login = mock.Mock(return_value="")
        self._logger = mock.Mock(return_value=logging.getLogger("tg-test"))


def make_update(text, chat_id="42", chat_type="private"):
    return {
        "update_id": 1,
        "message": {
            "chat": {"id": chat_id, "type": chat_type},
            "text": text,
        },
    }


class FakeResponse:
    def __init__(self, payload):
        self.payload = json.dumps(payload).encode("utf-8")

    def read(self):
        return self.payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FakeOpener:
    def __init__(self, payload):
        self.response = FakeResponse(payload)
        self.url = ""

    def open(self, request, timeout=0):
        self.url = request.full_url
        return self.response


class TelegramPollerTest(unittest.TestCase):
    def setUp(self):
        self.app = FakeApp()
        self.sent = []

        def capture(cfg, text, **kwargs):
            self.sent.append(text)
            return {"ok": True, "message_id": 1}

        patcher = mock.patch.object(tg_poller.notify, "send_message", side_effect=capture)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_plain_share_link_starts_apply_job(self):
        link = "https://115.com/s/swftg3z33tk?password=1128"
        self.assertTrue(tg_poller.handle_update(self.app, make_update(link)))
        self.app.start_job.assert_called_once_with(
            apply=True, links=[link], force=False, password="", ignored=[],
            source="tg",
        )
        self.assertIn("job01", self.sent[0])

    def test_pasted_app_text_ignores_title_and_hints(self):
        text = (
            "20261128分享电影\n"
            "https://115.com/s/swftg3z33tk?password=1128\n"
            "访问码：1128\n"
            "复制这段内容，可在115生活App中直接打开！"
        )
        tg_poller.handle_update(self.app, make_update(text))
        kwargs = self.app.start_job.call_args.kwargs
        self.assertEqual(kwargs["links"], ["https://115.com/s/swftg3z33tk?password=1128"])
        self.assertEqual(len(kwargs["ignored"]), 2)
        self.assertIn("已忽略 2 行", self.sent[0])

    def test_preview_command_does_not_write_files(self):
        tg_poller.handle_update(self.app, make_update("/preview abc123"))
        self.assertFalse(self.app.start_job.call_args.kwargs["apply"])
        self.app.require_115_login.assert_not_called()

    def test_force_command_sets_force_flag(self):
        tg_poller.handle_update(self.app, make_update("/force abc123"))
        kwargs = self.app.start_job.call_args.kwargs
        self.assertTrue(kwargs["apply"])
        self.assertTrue(kwargs["force"])

    def test_password_is_extracted_for_bare_code(self):
        tg_poller.handle_update(self.app, make_update("abc123 提取码：1128"))
        self.assertEqual(self.app.start_job.call_args.kwargs["password"], "1128")
        self.assertEqual(self.app.start_job.call_args.kwargs["links"], ["abc123"])

    def test_help_command_replies_without_starting_job(self):
        self.assertFalse(tg_poller.handle_update(self.app, make_update("/start")))
        self.app.start_job.assert_not_called()
        self.assertIn("/preview", self.sent[0])

    def test_other_chat_group_and_disabled_switch_are_ignored(self):
        link = "https://115.com/s/swftg3z33tk?password=1128"
        tg_poller.handle_update(self.app, make_update(link, chat_id="999"))
        tg_poller.handle_update(self.app, make_update(link, chat_type="group"))
        self.app.config.notify.tg_bot_control = False
        tg_poller.handle_update(self.app, make_update(link))
        self.app.start_job.assert_not_called()
        self.assertEqual(self.sent, [])

    def test_login_gate_blocks_apply_job(self):
        self.app.require_115_login.return_value = "请先扫码授权"
        self.assertFalse(tg_poller.handle_update(self.app, make_update("abc123")))
        self.app.start_job.assert_not_called()
        self.assertIn("请先扫码授权", self.sent[0])

    def test_fetch_updates_uses_offset_and_scoped_opener(self):
        fake = FakeOpener({
            "ok": True,
            "result": [{"update_id": 8, "message": {"text": "abc123"}}],
        })
        with mock.patch.object(tg_poller.notify, "_opener", return_value=fake) as opener:
            updates = tg_poller.fetch_updates("123:abc", 5, self.app.config.proxy)
        self.assertEqual(len(updates), 1)
        self.assertIn("/getUpdates", fake.url)
        self.assertIn("offset=5", fake.url)
        opener.assert_called_once_with(self.app.config.proxy)

    def test_poll_loop_advances_offset(self):
        class Stop(Exception):
            pass

        offsets = []

        def fake_fetch(token, offset, proxy):
            offsets.append(offset)
            if len(offsets) == 1:
                return [make_update("abc123")]
            raise RuntimeError("stop polling")

        def sleeper(seconds):
            raise Stop()

        with mock.patch.object(tg_poller, "fetch_updates", side_effect=fake_fetch), \
                mock.patch.object(tg_poller, "handle_update", return_value=True):
            with self.assertRaises(Stop):
                tg_poller.poll_loop(self.app, sleep_fn=sleeper)
        self.assertEqual(offsets, [0, 2])

    def test_poll_loop_skips_api_when_disabled(self):
        class Stop(Exception):
            pass

        self.app.config.notify.tg_bot_control = False
        with mock.patch.object(tg_poller, "fetch_updates") as fetch, \
                self.assertRaises(Stop):
            tg_poller.poll_loop(self.app, sleep_fn=lambda seconds: (_ for _ in ()).throw(Stop()))
        fetch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
