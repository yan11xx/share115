"""智能分类规则独立标签页与受控下拉选项。"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from share_organizer.classifier import validate_category_values  # noqa: E402
from share_organizer.config import AppConfig  # noqa: E402
from share_organizer.db import RecordStore  # noqa: E402
from share_organizer.web import WebApp, make_handler  # noqa: E402
from share_organizer.yaml_lite import loads as yaml_loads  # noqa: E402

CATEGORY = """\
movie:
  动画电影:
    path: 动画电影
    genre_ids: "16"
  华语电影:
    path: 华语电影
    original_language: "zh,cn,bo,za"
  外语电影:
    path: 外语电影
tv:
  国漫:
    path: 国漫
    genre_ids: "16"
    origin_country: "CN,TW,HK"
  欧美剧:
    path: 欧美剧
    origin_country: "US,FR,GB,DE,ES,IT,NL,PT,RU,UK"
  其它:
    path: 其它
"""


class TestCategoryOptions(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = AppConfig(db_path=os.path.join(self.tmp, "category.db"))
        self.cfg.recognize.mode = "none"
        self.cfg.category_yaml = CATEGORY
        self.store = RecordStore(self.cfg.db_path)
        self.app = WebApp(self.store, self.cfg)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.app, require_auth=False))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = "http://127.0.0.1:%d" % self.server.server_address[1]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.store.close()
        self.app.settings.close()

    def _post(self, path: str, payload: dict) -> dict:
        req = Request(
            self.base + path,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urlopen(req, timeout=5) as response:
                return json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            return json.loads(exc.read().decode("utf-8"))

    def test_options_exposed_to_editor(self):
        with urlopen(self.base + "/api/rules", timeout=5) as response:
            data = json.loads(response.read().decode("utf-8"))
        view = data["category_options"]
        self.assertIn(["genre_ids", "类型"], view["fields"])
        genres = {o["value"]: o["label"] for o in view["options"]["genre_ids"]}
        self.assertEqual(genres["16"], "动画")
        countries = {o["value"] for o in view["options"]["origin_country"]}
        self.assertTrue({"CN", "TW", "HK", "JP", "UK"}.issubset(countries))
        languages = {o["value"] for o in view["options"]["original_language"]}
        self.assertTrue({"zh", "cn", "bo", "za", "en"}.issubset(languages))

    def test_valid_values_pass_validation(self):
        self.assertEqual(validate_category_values(yaml_loads(CATEGORY)), [])
        result = self._post("/api/rules", {"category_yaml": CATEGORY})
        self.assertTrue(result.get("ok"), result)
        self.assertEqual(result["rules"]["category_yaml"], CATEGORY)

    def test_invalid_values_rejected(self):
        bad = CATEGORY.replace('genre_ids: "16"', 'genre_ids: "999999"')
        result = self._post("/api/config", {"category_yaml": bad})
        self.assertIn("类型", result.get("error", ""))
        self.assertIn("999999", result.get("error", ""))
        with urlopen(self.base + "/api/config", timeout=5) as response:
            saved = json.loads(response.read().decode("utf-8"))
        self.assertEqual(saved["category_yaml"], CATEGORY)

        bad_country = CATEGORY.replace('origin_country: "CN,TW,HK"', 'origin_country: "MOON"')
        result = self._post("/api/rules", {"category_yaml": bad_country})
        self.assertIn("国家地区", result.get("error", ""))

    def test_title_condition_stays_free_text(self):
        rule = "movie:\n  关键词分类:\n    path: 关键词分类\n    title: 复仇者\n"
        result = self._post("/api/rules", {"category_yaml": rule})
        self.assertTrue(result.get("ok"), result)
        self.assertIn("title: 复仇者", result["rules"]["category_yaml"])

    def test_standalone_tab_and_dropdown_in_page(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "share_organizer", "static", "index.html"),
                  encoding="utf-8") as handle:
            html = handle.read()
        self.assertIn("data-tab=\"category\"", html)
        self.assertIn('id="panel-category"', html)
        self.assertNotIn('id="naming-category"', html)
        self.assertNotIn("CATEGORY_FIELDS", html)
        self.assertIn('toggleCatSelect', html)
        self.assertIn('cat-select-menu', html)
        self.assertNotIn('select multiple size="4"', html)


if __name__ == "__main__":
    unittest.main()
