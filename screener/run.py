# -*- coding: utf-8 -*-
"""숨은 우량주 발굴기 실행.

  python -m screener.run              # 한국+미국
  python -m screener.run --market kr  # 한국만
  python -m screener.run --limit 200  # 시험용(시장별 앞쪽 N개만)

결과: screener/out/gems.json(앱 연동용), evaluated_{kr,us}.csv(전수 감사용), report.html(사람용)

종료 코드: 0 정상 · 3 문구 검사 실패(gems.json 을 공개하지 말 것)
          · 4 받지 못한 시장이 있음(그 시장은 공개본의 지난 목록 그대로이거나, 되살릴 목록이 없었다면 비어 있다.
            gems.json 은 공개해도 된다)
          · 5 받은 시장도 되살릴 지난 목록도 없음(gems.json 을 쓰지 않았다)
"""
import argparse
import csv
import datetime as dt
import json
import sys
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from . import config as C
from . import kr_naver, net, normalize, prices, rules, sectors, us_sec, us_yahoo

ROOT = Path(__file__).resolve().parent
REPO = ROOT.parent
OUT = ROOT / "out"
PUBLISHED_GEMS = REPO / "gems.json"   # 주간 워크플로가 올리는 공개본. 받지 못한 시장에는 여기 있는 지난 목록을 되살린다
EXIT_COPY_GUARD = 3
EXIT_MARKET_FAILED = 4
EXIT_NO_LIST = 5
ANALYST_MAX_FAILS = 6                 # 미국 애널리스트 자료: 이만큼 연달아 실패하면 그 실행에서는 더 묻지 않는다
ANALYST_MAX_SECONDS = 40 * 60         # 그 자료를 묻는 데 이만큼 넘게 걸려도 더 묻지 않는다(보통은 몇 분이면 끝난다)
ANALYST_MAX_FAIL_SHARE = 0.1          # 그 자료를 받지 못한 비율이 이보다 높으면 미국 목록을 새로 내지 않는다
ANALYST_MIN_KNOWN_SHARE = 0.5         # 그 자료에 값이 있는 종목의 비율이 이에 못 미치면 통째로 빈 것으로 본다(2026-12-24 실행: 96%)
SUSPECT_EMPTY_FROM = 10               # 지난 목록에 이만큼 있던 갈래가 통째로 비면 수집 고장으로 본다


class CollectError(Exception):
    """수집이 온전하지 않아 그 시장의 이번 결과를 쓰지 않는다(main 이 지난 목록을 그대로 둔다)."""


FIN_SECTOR_SIC = range(6000, 6800)   # 금융·보험·부동산(리츠)·스팩(6770)


def log(*a):
    print(*a, flush=True)


def app_universe():
    """앱이 이미 다루는 종목(scores.json) — 제외 대상."""
    p = REPO / "scores.json"
    if not p.exists():
        return set()
    d = json.loads(p.read_text(encoding="utf-8"))
    out = set()
    for mk in ("kr", "us"):
        for r in d.get(mk) or []:
            t = (r.get("ticker") or "").upper()
            if t:
                out.add(t)
                out.add(us_sec.norm_ticker(t))
    return out


def _pmap(fn, items, workers=8, label=""):
    res = {}
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(fn, it): i for i, it in enumerate(items)}
        done = 0
        for fu in as_completed(futs):
            i = futs[fu]
            try:
                res[i] = fu.result()
            except Exception as e:  # noqa: BLE001 — 한 종목 실패가 전체를 멈추지 않게
                res[i] = e
            done += 1
            if done % 200 == 0:
                log(f"    {label} {done}/{len(items)} ({time.time() - t0:.0f}s)")
    return [res[i] for i in range(len(items))]


def evaluate(f, quote, px, extra=None):
    extra = extra or {}
    m = rules.metrics(f, quote, px)
    h = rules.health(f, m)
    out = {"metrics": m, "health": h, "A": None, "B": None}
    if h["status"] == "fail":
        return out
    hp = rules.health_points(f, m, h)
    trend = (3 if m.get("above_ma200") else 0) + (2 if (m.get("ret_6m") is not None and 0 <= m["ret_6m"] <= 0.8) else 0)
    a_ok, a_sc, a_no = rules.track_a(m, extra)
    b_ok, b_sc, b_no = rules.track_b(m)
    out["A"] = {"ok": a_ok, "score": round(a_sc + hp + trend, 1), "why_not": a_no}
    out["B"] = {"ok": b_ok, "score": round(b_sc + hp, 1), "why_not": b_no}
    return out


# gems.json 에 나가는 지표 이름. 종목의 주가 변동은 '수익률(ret)'이 아니라 사실 지표라서 이름도 그렇게 쓴다
# (성과 표시 금지 원칙, screener/copy_guard.py). 내부 계산(rules·backtest)은 ret_* 이름을 그대로 쓴다.
OUT_KEY = {"ret_1y": "price_chg_1y", "ret_6m": "price_chg_6m"}


def candidate(row, f, ev, track, extra):
    m, h = ev["metrics"], ev["health"]
    keep = ("rev_g", "op_g", "op_turnaround", "recent_label", "rev_g_fy", "op_g_fy", "fwd_op_g", "fwd_label",
            "mcap_to_op", "op_per", "per", "pbr", "peg", "roe_last", "roe_avg3", "op_margin_ttm",
            "op_margin_fy_prev", "op_keep", "drawdown_3y", "ret_1y", "ret_6m", "above_ma200",
            "fcf_yield", "per_vs_hist", "dollar_vol_20", "ttm_op", "ttm_rev", "q_op_g", "q_rev_g")
    mm = {OUT_KEY.get(k, k): (round(v, 4) if isinstance(v, float) else v) for k, v in m.items() if k in keep}
    bs = f.get("bs") or {}
    mm["debt_ratio_pct"] = None if bs.get("debt_ratio_pct") is None else round(bs["debt_ratio_pct"], 1)
    mm["quick_pct"] = None if bs.get("quick_pct") is None else round(bs["quick_pct"], 1)
    mm["current_ratio"] = None if bs.get("current_ratio") is None else round(bs["current_ratio"], 2)
    mm["net_cash"] = (bs["cash"] - bs["debt"]) if (bs.get("cash") is not None and bs.get("debt") is not None) else None
    mm["fscore"] = None if h.get("fscore") is None else round(h["fscore"], 1)
    return {
        "market": row["market"], "ticker": row["ticker"], "code": row.get("code"), "name": row["name"],
        "exchange": row.get("exchange") or row.get("exchange_sec"), "sector": row.get("sector") or row.get("industry") or "",
        "track": track, "health_status": h["status"],
        "cyclical": bool(extra.get("cyclical")), "uncovered": bool(extra.get("uncovered")),
        "price": row.get("price"), "mcap": row.get("mcap"), "currency": f.get("currency"),
        "metrics": mm,
        "gates": [{"name": n, "ok": ok, "desc": d} for n, ok, d in h["gates"]],
        "reasons": rules.reasons(track, f, m, h, extra),
        "risks": rules.risks(track, f, m, h, extra),
        "fin_period": (f.get("fy") or [{}])[-1].get("end"),
        "recent_period": (f.get("recent") or {}).get("end") or ((f.get("q") or [{}])[-1].get("end") if f.get("q") else None),
        "price_date": extra.get("price_date"),
    }


# ── 한국 ───────────────────────────────────────────────────────────────────
def run_kr(limit=None, app=None):
    log("[KR] 종목 목록")
    allrows = kr_naver.fetch_list()
    funnel = {"listed": len(allrows)}
    rows = [r for r in allrows if not r["excluded_reason"]]
    funnel["common_stock"] = len(rows)
    rows = [r for r in rows if r["mcap"] >= C.KR_MIN_MCAP_EOK * 1e8]
    funnel["mcap_ok"] = len(rows)
    if C.EXCLUDE_APP_UNIVERSE:
        caps = sorted((r["mcap"] for r in rows), reverse=True)
        cut = caps[54] if len(caps) > 55 else float("inf")
        rows = [r for r in rows if r["ticker"].upper() not in (app or set()) and r["mcap"] < cut]
        funnel["top50_cut_krw"] = round(cut)
    funnel["not_in_app"] = len(rows)
    rows.sort(key=lambda r: -r["mcap"])
    if limit:
        rows = rows[:limit]
    log(f"  대상 {len(rows)}종목 재무 수집")
    fins = _pmap(lambda r: kr_naver.fetch_fin(r["code"]), rows, workers=8, label="재무")

    dart_key = _dart_key()
    dart_mod = None
    if dart_key:
        from . import kr_dart
        dart_mod = kr_dart
        log("  DART 키 있음 → 현금흐름·이자비용 보강")

    evaluated, stage = [], []
    for r, fin in zip(rows, fins):
        if isinstance(fin, Exception) or not fin.get("annual"):
            evaluated.append({**_brief(r), "status": "데이터없음"})
            continue
        f = normalize.kr_normalize(fin)
        ev = evaluate(f, r, None)
        if ev["health"]["status"] == "fail":
            evaluated.append({**_brief(r), "status": "재무탈락", "why": _fails(ev)})
            continue
        stage.append((r, fin, f))
    funnel["health_prelim_ok"] = len(stage)
    log(f"  1차 재무 통과 {len(stage)} → 주가·요약·(DART) 수집")

    def enrich(item):
        r, fin, f = item
        summ = kr_naver.fetch_summary(r["code"])
        hist = prices.fetch_history(r["ticker"])
        dart = None
        if dart_mod:
            fy_end = (f.get("fy") or [{}])[-1].get("end")
            q_end = (f.get("q") or [{}])[-1].get("end") if f.get("q") else None
            try:
                dart = dart_mod.enrich(dart_key, r["code"], fy_end=fy_end, latest_q_end=q_end)
            except Exception as e:  # noqa: BLE001 — DART 실패는 '미확인'으로 남긴다
                log(f"    DART 실패 {r['code']}: {str(e)[:80]}")
        return summ, hist, dart

    enr = _pmap(enrich, stage, workers=6, label="보강")
    try:
        industries = kr_naver.fetch_industries()
    except Exception:  # noqa: BLE001
        industries = {}
    cands = {"A": [], "B": []}
    n_pass = n_prov = n_liq = n_fin = 0
    n_dart = {"ok": 0, "none": 0, "mismatch": 0}
    for (r, fin, f), e in zip(stage, enr):
        if isinstance(e, Exception):
            evaluated.append({**_brief(r), "status": "보강실패", "why": str(e)[:120]})
            continue
        summ, hist, dart = e
        ic = str(summ.get("industry_code") or "")
        r = {**r, "sector": industries.get(ic, "")}
        if ic in C.KR_EXCLUDE_INDUSTRY:
            n_fin += 1
            evaluated.append({**_brief(r), "status": "금융업제외", "why": C.KR_EXCLUDE_INDUSTRY[ic]})
            continue
        f = normalize.kr_normalize(fin, summ, dart)
        if dart_mod:
            n_dart["none" if not dart else ("mismatch" if f.get("dart_mismatch") else "ok")] += 1
        px = prices.stats(hist)
        if px and px["dollar_vol_20"] < C.KR_MIN_TRADING_VALUE_EOK * 1e8:
            n_liq += 1
            evaluated.append({**_brief(r), "status": "유동성부족", "why": f"20일 평균 거래대금 {px['dollar_vol_20'] / 1e8:.1f}억"})
            continue
        covered = bool(summ.get("target_price"))     # 증권사 목표주가 컨센서스가 있으면 '분석 대상'
        extra = {"price_date": px["date"] if px else None, "uncovered": not covered,
                 "hidden_note": None if covered else "증권사 목표주가 없음 — 아직 시장의 관심 밖",
                 "cyclical": sectors.kr_cyclical(ic)}
        ev = evaluate(f, r, px, extra)
        st = ev["health"]["status"]
        if st == "fail":
            evaluated.append({**_brief(r), "status": "재무탈락", "why": _fails(ev)})
            continue
        n_pass += st == "pass"
        n_prov += st == "provisional"
        row_out = {**_brief(r), "status": f"재무{'통과' if st == 'pass' else '잠정'}",
                   "A": ev["A"]["ok"], "A_score": ev["A"]["score"], "A_why_not": "; ".join(ev["A"]["why_not"]),
                   "B": ev["B"]["ok"], "B_score": ev["B"]["score"], "B_why_not": "; ".join(ev["B"]["why_not"])}
        evaluated.append(row_out)
        for t in ("A", "B"):
            if ev[t]["ok"]:
                cands[t].append(candidate(r, f, ev, t, extra))
    funnel.update({"financial_excluded": n_fin, "liquidity_fail": n_liq, "health_pass": n_pass,
                   "health_provisional": n_prov, "track_a": len(cands["A"]), "track_b": len(cands["B"]),
                   "dart": bool(dart_key), **({f"dart_{k}": v for k, v in n_dart.items()} if dart_mod else {})})
    return cands, funnel, evaluated


def _dart_key():
    import os
    k = os.environ.get("DART_API_KEY")
    if k:
        return k.strip()
    p = ROOT / ".secrets" / "dart_api_key.txt"
    if p.exists():
        return p.read_text(encoding="utf-8").strip() or None
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k_:
            v, _ = winreg.QueryValueEx(k_, "DART_API_KEY")
            return (v or "").strip() or None
    except (OSError, ImportError):
        return None


def _brief(r):
    return {"ticker": r["ticker"], "name": r["name"], "mcap": r.get("mcap"), "price": r.get("price"),
            "sector": r.get("sector")}


def _fails(ev):
    return "; ".join(f"{n}({d})" for n, ok, d in ev["health"]["gates"] if ok is False)


# ── 미국 ───────────────────────────────────────────────────────────────────
def _first_unread(stage, fcs, covs):
    """애널리스트 응답을 읽다 난 첫 오류를 로그에 실을 말로(없으면 None): 어느 종목의 어느 자료에서 무슨 오류였는가."""
    for label, got in (("컨센서스", fcs), ("커버리지", covs)):
        for (r, _), x in zip(stage, got):
            if isinstance(x, Exception):
                return net.oneline(net.redact(f"{r['ticker']} {label} — {type(x).__name__}: {x}"))[:200]
    return None


def run_us(limit=None, app=None, today=None):
    # 종목 목록 · 시세 · 애널리스트 자료는 깃허브 러너에서 응답하는 곳에서 받는다(us_yahoo.py 머리말: api.nasdaq.com 은
    # 러너의 요청에 응답하지 않는다). 목록의 티커는 SEC 제출목록 · Yahoo 와 같은 표기다(종류주 BF-B)
    log("[US] 종목 목록(나스닥 트레이더 종목 디렉터리 + Yahoo 시세 · 시총)")
    allrows = us_yahoo.fetch_list(log=log)
    funnel = {"listed": len(allrows)}
    rows = [r for r in allrows if not r["excluded_reason"]]
    funnel["common_stock"] = len(rows)
    # 시세나 시총이 오지 않은 종목은 아래 시총 하한에서 빠진다. 몇 종목이 그랬는지 남긴다. Yahoo 는 같은 종목의 시총을 실행에 따라
    # 싣기도 하고 빼기도 한다(2026-12-24 의 러너 실행들에서는 30종목인 실행도 86종목인 실행도 있었다. README '데이터 출처')
    funnel["mcap_unknown"] = sum(1 for r in rows if r["mcap"] is None)
    rows = [r for r in rows if (r["mcap"] or 0) >= C.US_MIN_MCAP_USD]
    funnel["mcap_ok"] = len(rows)
    if C.EXCLUDE_APP_UNIVERSE:
        # 앱 티커 + 시총 상위 50(주식 종류 중복 포함) 컷 이상은 제외
        caps = sorted((r["mcap"] or 0 for r in rows), reverse=True)
        cut = caps[59] if len(caps) > 60 else float("inf")
        rows = [r for r in rows if us_sec.norm_ticker(r["ticker"]) not in (app or set()) and (r["mcap"] or 0) < cut]
        funnel["top50_cut_usd"] = round(cut)
    funnel["not_in_app"] = len(rows)
    by_tk = {us_sec.norm_ticker(r["ticker"]): r for r in rows}

    log("[US] SEC frames 1차 거름")
    s1 = us_sec.stage1(today=today, log=log)
    funnel["sec_stage1_cik"] = len(s1)
    ciks = sorted(s1)
    log(f"  submissions {len(ciks)}개 (30일 캐시)")
    subs = _pmap(us_sec.submissions, ciks, workers=4, label="submissions")
    joined = []
    for cik, sb in zip(ciks, subs):
        if isinstance(sb, Exception) or not sb:
            continue
        try:
            sic = int(sb.get("sic") or 0)
        except ValueError:
            sic = 0
        if sic in FIN_SECTOR_SIC:
            continue
        if app and any(us_sec.norm_ticker(t) in app for t in sb.get("tickers") or []):
            continue   # 같은 회사의 다른 주식 종류(GOOG↔GOOGL 등)
        for t in sb.get("tickers") or []:
            r = by_tk.get(us_sec.norm_ticker(t))
            if r:
                joined.append((cik, sb, r))
                break
    funnel["joined"] = len(joined)
    joined.sort(key=lambda x: -(x[2]["mcap"] or 0))
    if limit:
        joined = joined[:limit]
    log(f"  companyfacts {len(joined)}개 (6일 캐시)")
    facts = _pmap(lambda x: us_sec.companyfacts(x[0]), joined, workers=4, label="companyfacts")

    evaluated, stage = [], []
    for (cik, sb, r), fj in zip(joined, facts):
        r = {**r, "name": us_sec.clean_name(r["name"]),
             "exchange_sec": ",".join(x for x in sb.get("exchanges") or [] if x),   # null 이 섞인 회사가 있다
             "cik": cik, "sic": sb.get("sic"),
             "sector": sectors.us_sector(sb.get("sic"), fallback=r.get("sector") or sb.get("sic_desc") or "")}
        if isinstance(fj, Exception) or not fj:
            evaluated.append({**_brief(r), "status": "데이터없음"})
            continue
        try:
            f = normalize.us_normalize(fj)
        except Exception as e:  # noqa: BLE001
            evaluated.append({**_brief(r), "status": "파싱실패", "why": repr(e)[:120]})
            continue
        ev = evaluate(f, r, None)
        if ev["health"]["status"] == "fail":
            evaluated.append({**_brief(r), "status": "재무탈락", "why": _fails(ev)})
            continue
        stage.append((r, f))
    funnel["health_prelim_ok"] = len(stage)
    log(f"  1차 재무 통과 {len(stage)} → 주가 수집")
    hists = _pmap(lambda x: prices.fetch_history(x[0]["ticker"]), stage, workers=4, label="주가")
    # 애널리스트 자료가 없는 종목은 정상이다: 예상치가 없으면 최근 실적 증가율로 PEG 를 보고, 의견을 낸 애널리스트가
    # 두 명 이하(없음 포함)면 '관심 밖' 표시를 붙인다. 요청이 실패해 알 수 없는 종목에는 그 표시를 붙이지 않는다.
    # 그러나 요청이 무더기로 실패한 날에 그대로 판정하면 A 갈래에 드는 종목과 '관심 밖' 표시가 통째로 달라진다 → 그 목록은 쓰지 않는다.
    # 수집원이 응답을 붙잡아 두는 날에 건마다 재시도 끝까지 기다리면 작업 제한 시간을 넘긴다(그러면 한국 목록도 커밋되지 못한다)
    # → 연달아 실패하거나, 실패가 띄엄띄엄 나서 이 단계가 너무 오래 걸리면 그만 묻는다.
    # 요청은 둘씩 나란히 보낸다(workers=2). 막히기 직전에 나가 있던 요청 하나가 실패 다섯 건 뒤에 성공으로 돌아오면 연속 수가
    # 0 으로 돌아가므로, 목록 끝의 빠른 실패는 10건까지 그만 묻지 않고 지나갈 수 있다(그때는 아래 비율 기준만 적용된다).
    # 워커를 늘리면 이 한계도 그만큼 늘어난다.
    analyst = net.FailStreak(limit=ANALYST_MAX_FAILS, budget=ANALYST_MAX_SECONDS)
    fcs = _pmap(lambda x: us_yahoo.analyst_forecast(x[0]["ticker"], analyst), stage, workers=2, label="컨센서스")
    covs = _pmap(lambda x: us_yahoo.analyst_coverage(x[0]["ticker"], analyst), stage, workers=2, label="커버리지")
    # 응답을 읽다 난 오류(안쪽 모양이 바뀐 응답)도 받지 못한 것으로 센다('연달아 실패'에는 들지 않는다: 요청은 응답을 받았다).
    # 그런 오류는 _pmap 이 종목별 값으로 돌려준다
    lost = analyst.failed + sum(isinstance(x, Exception) for x in fcs + covs)
    if lost:
        # 까닭도 남긴다: 시간 초과인지, 차단(오류 본문)인지, 응답 모양이 바뀐 것인지에 따라 다시 돌릴지 코드를 손볼지가 갈린다.
        # 처음 실패가 따로 난 한 건일 수 있어, 마지막으로 실패한 요청(그만 묻게 만든 쪽)의 까닭이 다르면 함께 적는다
        unread = _first_unread(stage, fcs, covs)
        log(f"  애널리스트 자료 {analyst.asked}건 중 {lost}건을 받지 못함" + (f" ({analyst.why})" if analyst.stopped else "")
            + (f". 처음 실패한 요청: {analyst.first_error}" if analyst.first_error else "")
            + (f". 마지막으로 실패한 요청: {analyst.last_error}" if analyst.last_error != analyst.first_error else "")
            + (f". 처음 읽지 못한 응답: {unread}" if unread else ""))
    # 그만 묻기로 한 실행은 받지 못한 비율과 상관없이 쓰지 않는다. 멈춘 뒤의 요청은 모두 건너뛰므로 빠진 자료가 목록의 끝
    # (시총이 작은 종목. '관심 밖' 표시가 몰린 곳)에 몰린다.
    if analyst.stopped or lost > analyst.asked * ANALYST_MAX_FAIL_SHARE:
        raise CollectError(f"애널리스트 자료 {analyst.asked}건 중 {lost}건을 받지 못했다"
                           + (f"({analyst.why})" if analyst.stopped else "")
                           + ". 그 자료 없이 판정한 목록은 쓰지 않는다")
    # 응답은 정상 모양으로 왔는데 값이 통째로 빈 날에도 그 목록은 쓰지 않는다(자료 제공이 끊겼거나 칸의 뜻이 바뀐 날의 모습).
    # 요청 실패도 읽기 오류도 0건이라 위 기준에는 걸리지 않고, 그대로 두면 모든 종목에 '관심 밖' 표시가 붙고 A 갈래가
    # 최근 실적 증가율로만 판정된다. 2026-12-24 실행에서는 301종목 가운데 288 · 290종목에 값이 있었다. 예상 EPS 는 종목 전체에서, 의견 수는 답을 받은
    # 종목에서 센다(요청이 실패한 종목의 의견 수는 '0명'이 아니라 '모름'이다). --limit 시험 실행은 몇 종목만 보므로 뺀다.
    with_fc = sum(isinstance(x, dict) for x in fcs)
    answered = [x for x in covs if isinstance(x, dict)]
    covered = sum(x["n"] > 0 for x in answered)
    log(f"  애널리스트 자료: 예상 EPS 가 있는 종목 {with_fc}/{len(stage)} · 의견을 낸 애널리스트가 있는 종목 {covered}/{len(answered)}")
    if not limit and (with_fc < len(stage) * ANALYST_MIN_KNOWN_SHARE or covered < len(answered) * ANALYST_MIN_KNOWN_SHARE):
        us_yahoo.forget_analyst(x[0]["ticker"] for x in stage)     # 캐시에 두면 다시 돌려도 같은 응답을 꺼낸다 → 새로 묻게 한다
        raise CollectError(f"애널리스트 자료가 통째로 비어 왔다(예상 EPS 가 있는 종목 {with_fc}/{len(stage)} · 의견을 낸 애널리스트가 "
                           f"있는 종목 {covered}/{len(answered)}. 평소에는 거의 전부다). 그 자료 없이 판정한 목록은 쓰지 않는다")
    cands = {"A": [], "B": []}
    n_pass = n_prov = n_liq = 0
    for (r, f), hist, fc, cov in zip(stage, hists, fcs, covs):
        px = prices.stats(hist) if not isinstance(hist, Exception) else None
        # 목록의 시세는 받은 때의 값이다(장중이거나 하루 늦을 수 있다) → 주가 이력의 최신 종가로 바꾸고 시총도 같은 비율로 보정
        if px and r.get("price") and px.get("close") and 0.5 < px["close"] / r["price"] < 2:
            ratio = px["close"] / r["price"]
            r = {**r, "price": round(px["close"], 4), "mcap": (r.get("mcap") or 0) * ratio}
        if px and px["dollar_vol_20"] < C.US_MIN_DOLLAR_VOLUME:
            n_liq += 1
            evaluated.append({**_brief(r), "status": "유동성부족", "why": f"20일 평균 거래대금 ${px['dollar_vol_20'] / 1e6:.1f}M"})
            continue
        if fc and not isinstance(fc, Exception):
            f["fwd_eps"] = fc
        n_cov = cov["n"] if (cov and not isinstance(cov, Exception)) else None
        uncovered = n_cov is not None and n_cov <= 2
        extra = {"price_date": px["date"] if px else None, "uncovered": uncovered,
                 "hidden_note": ((f"투자의견을 낸 애널리스트 {n_cov}명 — 아직 시장의 관심 밖" if n_cov else
                                  "투자의견을 낸 애널리스트 없음 — 아직 시장의 관심 밖") if uncovered else None),
                 "cyclical": sectors.us_cyclical(r.get("sic"))}
        ev = evaluate(f, r, px, extra)
        st = ev["health"]["status"]
        if st == "fail":
            evaluated.append({**_brief(r), "status": "재무탈락", "why": _fails(ev)})
            continue
        n_pass += st == "pass"
        n_prov += st == "provisional"
        evaluated.append({**_brief(r), "status": f"재무{'통과' if st == 'pass' else '잠정'}",
                          "A": ev["A"]["ok"], "A_score": ev["A"]["score"], "A_why_not": "; ".join(ev["A"]["why_not"]),
                          "B": ev["B"]["ok"], "B_score": ev["B"]["score"], "B_why_not": "; ".join(ev["B"]["why_not"])})
        for t in ("A", "B"):
            if ev[t]["ok"]:
                cands[t].append(candidate(r, f, ev, t, extra))
    funnel.update({"liquidity_fail": n_liq, "health_pass": n_pass, "health_provisional": n_prov,
                   "track_a": len(cands["A"]), "track_b": len(cands["B"]),
                   "analyst_asked": analyst.asked, "analyst_failed": lost,
                   "analyst_with_forecast": with_fc, "analyst_covered": covered})
    return cands, funnel, evaluated


# ── 출력 ───────────────────────────────────────────────────────────────────
# gems-0.3: metrics.ret_1y/ret_6m → price_chg_1y/price_chg_6m, criteria.A_MAX_1Y_RETURN → A_MAX_1Y_PRICE_CHG
GEMS_VERSION = "gems-0.3"
def _list(cands):
    """시장 × 갈래별로 조건을 통과한 후보 전체를 이름순으로(순위 없음).
    점수순 상위 목록은 내부 검증에서 근거를 찾지 못해 쓰지 않는다. 점수는 evaluated CSV 에만 남는다."""
    return {t: sorted(cands[t], key=lambda c: ((c.get("name") or "").casefold(), c.get("ticker") or "")) for t in ("A", "B")}


def write_csv(path, rows):
    if not rows:
        return
    keys = []
    for r in rows:
        for k in r:
            if k not in keys:
                keys.append(k)
    with open(path, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=keys)
        w.writeheader()
        for r in rows:
            w.writerow(r)


def _load_gems(path):
    """gems.json 을 읽는다. 없으면 None. 있는데 깨졌거나 형식(version)이 다르면 이유를 알리고 None
    (필드 이름이 다른 옛 형식은 섞지 않는다)."""
    path = Path(path)
    if not path.is_file():
        return None
    try:
        d = json.loads(path.read_text(encoding="utf-8-sig"))     # 손으로 고쳐 BOM 이 붙은 파일도 읽는다
    except (OSError, ValueError) as e:
        log(f"지난 목록 파일을 읽지 못해 쓰지 않는다: {path} ({type(e).__name__})")
        return None
    version = d.get("version") if isinstance(d, dict) else None
    if version != GEMS_VERSION:
        log(f"지난 목록 파일의 형식({version})이 지금({GEMS_VERSION})과 달라 쓰지 않는다: {path}")
        return None
    return d


def _market_part(d, mk):
    """gems.json 한 벌에서 한 시장 몫(목록·개수·깔때기·생성 시각)을 떼어 낸다. 그 시장이 없으면(null) None."""
    if not d or d.get(mk) is None:
        return None
    return {"list": d[mk], "counts": d.get(mk + "_all_counts"), "funnel": (d.get("funnel") or {}).get(mk),
            "at": (d.get("generated_at_by_market") or {}).get(mk) or d.get("generated_at")}


def _vanished(cands, prev):
    """지난 목록에 SUSPECT_EMPTY_FROM 개 이상 있던 갈래 가운데 이번에 하나도 남지 않은 것.
    원천 응답이 비거나 막히면 예외 없이 빈 목록이 나온다. 그것을 '이번 주 통과 종목 없음'으로 공개하지 않으려는 것이다."""
    prev = prev or {}
    was = prev.get("counts") or {t: len(v) for t, v in (prev.get("list") or {}).items() if isinstance(v, list)}
    return [t for t in ("A", "B") if not cands.get(t) and (was.get(t) or 0) >= SUSPECT_EMPTY_FROM]


def _when(iso):
    """생성 시각 문자열 → 비교용 시각. 읽을 수 없으면 가장 옛날로 친다."""
    try:
        t = dt.datetime.fromisoformat(iso)
    except (TypeError, ValueError):
        return dt.datetime.min.replace(tzinfo=dt.timezone.utc)
    return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)


def _last_part(mk, sources):
    """한 시장의 지난 목록: 여러 gems.json(이 폴더의 직전 실행, 저장소 루트의 공개본) 가운데 가장 새것. 없으면 None."""
    parts = [p for p in (_market_part(d, mk) for d in sources) if p]
    return max(parts, key=lambda p: _when(p["at"])) if parts else None


def criteria():
    keys = [k for k in dir(C) if k.isupper() and not k.startswith(("MIN_INTERVAL", "CACHE", "SEC_USER", "BROWSER"))]
    return {k: getattr(C, k) for k in keys}


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):       # 콘솔 인코딩에 없는 글자가 로그에 섞여도 죽지 않게 한다(Windows 에서 출력을
        try:                                      # 파일로 돌리면 cp949 다). 죽으면 지난 목록을 지키는 데까지 가지 못한다
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--market", choices=["kr", "us", "all"], default="all")
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--out", default=str(OUT))
    a = ap.parse_args(argv)
    out_dir = Path(a.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    app = app_universe()
    log(f"앱 유니버스(제외) 티커 표기 {len(app)}개")
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    markets = ("kr", "us") if a.market == "all" else (a.market,)
    gems_path = out_dir / "gems.json"
    local, published = _load_gems(gems_path), _load_gems(PUBLISHED_GEMS)
    parts, failed = {}, []
    for mk in ("kr", "us"):
        if mk not in markets:
            parts[mk] = _last_part(mk, [local, published])     # 돌리지 않는 시장은 지난 결과를 그대로 둔다
            continue
        # 수집이 실패한 시장에 되살리는 것도, 아래 '통째로 빔'의 기준선도 공개본(이용자가 지금 보는 목록)뿐이다.
        # 이 폴더의 직전 실행은 --limit 시험이거나 손보던 코드의 결과일 수 있다.
        shown = _market_part(published, mk)
        t0 = time.time()
        try:
            cands, funnel, evaluated = (run_kr if mk == "kr" else run_us)(limit=a.limit, app=app)
            if not a.limit:                             # --limit 시험 실행은 몇 종목만 보므로 아래 두 검사에서 뺀다
                # 원천 응답이 비거나 막히면 예외 없이 빈 결과가 나온다. 그것을 '이번 주 통과 종목 없음'으로 공개하지 않는다.
                if not (funnel.get("health_pass") or funnel.get("health_provisional")):
                    raise CollectError("재무 관문을 통과한 종목이 하나도 없다. 수집 고장으로 보고 이번 결과를 쓰지 않는다")
                gone = _vanished(cands, shown)
                if gone:
                    raise CollectError(f"지난 목록에 {SUSPECT_EMPTY_FROM}개 이상 있던 {'·'.join(gone)} 갈래가 통째로 비었다. "
                                       "수집 고장으로 보고 이번 결과를 쓰지 않는다")
        except Exception:
            # 받지 못한 시장을 빈 목록(null)으로 덮어쓰지 않는다. 지난 목록과 그 생성 시각을 그대로 두고 종료 코드로 알린다.
            # (2026-12-20: 나스닥 목록이 시간 초과로 실패했는데 us 가 null 인 gems.json 이 '성공'으로 커밋돼 앱에서 미국 종목이 사라졌다)
            log(f"[{mk}] 실패\n" + traceback.format_exc())
            failed.append(mk)
            parts[mk] = shown
            log(f"[{mk}] " + (f"지난 목록({shown['at']})을 그대로 둔다" if shown else "지난 목록이 없어 비워 둔다"))
            continue
        funnel["seconds"] = round(time.time() - t0)
        parts[mk] = {"list": _list(cands), "counts": {t: len(cands[t]) for t in cands}, "funnel": funnel, "at": now}
        write_csv(out_dir / f"evaluated_{mk}.csv", evaluated)
        log(f"[{mk}] 깔때기 {json.dumps(funnel, ensure_ascii=False)}")
    if failed and not any(parts.values()):
        # 실을 목록이 하나도 없다. kr·us 가 모두 null 인 파일을 쓰면 주간 워크플로가 그것으로 공개본을 덮는다.
        log(f"받지 못한 시장: {', '.join(failed)}. 되살릴 지난 목록도 없어 gems.json 을 쓰지 않는다")
        return EXIT_NO_LIST
    ats = [p["at"] for p in parts.values() if p and p["at"]]
    # generated_at 은 가장 최근에 받은 시장의 시각이다. 아무 시장도 받지 못하면 지난 값 그대로라서 파일이 바뀌지 않는다.
    result = {"version": GEMS_VERSION, "generated_at": max(ats, key=_when) if ats else now, "generated_at_by_market": {},
              "criteria": criteria(), "funnel": {}, "kr": None, "us": None,
              "notes": ["규칙 기반 선별 결과이며 투자 권유가 아닙니다. 원금 손실이 날 수 있습니다.",
                        "목록은 순위가 아닙니다. 조건을 모두 충족한 종목 전체를 이름순으로 보여 줍니다.",
                        "재무 수치는 공시·데이터 제공처 기준이며 지연·오류가 있을 수 있습니다."]}
    for mk in ("kr", "us"):
        p = parts[mk]
        if p:
            result[mk] = p["list"]
            result[mk + "_all_counts"] = p["counts"]
            result["funnel"][mk] = p["funnel"]
            result["generated_at_by_market"][mk] = p["at"]
    gems_path.write_text(json.dumps(result, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    from . import copy_guard, preview, report
    report.write(result, out_dir / "report.html")
    preview.write(result, out_dir / "app_preview.html")
    # 성과 표시 금지·금칙어 검사. 걸리면 실패로 끝내 주간 워크플로가 gems.json 을 커밋하지 않게 한다.
    errs = copy_guard.check_outputs(result, [out_dir / "report.html", out_dir / "app_preview.html"])
    if errs:
        log(f"문구 검사 실패 {len(errs)}건 — gems.json 을 공개하지 말 것\n  " + "\n  ".join(errs[:30]))
        return EXIT_COPY_GUARD
    if failed:
        kept = ", ".join(mk for mk in failed if parts[mk])
        empty = ", ".join(mk for mk in failed if not parts[mk])
        log("받지 못한 시장: " + " / ".join(filter(None, [kept and f"{kept}(공개본의 지난 목록을 그대로 뒀다)",
                                                       empty and f"{empty}(되살릴 지난 목록이 없어 비어 있다)"]))
            + f" → {out_dir}")
        return EXIT_MARKET_FAILED
    log(f"완료 → {out_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
