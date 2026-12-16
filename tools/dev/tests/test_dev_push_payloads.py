#!/usr/bin/env python3
"""push_alerts 메시지 모양 시험 — 아침 브리핑과 기기 시험(--test-kind)의 안드로이드 채널·팝업 값(네트워크·비밀 없음).

  python -m unittest discover -s tools/dev/tests -p "test_dev_*.py" -v

브리핑은 팝업 채널 brief_alert 와 팝업 값(BRIEF_POPUP)으로 나가야 한다. 예전 'brief' 채널은 '기본' 중요도라
팝업 없이 상태바에만 들어갔다. 재생 불변식(devlib)은 --auto 흐름만 보므로 기기 시험 메시지는 여기서 본다.
"""
import contextlib
import datetime as dt
import importlib.util
import io
import json
import sys
import unittest

import _devpath  # noqa: F401
import devlib

KST = dt.timezone(dt.timedelta(hours=9))
NOW = dt.datetime(2026, 12, 17, 8, 30, tzinfo=KST)


def load_push_alerts():
    spec = importlib.util.spec_from_file_location("push_alerts_payload_test", devlib.REPO_ROOT / "tools" / "push_alerts.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class PushPayloadTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pa = load_push_alerts()

    def assert_popup(self, an):
        for k, v in devlib.BRIEF_POPUP.items():
            self.assertIn(k, an)
            self.assertEqual(an[k], v, k)
            self.assertIs(type(an[k]), type(v), k)       # JSON 에서 true/문자열 — 1·"true" 는 안 된다

    def test_constants_match_harness(self):
        self.assertEqual(self.pa.BRIEF_CHANNEL, devlib.BRIEF_CHANNEL)
        self.assertEqual(self.pa.BRIEF_POPUP, devlib.BRIEF_POPUP)
        self.assertNotEqual(self.pa.BRIEF_CHANNEL, "brief")   # 예전 채널(앱이 지운 id)로 돌아가면 안 된다

    def test_brief_message_is_popup(self):
        m = self.pa.build_brief_message({"kr": [], "us": [], "market": {}}, NOW)
        an = m["android"]["notification"]
        self.assertEqual(m["topic"], "brief_kr")
        self.assertEqual(an["channel_id"], devlib.BRIEF_CHANNEL)
        self.assert_popup(an)
        self.assertIn('"default_sound": true', json.dumps(m))

    def test_device_test_brief_kind_matches_brief(self):
        m = self.pa.build_test_message("abcdefgh", NOW, "brief")
        an = m["android"]["notification"]
        self.assertEqual(m["topic"], "t_abcdefgh")
        self.assertEqual(m["data"], {"kind": "test"})
        self.assertEqual(an["channel_id"], devlib.BRIEF_CHANNEL)
        self.assert_popup(an)

    def test_device_test_default_is_score(self):
        m = self.pa.build_test_message("abcdefgh", NOW)
        an = m["android"]["notification"]
        self.assertEqual(an["channel_id"], devlib.SCORE_CHANNEL)
        for k in devlib.BRIEF_POPUP:
            self.assertNotIn(k, an)

    def test_cli_rejects_unknown_test_kind(self):
        argv = sys.argv
        sys.argv = ["push_alerts.py", "--test", "abcdefgh", "--test-kind", "brief_alert", "--dry-run"]
        try:
            with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaises(SystemExit) as cm:
                    self.pa.main()
            self.assertEqual(cm.exception.code, 2)
        finally:
            sys.argv = argv


if __name__ == "__main__":
    unittest.main()
