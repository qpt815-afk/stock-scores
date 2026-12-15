# -*- coding: utf-8 -*-
"""숨은 우량주 발굴기 실행.

  python -m screener.run              # 한국+미국
  python -m screener.run --market kr  # 한국만
  python -m screener.run --limit 200  # 시험용(시장별 앞쪽 N개만)

결과: screener/out/gems.json(앱 연동용), evaluated_{kr,us}.csv(전수 감사용), report.html(사람용)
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
from . import kr_naver, normalize, prices, rules, sectors, us_sec

ROOT = Path(__file__).resolve().parent
REPO = ROOT.parent
OUT = ROOT / "out"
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
def run_us(limit=None, app=None, today=None):
    log("[US] 나스닥 전 종목 목록")
    allrows = us_sec.fetch_nasdaq_list()
    funnel = {"listed": len(allrows)}
    rows = [r for r in allrows if not r["excluded_reason"]]
    funnel["common_stock"] = len(rows)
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
             "exchange_sec": ",".join(sb.get("exchanges") or []), "cik": cik, "sic": sb.get("sic"),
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
    hists = _pmap(lambda x: prices.fetch_history(x[0]["ticker"].replace("/", "-")), stage, workers=4, label="주가")
    fcs = _pmap(lambda x: us_sec.analyst_forecast(x[0]["ticker"].replace("/", ".")), stage, workers=2, label="컨센서스")
    covs = _pmap(lambda x: us_sec.analyst_coverage(x[0]["ticker"].replace("/", ".")), stage, workers=2, label="커버리지")
    cands = {"A": [], "B": []}
    n_pass = n_prov = n_liq = 0
    for (r, f), hist, fc, cov in zip(stage, hists, fcs, covs):
        px = prices.stats(hist) if not isinstance(hist, Exception) else None
        # 나스닥 목록 가격은 하루 늦을 때가 있다 → Yahoo 최신 종가로 바꾸고 시총도 같은 비율로 보정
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
                   "track_a": len(cands["A"]), "track_b": len(cands["B"])})
    return cands, funnel, evaluated


# ── 출력 ───────────────────────────────────────────────────────────────────
# gems-0.3: metrics.ret_1y/ret_6m → price_chg_1y/price_chg_6m, criteria.A_MAX_1Y_RETURN → A_MAX_1Y_PRICE_CHG
GEMS_VERSION = "gems-0.3"
def _list(cands):
    """시장 × 갈래별로 조건을 통과한 후보 전체를 이름순으로(순위 없음).
    점수순 상위 목록은 한국 백테스트에서 조건 충족 전체보다 못해 쓰지 않는다. 점수는 evaluated CSV 에만 남는다."""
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


def criteria():
    keys = [k for k in dir(C) if k.isupper() and not k.startswith(("MIN_INTERVAL", "CACHE", "SEC_USER", "BROWSER"))]
    return {k: getattr(C, k) for k in keys}


def main(argv=None):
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
    result = {"version": GEMS_VERSION, "generated_at": now, "generated_at_by_market": {},
              "criteria": criteria(), "funnel": {}, "kr": None, "us": None,
              "notes": ["규칙 기반 선별 결과이며 투자 권유가 아닙니다. 원금 손실이 날 수 있습니다.",
                        "목록은 순위가 아닙니다. 조건을 모두 충족한 종목 전체를 이름순으로 보여 줍니다.",
                        "재무 수치는 공시·데이터 제공처 기준이며 지연·오류가 있을 수 있습니다."]}
    markets = ("kr", "us") if a.market == "all" else (a.market,)
    gems_path = out_dir / "gems.json"
    if a.market != "all" and gems_path.exists():
        # 한 시장만 다시 돌릴 때는 다른 시장의 직전 결과를 그대로 둔다
        try:
            prev = json.loads(gems_path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            prev = {}
        if prev.get("version") != GEMS_VERSION:
            prev = {}   # 필드 이름이 다른 옛 형식은 섞지 않는다(두 시장을 다시 돌려야 한다)
        for mk in ("kr", "us"):
            if mk not in markets and prev.get(mk) is not None:
                result[mk] = prev[mk]
                result[mk + "_all_counts"] = prev.get(mk + "_all_counts")
                result["funnel"][mk] = (prev.get("funnel") or {}).get(mk)
                result["generated_at_by_market"][mk] = ((prev.get("generated_at_by_market") or {}).get(mk)
                                                        or prev.get("generated_at"))
    for mk in markets:
        t0 = time.time()
        try:
            cands, funnel, evaluated = (run_kr if mk == "kr" else run_us)(limit=a.limit, app=app)
        except Exception:
            log(f"[{mk}] 실패\n" + traceback.format_exc())
            continue
        funnel["seconds"] = round(time.time() - t0)
        result["funnel"][mk] = funnel
        result["generated_at_by_market"][mk] = now
        result[mk] = _list(cands)
        result[mk + "_all_counts"] = {t: len(cands[t]) for t in cands}
        write_csv(out_dir / f"evaluated_{mk}.csv", evaluated)
        log(f"[{mk}] 깔때기 {json.dumps(funnel, ensure_ascii=False)}")
    gems_path.write_text(json.dumps(result, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    from . import copy_guard, preview, report
    report.write(result, out_dir / "report.html")
    preview.write(result, out_dir / "app_preview.html")
    # 성과 표시 금지·금칙어 검사. 걸리면 실패로 끝내 주간 워크플로가 gems.json 을 커밋하지 않게 한다.
    errs = copy_guard.check_outputs(result, [out_dir / "report.html", out_dir / "app_preview.html"])
    if errs:
        log(f"문구 검사 실패 {len(errs)}건 — gems.json 을 공개하지 말 것\n  " + "\n  ".join(errs[:30]))
        return 3
    log(f"완료 → {out_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
