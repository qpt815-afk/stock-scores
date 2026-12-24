# -*- coding: utf-8 -*-
"""gems_timing.py — '발굴' 종목의 매수 타이밍 점수(점수 탭과 같은 엔진) 단위 테스트. 네트워크 없이 돈다.

실행: 저장소 루트에서 python -m pytest tests -q
"""
import ast
import datetime
import inspect
import json
import re
from pathlib import Path

import pytest

import engine
import gems_timing as gt
from screener import copy_guard

ROOT = Path(__file__).resolve().parents[1]
D12, D15 = datetime.date(2026, 12, 12), datetime.date(2026, 12, 15)


def close_ts(d):
    """그날 한국 장 마감(15:30 KST = 06:30 UTC) 시각. 미국 시간대로도 같은 날짜다."""
    return int(datetime.datetime(d.year, d.month, d.day, 6, 30, tzinfo=datetime.timezone.utc).timestamp())


def _gems():
    return {"generated_at": "2026-12-15T12:01:01+00:00",
            "kr": {"A": [{"ticker": "265520.KQ", "name": "AP시스템"}, {"ticker": "036930.KQ", "name": "주성엔지니어링"}],
                   "B": [{"ticker": "265520.KQ", "name": "AP시스템"}, {"ticker": "bad ticker", "name": "깨진값"}]},
            "us": {"A": [{"ticker": "AAON", "name": "AAON Inc."}], "B": [{"ticker": "BELFB", "name": "Bel Fuse"}]}}


# ── 발굴 목록 → 계산할 종목 ─────────────────────────────────────────────────
def test_gem_stocks_dedupes_tracks_and_skips_bad_tickers():
    kr = gt.gem_stocks(_gems(), "kr")
    assert [s["ticker"] for s in kr] == ["265520.KQ", "036930.KQ"]      # A·B 양쪽 종목은 한 번만, 깨진 티커는 뺀다
    assert kr[0]["name"] == "AP시스템"
    assert [s["ticker"] for s in gt.gem_stocks(_gems(), "us")] == ["AAON", "BELFB"]
    assert gt.gem_stocks({"kr": None}, "kr") == [] and gt.gem_stocks({}, "us") == []


# ── 저장 형식 ──────────────────────────────────────────────────────────────
def test_compact_keeps_display_and_carry_fields_only():
    row = {"ticker": "AAON", "total": 64, "type_v3_0": "B", "gate_v3_0": "below", "display_label": "대기",
           "gate_reason": "B유형 기준점수(65) 미달 (현재 64)", "close": 80.12, "chg_pct": 1.2, "last_ts": 1,
           "recovery_signal_count": 2, "stop_loss_pct": 6.1, "op_profit_yoy": 12.5, "fund_source": "yahoo",
           "fund_origin": "yahoo", "fund_as_of": "2026-12-16", "fund_period": "2026-09-30 분기 영업이익",
           "ma20": 79.0, "c_box_score": None, "hi52": 120}
    assert gt.compact(row) == {
        "total": 64, "type": "B", "gate": "below", "label": "대기", "reason": "B유형 기준점수(65) 미달 (현재 64)",
        "close": 80.12, "chg_pct": 1.2, "last_ts": 1, "recovery": 2, "stop_loss_pct": 6.1,
        "op_profit_yoy": 12.5, "fund_source": "yahoo", "fund_origin": "yahoo", "fund_as_of": "2026-12-16",
        "fund_period": "2026-09-30 분기 영업이익"}


# ── 문구: 발굴 탭은 금칙어 검사(screener/copy_guard.py)를 받는다 ─────────────────
def test_reason_text_avoids_banned_words():
    assert gt.clean_text("C유형 후보였으나 최근 5일 급락") == "C유형 후보였으나 최근 5일 큰 폭 하락"
    assert gt.clean_text("A유형 추세·점수(72) 기준 충족") == "A유형 추세·점수(72) 기준 충족"
    assert gt.clean_text(None) is None
    assert gt.clean_text("AI 가 고른 시점") is None            # 바꿀 말이 정해지지 않은 금칙어는 문장째 뺀다


def _engine_strings(*objs):
    out = []
    for o in objs:
        if isinstance(o, dict):
            out += [v for v in o.values() if isinstance(v, str)]
            continue
        tree = ast.parse(inspect.getsource(o))
        out += [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
    return out


def test_every_engine_label_and_reason_passes_copy_guard_after_cleaning():
    # 점수 엔진의 게이트 이름·사유 문구 틀을 모두 정리 규칙에 통과시켜, 엔진 문구가 바뀌어도
    # 발굴 카드에 금칙어가 실리지 않게 한다(바꿀 말이 없으면 이 테스트가 먼저 실패한다).
    strings = _engine_strings(engine.final_gate_v3, engine.GATE_LABEL_V3, engine.EXCLUDE_TEXT)
    assert len(strings) > 20
    for s in strings:
        c = gt.clean_text(s)
        assert c is not None, s
        assert copy_guard.find_words(c) == [], (s, c)


# ── 시장 단위 보호: 대부분 실패하거나 거래일이 거꾸로 가면 직전 값을 쓴다 ─────────────
def _row(total, d):
    return {"total": total, "gate": "below", "label": "대기", "last_ts": close_ts(d)}


def test_pick_market_uses_new_rows():
    new = {"000001.KQ": _row(60, D15), "000002.KQ": _row(70, D15)}
    rows, st = gt.pick_market(new, {"000001.KQ": _row(50, D12)}, {"000001.KQ", "000002.KQ"}, "kr")
    assert rows == new and st == "ok"


def test_pick_market_keeps_previous_when_most_fetches_fail():
    listed = {f"{i:06d}.KQ" for i in range(10)}
    new = {"000000.KQ": _row(60, D15)}
    old = {t: _row(55, D12) for t in listed}
    old["999999.KQ"] = _row(1, D12)                                   # 이번 주 목록에서 빠진 종목
    rows, st = gt.pick_market(new, old, listed, "kr")
    assert st == "carry" and set(rows) == listed and rows["000000.KQ"]["total"] == 55


def test_pick_market_keeps_previous_when_new_data_is_older():
    rows, st = gt.pick_market({"000001.KQ": _row(60, D12)}, {"000001.KQ": _row(50, D15)}, {"000001.KQ"}, "kr")
    assert st == "carry" and rows["000001.KQ"]["total"] == 50


def test_pick_market_without_previous_keeps_partial_rows():
    listed = {f"{i:06d}.KQ" for i in range(10)}
    new = {"000000.KQ": _row(60, D15)}
    assert gt.pick_market(new, {}, listed, "kr") == (new, "partial")
    assert gt.pick_market({}, {}, set(), "kr") == ({}, "empty")


# ── 차트(일봉): 점수와 같은 쪽을 쓴다 ─────────────────────────────────────────
def test_pick_candles_follows_the_scores_side():
    new = {"000001.KQ": [[1, 2, 0, 1]], "000002.KQ": [[3, 4, 2, 3]]}
    old = {"000001.KQ": [[9, 9, 9, 9]], "000003.KQ": [[5, 5, 5, 5]]}
    assert gt.pick_candles(new, old, {"000001.KQ": {}, "000002.KQ": {}}, "ok") == new
    assert gt.pick_candles(new, old, {"000001.KQ": {}, "000002.KQ": {}}, "partial") == new
    # 직전 점수를 유지한 시장은 차트도 직전 것(새 차트와 점수가 어긋나지 않게), 목록에 남은 종목만
    assert gt.pick_candles(new, old, {"000001.KQ": {}, "000003.KQ": {}}, "carry") == \
        {"000001.KQ": [[9, 9, 9, 9]], "000003.KQ": [[5, 5, 5, 5]]}
    assert gt.pick_candles(new, old, {}, "empty") == {}


def test_slim_drops_only_the_trailing_zero():
    bars = gt.slim([[15250.0, 15400.0, 15100.5, 15300.0], [82.27, 83.0, 81.5, 82.27]])
    assert bars == [[15250, 15400, 15100.5, 15300], [82.27, 83, 81.5, 82.27]]
    assert json.dumps(bars) == "[[15250, 15400, 15100.5, 15300], [82.27, 83, 81.5, 82.27]]"


# ── 전체 실행: 점수 탭과 같은 엔진·같은 입력 ───────────────────────────────────
def _hist(closes, last_day=D15, vol=1_000_000):
    ma = lambda n: sum(closes[-n:]) / n
    return {"close": closes[-1], "prev": closes[-2], "chg_pct": (closes[-1] - closes[-2]) / closes[-2] * 100,
            "ma20": ma(20), "ma60": ma(60), "ma5": ma(5), "ma5_prev": sum(closes[-6:-1]) / 5,
            "ret5": (closes[-1] - closes[-6]) / closes[-6] * 100,
            "hi52": max(closes) * 1.01, "lo52": min(closes) * 0.99,
            "vol": vol * 1.3, "avg_vol5": vol, "avg_vol20": vol,
            "ohlc": [[c, c * 1.01, c * 0.99, c] for c in closes][-120:], "yahoo_name": "", "last_ts": close_ts(last_day)}


DOWN_THEN_UP = [100 - i * 0.27 for i in range(150)] + [59.5 + i * 0.7 for i in range(10)]   # 크게 빠진 뒤 반등(B)
UPTREND = [50 + i * 0.3 for i in range(200)]                                               # 꾸준한 상승(A)
MKT = {"score": 10, "weak": False, "above": True, "rising": False, "close": 1.0, "ma20": 1.0}


@pytest.fixture
def offline(monkeypatch):
    import foreign_flow
    import us_earnings
    hist = {"265520.KQ": _hist(DOWN_THEN_UP), "036930.KQ": _hist(UPTREND),
            "AAON": _hist(UPTREND), "BELFB": _hist(DOWN_THEN_UP)}
    monkeypatch.delenv("DART_API_KEY", raising=False)
    monkeypatch.setattr(engine, "CONFIRMED", {})                       # run() 이 채우는 전역 — 테스트 뒤 되돌린다
    monkeypatch.setattr(engine.time, "sleep", lambda s: None)
    monkeypatch.setattr(engine, "confirmed_session", lambda mk, now=None: (D15, False))
    monkeypatch.setattr(engine, "fetch_fx", lambda old=None: (1450.0, "live"))
    monkeypatch.setattr(engine, "index_trend", lambda sym, mk: dict(MKT))
    monkeypatch.setattr(engine, "load_inputs", lambda path="inputs.csv", today=None: {})
    monkeypatch.setattr(engine, "fetch_history", lambda sym, market, candle_days=120: hist[sym])
    monkeypatch.setattr(us_earnings, "_fetch_yoy", lambda t: (25.0, "2026-09-30 분기 영업이익"))
    monkeypatch.setattr(foreign_flow, "_signal", lambda code, max_date=None: ("buy", 1000, "2026-12-15"))
    return hist


def test_run_scores_gems_with_the_same_engine_as_score_tab(offline):
    out = gt.run(_gems(), {}, today=datetime.date(2026, 12, 16))
    assert set(out["kr"]) == {"265520.KQ", "036930.KQ"} and set(out["us"]) == {"AAON", "BELFB"}
    for mk, t in (("kr", "265520.KQ"), ("kr", "036930.KQ"), ("us", "AAON"), ("us", "BELFB")):
        inp = {t: {"op_profit_yoy": 25.0, "foreign_flow": "buy" if mk == "kr" else "neutral"}}
        want = engine.build_row({"rank": 1, "name": "x", "ticker": t}, mk, 1450.0, inp, None, dict(MKT))
        got = out[mk][t]
        assert (got["total"], got["type"], got["gate"], got["label"]) == \
               (want["total"], want["type_v3_0"], want["gate_v3_0"], want["display_label"]), t
        assert got["op_profit_yoy"] == 25.0 and got["fund_source"] == "yahoo"
    assert out["kr"]["265520.KQ"]["type"] == "B" and out["kr"]["036930.KQ"]["type"] == "A"   # 픽스처가 두 유형으로 갈렸나
    assert out["status"] == {"kr": "ok", "us": "ok"}
    assert out["trade_date"] == {"kr": "2026-12-15", "us": "2026-12-15"}
    assert out["fx_usdkrw"] == 1450.0 and out["gems_generated_at"] == "2026-12-15T12:01:01+00:00"
    assert out["version"] == gt.VERSION and out["score_version"] == "v3.2"
    assert copy_guard.check_result({k: v for k, v in out.items() if k not in ("kr", "us")}) == []
    for mk in ("kr", "us"):
        for r in out[mk].values():
            assert copy_guard.find_words((r["label"] or "") + " " + (r["reason"] or "")) == []


def test_run_carries_previous_fundamentals_when_collection_fails(offline, monkeypatch):
    import us_earnings
    monkeypatch.setattr(us_earnings, "_fetch_yoy", lambda t: (None, None))
    old = {"us": {"AAON": {"total": 50, "op_profit_yoy": 18.0, "fund_source": "yahoo", "fund_origin": "yahoo",
                           "fund_as_of": "2026-12-10", "fund_period": "2026-09-30 분기 영업이익", "last_ts": close_ts(D12)}}}
    out = gt.run(_gems(), old, today=datetime.date(2026, 12, 16))
    a = out["us"]["AAON"]
    assert a["op_profit_yoy"] == 18.0 and a["fund_source"] == "carry" and a["fund_origin"] == "yahoo"
    b = out["us"]["BELFB"]                                            # 이월할 값도 없으면 점수 탭처럼 데이터대기
    assert b["total"] is None and b["gate"] == "pending"


def test_run_collects_the_same_chart_as_score_tab(offline):
    co = {}
    out = gt.run(_gems(), {}, today=datetime.date(2026, 12, 16), candles_out=co)
    assert set(co["stocks"]) == {"265520.KQ", "036930.KQ", "AAON", "BELFB"}
    for t in co["stocks"]:                                            # 점수 탭 candles.json 과 같은 일봉([시가,고가,저가,종가])
        assert co["stocks"][t] == gt.slim(offline[t]["ohlc"]), t
    assert co["version"] == gt.VERSION and co["as_of"] == out["as_of"] and co["trade_date"] == out["trade_date"]


def test_run_keeps_previous_chart_when_scores_are_carried(offline, monkeypatch):
    hist = dict(offline)
    monkeypatch.setattr(engine, "fetch_history", lambda sym, market, candle_days=120: hist.get(sym) if market == "kr" else None)
    old = {"us": {"AAON": _row(50, D12), "BELFB": _row(40, D12)}}
    old_c = {"stocks": {"AAON": [[1, 2, 0, 1]], "BELFB": [[2, 3, 1, 2]], "OLD": [[7, 7, 7, 7]]}}
    co = {}
    out = gt.run(_gems(), old, today=datetime.date(2026, 12, 16), old_candles=old_c, candles_out=co)
    assert out["status"] == {"kr": "ok", "us": "carry"}
    assert co["stocks"]["AAON"] == [[1, 2, 0, 1]] and co["stocks"]["BELFB"] == [[2, 3, 1, 2]]
    assert "OLD" not in co["stocks"] and co["stocks"]["036930.KQ"] == gt.slim(offline["036930.KQ"]["ohlc"])


def test_main_writes_file_and_does_nothing_without_gems(offline, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert gt.main([]) == 0 and not (tmp_path / "gems_timing.json").exists()
    assert not (tmp_path / "gems_candles.json").exists()
    (tmp_path / "gems.json").write_text(json.dumps(_gems(), ensure_ascii=False), encoding="utf-8")
    assert gt.main([]) == 0
    data = json.loads((tmp_path / "gems_timing.json").read_text(encoding="utf-8"))
    assert data["version"] == gt.VERSION and set(data["kr"]) == {"265520.KQ", "036930.KQ"}
    chart = json.loads((tmp_path / "gems_candles.json").read_text(encoding="utf-8"))
    assert set(chart["stocks"]) == {"265520.KQ", "036930.KQ", "AAON", "BELFB"} and chart["as_of"] == data["as_of"]
    assert not (tmp_path / "scores.json").exists()                     # 점수 탭 파일은 건드리지 않는다
    assert not (tmp_path / "candles.json").exists()


# ── 워크플로 ───────────────────────────────────────────────────────────────
def test_timing_workflow_follows_score_updates_and_commits_only_its_files():
    wf = (ROOT / ".github" / "workflows" / "gems-timing.yml").read_text(encoding="utf-8")
    names = {}
    for f in ("daily-scores.yml", "gems-weekly.yml"):
        names[f] = re.search(r"^name: (.+)$", (ROOT / ".github" / "workflows" / f).read_text(encoding="utf-8"), re.M).group(1)
    # workflow_run 은 워크플로 '이름'으로 묶인다 — 두 워크플로 이름이 바뀌면 여기도 함께 바꿔야 한다
    assert f'workflows: ["{names["daily-scores.yml"]}", "{names["gems-weekly.yml"]}"]' in wf
    assert re.findall(r"^\s*git add (.+)$", wf, re.M) == ["gems_timing.json gems_candles.json"]
    assert "python gems_timing.py" in wf and "python engine.py" not in wf
    assert "python -m pytest tests -q" in wf
    assert "vars.GEMS_PAUSED != 'true'" in wf
    assert "DART_API_KEY: ${{ secrets.DART_API_KEY }}" in wf
    assert "git add -A" not in wf and "git add ." not in wf and "git commit -a" not in wf
