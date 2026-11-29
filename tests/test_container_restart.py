"""Emby proxy tab and container restart endpoint."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock
from urllib.request import Request, urlopen

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from share_organizer import container  # noqa: E402
from share_organizer.config import AppConfig, ShareConfig  # noqa: E402
from share_organizer.db import RecordStore  # noqa: E402
from share_organizer.web import WebApp, make_handler  # noqa: E402

INDEX = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "share_organizer", "static", "index.html",
)


class TestRestartHelper(unittest.TestCase):
    def test_rejects_non_container_host(self):
        with mock.patch.object(container.os.path, "exists", return_value=False):
            result = container.restart_container()
        self.assertFalse(result["ok"])
        self.assertIn("docker restart", result["error"])

    def test_docker_api_when_socket_available(self):
        response = mock.Mock(status=204)
        response.read.return_value = b""
        conn = mock.Mock()
        conn.getresponse.return_value = response
        with mock.patch.object(container.os.path, "exists", return_value=True), \
             mock.patch.object(container, "_container_id", return_value="a" * 12), \
             mock.patch.object(container, "_UnixHTTPConnection", return_value=conn):
            result = container.restart_container()
        self.assertTrue(result["ok"])
        self.assertEqual(result["method"], "docker-api")
        self.assertIn("/restart?t=2", conn.request.call_args.args[1])

    def test_self_exit_fallback_in_container(self):
        called = threading.Event()

        def fake_exit(code):
            self.assertEqual(code, 0)
            called.set()

        with mock.patch.object(container, "_docker_restart", return_value=None), \
             mock.patch.object(container.os.path, "exists", return_value=True):
            result = container.restart_container(delay=0.01, exit_fn=fake_exit)
        self.assertTrue(result["ok"])
        self.assertEqual(result["method"], "process-exit")
        self.assertTrue(called.wait(2), "fallback exit was not invoked")


class TestRestartApiAndTab(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        cfg = AppConfig(
            db_path=os.path.join(self.tmp, "web.db"),
            dry_run=True,
            share=ShareConfig(local_path=os.path.join(self.tmp, "strm")),
        )
        cfg.recognize.mode = "none"
        self.store = RecordStore(cfg.db_path)
        self.app = WebApp(self.store, cfg)
        self.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), make_handler(self.app, require_auth=False)
        )
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.store.close()
        self.app.settings.close()
        self.app.auth.close()

    def _post(self, path, payload):
        req = Request(
            "http://127.0.0.1:%d%s" % (self.port, path),
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(req, timeout=5) as response:
            return response.status, json.loads(response.read().decode("utf-8"))

    def test_restart_endpoint(self):
        with mock.patch(
            "share_organizer.web.container.restart_container",
            return_value={"ok": True, "method": "docker-api", "message": "ok"},
        ) as patched:
            status, data = self._post("/api/container/restart", {})
        self.assertEqual(status, 200)
        self.assertEqual(data["method"], "docker-api")
        patched.assert_called_once()

    def test_emby_proxy_has_own_tab(self):
        with open(INDEX, encoding="utf-8") as handle:
            html = handle.read()
        self.assertIn('data-tab="embyproxy"', html)
        self.assertIn('id="panel-embyproxy"', html)
        self.assertIn('id="restartContainerBtn"', html)
        self.assertIn('restartContainer()', html)
        # proxy panel no longer owns the Emby card
        proxy_panel = html.split('id="panel-proxy"', 1)[1].split("<!-- Emby 反代 -->", 1)[0]
        self.assertNotIn("emby_proxy.enabled", proxy_panel)
        emby_panel = html.split('id="panel-embyproxy"', 1)[1].split("<!-- TMDB 设置 -->", 1)[0]
        self.assertIn('id="embyProxyList"', emby_panel)
        self.assertIn("addEmbyProxy()", emby_panel)
        self.assertIn("function collectEmbyProxies()", html)


if __name__ == "__main__":
    unittest.main()
