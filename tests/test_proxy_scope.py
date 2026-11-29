"""Proxy must be scoped to TMDB only; never leak into process env / 115 paths."""
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from share_organizer.config import ProxyConfig  # noqa: E402
from share_organizer.tmdb import build_opener  # noqa: E402


class TestProxyScope(unittest.TestCase):
    def setUp(self):
        self._saved = {k: v for k, v in os.environ.items() if "proxy" in k.lower()}

    def tearDown(self):
        for k in [k for k in os.environ if "proxy" in k.lower()]:
            del os.environ[k]
        os.environ.update(self._saved)

    def test_disabled_ignores_process_proxy(self):
        """A disabled proxy must not inherit process HTTP_PROXY/HTTPS_PROXY."""
        os.environ["HTTP_PROXY"] = "http://leak.invalid:3128"
        os.environ["HTTPS_PROXY"] = "http://leak.invalid:3128"
        cfg = ProxyConfig(enabled=False)
        opener = build_opener(cfg)
        # No handler may carry a non-empty proxy map (env proxy must not leak).
        for h in opener.handlers:
            proxies = dict(getattr(h, "proxies", {}) or {})
            for value in proxies.values():
                self.assertNotIn("leak.invalid", value,
                                 "disabled proxy must not inherit process HTTP_PROXY")

    def test_enabled_does_not_mutate_environ(self):
        """no_proxy must be scoped to the opener, not os.environ.setdefault."""
        before = dict(os.environ)
        cfg = ProxyConfig(
            enabled=True,
            http_proxy="http://proxy.lan:8080",
            https_proxy="http://proxy.lan:8080",
            no_proxy="localhost,127.0.0.1,.internal.lan",
        )
        build_opener(cfg)
        self.assertEqual(before, os.environ, "build_opener must not touch os.environ")

    def test_enabled_uses_web_proxy_values(self):
        cfg = ProxyConfig(
            enabled=True,
            http_proxy="http://proxy.lan:8080",
            https_proxy="https://proxy.lan:8443",
        )
        opener = build_opener(cfg)
        proxies = {}
        for h in opener.handlers:
            if hasattr(h, "proxies") and h.proxies:
                proxies.update(h.proxies)
        self.assertEqual(proxies.get("http"), "http://proxy.lan:8080")
        self.assertEqual(proxies.get("https"), "https://proxy.lan:8443")

    def test_no_proxy_bypass_is_local(self):
        from share_organizer.tmdb import _ScopedProxyHandler

        h = _ScopedProxyHandler({"http": "http://proxy.lan:8080"}, "localhost,.internal.lan")
        req = mock.Mock(host="api.internal.lan")
        self.assertIsNone(h.proxy_open(req, "http://proxy.lan:8080", "http"))
        self.assertNotIn("internal.lan", os.environ.get("no_proxy", ""))


if __name__ == "__main__":
    unittest.main()
