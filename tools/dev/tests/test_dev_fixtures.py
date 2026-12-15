#!/usr/bin/env python3
"""fixture 무결성·사실·파생 연산·git 이력 출처 시험(네트워크·비밀 없음, 쓰기는 임시 폴더만).

  python -m unittest discover -s tools/dev/tests -p "test_dev_*.py" -v
  python tools/dev/tests/test_dev_fixtures.py --repo <git 저장소>     # 이력 시험까지(MS_DEV_REPO 와 같다)

이력 시험은 git 이력이 없으면(사본·얕은 클론) skip, MS_REQUIRE_REPLAY=1 이면 실패다.
"""
import collections
import json
import os
import re
import tempfile
import unittest

import _devpath  # noqa: F401
import devlib

HEX40 = re.compile(r"[0-9a-f]{40}")


def _no_history(tc, why):
    if os.environ.get("MS_REQUIRE_REPLAY") == "1":
        tc.fail(f"git 이력을 읽지 못함 — --repo 또는 MS_DEV_REPO 를 지정: {why}")
    tc.skipTest(f"git 이력 없음(--repo/MS_DEV_REPO 로 지정) — 이력 시험 건너뜀: {why}")


def _history_repo(tc):
    repo = devlib.history_repo()
    if repo is None:
        _no_history(tc, "저장소를 찾지 못함")
    return repo


class Fixtures(unittest.TestCase):
    def test_manifest_shape(self):
        m = devlib.manifest()
        self.assertEqual(m["v"], 1)
        self.assertEqual({k: len(m[k]) for k in ("fixtures", "derived", "sim", "wait")},
                         {"fixtures": 10, "derived": 4, "sim": 3, "wait": 2})
        names = devlib.case_names()
        self.assertEqual(len(names), 19)
        self.assertEqual(len(names), len(set(names)), "이름 중복")
        n_files = 0
        for e in m["fixtures"]:
            self.assertTrue(HEX40.fullmatch(e["source_sha"]), e["name"])
            for fname, info in e["files"].items():
                self.assertIn(fname, devlib.FIXTURE_FILES)
                self.assertTrue(HEX40.fullmatch(info["blob"]), f"{e['name']}/{fname}")
                self.assertIsInstance(info["bytes"], int)
                n_files += 1
        self.assertEqual(n_files, 19)
        fixture_names = devlib.case_names("fixture")
        self.assertEqual(len(fixture_names), 10)
        for kind in ("derived", "sim", "wait"):
            for e in m[kind]:
                self.assertIn(e["base"], fixture_names, e["name"])
        confirm = next(e for e in m["fixtures"] if e["name"] == "confirm-1211pm")
        self.assertEqual(confirm["source_sha"], "5bbbc2a1e687a08f53dd99f0251adc7d5f3bf4b9")
        self.assertEqual(confirm["nows"], [])
        matrix = devlib.default_matrix()
        self.assertEqual(len(matrix), 39)
        self.assertEqual(len({name for name, _, _ in matrix}), 18)
        self.assertNotIn("confirm-1211pm", {name for name, _, _ in matrix})
        self.assertEqual(collections.Counter(mode for _, _, mode in matrix), {"dry": 34, "sim": 3, "wait": 2})
        self.assertEqual(m["limits"], devlib.LIMITS)
        hw = m["history_window"]
        self.assertEqual((hw["until"], hw["count"]), (devlib.HISTORY_UNTIL, devlib.HISTORY_COUNT))

    def test_blob_integrity(self):
        self.assertEqual(devlib.git_blob_sha1(b"{\n}\n"), "2c63c0851048d8f7bff41ecf0f8cee05f52fd120")
        for e in devlib.manifest()["fixtures"]:
            for fname, info in e["files"].items():
                with self.subTest(fixture=e["name"], file=fname):
                    p = devlib.fixture_file(e["name"], fname)
                    self.assertTrue(p.is_file(), f"fixture 없음 — WS7 계약 fixtures 확인: {e['name']}/{fname}")
                    data = p.read_bytes()
                    self.assertEqual(len(data), info["bytes"])
                    self.assertEqual(devlib.git_blob_sha1(data), info["blob"])

    def test_gitattributes(self):
        p = devlib.FIXTURES_DIR / ".gitattributes"
        self.assertTrue(p.is_file())
        lines = [ln.strip() for ln in p.read_bytes().decode("utf-8").splitlines()]
        self.assertIn("* -text", lines)

    def test_facts_match(self):
        for e in devlib.manifest()["fixtures"]:
            with self.subTest(fixture=e["name"]):
                scores, state = devlib.load_fixture(e["name"])
                self.assertEqual(devlib.facts_of(scores, state), e["facts"])

    def test_derived_ops(self):
        raw_scores = json.loads(devlib.fixture_file("normal-1211pm", "scores.json").read_bytes().decode("utf-8"))
        raw_state = json.loads(devlib.fixture_file("inc0-1209am", "push_state.json").read_bytes().decode("utf-8"))

        sc, st = devlib.load_fixture("us-confirm-1212")
        self.assertEqual(sc["trade_date"]["us"], "2026-12-11")
        self.assertEqual(sc["session"]["us"]["confirmed"], "2026-12-11")
        self.assertEqual(sc["as_of"], "2026-12-12 05:51")
        self.assertEqual(list(sc), list(raw_scores), "set 은 키 순서를 바꾸지 않는다")
        self.assertIsNotNone(st)

        for name in ("inc0-1209am+force-us", "sim-force-us"):
            with self.subTest(case=name):
                _, st = devlib.load_fixture(name)
                pend = st["pending"]["us"]
                self.assertEqual(list(pend), ["AAPL", "GOOG", "NVDA"])
                for t in pend:
                    self.assertEqual(pend[t], {"dir": 1, "n": 1, "td": "2026-12-03"})
                self.assertEqual({t: st["last"][t]["total"] for t in pend}, {"AAPL": 41, "GOOG": 55, "NVDA": 36})
                self.assertEqual(len(st["pending"]["kr"]), len(raw_state["pending"]["kr"]))

        sc, _ = devlib.load_fixture("empty-arrays")
        self.assertEqual((sc["kr"], sc["us"]), ([], []))
        self.assertIn("market", sc)
        sc, _ = devlib.load_fixture("empty-nomarket")
        self.assertEqual((sc["kr"], sc["us"]), ([], []))
        self.assertNotIn("market", sc)
        self.assertNotIn("market_trend", sc)

        st = devlib.force_pending({"us": [{"ticker": "X", "total": 30, "gate": "below"}, {"ticker": None, "total": 1}]},
                                  None, "us", 3, -12, "2026-12-01")
        self.assertEqual(st["last"], {"X": {"total": 42, "gate": "below", "date": "2026-12-01"}})
        self.assertEqual(st["pending"], {"us": {"X": {"dir": -1, "n": 1, "td": "2026-12-01"}}})
        self.assertEqual(st["brief"], {})

        # 두 번 불러도(그리고 돌려받은 값을 고쳐도) 기본 fixture 는 그대로다.
        a, _ = devlib.load_fixture("normal-1211pm")
        self.assertEqual(a, raw_scores)
        a["kr"].clear()
        a["as_of"] = "x"
        b, _ = devlib.load_fixture("normal-1211pm")
        self.assertEqual(b, raw_scores)
        _, st2 = devlib.load_fixture("inc0-1209am")
        self.assertEqual(st2, raw_state)
        self.assertEqual(st2["pending"]["us"], {})

    def test_legacy_no_state(self):
        sc, st = devlib.load_fixture("legacy-1014am")
        self.assertIsNone(st)
        self.assertNotIn("trade_date", sc)
        self.assertEqual(len(sc), 17)
        p = devlib.fixture_file("legacy-1014am", "push_state.json")
        self.assertEqual(p, devlib.FIXTURES_DIR / "legacy-1014am" / "push_state.json")
        self.assertFalse(p.exists())
        with self.assertRaises(ValueError) as cm:
            devlib.fixture_file("us-confirm-1212", "scores.json")
        self.assertIn("fixture 없음 — WS7 계약 fixtures 확인", str(cm.exception))
        with self.assertRaises(ValueError):
            devlib.fixture_file("normal-1211pm", "candles.json")
        c = devlib.load_case("sim-legacy-nostate")
        self.assertEqual((c.kind, c.mode, c.base, c.state), ("sim", "sim", "legacy-1014am", None))

    def test_history_provenance(self):
        repo = _history_repo(self)
        files = [(e["name"], fname, e["source_sha"], info["from"], info["blob"])
                 for e in devlib.manifest()["fixtures"] for fname, info in e["files"].items()]
        self.assertEqual(len(files), 19)
        missing = sorted({sha[:7] for _, _, sha, _, _ in files if not devlib.has_commit(repo, sha)})
        if missing:
            _no_history(self, f"출처 커밋 없음 {missing}")
        for name, fname, sha, src, blob in files:
            with self.subTest(fixture=name, file=fname):
                self.assertEqual(devlib.git_text(repo, "rev-parse", f"{sha}:{src}"), blob)

    def test_history_window(self):
        with tempfile.TemporaryDirectory(prefix="msnogit-") as d:
            with self.assertRaises(devlib.HistoryUnavailable):
                devlib.scores_history(d)
        repo = _history_repo(self)
        try:
            ents = devlib.scores_history(repo)
        except devlib.HistoryUnavailable as e:
            _no_history(self, e)
        hw = devlib.manifest()["history_window"]
        self.assertEqual(len(ents), 216)
        self.assertEqual(ents[0].sha, "e5ba9483954ffe3d50b907b7b5983b94eb30dbae")
        self.assertEqual(ents[-1].sha, "513c763c3160c67e4969635d5a0ef4f6f5827039")
        with_session = sum(1 for e in ents if "trade_date" in e.data and "session" in e.data)
        self.assertEqual(with_session, 214)
        self.assertEqual((ents[0].sha, ents[-1].sha, with_session), (hw["newest"], hw["oldest"], hw["with_session"]))
        self.assertTrue(ents[0].committed_at.startswith("2026-12-10"), ents[0].committed_at)
        self.assertIsInstance(ents[0].data, dict)


if __name__ == "__main__":
    devlib.take_repo_arg()
    unittest.main(verbosity=2)
