"""Persistent application log and its web endpoints."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.request import urlopen

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from share_organizer import app_log  # noqa: E402
from share_organizer.config import AppConfig  # noqa: E402
from share_organizer.db import RecordStore  # noqa: E402
from share_organizer.web import WebApp, make_handler  # noqa: E402


class TestAppLog(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.logger = app_log.logger_for(self.tmp)
        self.logger.info("日志模块启动：%s", "marker-alpha")
        self.logger.warning("代理异常：%s", "marker-beta")
        self.logger.error("任务失败：%s", "marker-gamma")

    def tearDown(self):
        app_log.close_logger(self.tmp)

    def test_log_file_and_filters(self):
        path = app_log.log_path(self.tmp)
        self.assertTrue(os.path.isfile(path))
        result = app_log.read_logs(path)
        self.assertEqual(result["total"], 3)
        self.assertIn("marker-alpha", result["items"][0])

        errors = app_log.read_logs(path, level="ERROR")
        self.assertEqual(errors["total"], 1)
        self.assertIn("marker-gamma", errors["items"][0])

        found = app_log.read_logs(path, keyword="代理异常")
        self.assertEqual(found["total"], 1)
        self.assertIn("marker-beta", found["items"][0])

        limited = app_log.read_logs(path, limit=1)
        self.assertEqual(len(limited["items"]), 1)
        self.assertEqual(limited["total"], 3)

    def test_log_api_and_page(self):
        config = AppConfig(db_path=os.path.join(self.tmp, "log.db"))
        config.recognize.mode = "none"
        store = RecordStore(config.db_path)
        web = WebApp(store, config)
        web.log.info("页面测试标记：marker-delta")
        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(web, require_auth=False))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = "http://127.0.0.1:%d" % server.server_address[1]
            with urlopen(base + "/api/logs?keyword=marker-delta", timeout=5) as response:
                data = json.loads(response.read().decode("utf-8"))
            self.assertEqual(data["total"], 1)
            self.assertIn("marker-delta", data["items"][0])

            with urlopen(base + "/api/logs/download", timeout=5) as response:
                body = response.read().decode("utf-8")
            self.assertIn("marker-delta", body)

            with urlopen(base + "/", timeout=5) as response:
                page = response.read().decode("utf-8")
            for needle in ("panel-logs", "logView", "logAutoRefresh", "downloadLog", "api/logs"):
                self.assertIn(needle, page)
        finally:
            server.shutdown()
            server.server_close()
            web.settings.close()
            store.close()
            app_log.close_logger(self.tmp)


if __name__ == "__main__":
    unittest.main()
