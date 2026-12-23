#!/usr/bin/env python3
"""자기 점검(tools/selfcheck.py) 시험. 네트워크·비밀 없음.

  python -m unittest discover -s tools/dev/tests -p "test_selfcheck.py" -v

실제 사고를 재현한다: 12/20 발굴 미국편 소실 · 12/8~12/10 점수 사고(fixtures/inc0-*) · 12/19 스레드 글 실패.
새 데이터 파일·새 워크플로가 점검 목록(EXPECT_DATA · EXPECT_WORKFLOWS)에 없으면 여기서 실패한다.
"""
import datetime as dt
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import _devpath  # noqa: F401
import devlib

SCRIPT = devlib.REPO_ROOT / "tools" / "selfcheck.py"
sc = devlib.import_from_path(SCRIPT, "selfcheck")

KST = dt.timezone(dt.timedelta(hours=9))
UTC = dt.timezone.utc


def kst(y, mo, d, h=0, mi=0) -> dt.datetime:
    return dt.datetime(y, mo, d, h, mi, tzinfo=KST)


def C(id_, status, **kw):
    kw.setdefault("group", "시험")
    kw.setdefault("title", id_)
    return sc.Check(id=id_, status=status, **kw)


def by_id(checks) -> dict:
    return {c.id: c for c in checks}


def bad(checks) -> dict:
    return {c.id: c.status for c in checks if c.status != sc.OK}


def fixture_scores(name: str) -> dict:
    return json.loads((devlib.FIXTURES_DIR / name / "scores.json").read_text(encoding="utf-8"))


# ───────────────────────────── Task 1: 뼈대 ─────────────────────────────
class TimeHelpers(unittest.TestCase):
    def test_parse_kst_with_suffix(self):
        self.assertEqual(sc.parse_kst("2026-11-28 19:22   🛑 한국장 휴장(주말)"), kst(2026, 11, 28, 19, 22))
        self.assertEqual(sc.parse_kst("2026-12-23 19:22"), kst(2026, 12, 23, 19, 22))
        for junk in (None, "", "x", 3, "2026-13-40 99:99"):
            self.assertIsNone(sc.parse_kst(junk), junk)

    def test_parse_iso_accepts_z_and_offset(self):
        a = sc.parse_iso("2026-12-20T01:24:59+00:00")
        self.assertEqual(a, sc.parse_iso("2026-12-20T01:24:59Z"))
        self.assertEqual(a, dt.datetime(2026, 12, 20, 1, 24, 59, tzinfo=UTC))
        for junk in (None, "", "어제", 7):
            self.assertIsNone(sc.parse_iso(junk), junk)

    def test_fmt_kst_and_span(self):
        self.assertEqual(sc.fmt_kst(dt.datetime(2026, 12, 23, 10, 22, tzinfo=UTC)), "12/23(수) 19:22")
        self.assertEqual(sc.fmt_span(0.5), "30분")
        self.assertEqual(sc.fmt_span(26), "26시간")
        self.assertEqual(sc.fmt_span(84), "3일 12시간")


class MergeState(unittest.TestCase):
    NOW = kst(2026, 12, 23, 22, 40)

    def test_merge_first_run_empty_prev(self):
        st = sc.merge_state({}, [C("a.x", sc.FAIL), C("a.y", sc.OK)], ["a."], self.NOW)
        self.assertEqual(st["v"], 1)
        self.assertEqual(st["overall"], sc.FAIL)
        self.assertEqual(st["counts"], {"ok": 1, "warn": 0, "fail": 1})
        self.assertEqual(st["open"]["a.x"]["since"], "2026-12-23T13:40:00+00:00")
        self.assertEqual(st["checked_at_kst"], "2026-12-23 22:40")
        self.assertEqual(len(st["history"]), 1)
        self.assertEqual(st["history"][0]["fail"], ["a.x"])

    def test_merge_keeps_since(self):
        first = sc.merge_state({}, [C("a.x", sc.FAIL)], ["a."], self.NOW)
        later = self.NOW + dt.timedelta(hours=6)
        second = sc.merge_state(first, [C("a.x", sc.FAIL)], ["a."], later)
        self.assertEqual(second["open"]["a.x"]["since"], first["open"]["a.x"]["since"])
        self.assertEqual(second["open"]["a.x"]["last_seen"], "2026-12-23T19:40:00+00:00")
        self.assertEqual(len(second["history"]), 2)

    def test_merge_resolves_within_scope(self):
        first = sc.merge_state({}, [C("a.x", sc.FAIL, title="엑스 고장")], ["a."], self.NOW)
        later = self.NOW + dt.timedelta(hours=6)
        second = sc.merge_state(first, [C("a.x", sc.OK)], ["a."], later)
        self.assertEqual(second["open"], {})
        self.assertEqual(second["overall"], sc.OK)
        r = second["resolved"][-1]
        self.assertEqual((r["id"], r["was"], r["title"]), ("a.x", sc.FAIL, "엑스 고장"))
        self.assertEqual(r["resolved_at"], "2026-12-23T19:40:00+00:00")
        # 사라진 id(동적 항목)도 scope 안이면 해결로 본다
        third = sc.merge_state(first, [], ["a."], later)
        self.assertEqual(third["open"], {})
        self.assertEqual(third["resolved"][-1]["id"], "a.x")

    def test_merge_keeps_out_of_scope_open(self):
        first = sc.merge_state({}, [C("push.brief", sc.FAIL, title="브리핑 안 나감")], ["push."], self.NOW)
        # 다음 점검은 push 를 판정하지 않았다(창 밖) → 그대로 열려 있어야 한다
        second = sc.merge_state(first, [C("data.x", sc.OK)], ["data."], self.NOW + dt.timedelta(hours=8))
        self.assertIn("push.brief", second["open"])
        self.assertEqual(second["overall"], sc.FAIL)
        self.assertEqual(second["resolved"], [])
        carried = [c for c in second["checks"] if c["id"] == "push.brief"]
        self.assertEqual(len(carried), 1)
        self.assertTrue(carried[0].get("carried"))
        self.assertEqual(carried[0]["since"], first["open"]["push.brief"]["since"])
        # 3일 넘게 다시 판정하지 못하면 버린다(영원히 남지 않게)
        third = sc.merge_state(second, [C("data.x", sc.OK)], ["data."], self.NOW + dt.timedelta(days=4))
        self.assertNotIn("push.brief", third["open"])
        self.assertEqual(third["overall"], sc.OK)

    def test_merge_confirm_downgrades_then_fails(self):
        chk = [C("site.home", sc.FAIL, confirm=True)]
        first = sc.merge_state({}, chk, ["site."], self.NOW)
        self.assertEqual(first["overall"], sc.WARN)
        self.assertEqual(first["open"]["site.home"]["status"], sc.WARN)
        self.assertTrue(first["open"]["site.home"]["pending"])
        second = sc.merge_state(first, chk, ["site."], self.NOW + dt.timedelta(hours=1))
        self.assertEqual(second["overall"], sc.FAIL)
        self.assertEqual(second["open"]["site.home"]["status"], sc.FAIL)
        self.assertNotIn("pending", second["open"]["site.home"])
        self.assertEqual(second["open"]["site.home"]["since"], first["open"]["site.home"]["since"])

    def test_merge_corrupt_prev(self):
        for prev in ([], None, "x", {"open": 3, "resolved": "x", "history": {}, "metrics": []},
                     {"open": {"a.x": "문자열"}, "resolved": [3, {"id": "b"}], "history": [1, 2]}):
            st = sc.merge_state(prev, [C("a.x", sc.WARN)], ["a."], self.NOW)
            self.assertEqual(st["overall"], sc.WARN, prev)
            self.assertEqual(st["open"]["a.x"]["since"], "2026-12-23T13:40:00+00:00", prev)
            json.dumps(st)

    def test_history_and_resolved_bounded(self):
        old = (self.NOW - dt.timedelta(days=9)).astimezone(UTC).isoformat(timespec="seconds")
        recent = (self.NOW - dt.timedelta(days=2)).astimezone(UTC).isoformat(timespec="seconds")
        prev = {"history": [{"t": recent, "overall": "ok", "fail": [], "warn": []}] * 200,
                "resolved": [{"id": "old", "was": "fail", "resolved_at": old},
                             {"id": "new", "was": "fail", "resolved_at": recent}]}
        st = sc.merge_state(prev, [C("a.x", sc.OK)], ["a."], self.NOW)
        self.assertEqual(len(st["history"]), 80)
        self.assertEqual([r["id"] for r in st["resolved"]], ["new"])

    def test_merge_carries_metrics(self):
        st = sc.merge_state({"metrics": {"gems.us.count": 48}}, [], [], self.NOW)
        self.assertEqual(st["metrics"], {"gems.us.count": 48})
        st = sc.merge_state({"metrics": {"gems.us.count": 48}}, [], [], self.NOW, metrics={"gems.kr.count": 125})
        self.assertEqual(st["metrics"], {"gems.kr.count": 125})


class Render(unittest.TestCase):
    NOW = kst(2026, 12, 23, 22, 40)

    def test_render_sections(self):
        first = sc.merge_state({}, [C("data.old", sc.FAIL, title="예전 고장")], ["data."], self.NOW - dt.timedelta(days=1))
        st = sc.merge_state(first, [
            C("data.gems.us", sc.FAIL, group="데이터", title="발굴 미국편 목록이 없음", detail="gems.json 의 us 가 비어 있음",
              impact="발굴 탭 미국편에 목록이 안 보임", hint="클로드에게 '발굴 미국편 고쳐 줘'"),
            C("threads.post.W51-3", sc.WARN, group="스레드", title="스레드 글 1건 실패", detail="HTTP 400"),
            C("data.scores.age", sc.OK, group="데이터", title="점수 갱신 시각", detail="2시간 전"),
        ], ["data.", "threads."], self.NOW)
        md = sc.render_markdown(st)
        self.assertIn("# 매수스카우터 자기 점검 — 🚨 문제 1건 · ⚠️ 주의 1건", md)
        self.assertIn("점검 시각 2026-12-23 22:40 KST", md)
        for part in ("## 🚨 문제", "### 발굴 미국편 목록이 없음", "처음 관측: 12/23(수) 22:40", "앱 영향: 발굴 탭 미국편에 목록이 안 보임",
                     "다음 행동: 클로드에게 '발굴 미국편 고쳐 줘'", "## ⚠️ 주의", "스레드 글 1건 실패", "## 최근 해결됨", "예전 고장",
                     "## 전체 항목", "| 묶음 | 항목 | 상태 | 근거 |", "| 데이터 | 점수 갱신 시각 | ✅ | 2시간 전 |"):
            self.assertIn(part, md)

    def test_render_all_ok(self):
        st = sc.merge_state({}, [C("data.scores.age", sc.OK, group="데이터", title="점수 갱신 시각")], ["data."], self.NOW)
        md = sc.render_markdown(st)
        self.assertIn("# 매수스카우터 자기 점검 — ✅ 전부 정상", md)
        self.assertNotIn("## 🚨 문제", md)
        self.assertNotIn("## ⚠️ 주의", md)

    def test_render_escapes_table_pipes(self):
        st = sc.merge_state({}, [C("a.x", sc.OK, group="데이터", title="가|나", detail="한 줄\n두 줄 | 셋")], ["a."], self.NOW)
        row = [ln for ln in sc.render_markdown(st).splitlines() if ln.startswith("| 데이터 |")][0]
        self.assertEqual(row.count("|"), 5)
        self.assertNotIn("\n", row)


if __name__ == "__main__":
    unittest.main()
