"""Tests for the pure-port Emby reverse proxy (stdlib implementation)."""
from __future__ import annotations

import http.client
import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.request import Request, urlopen

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from share_organizer import emby_proxy  # noqa: E402
from share_organizer.config import (  # noqa: E402
    AppConfig, EmbyProxyConfig, config_from_dict, config_to_dict,
)


class UpstreamHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _send(self, code, body, extra=None):
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.startswith("/range"):
            body = b"0123456789"
            self.send_response(206)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Range", "bytes 2-5/10")
            self.send_header("Content-Length", "4")
            self.end_headers()
            self.wfile.write(body[2:6])
            return
        self._send(200, json.dumps({
            "path": self.path, "host": self.headers.get("Host"),
            "xff": self.headers.get("X-Forwarded-For"),
            "ua": self.headers.get("User-Agent"),
        }).encode())

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        self._send(200, json.dumps({
            "path": self.path, "echo": body.decode(),
        }).encode())


class TestParseUpstream(unittest.TestCase):
    def test_defaults_and_scheme(self):
        self.assertEqual(
            emby_proxy.parse_upstream("http://192.0.2.10:18096"),
            ("192.0.2.10", 18096, False, ""),
        )
        self.assertEqual(
            emby_proxy.parse_upstream("https://example.com"),
            ("example.com", 443, True, ""),
        )
        self.assertEqual(
            emby_proxy.parse_upstream("192.0.2.2:8096/base"),
            ("192.0.2.2", 8096, False, "/base"),
        )

    def test_empty_rejected(self):
        with self.assertRaises(ValueError):
            emby_proxy.parse_upstream("")


class TestProxyPassThrough(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.upstream = ThreadingHTTPServer(("127.0.0.1", 0), UpstreamHandler)
        cls.upstream_thread = threading.Thread(
            target=cls.upstream.serve_forever, daemon=True
        )
        cls.upstream_thread.start()
        url = "http://127.0.0.1:%d" % cls.upstream.server_address[1]
        cls.proxy, cls.proxy_thread = emby_proxy.start_proxy(
            url, host="127.0.0.1", port=0
        )
        cls.port = cls.proxy.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.proxy.shutdown()
        cls.upstream.shutdown()

    def _get(self, path, headers=None):
        req = Request("http://127.0.0.1:%d%s" % (self.port, path), headers=headers or {})
        with urlopen(req, timeout=5) as resp:
            return resp.status, resp.read(), dict(resp.headers)

    def test_get_preserves_path_query_and_headers(self):
        status, body, _ = self._get(
            "/System/Info/Public?foo=bar", headers={"User-Agent": "emby-test"}
        )
        self.assertEqual(status, 200)
        data = json.loads(body.decode())
        self.assertEqual(data["path"], "/System/Info/Public?foo=bar")
        self.assertEqual(data["ua"], "emby-test")
        self.assertTrue(data["xff"])

    def test_post_forwards_body(self):
        req = Request(
            "http://127.0.0.1:%d/Auth/Login" % self.port,
            data=b'{"username":"u"}',
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode())
        self.assertEqual(data["path"], "/Auth/Login")
        self.assertEqual(data["echo"], '{"username":"u"}')

    def test_range_is_streamed(self):
        status, body, headers = self._get("/range", headers={"Range": "bytes=2-5"})
        self.assertEqual(status, 206)
        self.assertEqual(body, b"2345")
        self.assertEqual(headers.get("Content-Range"), "bytes 2-5/10")


class TestWebSocketTunnel(unittest.TestCase):
    def test_upgrade_relays_both_directions(self):
        received = []

        class WsHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def do_GET(self):
                key = self.headers.get("Sec-WebSocket-Key", "")
                self.send_response(101, "Switching Protocols")
                self.send_header("Upgrade", "websocket")
                self.send_header("Connection", "Upgrade")
                self.send_header("Sec-WebSocket-Accept", key)
                self.end_headers()
                # Echo one raw frame back after upgrade.
                self.connection.sendall(b"PONG")

        upstream = ThreadingHTTPServer(("127.0.0.1", 0), WsHandler)
        threading.Thread(target=upstream.serve_forever, daemon=True).start()
        url = "http://127.0.0.1:%d" % upstream.server_address[1]
        proxy, _ = emby_proxy.start_proxy(url, host="127.0.0.1", port=0)
        port = proxy.server_address[1]

        try:
            sock = socket.create_connection(("127.0.0.1", port), timeout=5)
            sock.sendall(
                b"GET /embywebsocket?api_key=x HTTP/1.1\r\n"
                b"Host: example.com\r\n"
                b"Upgrade: websocket\r\n"
                b"Connection: Upgrade\r\n"
                b"Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n"
                b"Sec-WebSocket-Version: 13\r\n\r\n"
            )
            response = b""
            while b"\r\n\r\n" not in response:
                response += sock.recv(4096)
            head, sep, early = response.partition(b"\r\n\r\n")
            headers = head + sep
            self.assertIn(b"101 Switching Protocols", headers)
            self.assertIn(b"Upgrade: websocket", headers)
            # Send a raw payload and expect the upstream PONG echoed through.
            # The upstream may send PONG in the same packet as the handshake,
            # so keep any bytes read past the header delimiter.
            sock.sendall(b"PING")
            data = early
            deadline = time.time() + 2
            while b"PONG" not in data and time.time() < deadline:
                sock.settimeout(max(0.1, deadline - time.time()))
                data += sock.recv(64)
            self.assertIn(b"PONG", data)
            sock.close()
        finally:
            proxy.shutdown()
            upstream.shutdown()


class TestPlaybackResolution(unittest.TestCase):
    """The reverse proxy intercepts stream requests and 302s to a 115 URL."""

    def test_pick_media_path_selects_source(self):
        payload = {"Items": [{
            "Path": "http://ignored/A",
            "MediaSources": [
                {"Id": "AAA", "Path": "http://host/d/first"},
                {"Id": "BBB", "Path": "http://host/d/second"},
            ],
        }]}
        self.assertEqual(emby_proxy.pick_media_path(payload, "BBB"), "http://host/d/second")
        self.assertEqual(emby_proxy.pick_media_path(payload, ""), "http://host/d/first")
        self.assertEqual(emby_proxy.pick_media_path(payload, "MISS"), "http://host/d/first")
        self.assertEqual(emby_proxy.pick_media_path({}, ""), "")

    def test_pickcode_from_media_path(self):
        self.assertEqual(
            emby_proxy.pickcode_from_media_path(
                "http://172.17.0.1:19527/d/dcbg4sre3l9rhxyao?/PPBD-300.mp4"
            ),
            ("d", "dcbg4sre3l9rhxyao"),
        )
        self.assertEqual(
            emby_proxy.pickcode_from_media_path("/d/abc123.mkv"), ("d", "abc123")
        )
        self.assertEqual(
            emby_proxy.pickcode_from_media_path(
                "/s/share123_recv456_file789.mp4?/name"
            ),
            ("s", "share123_recv456_file789"),
        )
        self.assertEqual(emby_proxy.pickcode_from_media_path("/data/movie.mkv"), ("", ""))

    def _start_proxy(self, resolver):
        upstream = ThreadingHTTPServer(("127.0.0.1", 0), UpstreamHandler)
        threading.Thread(target=upstream.serve_forever, daemon=True).start()
        url = "http://127.0.0.1:%d" % upstream.server_address[1]
        proxy, _ = emby_proxy.start_proxy(
            url, host="127.0.0.1", port=0, stream_resolver=resolver
        )
        return upstream, proxy, proxy.server_address[1]

    def test_stream_is_302_with_player_ua(self):
        seen = []

        def resolver(item, source, api_key, ua):
            seen.append((item, source, api_key, ua))
            return "https://cdn.115.com/file?f=1"

        upstream, proxy, port = self._start_proxy(resolver)
        try:
            # Raw HTTP so the 302 is observed instead of being followed.
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request(
                "GET",
                "/emby/videos/202231/stream.mp4?api_key=KEY&Static=true&MediaSourceId=SOURCE",
                headers={"User-Agent": "PlayerUA/1.0"},
            )
            resp = conn.getresponse()
            resp.read()
            self.assertEqual(resp.status, 302)
            self.assertEqual(resp.getheader("Location"), "https://cdn.115.com/file?f=1")
            conn.close()
            self.assertEqual(
                seen, [("202231", "SOURCE", "KEY", "PlayerUA/1.0")]
            )
        finally:
            proxy.shutdown()
            upstream.shutdown()

    def test_resolver_none_falls_back_to_passthrough(self):
        upstream, proxy, port = self._start_proxy(lambda *a: None)
        try:
            status, body, _ = self._get_stream(port, "/emby/videos/1/stream.mp4?api_key=K")
            self.assertEqual(status, 200)  # upstream JSON, not a 302
            self.assertIn("path", json.loads(body.decode()))
        finally:
            proxy.shutdown()
            upstream.shutdown()

    def test_head_is_also_intercepted(self):
        # Players probe with HEAD; passing it through to Emby would also 500.
        seen = []

        def resolver(*args):
            seen.append(args)
            return "https://cdn.115.com/x"

        upstream, proxy, port = self._start_proxy(resolver)
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("HEAD", "/emby/videos/1/stream.mp4?api_key=K")
            resp = conn.getresponse()
            resp.read()
            self.assertEqual(resp.status, 302)
            conn.close()
            self.assertEqual(len(seen), 1)
        finally:
            proxy.shutdown()
            upstream.shutdown()

    @staticmethod
    def _get_stream(port, path):
        with urlopen("http://127.0.0.1:%d%s" % (port, path), timeout=5) as resp:
            return resp.status, resp.read(), dict(resp.headers)


class TestConfigSerialization(unittest.TestCase):
    def test_emby_proxy_roundtrip(self):
        cfg = AppConfig()
        cfg.emby_proxy.enabled = True
        cfg.emby_proxy.port = 9121
        cfg.emby_proxy.upstream = "http://example.com:8096"
        data = config_to_dict(cfg)
        self.assertEqual(data["emby_proxy"]["port"], 9121)
        restored = config_from_dict(data)
        self.assertTrue(restored.emby_proxy.enabled)
        self.assertEqual(restored.emby_proxy.port, 9121)
        self.assertEqual(restored.emby_proxy.upstream, "http://example.com:8096")


class TestMultipleProxyConfig(unittest.TestCase):
    def test_multiple_entries_roundtrip(self):
        cfg = AppConfig()
        cfg.emby_proxies = [
            EmbyProxyConfig(name="客厅", enabled=True, port=9121, upstream="http://a.lan:8096"),
            EmbyProxyConfig(name="卧室", enabled=True, port=9122, upstream="http://b.lan:8096"),
        ]
        data = config_to_dict(cfg)
        self.assertEqual(len(data["emby_proxies"]), 2)
        restored = config_from_dict(data)
        self.assertEqual(len(restored.emby_proxies), 2)
        self.assertEqual(restored.emby_proxies[1].port, 9122)
        self.assertEqual(restored.emby_proxy.upstream, "http://a.lan:8096")

    def test_legacy_single_entry_is_migrated(self):
        cfg = config_from_dict({
            "emby_proxy": {"enabled": True, "port": 9121, "upstream": "http://old.lan:8096"}
        })
        self.assertEqual(len(cfg.emby_proxies), 1)
        self.assertEqual(cfg.emby_proxies[0].upstream, "http://old.lan:8096")
        self.assertEqual(cfg.emby_proxy.port, 9121)

    def test_replace_playback_defaults_on_and_roundtrips(self):
        cfg = config_from_dict({
            "emby_proxies": [{"enabled": True, "port": 9121, "upstream": "http://a.lan:8096"}]
        })
        self.assertTrue(cfg.emby_proxies[0].replace_playback)
        cfg.emby_proxies[0].replace_playback = False
        restored = config_from_dict(config_to_dict(cfg))
        self.assertFalse(restored.emby_proxies[0].replace_playback)

    def test_api_key_per_proxy_and_legacy_global_migration(self):
        cfg = config_from_dict({
            "notify": {"emby_api_key": "legacy-key"},
            "emby_proxies": [
                {"enabled": True, "port": 9121, "upstream": "http://a.lan:8096",
                 "api_key": "own-key"},
                {"enabled": True, "port": 9122, "upstream": "http://b.lan:8096"},
            ],
        })
        self.assertEqual(cfg.emby_proxies[0].api_key, "own-key")
        self.assertEqual(cfg.emby_proxies[1].api_key, "legacy-key")
        self.assertNotIn("emby_api_key", config_to_dict(cfg)["notify"])
        self.assertEqual(config_to_dict(cfg)["emby_proxies"][0]["api_key"], "own-key")


class TestServeUsesDatabaseProxyConfig(unittest.TestCase):
    def test_restart_starts_every_web_saved_proxy(self):
        from types import SimpleNamespace
        from unittest import mock

        from share_organizer import web

        yaml_cfg = AppConfig()
        yaml_cfg.emby_proxy.enabled = True
        yaml_cfg.emby_proxy.upstream = "http://yaml.invalid:18096"
        db_cfg = AppConfig()
        db_cfg.emby_proxy = EmbyProxyConfig(
            name="客厅", enabled=True, port=9121, upstream="http://a.lan:8096"
        )
        db_cfg.emby_proxies = [
            db_cfg.emby_proxy,
            EmbyProxyConfig(name="卧室", enabled=True, port=9122, upstream="http://b.lan:8096"),
            EmbyProxyConfig(name="停用", enabled=False, port=9123, upstream="http://c.lan:8096"),
        ]
        fake_app = SimpleNamespace(
            config=db_cfg,
            auth=SimpleNamespace(initial_password=None),
            _logger=lambda: mock.Mock(),
        )
        server = mock.Mock()
        with mock.patch.object(web, "WebApp", return_value=fake_app), \
             mock.patch.object(web, "ThreadingHTTPServer", return_value=server), \
             mock.patch.object(emby_proxy, "start_proxy", return_value=(mock.Mock(), None)) as started:
            web.serve(mock.Mock(), yaml_cfg, "127.0.0.1", 0)
        self.assertEqual(started.call_count, 2)
        self.assertEqual([c.args[0] for c in started.call_args_list],
                         ["http://a.lan:8096", "http://b.lan:8096"])
        self.assertEqual([c.args[2] for c in started.call_args_list], [9121, 9122])


class CheckUpstreamHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path != "/emby/System/Info/Public":
            self.send_error(404)
            return
        body = json.dumps({
            "ServerName": "客厅 Emby", "Version": "4.8.11.0",
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class TestCheckUpstream(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), CheckUpstreamHandler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = "http://127.0.0.1:%d" % cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def test_public_info_and_direct_connection(self):
        from unittest import mock
        with mock.patch.dict(os.environ, {
            "HTTP_PROXY": "http://127.0.0.1:1",
            "HTTPS_PROXY": "http://127.0.0.1:1",
        }):
            result = emby_proxy.check_upstream(self.base + "/")
        self.assertTrue(result["ok"])
        self.assertEqual(result["name"], "客厅 Emby")
        self.assertEqual(result["version"], "4.8.11.0")
        self.assertGreaterEqual(result["latency_ms"], 0)

    def test_empty_and_unreachable(self):
        self.assertFalse(emby_proxy.check_upstream("")["ok"])
        self.assertFalse(emby_proxy.check_upstream("http://127.0.0.1:1")["ok"])

    def test_web_app_delegates_to_check_upstream(self):
        from unittest import mock
        from share_organizer import web
        with mock.patch.object(emby_proxy, "check_upstream", return_value={"ok": True}) as fn:
            result = web.WebApp.check_emby_proxy(mock.Mock(), {"upstream": " http://x "})
        self.assertEqual(result, {"ok": True})
        fn.assert_called_once_with("http://x")


if __name__ == "__main__":
    unittest.main()
