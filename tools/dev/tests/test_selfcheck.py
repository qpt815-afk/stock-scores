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


# ───────────────────────────── Task 2: 데이터 ─────────────────────────────
H = dt.timedelta(hours=1)
D = dt.timedelta(days=1)


def gems_doc(kr=(69, 56), us=(16, 32), gen="2026-12-20T01:24:59+00:00"):
    def market(n):
        return None if n is None else {"A": [{"ticker": f"A{i}"} for i in range(n[0])],
                                       "B": [{"ticker": f"B{i}"} for i in range(n[1])]}
    by = {m: gen for m, n in (("kr", kr), ("us", us)) if n is not None}
    return {"version": "gems-0.3", "generated_at": gen, "generated_at_by_market": by, "kr": market(kr), "us": market(us)}


def timing_doc(status=None, counts=None, as_of="2026-12-23 19:32", trade_date=None, confirmed=None):
    return {"version": "gems-timing-1", "as_of": as_of,
            "status": status or {"kr": "ok", "us": "ok"},
            "counts": counts or {"kr": {"listed": 125, "scored": 125}, "us": {"listed": 48, "scored": 48}},
            "trade_date": trade_date or {"kr": "2026-12-23", "us": "2026-12-22"},
            "session": {m: {"confirmed": d, "intraday": False}
                        for m, d in (confirmed or {"kr": "2026-12-23", "us": "2026-12-22"}).items()}}


def candles_doc(tickers):
    return {"as_of": "2026-12-23 19:22", "stocks": {t: [[1, 2, 0.5, 1.5]] for t in tickers}}


class Scores(unittest.TestCase):
    def test_scores_normal_fixtures_no_alarm(self):
        for name in ("normal-1204am", "weekend-1128pm", "holiday-us-1127am", "monday-1130am", "normal-1211pm"):
            s = fixture_scores(name)
            now = sc.parse_kst(s["as_of"]) + H
            self.assertEqual(bad(sc.check_scores(s, now)), {}, name)

    def test_scores_stale_17h_warn_27h_fail(self):
        s = fixture_scores("normal-1204am")
        t = sc.parse_kst(s["as_of"])
        self.assertEqual(by_id(sc.check_scores(s, t + 15 * H))["data.scores.age"].status, sc.OK)
        self.assertEqual(by_id(sc.check_scores(s, t + 17 * H))["data.scores.age"].status, sc.WARN)
        c = by_id(sc.check_scores(s, t + 27 * H))["data.scores.age"]
        self.assertEqual(c.status, sc.FAIL)
        self.assertEqual(c.title, "점수가 27시간째 그대로")
        self.assertIn("12/4(금) 05:48", c.detail)
        self.assertTrue(c.impact and c.hint)

    def test_scores_incident_fixture_fails_health(self):
        s = fixture_scores("inc0-1209am")   # 12/8~12/10 사고: 미국 시세가 12/04 에 멈춤, 엔진 치명 경고 10회 연속
        r = by_id(sc.check_scores(s, sc.parse_kst(s["as_of"]) + H))
        self.assertEqual(r["data.scores.health"].status, sc.FAIL)
        self.assertIn("10회 연속", r["data.scores.health"].title)
        self.assertIn("미국: 시세 수집 0/50종목", r["data.scores.health"].detail)
        self.assertEqual(r["data.scores.us"].status, sc.WARN)     # 반영 12-04 · 확정 12-08 → 평일 2일 뒤처짐
        self.assertIn("2026-12-04", r["data.scores.us"].detail)
        self.assertEqual(r["data.scores.kr"].status, sc.OK)

    def test_scores_health_streak_one_is_warn(self):
        s = fixture_scores("normal-1204am")
        s["health"] = {"status": "CRITICAL", "critical": ["환율 조회 실패(carry)"], "streak": 1}
        c = by_id(sc.check_scores(s, sc.parse_kst(s["as_of"]) + H))["data.scores.health"]
        self.assertEqual(c.status, sc.WARN)
        self.assertIn("환율 조회 실패", c.detail)

    def test_scores_missing_and_malformed(self):
        now = kst(2026, 12, 23, 22, 40)
        for junk in (None, {}, [], "x", 7):
            r = sc.check_scores(junk, now)
            self.assertEqual([(c.id, c.status) for c in r], [("data.scores.file", sc.FAIL)], junk)
        r = by_id(sc.check_scores({"as_of": "2026-12-23 19:22", "kr": 3, "us": [{"total": 50}] * 50,
                                   "health": {"status": "OK", "critical": [], "streak": 0},
                                   "trade_date": "문자열", "session": []}, now))
        self.assertEqual(r["data.scores.kr"].status, sc.FAIL)
        self.assertEqual(r["data.scores.us"].status, sc.OK)
        r = by_id(sc.check_scores({"as_of": None, "kr": [], "us": None, "health": "x"}, now))
        self.assertEqual(r["data.scores.age"].status, sc.FAIL)
        self.assertEqual(r["data.scores.us"].status, sc.FAIL)

    def test_scores_few_rows(self):
        s = fixture_scores("normal-1204am")
        now = sc.parse_kst(s["as_of"]) + H
        s["us"] = s["us"][:44]
        self.assertEqual(by_id(sc.check_scores(s, now))["data.scores.us"].status, sc.WARN)
        s["us"] = s["us"][:29]
        c = by_id(sc.check_scores(s, now))["data.scores.us"]
        self.assertEqual(c.status, sc.FAIL)
        self.assertIn("29", c.detail)

    def test_scores_legacy_fixture_has_no_fail(self):
        s = fixture_scores("legacy-1014am")   # health · trade_date · session 이 없던 옛 출력
        r = sc.check_scores(s, sc.parse_kst(s["as_of"]) + H)
        self.assertNotIn(sc.FAIL, [c.status for c in r])


class Candles(unittest.TestCase):
    def test_candles_ok_and_missing(self):
        s = fixture_scores("normal-1204am")
        tickers = [r["ticker"] for m in ("kr", "us") for r in s[m]]
        self.assertEqual(bad(sc.check_candles(candles_doc(tickers), s)), {})
        self.assertEqual(bad(sc.check_candles(candles_doc(tickers[2:]), s)), {"data.candles": sc.WARN})
        c = sc.check_candles(candles_doc(tickers[: len(tickers) * 7 // 10]), s)
        self.assertEqual(bad(c), {"data.candles": sc.FAIL})
        for junk in (None, {}, {"stocks": []}, "x"):
            self.assertEqual(bad(sc.check_candles(junk, s)), {"data.candles": sc.FAIL}, junk)
        self.assertEqual(bad(sc.check_candles(candles_doc(tickers), None)), {})   # 점수가 없어도 차트만으로 판정


class Gems(unittest.TestCase):
    NOW = kst(2026, 12, 23, 22, 40)

    def test_gems_us_null_is_fail(self):
        # 2026-12-20 주간 발굴이 미국 계산에 실패하고도 '성공'으로 끝나 us 가 null 이 된 실제 사고
        checks, metrics = sc.check_gems(gems_doc(us=None), {"gems.kr.count": 127, "gems.us.count": 48}, self.NOW)
        r = by_id(checks)
        self.assertEqual(r["data.gems.us"].status, sc.FAIL)
        self.assertEqual(r["data.gems.us"].title, "발굴 미국편 목록이 없음")
        self.assertIn("직전에는 48종목", r["data.gems.us"].detail)
        self.assertIn("12/20(일) 10:24", r["data.gems.us"].detail)
        self.assertTrue(r["data.gems.us"].impact and r["data.gems.us"].hint)
        # 안내가 찾으라고 하는 로그 줄은 발굴 실행(screener/run.py)이 찍는 '[us] 실패' 다(그 줄은 screener/tests 가 고정한다)
        self.assertIn("'[us] 실패'", r["data.gems.us"].hint)
        self.assertEqual(r["data.gems.kr"].status, sc.OK)
        self.assertEqual(metrics, {"gems.kr.count": 125, "gems.us.count": 48})   # 미국은 마지막 정상 수를 기억

    def test_gems_both_markets_ok(self):
        checks, metrics = sc.check_gems(gems_doc(), {}, self.NOW)
        self.assertEqual(bad(checks), {})
        self.assertEqual(metrics, {"gems.kr.count": 125, "gems.us.count": 48})
        self.assertIn("125종목", by_id(checks)["data.gems.kr"].detail)

    def test_gems_zero_and_collapse_warn(self):
        checks, metrics = sc.check_gems(gems_doc(kr=(20, 10), us=(0, 0)), {"gems.kr.count": 125, "gems.us.count": 48}, self.NOW)
        r = by_id(checks)
        self.assertEqual(r["data.gems.us"].status, sc.WARN)
        self.assertIn("0개", r["data.gems.us"].title)
        self.assertEqual(r["data.gems.kr"].status, sc.WARN)
        self.assertIn("125 → 30", r["data.gems.kr"].detail)
        self.assertEqual(metrics, {"gems.kr.count": 30, "gems.us.count": 48})
        # 절반 이상이면 정상(매주 조금씩 바뀐다)
        checks, _ = sc.check_gems(gems_doc(kr=(40, 30)), {"gems.kr.count": 125}, self.NOW)
        self.assertEqual(by_id(checks)["data.gems.kr"].status, sc.OK)

    def test_gems_age_9d_warn_11d_fail(self):
        gen = sc.parse_iso("2026-12-20T01:24:59+00:00")
        for days, want in ((7, sc.OK), (9, sc.WARN), (11, sc.FAIL)):
            checks, _ = sc.check_gems(gems_doc(), {}, gen + days * D)
            self.assertEqual(by_id(checks)["data.gems.kr"].status, want, days)
            self.assertEqual(by_id(checks)["data.gems.us"].status, want, days)
        c = by_id(sc.check_gems(gems_doc(), {}, gen + 11 * D)[0])["data.gems.us"]
        self.assertIn("11일째", c.title)

    def test_gems_malformed(self):
        for junk in (None, [], "x", {}):
            checks, metrics = sc.check_gems(junk, {"gems.us.count": 48}, self.NOW)
            self.assertEqual(bad(checks), {"data.gems.file": sc.FAIL}, junk)
            self.assertEqual(metrics, {"gems.us.count": 48})
        checks, _ = sc.check_gems({"generated_at_by_market": "x", "kr": [], "us": 3}, {}, self.NOW)
        self.assertEqual(bad(checks), {"data.gems.kr": sc.FAIL, "data.gems.us": sc.FAIL})


class GemsTiming(unittest.TestCase):
    NOW = kst(2026, 12, 23, 22, 40)
    ALL = [f"T{i}" for i in range(173)]

    def test_timing_ok(self):
        r = sc.check_gems_timing(timing_doc(), candles_doc(self.ALL), gems_doc(), self.NOW)
        self.assertEqual(bad(r), {})
        self.assertEqual({c.id for c in r}, {"data.gems_timing.file", "data.gems_timing.age", "data.gems_timing.kr",
                                             "data.gems_timing.us", "data.gems_candles"})

    def test_timing_not_duplicated_when_gems_missing(self):
        t = timing_doc(status={"kr": "ok", "us": "empty"},
                       counts={"kr": {"listed": 125, "scored": 125}, "us": {"listed": 0, "scored": 0}})
        r = sc.check_gems_timing(t, candles_doc(self.ALL[:125]), gems_doc(us=None), self.NOW)
        self.assertEqual(bad(r), {})                                   # 원인(목록 없음)은 check_gems 가 이미 보고한다
        self.assertNotIn("data.gems_timing.us", {c.id for c in r})

    def test_timing_empty_with_list_is_fail(self):
        for st in ("empty", "partial", "failed", None, 3):
            t = timing_doc(status={"kr": "ok", "us": st})
            r = by_id(sc.check_gems_timing(t, candles_doc(self.ALL), gems_doc(), self.NOW))
            self.assertEqual(r["data.gems_timing.us"].status, sc.FAIL, st)
            self.assertEqual(r["data.gems_timing.kr"].status, sc.OK, st)

    def test_timing_partial_scored_warn(self):
        t = timing_doc(counts={"kr": {"listed": 125, "scored": 125}, "us": {"listed": 48, "scored": 40}})
        r = by_id(sc.check_gems_timing(t, candles_doc(self.ALL), gems_doc(), self.NOW))
        self.assertEqual(r["data.gems_timing.kr"].status, sc.OK)
        self.assertEqual(r["data.gems_timing.us"].status, sc.WARN)
        self.assertIn("40/48", r["data.gems_timing.us"].detail)

    def test_timing_carry_on_latest_session_is_ok(self):
        # 2026-12-24 새벽 실제 상태: 밤사이 새 수집이 거꾸로 가서 직전 값을 지킨 것(carry) — 거래일은 확정 세션과 같다
        t = timing_doc(status={"kr": "carry", "us": "ok"}, as_of="2026-12-24 05:57")
        c = by_id(sc.check_gems_timing(t, candles_doc(self.ALL), gems_doc(), kst(2026, 12, 24, 6, 0)))["data.gems_timing.kr"]
        self.assertEqual(c.status, sc.OK)
        self.assertIn("직전 값 유지", c.detail)

    def test_timing_carry_behind_confirmed_session_warns(self):
        t = timing_doc(status={"kr": "carry", "us": "ok"}, trade_date={"kr": "2026-12-22", "us": "2026-12-22"})
        c = by_id(sc.check_gems_timing(t, candles_doc(self.ALL), gems_doc(), self.NOW))["data.gems_timing.kr"]
        self.assertEqual(c.status, sc.WARN)              # 지킨 값이 확정 거래일보다 옛날이면 진짜 뒤처진 것
        self.assertIn("2026-12-22", c.detail)
        self.assertIn("2026-12-23", c.detail)
        for junk in ({"trade_date": {"kr": None, "us": None}}, {"confirmed": {"kr": None, "us": None}}):
            t = timing_doc(status={"kr": "carry", "us": "ok"}, **junk)
            t["trade_date"] = junk.get("trade_date", t["trade_date"])
            c = by_id(sc.check_gems_timing(t, candles_doc(self.ALL), gems_doc(), self.NOW))["data.gems_timing.kr"]
            self.assertEqual(c.status, sc.WARN, junk)    # 거래일을 알 수 없으면 주의로 남긴다

    def test_timing_stale(self):
        t = sc.parse_kst("2026-12-23 19:32")
        for hours, want in ((15, sc.OK), (17, sc.WARN), (27, sc.FAIL)):
            r = by_id(sc.check_gems_timing(timing_doc(), candles_doc(self.ALL), gems_doc(), t + hours * H))
            self.assertEqual(r["data.gems_timing.age"].status, want, hours)

    def test_timing_missing_files(self):
        r = sc.check_gems_timing(None, candles_doc(self.ALL), gems_doc(), self.NOW)
        self.assertEqual(bad(r), {"data.gems_timing.file": sc.FAIL})
        for junk in (None, {}, {"stocks": 3}):
            r = sc.check_gems_timing(timing_doc(), junk, gems_doc(), self.NOW)
            self.assertEqual(bad(r), {"data.gems_candles": sc.FAIL}, junk)

    def test_gems_candles_short_warn(self):
        r = sc.check_gems_timing(timing_doc(), candles_doc(self.ALL[:100]), gems_doc(), self.NOW)   # 173종목 중 100
        self.assertEqual(bad(r), {"data.gems_candles": sc.WARN})


class Inventory(unittest.TestCase):
    def test_inventory_real_repo_matches(self):
        """앱 코드(index.html · *.js)가 받아 가는 데이터 파일이 점검 목록과 정확히 같아야 한다.
        실패하면: 새 파일을 tools/selfcheck.py 의 EXPECT_DATA 에 넣고 check_* 에 판정을 추가(또는 IGNORE_JSON 에)."""
        found = sc.discover_data_files(devlib.REPO_ROOT)
        self.assertEqual(found - sc.IGNORE_JSON, set(sc.EXPECT_DATA))
        self.assertEqual(bad(sc.check_inventory(devlib.REPO_ROOT)), {})

    def test_inventory_new_file_warns(self):
        with tempfile.TemporaryDirectory(prefix="msinv-") as d:
            root = Path(d)
            (root / "index.html").write_text(
                '<script>fetch("https://raw.githubusercontent.com/o/r/main/scores.json?t=1").then(function(r){return r.json()})'
                '</script><link rel="manifest" href="manifest.json">', encoding="utf-8")
            (root / "gems.js").write_text(
                'var U="https://x/main/gems.json";var T=U.replace(/gems\\.json$/,"gems_timing.json");'
                'var N=U.replace(/gems\\.json$/,"news_feed.json");', encoding="utf-8")
            self.assertEqual(sc.discover_data_files(root), {"scores.json", "manifest.json", "gems.json", "gems_timing.json",
                                                            "news_feed.json"})
            r = sc.check_inventory(root)
            self.assertEqual(bad(r), {"data.inventory.news_feed.json": sc.WARN})
            self.assertIn("EXPECT_DATA", by_id(r)["data.inventory.news_feed.json"].hint)

    def test_inventory_unreadable_root_warns(self):
        with tempfile.TemporaryDirectory(prefix="msinv-") as d:
            self.assertEqual(bad(sc.check_inventory(Path(d))), {"data.inventory": sc.WARN})   # 앱 파일이 하나도 없음


# ───────────────────────────── Task 3: 로봇 · 푸시 · 스레드 ─────────────────────────────
def run(event, conclusion, created: dt.datetime, status="completed") -> dict:
    iso = created.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"event": event, "status": status, "conclusion": conclusion, "created_at": iso,
            "run_started_at": iso, "updated_at": iso, "head_branch": "main"}


def wf_list(states=None) -> list:
    states = states or {}
    return [{"name": f, "state": states.get(f, "active"),
             "path": "dynamic/pages/pages-build-deployment" if f == "pages-build-deployment" else f".github/workflows/{f}"}
            for f in sc.EXPECT_WORKFLOWS]


def green_runs() -> dict:
    """2026-12-23(수) 22:40 KST 기준, 12/23 실제 실행 기록과 같은 모양의 '전부 정상'."""
    d = lambda h, mi: kst(2026, 12, 23, h, mi)   # noqa: E731
    return {
        "daily-scores.yml": [run("workflow_dispatch", "success", d(19, 13)), run("schedule", "success", d(9, 47)),
                             run("workflow_dispatch", "success", d(5, 47)), run("schedule", "success", d(2, 32))],
        "push-alerts.yml": [run("workflow_run", "success", d(19, 22)), run("schedule", "success", d(12, 17))],
        "gems-timing.yml": [run("workflow_run", "success", d(19, 22)), run("workflow_run", "success", d(9, 57))],
        "gems-weekly.yml": [run("schedule", "success", kst(2026, 12, 20, 10, 24))],
        "threads-post.yml": [run("schedule", "success", d(19, 30)), run("workflow_run", "success", d(19, 22))],
        "web-smoke.yml": [run("push", "success", kst(2026, 12, 17, 0, 27))],
        "gems-tests.yml": [run("push", "success", kst(2026, 12, 17, 0, 27))],
        "pages-build-deployment": [run("dynamic", "success", d(19, 32)), run("dynamic", "cancelled", d(19, 22))],
    }


WF_FILES = ["daily-scores.yml", "gems-tests.yml", "gems-timing.yml", "gems-weekly.yml", "ios-testflight.yml",
            "push-alerts.yml", "threads-post.yml", "web-smoke.yml"]


class Workflows(unittest.TestCase):
    NOW = kst(2026, 12, 23, 22, 40)

    def check(self, runs=None, states=None, files=None, now=None):
        return sc.check_workflows(wf_list(states), green_runs() if runs is None else runs,
                                  WF_FILES if files is None else files, now or self.NOW)

    def test_wf_all_green(self):
        r = self.check()
        self.assertEqual(bad(r), {})
        self.assertEqual({c.id for c in r}, {"robot.daily-scores.yml", "robot.daily-scores.yml.ontime", "robot.push-alerts.yml",
                                             "robot.gems-timing.yml", "robot.gems-weekly.yml", "robot.threads-post.yml",
                                             "robot.web-smoke.yml", "robot.gems-tests.yml", "robot.pages-build-deployment"})

    def test_wf_two_failures_fail_one_warn(self):
        runs = green_runs()
        runs["daily-scores.yml"][0]["conclusion"] = "failure"
        c = by_id(self.check(runs))["robot.daily-scores.yml"]
        self.assertEqual(c.status, sc.WARN)
        self.assertIn("1회 실패", c.title)
        runs["daily-scores.yml"][1]["conclusion"] = "failure"
        c = by_id(self.check(runs))["robot.daily-scores.yml"]
        self.assertEqual(c.status, sc.FAIL)
        self.assertEqual(c.title, "점수 갱신 로봇이 2회 연속 실패")
        self.assertIn("첫 실패 12/23(수) 09:47", c.detail)
        self.assertIn("마지막 성공 12/23(수) 05:47", c.detail)
        self.assertTrue(c.impact and c.hint)

    def test_wf_startup_failure_and_timeout_count_as_failure(self):
        runs = green_runs()
        runs["push-alerts.yml"] = [run("workflow_run", "timed_out", kst(2026, 12, 23, 19, 22)),
                                   run("workflow_run", "startup_failure", kst(2026, 12, 23, 9, 57))]
        c = by_id(self.check(runs))["robot.push-alerts.yml"]
        self.assertEqual(c.status, sc.FAIL)
        self.assertIn("성공 없음", c.detail)

    def test_wf_threads_capped_at_warn(self):
        runs = green_runs()
        runs["threads-post.yml"] = [run("schedule", "failure", kst(2026, 12, 23, h, 30)) for h in (19, 15, 11)]
        c = by_id(self.check(runs))["robot.threads-post.yml"]
        self.assertEqual(c.status, sc.WARN)       # 홍보용이라 가장 높아도 주의
        self.assertIn("3회 연속 실패", c.title)

    def test_wf_gap_warn_and_fail(self):
        for hours, want in ((15, sc.OK), (17, sc.WARN), (27, sc.FAIL)):     # 정상 간격이 최대 13시간 26분(05:47 → 19:13)
            runs = green_runs()
            runs["gems-timing.yml"] = [run("workflow_run", "success", self.NOW - hours * H)]
            c = by_id(self.check(runs))["robot.gems-timing.yml"]
            self.assertEqual(c.status, want, hours)
        self.assertIn("27시간째 돌지 않음", c.title)
        for days, want in ((6, sc.OK), (9, sc.WARN), (11, sc.FAIL)):
            runs = green_runs()
            runs["gems-weekly.yml"] = [run("schedule", "success", self.NOW - days * D)]
            self.assertEqual(by_id(self.check(runs))["robot.gems-weekly.yml"].status, want, days)
        runs = green_runs()                       # 스레드는 오래 안 돌아도 주의까지만
        runs["threads-post.yml"] = [run("schedule", "success", self.NOW - 5 * D)]
        self.assertEqual(by_id(self.check(runs))["robot.threads-post.yml"].status, sc.WARN)

    def test_wf_disabled_is_fail(self):
        c = by_id(self.check(states={"push-alerts.yml": "disabled_inactivity"}))["robot.push-alerts.yml"]
        self.assertEqual(c.status, sc.FAIL)
        self.assertIn("꺼져", c.title)
        self.assertIn("disabled_inactivity", c.detail)

    def test_wf_no_ontime_dispatch_warn(self):
        runs = green_runs()
        for r_ in runs["daily-scores.yml"]:
            r_["event"] = "schedule"              # 외부 스케줄러가 죽고 깃허브 지연 실행만 도는 상태
        r = by_id(self.check(runs))
        self.assertEqual(r["robot.daily-scores.yml"].status, sc.OK)
        self.assertEqual(r["robot.daily-scores.yml.ontime"].status, sc.WARN)
        self.assertIn("05:47", r["robot.daily-scores.yml.ontime"].detail)

    def test_wf_ontime_window(self):
        runs = green_runs()
        runs["daily-scores.yml"] = [run("workflow_dispatch", "success", kst(2026, 12, 23, 19, 25)),   # +12분: 인정
                                    run("schedule", "success", kst(2026, 12, 23, 9, 47))]
        self.assertEqual(by_id(self.check(runs))["robot.daily-scores.yml.ontime"].status, sc.OK)
        runs["daily-scores.yml"][0] = run("workflow_dispatch", "success", kst(2026, 12, 23, 14, 0))    # 수동 실행: 정시 아님
        self.assertEqual(by_id(self.check(runs))["robot.daily-scores.yml.ontime"].status, sc.WARN)
        runs["daily-scores.yml"][0] = run("workflow_dispatch", "success", kst(2026, 12, 22, 19, 13))   # 27시간 전: 창 밖
        self.assertEqual(by_id(self.check(runs))["robot.daily-scores.yml.ontime"].status, sc.WARN)

    def test_wf_unregistered_file_warn(self):
        r = self.check(files=WF_FILES + ["new-robot.yml"])
        self.assertEqual(bad(r), {"robot.unregistered.new-robot.yml": sc.WARN})
        self.assertIn("EXPECT_WORKFLOWS", by_id(r)["robot.unregistered.new-robot.yml"].hint)

    def test_wf_api_unavailable_single_warn(self):
        for wl, runs in ((None, None), (wf_list(), None), (None, green_runs())):
            r = sc.check_workflows(wl, runs, WF_FILES, self.NOW)
            self.assertEqual(bad(r), {"robot.api": sc.WARN})
            self.assertEqual([c.id for c in r], ["robot.api"])   # 로봇별 판정을 내지 않는다(직전 판정을 지우지 않게)

    def test_wf_runs_missing_for_one(self):
        runs = green_runs()
        del runs["gems-weekly.yml"]
        self.assertEqual(bad(self.check(runs)), {"robot.gems-weekly.yml": sc.WARN})

    def test_wf_skipped_runs_warn(self):
        runs = green_runs()
        runs["gems-timing.yml"] = [run("workflow_run", "skipped", kst(2026, 12, 23, 19, 22))]
        c = by_id(self.check(runs))["robot.gems-timing.yml"]
        self.assertEqual(c.status, sc.WARN)
        self.assertIn("건너뜀", c.title)

    def test_wf_on_change_without_runs_ok_and_failure_warn(self):
        runs = green_runs()
        runs["web-smoke.yml"] = []
        runs["pages-build-deployment"] = [run("dynamic", "cancelled", kst(2026, 12, 23, 19, 22)),
                                          run("dynamic", "failure", kst(2026, 12, 23, 19, 21))]
        r = by_id(self.check(runs))
        self.assertEqual(r["robot.web-smoke.yml"].status, sc.OK)
        self.assertEqual(r["robot.pages-build-deployment"].status, sc.WARN)   # 취소(겹친 배포)는 세지 않고 그 앞의 실패를 본다

    def test_wf_gems_tests_is_ok_before_its_first_main_run_and_warns_at_most(self):
        """발굴 시험(gems-tests.yml)은 PR 과 main 의 발굴 코드 변경 때만 돈다 — 간격을 보지 않는다.
        실패가 이어져도 주의까지만이다(앱이 받는 데이터가 멈춘 것은 아니고, 멈추면 주간 발굴 · 발굴 타이밍 항목이 알린다)."""
        runs = green_runs()
        runs["gems-tests.yml"] = []                                   # PR 에서만 돌았고 main 실행 기록은 아직 없음
        self.assertEqual(by_id(self.check(runs))["robot.gems-tests.yml"].status, sc.OK)
        runs["gems-tests.yml"] = [run("push", "failure", kst(2026, 12, 23, 20, 0)), run("push", "failure", kst(2026, 12, 22, 20, 0))]
        c = by_id(self.check(runs))["robot.gems-tests.yml"]
        self.assertEqual(c.status, sc.WARN)
        self.assertIn("2회 연속 실패", c.title)
        self.assertIn("주간 발굴", c.impact)

    def test_wf_malformed_runs(self):
        runs = green_runs()
        runs["daily-scores.yml"] = [None, 3, {"status": 3}, {"status": "completed", "conclusion": "success", "created_at": "어제"},
                                    run("workflow_dispatch", "success", kst(2026, 12, 23, 19, 13))]
        runs["push-alerts.yml"] = "문자열"
        r = by_id(self.check(runs))
        self.assertEqual(r["robot.daily-scores.yml"].status, sc.OK)
        self.assertEqual(r["robot.push-alerts.yml"].status, sc.WARN)
        r = sc.check_workflows([None, {"path": 3}, "x"], green_runs(), WF_FILES, self.NOW)
        self.assertTrue(all(c.status in (sc.OK, sc.WARN, sc.FAIL) for c in r))

    def test_wf_registered_matches_repo(self):
        """저장소의 워크플로 파일이 전부 점검 목록에 등록돼 있어야 한다.
        실패하면: 새 워크플로를 tools/selfcheck.py 의 EXPECT_WORKFLOWS 에 넣는다(예약 실행이면 기대 간격 gap_h 도)."""
        files = {p.name for p in (devlib.REPO_ROOT / ".github" / "workflows").glob("*.y*ml")}
        self.assertEqual(files - set(sc.EXPECT_WORKFLOWS), set())
        self.assertEqual(sc.list_workflow_files(devlib.REPO_ROOT), sorted(files))


class Push(unittest.TestCase):
    NOW = kst(2026, 12, 23, 19, 40)     # 수요일 저녁
    SCORES = {"as_of": "2026-12-23 19:22", "kr_closed": False, "us_closed": False, "us_holiday": None}

    def test_push_brief_sent_ok(self):
        r = sc.check_push({"brief": {"kr": "2026-12-23"}}, self.SCORES, self.NOW)
        self.assertEqual([(c.id, c.status) for c in r], [("push.brief", sc.OK)])

    def test_push_brief_missing_after_16_fail(self):
        r = sc.check_push({"brief": {"kr": "2026-12-22"}}, self.SCORES, self.NOW)
        self.assertEqual(bad(r), {"push.brief": sc.FAIL})
        self.assertEqual(r[0].title, "12/23(수) 아침 브리핑이 나가지 않음")
        self.assertIn("2026-12-22", r[0].detail)
        self.assertEqual(bad(sc.check_push({"brief": {}}, self.SCORES, kst(2026, 12, 23, 16, 0))), {"push.brief": sc.FAIL})

    def test_push_before_16_or_weekend_none(self):
        state = {"brief": {"kr": "2026-12-22"}}
        self.assertIsNone(sc.check_push(state, self.SCORES, kst(2026, 12, 23, 15, 59)))   # 브리핑 창(~15:30)이 닫히기 전
        self.assertIsNone(sc.check_push(state, self.SCORES, kst(2026, 12, 23, 7, 40)))
        self.assertIsNone(sc.check_push(state, dict(self.SCORES, as_of="2026-12-26 19:22"), kst(2026, 12, 26, 19, 40)))   # 토요일

    def test_push_both_closed_ok(self):
        closed = dict(self.SCORES, as_of="2026-12-25 19:22", kr_closed=True, us_closed=True, us_holiday="성탄절")
        r = sc.check_push({"brief": {"kr": "2026-12-24"}}, closed, kst(2026, 12, 25, 19, 40))   # 금요일 성탄절
        self.assertEqual([(c.id, c.status) for c in r], [("push.brief", sc.OK)])
        self.assertIn("휴장", r[0].detail)
        # 한국만 휴장이면 브리핑은 나가야 한다 · 평일의 미국 '주말' 표시는 휴장으로 치지 않는다(push_alerts 와 같은 규칙)
        for extra in ({"us_closed": False}, {"us_closed": True, "us_holiday": "주말"}):
            s = dict(closed, **extra)
            self.assertEqual(bad(sc.check_push({"brief": {"kr": "2026-12-24"}}, s, kst(2026, 12, 25, 19, 40))),
                             {"push.brief": sc.FAIL}, extra)

    def test_push_stale_scores_none(self):
        stale = dict(self.SCORES, as_of="2026-12-22 19:22")    # 오늘 점수가 없으면 휴장 여부를 알 수 없다 → 판정 보류(점수 항목이 알린다)
        self.assertIsNone(sc.check_push({"brief": {"kr": "2026-12-22"}}, stale, self.NOW))
        self.assertIsNone(sc.check_push({"brief": {"kr": "2026-12-22"}}, None, self.NOW))

    def test_push_state_missing_warn(self):
        for junk in (None, [], {"brief": 3}):
            r = sc.check_push(junk, self.SCORES, self.NOW)
            self.assertIn(bad(r), ({"push.brief": sc.WARN}, {"push.brief": sc.FAIL}), junk)
        self.assertEqual(bad(sc.check_push(None, self.SCORES, self.NOW)), {"push.brief": sc.WARN})


class Threads(unittest.TestCase):
    NOW = kst(2026, 12, 23, 22, 40)
    QUEUE = {"posts": [
        {"id": "2026-W51-1", "publish_at": "2026-12-15T20:30", "text": "가", "status": "posted", "posted_at": "2026-12-16T13:26:37+09:00"},
        {"id": "2026-W51-2", "publish_at": "2026-12-17T20:30", "text": "나", "status": "posted", "posted_at": "2026-12-17T20:30:42+09:00"},
        {"id": "2026-W51-3", "publish_at": "2026-12-19T20:30", "text": "다", "status": "failed", "error": "HTTP 400: Fatal"}]}

    def test_threads_failed_post_warn(self):
        r = sc.check_threads(self.QUEUE, self.NOW)      # 2026-12-19 실제 실패
        self.assertEqual(bad(r), {"threads.post.2026-W51-3": sc.WARN})
        c = by_id(r)["threads.post.2026-W51-3"]
        self.assertIn("HTTP 400: Fatal", c.detail)
        self.assertIn("12/19(토) 20:30", c.detail)
        self.assertTrue(c.hint)

    def test_threads_expired_and_blocked_warn(self):
        q = {"posts": [{"id": "a", "publish_at": "2026-12-19T20:30", "status": "expired"},
                       {"id": "b", "publish_at": "2026-12-19T20:30", "status": "blocked", "error": "금지 표현"}]}
        self.assertEqual(bad(sc.check_threads(q, self.NOW)), {"threads.post.a": sc.WARN, "threads.post.b": sc.WARN})

    def test_threads_overdue_queued_warn(self):
        q = {"posts": [{"id": "late", "publish_at": "2026-12-23T17:30", "text": "가"},
                       {"id": "soon", "publish_at": "2026-12-23T20:30", "text": "나", "status": "queued"},
                       {"id": "future", "publish_at": "2026-12-25T20:30", "text": "다"}]}
        r = sc.check_threads(q, self.NOW)
        self.assertEqual(bad(r), {"threads.post.late": sc.WARN})
        self.assertIn("5시간", by_id(r)["threads.post.late"].title)

    def test_threads_all_posted_ok(self):
        q = {"posts": self.QUEUE["posts"][:2]}
        r = sc.check_threads(q, self.NOW)
        self.assertEqual([(c.id, c.status) for c in r], [("threads.queue", sc.OK)])
        self.assertEqual([(c.id, c.status) for c in sc.check_threads({"posts": []}, self.NOW)], [("threads.queue", sc.OK)])

    def test_threads_malformed(self):
        for junk in (None, [], {"posts": 3}, "x"):
            self.assertEqual(bad(sc.check_threads(junk, self.NOW)), {"threads.queue": sc.WARN}, junk)
        r = sc.check_threads({"posts": [None, 3, {"status": "failed"}, {"id": "x", "publish_at": "어제"}]}, self.NOW)
        self.assertTrue(all(c.status in (sc.OK, sc.WARN) for c in r))    # 스레드는 가장 높아도 주의
        self.assertNotIn(sc.FAIL, [c.status for c in sc.check_threads(self.QUEUE, self.NOW)])


# ───────────────────────────── Task 4: 바깥 ─────────────────────────────
import http.server   # noqa: E402
import threading     # noqa: E402

PRIVACY = "<html><body>개인정보처리방침 2026-10-14 판</body></html>\n"
INDEX = "<!DOCTYPE html><html><body>매수 스카우터 웹앱</body></html>\n"
PING_JS = ('var CONFIG = {\n    SUPABASE_URL: "https://proj.supabase.co",\n'
           '    SUPABASE_KEY: "sb_publishable_TESTKEY",\n    APP_VERSION: "web"\n  };\n')


def R(status, body=b"", error=""):
    return sc.Resp(status, body.encode("utf-8") if isinstance(body, str) else body, error)


class FakeFetch:
    """주소의 일부 → 응답. 지정하지 않은 주소는 '정상' 응답을 돌려준다."""
    def __init__(self, **over):
        self.over, self.calls = over, []

    def __call__(self, url, method="GET", headers=None, data=None):
        self.calls.append({"url": url, "method": method, "headers": headers or {}, "data": data})
        for key, resp in self.over.items():
            if key in url:
                return resp
        if "supabase.co" in url:
            return R(403, '{"message":"bad token"}')
        if "play.google.com" in url:
            return R(200, "<title>매수 스카우터 - 주식 매수 타이밍 점수 - Google Play 앱</title>")
        if "github.io" in url:
            return R(200, INDEX)
        if url.endswith("privacy.html"):
            return R(200, PRIVACY)
        if url.endswith("app-ads.txt"):
            return R(200, "google.com, pub-3072905039105762, DIRECT, f08c47fec0942fa0\n")
        if "raw.githubusercontent.com" in url:
            return R(200, '{"as_of": "2026-12-23 19:22"}')
        return R(200, "<title>매수 스카우터 — 앱으로 이동 중</title>")


class Sites(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="mssite-")
        self.root = Path(self._tmp.name)
        (self.root / "privacy.html").write_text(PRIVACY, encoding="utf-8")
        (self.root / "index.html").write_text(INDEX, encoding="utf-8")
        (self.root / "ping.js").write_text(PING_JS, encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def sites(self, **over):
        self.fetch = FakeFetch(**over)
        return sc.check_sites(self.fetch, self.root)

    def test_sites_all_ok(self):
        r = self.sites()
        self.assertEqual(bad(r), {})
        self.assertEqual({c.id for c in r}, {"site.home", "site.web", "site.shortlink", "site.appads", "site.privacy",
                                             "site.webapp", "site.play", "site.supabase"})
        post = [c for c in self.fetch.calls if c["method"] == "POST"]
        self.assertEqual(len(post), 1)                      # Supabase 주소 · 키는 ping.js 에서 읽는다(한 곳에서만 관리)
        self.assertEqual(post[0]["url"], "https://proj.supabase.co/rest/v1/rpc/ms_weekly")
        self.assertEqual(post[0]["headers"].get("apikey"), "sb_publishable_TESTKEY")

    def test_site_down_is_fail_confirm(self):
        for resp in (R(None, error="timed out"), R(500), R(404)):
            c = by_id(self.sites(**{"maesuscouter.kr/web/": resp}))["site.web"]
            self.assertEqual(c.status, sc.FAIL, resp)
            self.assertTrue(c.confirm)                      # 처음 한 번은 재확인(일시 오류로 알림이 가지 않게)
        c = by_id(self.sites(**{"app-ads.txt": R(404)}))["site.appads"]
        self.assertEqual((c.status, c.confirm), (sc.FAIL, True))
        self.assertEqual(by_id(self.sites(**{"app-ads.txt": R(200, "empty")}))["site.appads"].status, sc.WARN)
        self.assertEqual(by_id(self.sites(**{"maesuscouter.kr/web/": R(200, "<title>parked domain</title>")}))["site.web"].status,
                         sc.WARN)

    def test_privacy_differs_warn(self):
        c = by_id(self.sites(**{"privacy.html": R(200, "<html>2026-07-21 판</html>")}))["site.privacy"]
        self.assertEqual(c.status, sc.WARN)                  # 2026-10-14 실제 사고: 사이트가 옛 판을 보여 줌
        self.assertIn("저장소", c.title)
        c = by_id(self.sites(**{"privacy.html": R(404)}))["site.privacy"]
        self.assertEqual((c.status, c.confirm), (sc.FAIL, True))
        self.assertEqual(bad(self.sites(**{"privacy.html": R(200, PRIVACY.replace("\n", "\r\n"))})), {})   # 줄바꿈 차이는 같은 것

    def test_webapp_differs_warn(self):
        c = by_id(self.sites(**{"github.io": R(200, "<html>옛 화면</html>")}))["site.webapp"]
        self.assertEqual(c.status, sc.WARN)
        self.assertEqual(by_id(self.sites(**{"github.io": R(None, error="dns")}))["site.webapp"].status, sc.FAIL)

    def test_play_404_fail_other_warn(self):
        c = by_id(self.sites(**{"play.google.com": R(404)}))["site.play"]
        self.assertEqual((c.status, c.confirm), (sc.FAIL, True))
        self.assertIn("404", c.detail)
        for resp in (R(429), R(None, error="timed out"), R(503), R(200, "<title>Google Play</title>")):
            self.assertEqual(by_id(self.sites(**{"play.google.com": resp}))["site.play"].status, sc.WARN, resp)   # 봇 차단일 수 있어 주의까지만

    def test_supabase_no_response_fail_403_ok_404_fail(self):
        c = by_id(self.sites(**{"supabase.co": R(None, error="Name or service not known")}))["site.supabase"]
        self.assertEqual((c.status, c.confirm), (sc.FAIL, True))      # 2026-09~10 실제 사고: 무료 프로젝트 일시중지
        self.assertIn("Name or service not known", c.detail)
        self.assertEqual(by_id(self.sites(**{"supabase.co": R(404)}))["site.supabase"].status, sc.FAIL)
        self.assertEqual(by_id(self.sites(**{"supabase.co": R(503)}))["site.supabase"].status, sc.WARN)
        for ok in (403, 401, 200):
            self.assertEqual(by_id(self.sites(**{"supabase.co": R(ok)}))["site.supabase"].status, sc.OK, ok)

    def test_supabase_config_missing_warn(self):
        (self.root / "ping.js").unlink()
        self.assertEqual(bad(self.sites()), {"site.supabase": sc.WARN})

    def test_repo_copy_missing_does_not_fail(self):
        (self.root / "privacy.html").unlink()
        (self.root / "index.html").unlink()
        self.assertEqual(bad(self.sites()), {})

    def test_cdn(self):
        r = sc.check_cdn(FakeFetch())
        self.assertEqual([(c.id, c.status) for c in r], [("cdn", sc.OK)])
        r = sc.check_cdn(FakeFetch(**{"/gems.json": R(200, "<html>not json"), "/candles.json": R(404)}))   # '/' 로 gems_candles.json 과 구분
        self.assertEqual(bad(r), {"cdn.gems.json": sc.FAIL, "cdn.candles.json": sc.FAIL})
        self.assertTrue(all(c.confirm for c in r))
        f = FakeFetch()
        sc.check_cdn(f)
        self.assertEqual(sorted(c["url"].rsplit("/", 1)[-1].split("?")[0] for c in f.calls), sorted(sc.EXPECT_DATA))

    def test_cert_under_14_days_warn(self):
        self.assertEqual(bad(sc.check_cert(13)), {"site.cert": sc.WARN})
        self.assertEqual(bad(sc.check_cert(0)), {"site.cert": sc.WARN})
        self.assertEqual([(c.id, c.status) for c in sc.check_cert(14)], [("site.cert", sc.OK)])
        self.assertEqual(sc.check_cert(None), [])


class _Handler(http.server.BaseHTTPRequestHandler):
    def _send(self, code, body):
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.server.hits.append(("GET", self.path))
        if self.path == "/short":        # 100바이트를 주겠다고 하고 5바이트만 보낸 뒤 끊는다
            self.send_response(200)
            self.send_header("Content-Length", "100")
            self.end_headers()
            self.wfile.write(b"12345")
            return
        if self.path == "/flaky":
            self.server.flaky += 1
            return self._send(503 if self.server.flaky < 3 else 200, b"ok-after-retry")
        self._send(404 if self.path == "/missing" else 200, ("본문 " + self.path).encode("utf-8"))

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        self.server.hits.append(("POST", self.path, self.rfile.read(n), self.headers.get("apikey")))
        self._send(403, b"denied")

    def log_message(self, *a):
        pass


class HttpFetch(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        cls.srv.hits, cls.srv.flaky = [], 0
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def test_get_ok_and_http_error_keep_status(self):
        r = sc.http_fetch(self.base + "/hello", sleep=lambda s: None)
        self.assertEqual((r.status, r.body.decode("utf-8")), (200, "본문 /hello"))
        r = sc.http_fetch(self.base + "/missing", sleep=lambda s: None)
        self.assertEqual(r.status, 404)                     # 404 는 다시 시도하지 않고 그대로 돌려준다
        self.assertEqual([h for h in self.srv.hits if h[1] == "/missing"], [("GET", "/missing")])

    def test_post_sends_body_and_headers(self):
        r = sc.http_fetch(self.base + "/rpc", method="POST", headers={"apikey": "K"}, data=b'{"a":1}', sleep=lambda s: None)
        self.assertEqual(r.status, 403)
        self.assertIn(("POST", "/rpc", b'{"a":1}', "K"), self.srv.hits)

    def test_retries_5xx_then_succeeds(self):
        waits = []
        r = sc.http_fetch(self.base + "/flaky", tries=3, sleep=waits.append)
        self.assertEqual((r.status, r.body), (200, b"ok-after-retry"))
        self.assertEqual(len(waits), 2)

    def test_incomplete_body_is_reported_not_raised(self):
        r = sc.http_fetch(self.base + "/short", tries=2, timeout=3, sleep=lambda s: None)
        self.assertIsNone(r.status)             # 본문이 끊기면 예외로 죽지 않고 '응답 없음'으로 돌려준다
        self.assertTrue(r.error)

    def test_unreachable_returns_none_status(self):
        waits = []
        r = sc.http_fetch("http://127.0.0.1:9/none", tries=2, timeout=2, sleep=waits.append)
        self.assertIsNone(r.status)
        self.assertTrue(r.error)
        self.assertEqual(len(waits), 1)


# ───────────────────────────── Task 5: 실행기 ─────────────────────────────
def make_repo(root: Path, gems_us=(16, 32)) -> Path:
    """자기 점검이 읽는 파일만 갖춘 작은 저장소. 기준 시각 2026-12-23(수) 22:40 KST 에 전부 정상."""
    rows = lambda pre: [{"ticker": f"{pre}{i}", "total": 50} for i in range(50)]   # noqa: E731
    scores = {"as_of": "2026-12-23 19:22", "kr": rows("K"), "us": rows("U"), "kr_closed": False, "us_closed": False,
              "health": {"status": "OK", "critical": [], "streak": 0},
              "trade_date": {"kr": "2026-12-23", "us": "2026-12-22"},
              "session": {"kr": {"confirmed": "2026-12-23"}, "us": {"confirmed": "2026-12-22"}}}
    gems = gems_doc(us=gems_us)
    n_us = sum(gems_us) if gems_us else 0
    timing = timing_doc(status={"kr": "ok", "us": "ok" if n_us else "empty"},
                        counts={"kr": {"listed": 125, "scored": 125}, "us": {"listed": n_us, "scored": n_us}})
    files = {
        "scores.json": scores,
        "candles.json": candles_doc([r["ticker"] for m in ("kr", "us") for r in scores[m]]),
        "gems.json": gems, "gems_timing.json": timing,
        "gems_candles.json": candles_doc([f"G{i}" for i in range(125 + n_us)]),
        "tools/push_state.json": {"brief": {"kr": "2026-12-23"}, "updated_at": "2026-12-23T19:22:24+09:00"},
        "promo/threads_queue.json": {"posts": []},
    }
    for name, doc in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    raw = "https://raw.githubusercontent.com/qpt815-afk/stock-scores/main/"
    (root / "index.html").write_text(f'<script>fetch("{raw}scores.json");fetch("{raw}candles.json")</script>\n', encoding="utf-8")
    (root / "gems.js").write_text(f'var U="{raw}gems.json";var T=U.replace(/gems\\.json$/,"gems_timing.json");'
                                  'var C=U.replace(/gems\\.json$/,"gems_candles.json");\n', encoding="utf-8")
    (root / "ping.js").write_text(PING_JS, encoding="utf-8")
    (root / "privacy.html").write_text(PRIVACY, encoding="utf-8")
    (root / ".github" / "workflows").mkdir(parents=True)
    for f in WF_FILES:
        (root / ".github" / "workflows" / f).write_text("name: x\n", encoding="utf-8")
    return root


NOW_ISO = "2026-12-23T13:40:00+00:00"   # = 22:40 KST


class ApiFetch(FakeFetch):
    """FakeFetch + 깃허브 API(워크플로 목록 · 실행 기록). api=False 면 API 만 403."""
    def __init__(self, api=True, runs=None, **over):
        super().__init__(**over)
        self.api, self.runs = api, runs or green_runs()

    def __call__(self, url, method="GET", headers=None, data=None):
        if "api.github.com" not in url:
            if "github.io" in url:
                self.calls.append({"url": url, "method": method, "headers": headers or {}, "data": data})
                return R(200, '<script>fetch("x")</script>')     # 내용 비교는 Sites 시험이 한다
            return super().__call__(url, method, headers, data)
        self.calls.append({"url": url, "method": method, "headers": headers or {}, "data": data})
        if not self.api:
            return R(403, '{"message":"API rate limit exceeded"}')
        ids = {f: i for i, f in enumerate(sc.EXPECT_WORKFLOWS, start=100)}
        if "/runs?" in url:
            f = next(f for f, i in ids.items() if f"/workflows/{i}/runs?" in url)
            return R(200, json.dumps({"workflow_runs": self.runs.get(f, [])}))
        return R(200, json.dumps({"workflows": [dict(w, id=ids[w["name"]]) for w in wf_list()]}))


class RunAll(unittest.TestCase):
    NOW = sc.parse_iso(NOW_ISO)

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="msrun-")
        self.root = make_repo(Path(self._tmp.name))

    def tearDown(self):
        self._tmp.cleanup()

    def run_all(self, prev=None, fetch=None, now=None, **kw):
        self.fetch = fetch or ApiFetch()
        return sc.run_all(self.root, prev or {}, now or self.NOW, fetch=self.fetch, cert=lambda host: 60,
                          repo="o/r", token=kw.pop("token", "T"), **kw)

    def test_run_all_healthy(self):
        st = self.run_all()
        self.assertEqual([(r["id"], r["status"]) for r in st["checks"] if r["status"] != sc.OK and r["id"] != "site.webapp"], [])
        ids = {r["id"] for r in st["checks"]}
        for must in ("data.scores.age", "data.gems.us", "data.gems_timing.us", "data.inventory", "robot.daily-scores.yml",
                     "robot.daily-scores.yml.ontime", "threads.queue", "site.home", "site.supabase", "site.cert", "cdn"):
            self.assertIn(must, ids)
        for scope in ("data.scores.", "data.gems.", "robot.", "threads.", "site.", "cdn", "push.", "selfcheck.internal."):
            self.assertIn(scope, st["scopes"])

    def test_run_all_push_scope_only_when_judged(self):
        st = self.run_all()
        self.assertIn("push.", st["scopes"])                      # 수요일 22:40 → 판정함(브리핑 기록 있음 → 정상)
        self.assertEqual([r["status"] for r in st["checks"] if r["id"] == "push.brief"], [sc.OK])
        st = self.run_all(now=sc.parse_iso("2026-12-23T01:00:00+00:00"))   # 10:00 KST → 판정 보류
        self.assertNotIn("push.", st["scopes"])

    def test_run_all_detects_gems_us_null_then_resolves(self):
        make_repo(Path(tempfile.mkdtemp(prefix="msrun2-", dir=self._tmp.name)))   # 다른 폴더가 있어도 영향 없음
        bad_root = make_repo(Path(tempfile.mkdtemp(prefix="msbad-", dir=self._tmp.name)), gems_us=None)
        first = sc.run_all(bad_root, {"metrics": {"gems.us.count": 48}}, self.NOW, fetch=ApiFetch(), cert=lambda h: 60, repo="o/r")
        self.assertEqual(first["open"]["data.gems.us"]["status"], sc.FAIL)
        self.assertEqual(first["overall"], sc.FAIL)
        self.assertIn("발굴 미국편 목록이 없음", sc.render_markdown(first))
        self.assertEqual(first["metrics"]["gems.us.count"], 48)
        later = self.NOW + dt.timedelta(hours=8)
        second = sc.run_all(self.root, first, later, fetch=ApiFetch(), cert=lambda h: 60, repo="o/r")   # 고쳐진 저장소
        self.assertNotIn("data.gems.us", second["open"])
        self.assertEqual([(r["id"], r["was"]) for r in second["resolved"]], [("data.gems.us", sc.FAIL)])

    def test_run_all_github_api_failure_keeps_robot_open(self):
        runs = green_runs()
        runs["daily-scores.yml"][0]["conclusion"] = runs["daily-scores.yml"][1]["conclusion"] = "failure"
        first = self.run_all(fetch=ApiFetch(runs=runs))
        self.assertEqual(first["open"]["robot.daily-scores.yml"]["status"], sc.FAIL)
        second = self.run_all(prev=first, fetch=ApiFetch(api=False), now=self.NOW + dt.timedelta(hours=1))
        self.assertEqual(second["open"]["robot.daily-scores.yml"]["status"], sc.FAIL)     # API 를 못 읽었다고 '해결됨'이 되면 안 된다
        self.assertEqual(second["open"]["robot.api"]["status"], sc.WARN)
        self.assertEqual(second["resolved"], [])
        self.assertNotIn("robot.", second["scopes"])
        third = self.run_all(prev=second, fetch=ApiFetch(), now=self.NOW + dt.timedelta(hours=2))
        self.assertEqual(sorted(r["id"] for r in third["resolved"]), ["robot.api", "robot.daily-scores.yml"])

    def test_run_all_sends_token_only_to_github_api(self):
        self.run_all(token="SECRET")
        for c in self.fetch.calls:
            auth = c["headers"].get("Authorization")
            self.assertEqual(auth, "Bearer SECRET" if "api.github.com" in c["url"] else None, c["url"])
        self.run_all(token="")
        self.assertTrue(all("Authorization" not in c["headers"] for c in self.fetch.calls))

    def test_run_all_offline_skips_network_scopes(self):
        st = sc.run_all(self.root, {}, self.NOW, network=False)
        self.assertEqual(st["overall"], sc.OK)
        self.assertFalse([s for s in st["scopes"] if s.startswith(("robot", "site", "cdn"))])
        self.assertFalse([r for r in st["checks"] if r["group"] in ("로봇", "바깥")])

    def test_run_safely_turns_exception_into_warn(self):
        checks, scopes = [], []

        def boom():
            raise RuntimeError("꽝")
        self.assertIsNone(sc.run_safely(checks, scopes, "boom", ["x."], boom))
        self.assertEqual(bad(checks), {"selfcheck.internal.boom": sc.WARN})
        self.assertIn("RuntimeError: 꽝", checks[0].detail)
        self.assertEqual(scopes, [])                              # 판정하지 못했으니 그 범위의 열린 문제를 건드리지 않는다
        got = sc.run_safely(checks, scopes, "fine", ["y."], lambda: [C("y.a", sc.OK)])
        self.assertEqual([c.id for c in got], ["y.a"])
        self.assertEqual(scopes, ["y."])
        self.assertIsNone(sc.run_safely(checks, scopes, "skip", ["z."], lambda: None))
        self.assertEqual(scopes, ["y."])


class Main(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="msmain-")
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def main(self, *args, **env):
        e = {k: v for k, v in os.environ.items() if k not in ("GITHUB_TOKEN", "GITHUB_STEP_SUMMARY", "GITHUB_REPOSITORY")}
        e.update({"PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8"}, **env)
        p = subprocess.run([sys.executable, "-B", str(SCRIPT), *[str(a) for a in args]], capture_output=True, env=e, timeout=120)
        return p.returncode, p.stdout, p.stderr.decode("utf-8", "replace")

    def test_main_offline_writes_outputs(self):
        root, out = make_repo(self.tmp / "repo"), self.tmp / "out"
        rc, stdout, err = self.main("--repo", root, "--out", out, "--no-network", "--now", NOW_ISO)
        self.assertEqual(rc, 0, err)
        st = json.loads((out / "selfcheck.json").read_text(encoding="utf-8"))
        self.assertEqual((st["v"], st["overall"], st["checked_at"]), (1, sc.OK, NOW_ISO))
        md = (out / "selfcheck.md").read_text(encoding="utf-8")
        self.assertTrue(md.startswith("# 매수스카우터 자기 점검 — ✅ 전부 정상"))
        self.assertIn("# 매수스카우터 자기 점검", stdout.decode("utf-8"))

    def test_main_reports_problem_but_exits_zero(self):
        root, out = make_repo(self.tmp / "repo", gems_us=None), self.tmp / "out"
        summary = self.tmp / "summary.md"
        rc, _, err = self.main("--repo", root, "--out", out, "--no-network", "--now", NOW_ISO, GITHUB_STEP_SUMMARY=str(summary))
        self.assertEqual(rc, 0, err)                                # 문제를 찾아도 exit 0 — 스크립트가 죽을 때만 0 이 아니다
        st = json.loads((out / "selfcheck.json").read_text(encoding="utf-8"))
        self.assertEqual(st["open"]["data.gems.us"]["status"], sc.FAIL)
        self.assertIn("발굴 미국편 목록이 없음", summary.read_text(encoding="utf-8"))
        # 직전 결과를 넘기면 '처음 관측'이 유지된다
        rc, _, err = self.main("--repo", root, "--out", self.tmp / "out2", "--no-network", "--now", "2026-12-23T21:40:00+00:00",
                               "--prev", out / "selfcheck.json")
        self.assertEqual(rc, 0, err)
        st2 = json.loads((self.tmp / "out2" / "selfcheck.json").read_text(encoding="utf-8"))
        self.assertEqual(st2["open"]["data.gems.us"]["since"], NOW_ISO)

    def test_main_survives_missing_files(self):
        (self.tmp / "empty").mkdir()
        (self.tmp / "prev.json").write_text("이건 JSON 이 아님", encoding="utf-8")
        rc, _, err = self.main("--repo", self.tmp / "empty", "--out", self.tmp / "out", "--no-network", "--now", NOW_ISO,
                               "--prev", self.tmp / "prev.json")
        self.assertEqual(rc, 0, err)
        st = json.loads((self.tmp / "out" / "selfcheck.json").read_text(encoding="utf-8"))
        for id_ in ("data.scores.file", "data.candles", "data.gems.file", "data.gems_timing.file"):
            self.assertEqual(st["open"][id_]["status"], sc.FAIL, id_)
        rc, _, err = self.main("--repo", self.tmp / "empty", "--no-network", "--prev", self.tmp / "없는파일.json")
        self.assertEqual(rc, 0, err)                                # --out 없이도, 직전 파일이 없어도

    def test_main_utf8_stdout(self):
        root = make_repo(self.tmp / "repo", gems_us=None)
        rc, stdout, err = self.main("--repo", root, "--no-network", "--now", NOW_ISO, PYTHONIOENCODING="cp949", PYTHONUTF8="0")
        self.assertEqual(rc, 0, err)                                # 윈도우 콘솔(cp949)에서도 이모지 때문에 죽지 않는다
        self.assertIn("발굴 미국편 목록이 없음", stdout.decode("utf-8"))

    def test_main_bad_now_is_usage_error(self):
        rc, _, err = self.main("--no-network", "--now", "어제")
        self.assertEqual(rc, 2)
        self.assertIn("--now", err)


# ───────────────────────────── Task 6: 워크플로 파일 ─────────────────────────────
import re   # noqa: E402

WORKFLOWS_DIR = devlib.REPO_ROOT / ".github" / "workflows"


class WorkflowFile(unittest.TestCase):
    def setUp(self):
        self.y = (WORKFLOWS_DIR / "self-check.yml").read_text(encoding="utf-8")

    def test_workflow_file_shape(self):
        self.assertIn('python3 tools/selfcheck.py --prev "$RUNNER_TEMP/prev.json" --out "$RUNNER_TEMP/status"', self.y)
        self.assertEqual(re.findall(r'cron:\s*"([^"]+)"', self.y), ["7 22 * * *", "37 11 * * *"])   # 07:07 · 20:37 KST 예비
        self.assertIn("workflow_dispatch:", self.y)
        self.assertNotIn("secrets.", self.y)                         # 새 비밀값 없음

    def test_workflow_permissions_are_minimal(self):
        block = re.search(r"^permissions:\n((?:  \S.*\n)+)", self.y, re.M).group(1)
        self.assertEqual(sorted(ln.split("#")[0].strip() for ln in block.splitlines()), ["actions: read", "contents: write"])

    def test_workflow_never_pushes_to_main(self):
        pushes = [ln.strip() for ln in self.y.splitlines() if "git push" in ln]
        self.assertEqual(len(pushes), 1)
        self.assertTrue(pushes[0].endswith(" selfcheck-status"), pushes[0])     # 결과 가지에만 덮어쓴다
        self.assertNotIn("main", pushes[0])
        self.assertNotIn("git pull", self.y)

    def test_workflow_triggers_name_real_workflows(self):
        """workflow_run 은 '이름'으로 걸린다 — 그 워크플로의 name 이 바뀌면 조용히 안 돌게 되므로 여기서 대조한다."""
        trig = re.search(r"workflow_run:\n\s+workflows:\s*\[(.+)\]", self.y).group(1)
        wanted = re.findall(r'"([^"]+)"', trig)
        self.assertEqual(wanted, ["Daily v2.2 Scores", "Gems timing (발굴 타이밍 점수)"])
        names = {re.search(r"^name:\s*(.+?)\s*$", p.read_text(encoding="utf-8"), re.M).group(1)
                 for p in WORKFLOWS_DIR.glob("*.y*ml")}
        for w in wanted:
            self.assertIn(w, names)

    def test_workflow_is_registered_as_self(self):
        self.assertTrue(sc.EXPECT_WORKFLOWS["self-check.yml"].get("self"))


if __name__ == "__main__":
    unittest.main()
