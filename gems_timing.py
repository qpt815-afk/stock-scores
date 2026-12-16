#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
gems_timing.py — '발굴' 종목의 매수 타이밍 점수 (2026-12-16)
────────────────────────────────────────────────────────────
발굴 목록(gems.json)은 시총 상위 50 밖이라 점수 탭(scores.json)에 점수가 없다. 이 스크립트는
점수 탭과 같은 엔진(engine.build_row)으로 발굴 종목의 타이밍 점수를 계산해 gems_timing.json 에 쓴다.
앱·웹 '발굴' 탭(gems.js)이 카드마다 붙여 보여 준다. 발굴 목록의 순서(이름순)는 바꾸지 않는다.

· 입력은 engine.main 과 같은 순서로 채운다: 확정 세션 봉 → 영업이익 YoY(한국 DART → 직전 DART 이월 →
  Yahoo → 이월, 미국 Yahoo → 이월) → 외국인 수급(한국, 절반 미만 성공이면 전 종목 중립) →
  시장지수 추세(코스피·S&P500) → 환율 페널티(미국).
· 이월의 기준은 직전 gems_timing.json 이다. scores.json 은 환율 폴백으로 읽기만 하고, candles.json 과 함께 쓰지 않는다.
· 시장 하나에서 절반 넘게 실패하거나 새 데이터의 거래일이 직전보다 이르면 그 시장은 직전 값을 유지한다.
· 게이트 이름·사유 문구는 발굴 탭의 금칙어 검사(screener/copy_guard.py)를 통과하도록 정리한다.
· 차트: 점수를 매기며 받은 일봉(점수 탭 candles.json 과 같은 [시가,고가,저가,종가] 120일)을 gems_candles.json 에 쓴다.
  발굴 카드를 펼치면 점수 탭과 같은 차트로 보여 준다. 점수를 직전 값으로 유지한 시장은 차트도 직전 것을 쓴다.
· 실행: .github/workflows/gems-timing.yml (점수 갱신·주간 발굴이 끝날 때마다). 로컬: python gems_timing.py
"""
import datetime
import json
import os
import sys

import engine
from screener import copy_guard

GEMS = "gems.json"
OUT = "gems_timing.json"
CANDLES_OUT = "gems_candles.json"
VERSION = "gems-timing-1"
INDEX = {"kr": "^KS11", "us": "^GSPC"}      # engine.main 과 같은 시장지수
REWORD = {"급락": "큰 폭 하락"}               # 엔진 문구 중 발굴 탭 금칙어 → 바꿀 말
# 저장할 필드(저장 이름, 엔진 행의 키): 화면 표시용 + 다음 실행의 펀더 이월용(engine.carry_fundamentals 가 읽는 키)
FIELDS = (("total", "total"), ("type", "type_v3_0"), ("gate", "gate_v3_0"), ("label", "display_label"),
          ("reason", "gate_reason"), ("close", "close"), ("chg_pct", "chg_pct"), ("last_ts", "last_ts"),
          ("recovery", "recovery_signal_count"), ("stop_loss_pct", "stop_loss_pct"),
          ("op_profit_yoy", "op_profit_yoy"), ("fund_source", "fund_source"), ("fund_origin", "fund_origin"),
          ("fund_as_of", "fund_as_of"), ("fund_period", "fund_period"))


def _valid(ticker, mk):
    if mk == "kr":
        return bool(engine._KRX_RE.match(ticker))
    return bool(engine._TICKER_RE.match(ticker)) and not ticker.endswith((".KS", ".KQ"))


def gem_stocks(gems, mk):
    """발굴 목록(A·B)의 종목을 engine.build_row 입력 형식으로. 두 갈래에 다 든 종목은 한 번만, 깨진 티커는 뺀다."""
    out, seen = [], set()
    lists = (gems or {}).get(mk) or {}
    for track in ("A", "B"):
        for c in lists.get(track) or []:
            t = str(c.get("ticker") or "").strip()
            if not t or t in seen or not _valid(t, mk):
                continue
            seen.add(t)
            out.append({"rank": len(out) + 1, "name": c.get("name") or t, "ticker": t})
    return out


def clean_text(s):
    """엔진 문구를 발굴 탭 금칙어 검사에 맞춘다. 바꿀 말이 정해지지 않은 금칙어가 남으면 None(문장째 뺀다)."""
    if s is None:
        return None
    for a, b in REWORD.items():
        s = s.replace(a, b)
    return None if copy_guard.find_words(s) else s


def compact(row):
    """엔진 행(engine.build_row) → 저장 형식."""
    c = {name: row.get(key) for name, key in FIELDS}
    c["label"] = clean_text(c["label"])
    c["reason"] = clean_text(c["reason"])
    return c


def _trade_date(rows, mk):
    return engine._trade_date(engine._last_ts(list((rows or {}).values())), mk)


def pick_market(new, old, listed, mk):
    """이번 실행 결과(new)와 직전 값(old) 중 쓸 것을 고른다. 반환 (rows, status).
    ok: 새 값 · carry: 절반 넘게 실패했거나 거래일이 거꾸로 가서 직전 값(이번 목록에 남은 종목만) ·
    partial: 절반 넘게 실패했는데 직전 값도 없어 받은 것만 · empty: 계산할 종목이 없음."""
    if not listed:
        return {}, "empty"
    prev = {t: r for t, r in (old or {}).items() if t in listed}
    if len(new) < 0.5 * len(listed):
        return (prev, "carry") if prev else (new, "partial")
    nd, od = _trade_date(new, mk), _trade_date(prev, mk)
    if nd and od and nd < od:
        return prev, "carry"
    return new, "ok"


def slim(ohlc):
    """일봉 값 중 정수(원화 가격)는 '.0' 을 떼어 파일을 줄인다. 값은 그대로다."""
    return [[int(v) if isinstance(v, float) and v.is_integer() else v for v in bar] for bar in ohlc]


def pick_candles(new_c, old_c, rows, status):
    """차트도 점수와 같은 쪽을 쓴다: 직전 점수를 유지(carry)한 시장은 직전 차트, 아니면 이번 차트. 목록에 남은 종목만."""
    src = old_c if status == "carry" else new_c
    return {t: src[t] for t in rows if src.get(t)}


def _fundamentals(stocks, inp, prev, today):
    """영업이익 YoY 를 engine.main 과 같은 순서로 채운다. 실패한 단계는 건너뛰고 다음 단계(이월)로 넘어간다."""
    kr, us = stocks["kr"], stocks["us"]
    if kr and os.environ.get("DART_API_KEY"):
        try:
            import dart
            print(f"DART: 발굴 한국 {dart.enrich(kr, os.environ['DART_API_KEY'], inp)}종목 영업이익 반영")
        except Exception as e:
            print(f"::warning::DART 건너뜀(Yahoo·이월로 폴백): {e}")
    # DART 가 일시 실패한 종목은 정의가 다른 Yahoo 로 갈아타지 말고 직전 DART 값을 먼저 이월(engine.main 과 같음)
    engine.carry_fundamentals(kr, inp, prev["kr"], today, origins=("dart",))
    import us_earnings
    for mk, lst in (("kr", kr), ("us", us)):
        try:
            us_earnings.enrich(lst, inp)
        except Exception as e:
            print(f"::warning::{mk} Yahoo 영업이익 건너뜀(이월로 폴백): {e}")
        engine.carry_fundamentals(lst, inp, prev[mk], today)


def _foreign_flow(kr, inp):
    """한국 외국인 수급. 절반 미만 성공이면 전 종목 중립(engine.main 과 같음). 반환: 상태."""
    if not kr:
        return "empty"
    n = 0
    try:
        import foreign_flow
        n = foreign_flow.enrich(kr, inp, engine.CONFIRMED.get("kr"))
    except Exception as e:
        print(f"  ! 외국인 수급 모듈 오류: {e}")
    print(f"외국인 수급: 발굴 한국 {n}/{len(kr)}종목")
    if n >= 0.5 * len(kr):
        return "ok"
    print(f"::warning::외국인 수급 {n}/{len(kr)}종목 — 전 종목 중립 처리")
    for s in kr:
        row = inp.get(s["ticker"])
        if row:
            row["foreign_flow"] = "neutral"
            row.pop("flow_net5", None)
            row.pop("flow_as_of", None)
    return "failed"


def run(gems, old, today=None, old_candles=None, candles_out=None):
    """발굴 목록 전체의 타이밍 점수를 계산해 gems_timing.json 으로 쓸 dict 를 만든다.
    candles_out(dict)을 주면 gems_candles.json 으로 쓸 차트 데이터를 채운다(old_candles 는 직전 gems_candles.json)."""
    today = today or engine._today_kst()
    old = old or {}
    old_c = (old_candles or {}).get("stocks") or {}
    session = {}
    for mk in ("kr", "us"):                      # 확정 세션보다 뒤(장중 미확정) 봉은 엔진이 버린다
        d, intraday = engine.confirmed_session(mk)
        engine.CONFIRMED[mk] = d
        session[mk] = {"confirmed": d.isoformat() if d else None, "intraday": intraday}
    fx, fx_source = engine.fetch_fx(old if old.get("fx_usdkrw") else (engine._load_json("scores.json") or {}))
    inp = engine.load_inputs(today=today)
    stocks = {mk: gem_stocks(gems, mk) for mk in ("kr", "us")}
    prev = {mk: [dict(r, ticker=t) for t, r in (old.get(mk) or {}).items()] for mk in ("kr", "us")}
    _fundamentals(stocks, inp, prev, today)
    flow_status = _foreign_flow(stocks["kr"], inp)

    out, status, counts, versions, chart = {}, {}, {}, set(), {}
    for mk in ("kr", "us"):
        rows, new_c = [], {}
        if stocks[mk]:                           # 빈 목록을 build_market 에 넘기면 시총 랭킹을 받으러 간다
            mkt = engine.index_trend(INDEX[mk], mk)
            rows = engine.build_market(mk, len(stocks[mk]), fx, inp, stocks=stocks[mk], candles=new_c, mkt=mkt)
        versions.update(r.get("score_version") for r in rows if r.get("score_version"))
        new = {r["ticker"]: compact(r) for r in rows}
        out[mk], status[mk] = pick_market(new, old.get(mk), {s["ticker"] for s in stocks[mk]}, mk)
        counts[mk] = {"listed": len(stocks[mk]), "scored": len(new)}
        chart.update(pick_candles({t: slim(v) for t, v in new_c.items()}, old_c, out[mk], status[mk]))

    td = {mk: (lambda d: d.isoformat() if d else None)(_trade_date(out[mk], mk)) for mk in ("kr", "us")}
    as_of = datetime.datetime.now(engine.KST).strftime("%Y-%m-%d %H:%M")
    if candles_out is not None:
        candles_out.update({"version": VERSION, "as_of": as_of, "trade_date": td, "stocks": chart})
    return {
        "version": VERSION,
        "as_of": as_of,
        "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        "score_version": (sorted(versions)[-1] if versions else old.get("score_version")),
        "gems_generated_at": (gems or {}).get("generated_at"),
        "fx_usdkrw": fx, "fx_source": fx_source,
        "foreign_flow_status": flow_status,
        "session": session,
        "trade_date": td,
        "status": status,
        "counts": counts,
        "kr": out["kr"],
        "us": out["us"],
    }


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):       # 한글 Windows 콘솔(cp949)에서 '—' 같은 글자로 죽지 않게
        sys.stdout.reconfigure(errors="replace")
    gems = engine._load_json(GEMS)
    if not gems:
        print(f"::warning::{GEMS} 없음 — 타이밍 점수를 계산하지 않음")
        return 0
    chart = {}
    data = run(gems, engine._load_json(OUT) or {}, old_candles=engine._load_json(CANDLES_OUT) or {}, candles_out=chart)
    for path, obj in ((OUT, data), (CANDLES_OUT, chart)):
        with open(path, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
    c = data["counts"]
    print(f"저장: {OUT} (한국 {len(data['kr'])}/{c['kr']['listed']} · 미국 {len(data['us'])}/{c['us']['listed']}"
          f" · 상태 {data['status']} · 거래일 {data['trade_date']}) · {CANDLES_OUT} (차트 {len(chart['stocks'])}종목)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
