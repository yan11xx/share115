"""Checks for the visual rule editors (structured tidy rules)."""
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

from share_organizer.config import AppConfig  # noqa: E402
from share_organizer.db import RecordStore  # noqa: E402
from share_organizer.web import WebApp, make_handler  # noqa: E402
from share_organizer.yaml_lite import loads  # noqa: E402

TIDY = """\
电影洗版策略:
  mode: replace
  scope: all
  media_type: movie
  priority_level:
    - releaseGroup: "WiKi"
      effect: "!DV"
    - resolution: "2160p"
剧集共存策略:
  mode: coexist
  scope: group
  media_type: tv
"""


CATEGORY = """\
movie:
  动画电影:
    path: 动画电影
    genre_ids: "16"
  外语电影:
    path: 外语电影
tv:
  国漫:
    path: 国漫
    genre_ids: "16"
    origin_country: "CN,TW,HK"
"""


class TestRuleEditor(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = AppConfig(db_path=os.path.join(self.tmp, "rule.db"))
        self.cfg.recognize.mode = "none"
        self.cfg.category_yaml = CATEGORY
        self.cfg.tidy_yaml = TIDY
        self.store = RecordStore(self.cfg.db_path)
        self.app = WebApp(self.store, self.cfg)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.app, require_auth=False))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.store.close()
        self.app.settings.close()

    def test_parse_tidy_policies(self):
        policies = self.app.parse_tidy_policies(TIDY)
        self.assertEqual(len(policies), 2)
        self.assertEqual(policies[0]["name"], "电影洗版策略")
        self.assertEqual(policies[0]["mode"], "replace")
        self.assertEqual(policies[0]["scope"], "all")
        self.assertEqual(policies[0]["media_type"], "movie")
        self.assertEqual(policies[0]["priority_level"], [
            {"releaseGroup": "WiKi", "effect": "!DV"},
            {"resolution": "2160p"},
        ])
        self.assertEqual(policies[1]["mode"], "coexist")
        self.assertEqual(policies[1]["scope"], "group")
        self.assertEqual(policies[1]["priority_level"], [])

    def test_parse_category_rules(self):
        rules = self.app.parse_category_rules(CATEGORY)
        self.assertEqual([r["name"] for r in rules["movie"]], ["动画电影", "外语电影"])
        self.assertEqual(rules["movie"][0]["path"], "动画电影")
        self.assertEqual(rules["movie"][0]["conditions"], {"genre_ids": "16"})
        self.assertEqual(rules["movie"][1]["conditions"], {})
        self.assertEqual(rules["tv"][0]["conditions"], {
            "genre_ids": "16", "origin_country": "CN,TW,HK"
        })

    def test_rules_api_exposes_structured_view(self):
        with urlopen("http://127.0.0.1:%d/api/rules" % self.server.server_address[1], timeout=5) as r:
            self.assertEqual(r.status, 200)
            data = json.loads(r.read().decode("utf-8"))
        self.assertEqual(data["tidy_yaml"], TIDY)
        self.assertEqual([p["name"] for p in data["tidy_policies"]], ["电影洗版策略", "剧集共存策略"])
        self.assertEqual([r["name"] for r in data["category_rules"]["movie"]], ["动画电影", "外语电影"])
        self.assertEqual(data["category_yaml"], CATEGORY)

    def test_generated_yaml_round_trips(self):
        # mirrors buildTidyYaml() in the page: the generated text must stay
        # loadable by the engine's YAML reader and keep every condition.
        policies = self.app.parse_tidy_policies(TIDY)
        lines = ["# generated", ""]
        for p in policies:
            lines.append(p["name"] + ":")
            lines.append('  mode: "%s"' % p["mode"])
            lines.append('  scope: "%s"' % p["scope"])
            if p["media_type"] != "all":
                lines.append('  media_type: "%s"' % p["media_type"])
            levels = [x for x in p["priority_level"] if x]
            if levels:
                lines.append("  priority_level:")
                for level in levels:
                    for i, (key, val) in enumerate(level.items()):
                        lines.append(("    - " if i == 0 else "      ") + '%s: "%s"' % (key, val))
            lines.append("")
        generated = "\n".join(lines)
        self.assertEqual(self.app.parse_tidy_policies(generated), policies)
        self.assertIsInstance(loads(generated), dict)

    def test_page_has_visual_editors(self):
        with urlopen("http://127.0.0.1:%d/" % self.server.server_address[1], timeout=5) as r:
            page = r.read().decode("utf-8")
        for token in ('id="blockList"', 'id="policyList"', 'id="policyEditor"',
                      'id="categoryList"', 'id="categoryEditor"', 'buildTidyYaml',
                      'buildCategoryYaml', 'previewTemplates', 'tool-grid'):
            self.assertIn(token, page)


if __name__ == "__main__":
    unittest.main()
