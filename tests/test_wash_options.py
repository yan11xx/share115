"""洗版规则受控选项：参数只能勾选，字段统一使用标准命名。"""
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

from share_organizer.config import AppConfig  # noqa: E402
from share_organizer.db import RecordStore  # noqa: E402
from share_organizer.models import MediaInfo  # noqa: E402
from share_organizer.washing import (  # noqa: E402
    _condition_match, normalize_tidy_text, rule_level, validate_priority_values,
)
from share_organizer.web import WebApp, make_handler  # noqa: E402
from share_organizer.yaml_lite import loads as yaml_loads  # noqa: E402

VALID = """\
电影洗版策略:
  mode: replace
  scope: all
  media_type: movie
  priority_level:
    - resolution: "2160p"
      effect: "!DV"
    - resolution: "1080p"
      videoFormat: "Remux"
"""

BAD_QUALITY = VALID.replace('resolution: "2160p"', 'resolution: "2160pp"')
BAD_EFFECT = VALID.replace('effect: "!DV"', 'effect: "!杜比视界"')
LEGACY_RULE = """\
p:
  priority_level:
    - resource_pix: "2160p,4k"
      resource_effect: "!DV"
      resource_team: "WiKi"
"""


class TestWashOptions(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = AppConfig(db_path=os.path.join(self.tmp, "wash.db"))
        self.cfg.recognize.mode = "none"
        self.cfg.tidy_yaml = VALID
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
        self.assertEqual(list(data["wash_field_options"]["resolution"]),
                         ["2160p", "1080p", "720p", "480p"])
        self.assertNotIn("resource_pix", data["wash_field_options"])
        self.assertNotIn("resource_effect", data["wash_field_options"])
        self.assertNotIn("wash_option_labels", data)
        self.assertIn("DV", data["wash_field_options"]["effect"])

    def test_valid_values_pass_validation(self):
        self.assertEqual(validate_priority_values(yaml_loads(VALID)), [])
        result = self._post("/api/rules", {"tidy_yaml": VALID})
        self.assertTrue(result.get("ok"), result)
        self.assertEqual(result["rules"]["tidy_yaml"], VALID)

    def test_legacy_keys_rewritten_on_save(self):
        cleaned = normalize_tidy_text(LEGACY_RULE)
        self.assertIn('resolution: "2160p"', cleaned)
        self.assertIn('effect: "!DV"', cleaned)
        self.assertIn('releaseGroup: "WiKi"', cleaned)
        self.assertNotIn("resource_", cleaned)
        result = self._post("/api/rules", {"tidy_yaml": LEGACY_RULE})
        self.assertTrue(result.get("ok"), result)
        self.assertEqual(result["rules"]["tidy_yaml"], cleaned)
        with urlopen(self.base + "/api/rules", timeout=5) as response:
            data = json.loads(response.read().decode("utf-8"))
        self.assertEqual(data["tidy_yaml"], cleaned)
        self.assertEqual(data["tidy_policies"][0]["priority_level"][0],
                         {"resolution": "2160p", "effect": "!DV", "releaseGroup": "WiKi"})

    def test_4k_is_always_written_as_2160p(self):
        for value in ("4k", "2160p,4k", "2160p"):
            rule = 'p:\n  priority_level:\n    - resolution: "%s"\n' % value
            result = self._post("/api/rules", {"tidy_yaml": rule})
            self.assertTrue(result.get("ok"), result)
            self.assertIn('resolution: "2160p"', result["rules"]["tidy_yaml"])

    def test_invalid_quality_and_effect_rejected(self):
        quality = self._post("/api/rules", {"tidy_yaml": BAD_QUALITY})
        self.assertFalse(quality.get("ok"))
        self.assertIn("不合法", quality.get("error", ""))
        effect = self._post("/api/rules", {"tidy_yaml": BAD_EFFECT})
        self.assertFalse(effect.get("ok"))
        self.assertIn("特效", effect.get("error", ""))
        with urlopen(self.base + "/api/rules", timeout=5) as response:
            self.assertEqual(json.loads(response.read().decode("utf-8"))["tidy_yaml"], VALID)

    def test_invalid_via_config_endpoint_rejected(self):
        result = self._post("/api/config", {"tidy_yaml": BAD_QUALITY})
        self.assertFalse(result.get("ok"))

    def test_negation_tokens(self):
        self.assertTrue(_condition_match("DV", "!HDR10,!HDR"))
        self.assertFalse(_condition_match("HDR10", "!HDR10,!HDR"))
        self.assertTrue(_condition_match("2160p", "2160p,1080p"))
        self.assertFalse(_condition_match("720p", "2160p,1080p"))

    def test_rule_level_uses_standard_effect(self):
        info = MediaInfo(title="测试", media_type="movie", resource_effect="DV")
        policy = {"media_type": "movie", "priority_level": [{"effect": "!DV,!HDR"}]}
        self.assertEqual(rule_level(info, policy), 999)
        info.resource_effect = "HDR10+ DV"
        self.assertEqual(rule_level(info, policy), 0)

    def test_page_has_no_legacy_field_labels(self):
        with urlopen(self.base + "/", timeout=5) as response:
            page = response.read().decode("utf-8")
        for token in ('opt-chip', 'toggleConditionValue', 'setConditionExclude',
                      'washFieldOptions', 'conditionValueCell', '从选项里勾选'):
            self.assertIn(token, page)
        for label in ('旧·画质', '旧·特效', '旧·小组', '旧：画质', '旧：小组', '4K / 2160p'):
            self.assertNotIn(label, page)


if __name__ == "__main__":
    unittest.main()
