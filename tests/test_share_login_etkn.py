import base64
import io
import json
import unittest
from urllib.parse import parse_qs

from share_organizer.share_login import APP_CHOICES, APP_USER_AGENTS, SUPPORTED_APPS, ShareLogin


class _Headers:
    def __init__(self, items=None):
        self.items = items or {}

    def get_all(self, name):
        return self.items.get(name.lower(), [])


class _Response:
    def __init__(self, body, headers=None):
        self.body = io.BytesIO(body.encode("utf-8"))
        self.headers = _Headers(headers)

    def read(self):
        return self.body.read()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.body.close()


class EtknShareLoginTest(unittest.TestCase):
    def test_etkn_flow_uses_device_ua_and_set_cookie(self):
        calls = []

        def fake_opener(request, timeout=None):
            calls.append(request)
            url = request.full_url
            if "/token/" in url:
                return _Response(json.dumps({
                    "state": 1,
                    "data": {
                        "uid": "u1", "time": "123", "sign": "sig",
                        "qrcode": "https://example.com/qr",
                    },
                }))
            if "/get/status/" in url:
                return _Response(json.dumps({"state": 1, "data": {"status": 2}}))
            if "/login/qrcode/" in url:
                return _Response(
                    json.dumps({"state": 1}),
                    headers={"set-cookie": ["UID=1; Path=/", "CID=abc; Path=/"]},
                )
            raise AssertionError("unexpected URL: " + url)

        login = ShareLogin(request_kwargs={"opener": fake_opener})
        started = login.start()
        self.assertEqual(started["app"], "alipaymini")
        self.assertEqual(started["qrcode_url"], "https://example.com/qr")
        try:
            import qrcode  # noqa: F401
        except ImportError:
            self.assertEqual(started["qrcode_png"], "")
        else:
            self.assertTrue(base64.b64decode(started["qrcode_png"]).startswith(b"\x89PNG"))

        status = login.status(started["session_id"])
        self.assertEqual(status["status"], 2)

        result = login.fetch_cookie(started["session_id"])
        self.assertEqual(result["cookie"], "UID=1; CID=abc")

        ua = APP_USER_AGENTS["alipaymini"]
        self.assertEqual(len(calls), 3)
        self.assertIn("/api/1.0/alipaymini/1.0/token/?app=alipaymini", calls[0].full_url)
        self.assertIn("/get/status/?uid=u1&time=123&sign=sig", calls[1].full_url)
        self.assertIn("/app/1.0/alipaymini/1.0/login/qrcode/", calls[2].full_url)
        for request in calls:
            self.assertEqual(request.get_header("User-agent"), ua)
        self.assertEqual(
            parse_qs(calls[2].data.decode("utf-8")), {"account": ["u1"]}
        )

    def test_app_choices_and_start_override(self):
        values = [item["value"] for item in APP_CHOICES]
        self.assertEqual(len(values), len(set(values)))
        self.assertTrue(set(values) <= SUPPORTED_APPS)
        self.assertIn("115android", values)
        self.assertIn("115ios", values)

        calls = []

        def fake_opener(request, timeout=None):
            calls.append(request)
            return _Response(json.dumps({
                "state": 1,
                "data": {
                    "uid": "u2", "time": "456", "sign": "sig2",
                    "qrcode": "https://example.com/qr2",
                },
            }))

        login = ShareLogin(app="alipaymini", request_kwargs={"opener": fake_opener})
        started = login.start("115android")
        self.assertEqual(started["app"], "115android")
        self.assertIn(
            "/api/1.0/115android/1.0/token/?app=115android", calls[0].full_url
        )
        self.assertEqual(
            calls[0].get_header("User-agent"), APP_USER_AGENTS["115android"]
        )
        fallback = login.start("not-a-client")
        self.assertEqual(fallback["app"], "alipaymini")


if __name__ == "__main__":
    unittest.main()
