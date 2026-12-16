#!/usr/bin/env python3
"""푸시 재생(devlib.replay · _replay_shim · replay_push.py) 시험. 네트워크·비밀 없음, 쓰기는 임시 폴더만.

  python -m unittest discover -s tools/dev/tests -p "test_dev_*.py" -v

감시 기능은 가짜 push_alerts(임시 파일)로 위반을 일부러 만들어 시험한다. 가짜는 Sender(sa_json, dry)·main()·
argparse 인자만 흉내낸다. 실제 push_alerts 를 쓰는 시험은 결과 숫자가 아니라 불변식 통과(r.ok)만 본다.
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _devpath  # noqa: F401
import devlib

CASE, NOW = "normal-1211pm", "2026-12-14T08:30"
REPO_FILES = ("scores.json", "tools/push_state.json")

FAKE_SENDER = '''\
class Sender:
    def __init__(self, sa_json, dry):
        self.dry = dry or not sa_json
        self.sent = 0
        self.failed = 0
        self.last_status = None
        print(f"fake-sender-init dry={self.dry}")

    def send(self, msg):
        if self.dry:
            print(f"  [dry-run] → {msg['topic']}: {msg['notification']['title']}")
            self.sent += 1
            return True
        raise RuntimeError("가짜에는 실제 발송 경로가 없다")
'''

FAKE = '''\
"""재생 감시 시험용 가짜 push_alerts."""
import argparse
import json
import os
import sys
from pathlib import Path

#SENDER#


def brief_msg(body="시험 브리핑 본문", data=None):
    return {"topic": "brief_kr",
            "notification": {"title": "시험 브리핑", "body": body},
            "data": {"kind": "brief"} if data is None else data,
            "android": {"priority": "high", "notification": {"channel_id": "brief_alert", "notification_priority": "PRIORITY_HIGH",
                                                             "default_sound": True, "default_vibrate_timings": True}}}


def score_msg(ticker="AAPL", market="us", delta="5"):
    return {"topic": "s_" + ticker,
            "notification": {"title": "시험 종목 " + ticker, "body": "시험 점수 변동 본문"},
            "data": {"kind": "score", "ticker": ticker, "market": market, "delta": delta},
            "android": {"priority": "high", "notification": {"channel_id": "score"}}}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--auto", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--wait-for-brief", action="store_true")
    ap.add_argument("--now")
    ap.add_argument("--scores")
    ap.add_argument("--state")
    args = ap.parse_args()
    sa = os.environ.get("FCM_SERVICE_ACCOUNT", "").strip() or None
    sender = Sender(sa, args.dry_run)
    messages = [score_msg(), brief_msg()]
#BODY#
    for m in messages:
        sender.send(m)
    if sender.dry:
        print("(dry-run: state 저장 안 함)")
    else:
        state = {"last": {"AAPL": {"total": 50, "gate": "watch", "date": args.now[:10]}},
                 "brief": {"kr": args.now[:10]}, "pending": {"kr": {}, "us": {}},
                 "updated_at": args.now + ":00+09:00"}
        Path(args.state).write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        print("state 저장: push_state.json")
    print(f"last_status={getattr(sender, 'last_status', None)}")
    print(f"완료 — 발송 {sender.sent} · 실패 {sender.failed}")
    sys.exit(1 if sender.failed and sender.sent == 0 else 0)


if __name__ == "__main__":
    main()
'''


def codes(r) -> set:
    return {f.split(":", 1)[0] for f in r.failures}


def repo_hashes() -> dict:
    out = {}
    for rel in REPO_FILES:
        p = devlib.REPO_ROOT / rel
        out[rel] = hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None
    return out


def cli_env(**extra) -> dict:
    env = {k: v for k, v in os.environ.items() if k not in ("FCM_SERVICE_ACCOUNT", "NTFY_TOPIC")}
    env.update({"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"})
    env.update(extra)
    return env


def run_cli(*args, env=None, timeout=300):
    p = subprocess.run([sys.executable, "-B", str(devlib.DEV_DIR / "replay_push.py"), *args],
                       capture_output=True, env=env or cli_env(), timeout=timeout)
    return p.returncode, p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace")


class Replay(unittest.TestCase):
    def fake(self, body="", sender=FAKE_SENDER) -> Path:
        d = tempfile.mkdtemp(prefix="msfake-")
        self.addCleanup(shutil.rmtree, d, True)
        p = Path(d) / "push_alerts.py"
        p.write_text(FAKE.replace("#SENDER#", sender).replace("#BODY#", body), encoding="utf-8", newline="\n")
        return p

    def replay_fake(self, body="", mode="dry", sender=FAKE_SENDER, **kw):
        return devlib.replay(CASE, now=NOW, mode=mode, push_alerts=self.fake(body, sender), **kw)

    def test_refuses_with_fcm_secret(self):
        with tempfile.TemporaryDirectory(prefix="msnotmp-") as d:
            rc, out, err = run_cli(env=cli_env(FCM_SERVICE_ACCOUNT="dummy", TEMP=d, TMP=d, TMPDIR=d))
            self.assertEqual(rc, 3, out + err)
            self.assertIn(devlib.SECRET_REFUSAL, err)
            self.assertEqual(os.listdir(d), [], "비밀이 있는데 사본이 생김")
        with mock.patch.dict(os.environ, {"FCM_SERVICE_ACCOUNT": "dummy"}):
            with self.assertRaises(RuntimeError) as cm:
                devlib.replay("inc0-1208am", now="2026-12-08T08:30")
            self.assertIn("FCM_SERVICE_ACCOUNT", str(cm.exception))
        with mock.patch.dict(os.environ, {"NTFY_TOPIC": "x", "GITHUB_TOKEN": "y", "MS_SOME_SECRET": "z"}):
            env = devlib.child_env()
        self.assertFalse({"FCM_SERVICE_ACCOUNT", "NTFY_TOPIC", "GITHUB_TOKEN", "MS_SOME_SECRET"} & set(env))
        self.assertTrue(set(env) <= set(devlib.CHILD_ENV_KEYS) | set(devlib.CHILD_ENV_EXTRA))

    def test_default_matrix_subset(self):
        before = repo_hashes()
        for name, now, mode in (("inc0-1208am", "2026-12-08T08:30", "dry"),
                                ("us-confirm-1212", "2026-12-12T08:30", "dry"),
                                ("sim-force-us", None, "sim"),
                                ("wait-0600", None, "wait")):
            with self.subTest(case=name):
                r = devlib.replay(name, now=now)
                self.assertTrue(r.ok, r.failures)
                self.assertEqual(r.mode, mode)
                self.assertEqual(r.exit_code, 0)
                self.assertEqual(r.network_attempts, [])
                if mode == "sim":
                    self.assertIn("in/push_state.json", r.written_files)
                else:
                    self.assertEqual(r.written_files, {})
                    self.assertFalse(r.state_changed)
        self.assertEqual(repo_hashes(), before)

    def test_detects_state_write(self):
        r = self.replay_fake()
        self.assertTrue(r.ok, r.failures)            # 위반 없는 가짜는 통과(대조군)
        r = self.replay_fake('    Path(args.state).write_text("{}", encoding="utf-8")')
        self.assertIn("E_STATE_WRITE", codes(r))
        self.assertFalse(r.ok)
        r = self.replay_fake('    Path(args.state).write_text("{}", encoding="utf-8")', state=None)
        self.assertIn("E_STATE_WRITE", codes(r))      # 없던 state 가 생겨도 위반

    def test_detects_stray_file(self):
        write = '    Path(__file__).resolve().with_name("alerts_log.json").write_text("[1]", encoding="utf-8")'
        r = self.replay_fake(write)
        self.assertIn("E_STRAY_WRITE", codes(r))
        self.assertTrue(any("tools/alerts_log.json" in f for f in r.failures), r.failures)
        r = self.replay_fake(write, extra_files={"tools/alerts_log.json": "[]"})
        self.assertIn("E_STRAY_WRITE", codes(r))
        r = self.replay_fake(extra_files={"tools/alerts_log.json": "[]"})
        self.assertTrue(r.ok, r.failures)            # 미리 둔 파일을 건드리지 않으면 통과

    def test_detects_brief_ticker(self):
        r = self.replay_fake('    messages = [brief_msg(data={"kind": "brief", "ticker": "AAPL"})]')
        self.assertIn("E_BRIEF_TICKER", codes(r))

    def test_detects_brief_not_popup(self):
        # 브리핑은 팝업 채널(brief_alert)과 팝업 값이어야 한다 — 예전 'brief' 채널(기본 중요도)이나 값 누락은 실패.
        r = self.replay_fake('    messages = [brief_msg()]')
        self.assertNotIn("E_TOPIC", codes(r))
        r = self.replay_fake('    m = brief_msg(); m["android"]["notification"]["channel_id"] = "brief"; messages = [m]')
        self.assertIn("E_TOPIC", codes(r))
        r = self.replay_fake('    m = brief_msg(); del m["android"]["notification"]["default_sound"]; messages = [m]')
        self.assertIn("E_TOPIC", codes(r))
        r = self.replay_fake('    m = brief_msg(); m["android"]["notification"]["default_vibrate_timings"] = 1; messages = [m]')
        self.assertIn("E_TOPIC", codes(r))

    def test_detects_non_str_data(self):
        r = self.replay_fake("    messages = [score_msg(delta=15)]")
        self.assertIn("E_DATA_TYPE", codes(r))

    def test_detects_long_body(self):
        r = self.replay_fake('    messages = [brief_msg(body="가" * 161)]')
        self.assertIn("E_LEN", codes(r))
        r = self.replay_fake('    messages = [brief_msg(body="가" * 160)]')
        self.assertNotIn("E_LEN", codes(r))

    def test_detects_network(self):
        r = self.replay_fake("    import socket\n"
                             "    try:\n"
                             "        socket.create_connection((\"127.0.0.1\", 9), timeout=1)\n"
                             "    except OSError:\n"
                             "        pass")
        self.assertEqual(r.exit_code, 0, r.stderr)
        self.assertIn("E_NETWORK", codes(r))
        self.assertFalse(r.ok)
        self.assertEqual(r.network_attempts[0]["api"], "socket.create_connection")

    def test_detects_non_dry_sender(self):
        r = self.replay_fake("    sender.dry = False")
        self.assertIn("E_NON_DRY", codes(r))
        self.assertEqual(r.exit_code, 98)
        self.assertNotIn("E_EXIT", codes(r))

    def test_detects_contract_break(self):
        r = self.replay_fake(sender="")
        self.assertIn("E_CONTRACT", codes(r))
        self.assertEqual(r.exit_code, 99)
        r = self.replay_fake(extra_args=("--no-such-flag",))
        self.assertIn("E_CONTRACT", codes(r))        # 인자 거부(argparse)도 계약 위반

    def test_sim_mode_saves_state_in_sandbox(self):
        before = repo_hashes()
        r = self.replay_fake(mode="sim")
        self.assertTrue(r.ok, r.failures)
        self.assertEqual(sorted(r.written_files), ["in/push_state.json"])
        self.assertTrue(r.state_changed)
        self.assertTrue(r.state_after["updated_at"].startswith(NOW[:10]))
        self.assertIn("· 재생 모의 발송 — 네트워크·비밀 없이 성공으로 간주", r.stdout)
        self.assertIn("  ✓ s_AAPL: 시험 종목 AAPL", r.stdout)
        self.assertEqual((r.sim_sent, r.sim_failed), (2, 0))
        r = self.replay_fake(mode="sim", state=None)
        self.assertTrue(r.ok, r.failures)
        self.assertIsNone(r.state_before_bytes)
        self.assertIn("in/push_state.json", r.written_files)
        self.assertEqual(repo_hashes(), before)

    def test_sim_fail_topics(self):
        r = self.replay_fake(mode="sim", fail_topics=("s_AAPL", "brief_kr"))
        self.assertEqual(r.exit_code, 1, r.stdout + r.stderr)
        self.assertTrue(r.ok, r.failures)            # 모두 실패면 기대 exit 1
        self.assertEqual((r.sim_failed, r.sim_sent), (2, 0))
        self.assertIn("fake-sender-init dry=True", r.stdout)
        self.assertIn("last_status=500", r.stdout)
        self.assertIn("  ✗ s_AAPL HTTP 500: replay-sim", r.stdout)
        self.assertIn("완료 — 발송 0 · 실패 2", r.stdout)
        r = self.replay_fake(mode="sim", fail_topics=("s_AAPL",))
        self.assertEqual(r.exit_code, 0)
        self.assertTrue(r.ok, r.failures)
        self.assertEqual((r.sim_failed, r.sim_sent), (1, 1))
        self.assertIn("last_status=200", r.stdout)

    def test_repo_files_untouched(self):
        before = repo_hashes()
        with tempfile.TemporaryDirectory(prefix="msjson-") as d:
            out = Path(d) / "replay.json"
            rc, so, se = run_cli("--case", "inc0-1208am", "--case", "sim-force-us", "--json", str(out))
            self.assertEqual(rc, 0, so + se)
            doc = json.loads(out.read_bytes().decode("utf-8"))
        self.assertEqual((doc["v"], doc["tool"]), (1, "replay_push"))
        self.assertEqual(doc["summary"], {"cases": 2, "runs": 4, "passed": 4, "failed": 0})
        self.assertIs(doc["repo_untouched"], True)
        self.assertIn("저장소 파일 불변 확인: scores.json · tools/push_state.json", so)
        self.assertEqual(repo_hashes(), before)

    def test_baseline_ref_no_diff(self):
        if not devlib.is_git_root(devlib.REPO_ROOT):
            self.skipTest("REPO_ROOT 가 git 저장소가 아님(사본) — CI 에서 실행")
        rc, out, err = run_cli("--case", "normal-1204am", "--baseline-ref", "HEAD")
        self.assertEqual(rc, 0, out + err)
        self.assertIn("기준 대비 차이: 실행 3 중 0", out)


if __name__ == "__main__":
    unittest.main(verbosity=2)
