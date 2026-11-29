"""Local admin authentication: password storage, sessions and HTTP gate."""
from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock
from urllib.error import HTTPError
from urllib.request import (
    HTTPRedirectHandler, Request, build_opener, urlopen,
)

import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from share_organizer.auth import AuthManager, SESSION_COOKIE  # noqa: E402
from share_organizer.config import AppConfig, ShareConfig  # noqa: E402
from share_organizer.db import RecordStore  # noqa: E402
from share_organizer.web import WebApp, make_handler  # noqa: E402


class TestAuthManager(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.db = os.path.join(self.tmp, "auth.db")

    def test_first_boot_generates_password_and_hashes_it(self):
        auth = AuthManager(self.db)
        self.assertTrue(auth.is_configured())
        self.assertEqual(auth.username, "admin")
        self.assertTrue(auth.initial_password)
        self.assertGreaterEqual(len(auth.initial_password), 12)
        row = auth.conn.execute(
            "SELECT value FROM app_settings WHERE key='admin_auth'"
        ).fetchone()
        raw = row["value"]
        self.assertNotIn(auth.initial_password, raw)
        self.assertTrue(auth.verify("admin", auth.initial_password))
        self.assertFalse(auth.verify("admin", "wrong"))
        self.assertFalse(auth.verify("other", auth.initial_password))
        auth.close()

    def test_env_preset_password_no_random_password(self):
        with mock.patch.dict(os.environ, {
            "SHARE115_ADMIN_USER": "operator",
            "SHARE115_ADMIN_PASSWORD": "StrongPass123",
        }):
            auth = AuthManager(self.db)
        self.assertEqual(auth.username, "operator")
        self.assertIsNone(auth.initial_password)
        self.assertTrue(auth.verify("operator", "StrongPass123"))
        auth.close()

    def test_sessions_and_password_change(self):
        auth = AuthManager(self.db)
        pwd = auth.initial_password
        token = auth.create_session()
        self.assertEqual(auth.session_user(token), "admin")
        self.assertFalse(auth.session_user("bogus"))
        self.assertTrue(auth.change_password(pwd, "BrandNewPass123"))
        self.assertIsNone(auth.session_user(token))  # all sessions invalidated
        self.assertFalse(auth.verify("admin", pwd))
        self.assertTrue(auth.verify("admin", "BrandNewPass123"))
        old = auth.create_session()
        auth.invalidate(old)
        self.assertIsNone(auth.session_user(old))
        auth.reset_password("ResetPass123")
        self.assertTrue(auth.verify("admin", "ResetPass123"))
        auth.close()

    def test_change_username(self):
        auth = AuthManager(self.db)
        pwd = auth.initial_password
        token = auth.create_session()
        self.assertFalse(auth.change_username("wrong", "operator"))
        self.assertFalse(auth.change_username(pwd, "   "))
        self.assertEqual(auth.username, "admin")
        self.assertTrue(auth.change_username(pwd, "  operator  "))
        self.assertEqual(auth.username, "operator")
        self.assertIsNone(auth.session_user(token))
        self.assertFalse(auth.verify("admin", pwd))
        self.assertTrue(auth.verify("operator", pwd))
        # CLI-style reset works without knowing the password
        self.assertFalse(auth.reset_username(""))
        self.assertTrue(auth.reset_username("second-admin"))
        self.assertTrue(auth.verify("second-admin", pwd))
        auth.close()

    def test_login_throttle(self):
        auth = AuthManager(self.db)
        for _ in range(5):
            auth.record_failure("1.2.3.4")
        locked, remain = auth.failures_for("1.2.3.4")
        self.assertTrue(locked)
        self.assertGreater(remain, 0)
        auth.clear_failures("1.2.3.4")
        self.assertFalse(auth.failures_for("1.2.3.4")[0])
        auth.close()


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class TestWebAuthGate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        with mock.patch.dict(os.environ, {"SHARE115_ADMIN_PASSWORD": "WebPass12345"}):
            self.cfg = AppConfig(
                db_path=os.path.join(self.tmp, "web.db"),
                dry_run=True,
                share=ShareConfig(local_path=os.path.join(self.tmp, "strm"), cookie="UID=secret; CID=secret"),
            )
            self.store = RecordStore(self.cfg.db_path)
            self.app = WebApp(self.store, self.cfg)
        self.password = "WebPass12345"
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.app))
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.app.auth.close()
        self.app.settings.close()
        self.store.close()

    def _url(self, path):
        return "http://127.0.0.1:%d%s" % (self.port, path)

    def _get(self, path, token=None, follow=True):
        headers = {"Cookie": "%s=%s" % (SESSION_COOKIE, token)} if token else {}
        req = Request(self._url(path), headers=headers)
        opener = build_opener() if follow else build_opener(_NoRedirect)
        try:
            with opener.open(req, timeout=5) as r:
                return r.status, r.read().decode("utf-8"), r.headers
        except HTTPError as exc:
            return exc.code, exc.read().decode("utf-8"), exc.headers

    def _get_json(self, path, token=None):
        status, text, headers = self._get(path, token=token)
        return status, json.loads(text), headers

    def _post(self, path, payload, token=None):
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Cookie"] = "%s=%s" % (SESSION_COOKIE, token)
        req = Request(
            self._url(path), data=json.dumps(payload).encode("utf-8"),
            headers=headers, method="POST",
        )
        try:
            with urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read().decode("utf-8")), r.headers
        except HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8") or b"{}"), exc.headers

    def _login(self, password=None):
        status, data, headers = self._post("/api/auth/login", {
            "username": "admin", "password": password or self.password,
        })
        self.assertEqual(status, 200, data)
        cookie = headers.get("Set-Cookie") or ""
        self.assertIn("%s=" % SESSION_COOKIE, cookie)
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Lax", cookie)
        return cookie.split("%s=" % SESSION_COOKIE, 1)[1].split(";", 1)[0]

    def test_unauthenticated_page_redirects_and_api_rejects(self):
        status, _, headers = self._get("/", follow=False)
        self.assertEqual(status, 302)
        self.assertEqual(headers.get("Location"), "/login.html")
        status, html, _ = self._get("/login.html")
        self.assertEqual(status, 200)
        self.assertIn("登录控制台", html)
        for path in ("/api/config", "/api/records", "/api/115/status", "/api/logs"):
            status, data, _ = self._get_json(path)
            self.assertEqual(status, 401, path)
            self.assertTrue(data.get("auth_required"))
        status, data, _ = self._post("/api/organize", {"apply": False})
        self.assertEqual(status, 401)
        self.assertTrue(data.get("auth_required"))
        status, data, _ = self._post("/api/auth/username", {
            "password": "whatever", "new_username": "someone",
        })
        self.assertEqual(status, 401)

    def test_login_then_access_and_logout(self):
        token = self._login()
        status, cfg, _ = self._get_json("/api/config", token=token)
        self.assertEqual(status, 200)
        self.assertIn("share", cfg)
        status, html, _ = self._get("/", token=token)
        self.assertEqual(status, 200)
        self.assertIn("保存配置", html)
        status, _, _ = self._post("/api/auth/logout", {}, token=token)
        self.assertEqual(status, 200)
        status, _, _ = self._get("/api/config", token=token)
        self.assertEqual(status, 401)

    def test_bad_password_rejected(self):
        status, data, _ = self._post("/api/auth/login", {
            "username": "admin", "password": "wrong-password",
        })
        self.assertEqual(status, 401)
        self.assertIn("密码", data["error"])

    def test_change_password_invalidates_old_credentials(self):
        token = self._login()
        status, data, _ = self._post("/api/auth/password", {
            "old_password": self.password, "new_password": "EvenNewerPass123",
        }, token=token)
        self.assertEqual(status, 200, data)
        self.assertEqual(self._get("/api/config", token=token)[0], 401)
        status, data, _ = self._post("/api/auth/login", {
            "username": "admin", "password": self.password,
        })
        self.assertEqual(status, 401)
        self.assertTrue(self._login(password="EvenNewerPass123"))

    def test_change_username_http(self):
        token = self._login()
        status, data, _ = self._post("/api/auth/username", {
            "password": self.password, "new_username": "   ",
        }, token=token)
        self.assertEqual(status, 400)
        status, data, _ = self._post("/api/auth/username", {
            "password": "wrong-password", "new_username": "operator",
        }, token=token)
        self.assertEqual(status, 401)
        status, data, _ = self._post("/api/auth/username", {
            "password": self.password, "new_username": "  operator  ",
        }, token=token)
        self.assertEqual(status, 200, data)
        self.assertEqual(data["username"], "operator")
        self.assertEqual(self._get("/api/config", token=token)[0], 401)
        self.assertEqual(self._post("/api/auth/login", {
            "username": "admin", "password": self.password,
        })[0], 401)
        status, _, _ = self._post("/api/auth/login", {
            "username": "operator", "password": self.password,
        })
        self.assertEqual(status, 200)

    def test_auth_status_does_not_leak_session_details(self):
        status, data, _ = self._get_json("/api/auth/status")
        self.assertEqual(status, 200)
        self.assertFalse(data["authenticated"])
        self.assertEqual(data["username"], "")
        self.assertTrue(data["configured"])
        token = self._login()
        status, data, _ = self._get_json("/api/auth/status", token=token)
        self.assertTrue(data["authenticated"])
        self.assertEqual(data["username"], "admin")



if __name__ == "__main__":
    unittest.main()
