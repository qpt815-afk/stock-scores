# -*- coding: utf-8 -*-
"""미국 시점 백테스트 — '그때 이 규칙을 돌렸다면 1·2년 뒤 어땠나'.

방법
- 기준일 D(2019-04 ~ 2025-10, 6개월 간격 14회)마다, D 까지 '제출된' SEC 공시값(companyfacts 의 filed)과
  D 까지의 주가만으로 라이브와 같은 규칙(재무 관문 → A/B)을 돌린다. 미래 정보는 쓰지 않는다.
- 시총 = D 당시 실제 종가(분할 역보정) × D 이전 마지막 공시 주식수. 시총 상위 50 은 앱 유니버스로 보고 제외.
- 수익률 = 수정주가(배당 재투자) 기준 D→D+12개월, D→D+24개월. 비교: SPY(S&P500), IWM(러셀2000), 같은 기준일의 전체 유니버스 평균.
한계(보고서에 함께 적는다)
- 지금 티커가 없는(상장폐지·피인수) 회사는 주가를 못 받아 빠진다(생존 편향). 모든 비교 집단에 같은 방식으로 적용된다.
- 애널리스트 컨센서스는 과거 시점 값이 없어 백테스트에서는 쓰지 않는다.

  python -m screener.backtest_us            # 전체(처음엔 수집에 수십 분)
  python -m screener.backtest_us --max 300  # 시험
"""
import argparse
import csv
import datetime as dt
import json
import statistics
import time
from pathlib import Path

from . import config as C
from . import net, normalize, prices, sectors, us_sec
from .run import FIN_SECTOR_SIC, _pmap, evaluate, log, write_csv

FEATS = ("rev_g", "op_g", "op_turnaround", "mcap_to_op", "peg", "roe_avg3", "drawdown_3y", "op_keep",
         "ret_1y", "ret_6m", "above_ma200", "from_lo60", "ma20_rising", "q_op_g", "fcf_yield", "op_margin_ttm")

OUT = Path(__file__).resolve().parent / "out"
DATES = [dt.date(y, m, d) for y, m, d in [
    (2019, 4, 30), (2019, 10, 31), (2020, 4, 30), (2020, 10, 30), (2021, 4, 30), (2021, 10, 29),
    (2022, 4, 29), (2022, 10, 31), (2023, 4, 28), (2023, 10, 31), (2024, 4, 30), (2024, 10, 31),
    (2025, 4, 30), (2025, 10, 31)]]
UNIVERSE_PERIODS = ["CY2018Q4I", "CY2019Q4I", "CY2020Q4I", "CY2021Q4I", "CY2022Q4I", "CY2023Q4I", "CY2024Q4I"]
BENCH = ["SPY", "IWM"]
TOP_N = 15
GROUPS = ("ALL", "HEALTH", "HEALTH_FAIL", "A", "A_TOP", "A_CYC", "B", "B_TOP")


def universe_ciks(min_assets=20e6):
    """과거 여러 연말 중 한 번이라도 자산 ≥ $20M 이었던 CIK. 기준을 낮게 둬서
    '나중에 커진 회사만 들어가는' 선택 편향을 줄인다(시총 하한은 각 기준일에 따로 적용)."""
    ciks = {}
    for per in UNIVERSE_PERIODS:
        for cik, (val, _, name) in us_sec.frame_map("us-gaap", "Assets", "USD", per).items():
            if val and val >= min_assets:
                ciks.setdefault(cik, name)
    return ciks


def fwd_return(hist, d, days):
    start = None
    for row in hist:
        if row[0] <= d:
            start = row
        else:
            break
    if not start or (d - start[0]).days > 7:
        return None
    end = prices.price_on_or_after(hist, d + dt.timedelta(days=days))
    if not end:
        return None
    return end[1] / start[1] - 1


def company_rows(item):
    cik, sb = item
    tickers = sb.get("tickers") or []
    if not tickers:
        return []
    tk = tickers[0].replace(".", "-").replace("/", "-")
    sic = sb.get("sic")
    cyc = sectors.us_cyclical(sic)
    facts = net.get_json(us_sec.FACTS.format(cik=cik), kind="companyfacts", ttl_hours=24 * 30,
                         allow_404=True, timeout=90)
    if not facts:
        return []
    hist, splits = prices.fetch_full(tk)
    if len(hist) < 260:
        return []
    out = []
    for d in DATES:
        if hist[0][0] > d - dt.timedelta(days=400):      # 상장 1년 미만
            continue
        try:
            f = normalize.us_normalize(facts, asof=d.isoformat())
        except Exception:  # noqa: BLE001
            continue
        if not f["fy"] or (d - dt.date.fromisoformat(f["fy"][-1]["end"])).days > 460:
            continue
        px = prices.stats(hist, asof=d)
        if not px or (d - dt.date.fromisoformat(px["date"])).days > 7:
            continue
        sh = f.get("shares_now")
        if not sh:
            continue
        raw_close = px["close"] * prices.split_factor_after(splits, d)
        mcap = raw_close * sh
        if mcap < C.US_MIN_MCAP_USD or px["dollar_vol_20"] < C.US_MIN_DOLLAR_VOLUME:
            continue
        # 경기순환 업종 제외는 집계 단계에서 한다(제외한 종목의 성과도 비교하려고)
        ev = evaluate(f, {"mcap": mcap, "price": raw_close}, px, {})
        h, m = ev["health"], ev["metrics"]
        a_raw = bool(ev["A"] and ev["A"]["ok"])
        row = {"cik": cik, "ticker": tk, "name": sb.get("name"), "date": d.isoformat(), "mcap": mcap,
               "sic": sic, "sector": sectors.us_sector(sic), "cyc": cyc,
               "health": h["status"], "fails": "|".join(n for n, ok, _ in h["gates"] if ok is False),
               "A_raw": a_raw, "A": a_raw and not (C.A_EXCLUDE_CYCLICAL and cyc),
               "A_score": ev["A"]["score"] if ev["A"] else None,
               "B": bool(ev["B"] and ev["B"]["ok"]), "B_score": ev["B"]["score"] if ev["B"] else None,
               "r12": fwd_return(hist, d, 365), "r24": fwd_return(hist, d, 730)}
        for k in FEATS:
            v = m.get(k)
            row[k] = round(v, 4) if isinstance(v, float) else v
        bs = f.get("bs") or {}
        row["debt_ratio_pct"] = bs.get("debt_ratio_pct")
        row["current_ratio"] = bs.get("current_ratio")
        row["fscore"] = h.get("fscore")
        out.append(row)
    return out


def summarize(vals, bench):
    vals = [v for v in vals if v is not None]
    if not vals:
        return None
    s = {"n": len(vals), "mean": statistics.mean(vals), "median": statistics.median(vals),
         "p_double": sum(v >= 1.0 for v in vals) / len(vals),
         "p_up50": sum(v >= 0.5 for v in vals) / len(vals),
         "p_down30": sum(v <= -0.3 for v in vals) / len(vals)}
    if bench is not None:
        s["beat_spy"] = sum(v > bench for v in vals) / len(vals)
        s["excess_mean"] = s["mean"] - bench
    return s


def run(max_companies=None):
    t0 = time.time()
    log("[BT] 유니버스 CIK(과거 7개 연말 frames, 자산 $20M 이상)")
    ciks = universe_ciks()
    log(f"  CIK {len(ciks)}")
    items = sorted(ciks)
    if max_companies:
        items = items[:max_companies]
    subs = _pmap(us_sec.submissions, items, workers=4, label="submissions")
    work, no_ticker, fin = [], 0, 0
    for cik, sb in zip(items, subs):
        if isinstance(sb, Exception) or not sb:
            continue
        try:
            sic = int(sb.get("sic") or 0)
        except ValueError:
            sic = 0
        if sic in FIN_SECTOR_SIC:
            fin += 1
            continue
        if not sb.get("tickers"):
            no_ticker += 1
            continue
        work.append((cik, sb))
    log(f"  금융업 제외 {fin}, 현재 티커 없음(상장폐지 등) {no_ticker}, 대상 {len(work)}")
    res = _pmap(company_rows, work, workers=4, label="회사")
    rows = [r for x in res if not isinstance(x, Exception) for r in x]
    errs = sum(1 for x in res if isinstance(x, Exception))
    log(f"  평가 행 {len(rows)} (오류 {errs})")
    OUT.mkdir(parents=True, exist_ok=True)
    write_csv(OUT / "backtest_us_rows.csv", rows)          # 집계 전에 먼저 저장(재집계용)
    meta = {"seconds_fetch": round(time.time() - t0), "universe_ciks": len(ciks), "no_ticker": no_ticker,
            "financial_excluded": fin, "companies_evaluated": len(work), "errors": errs}
    (OUT / "backtest_us_meta.json").write_text(json.dumps(meta), encoding="utf-8")
    return aggregate(rows, meta)


def load_rows(path=None):
    """backtest_us_rows.csv → 행 목록(재집계용)."""
    out = []
    with open(path or OUT / "backtest_us_rows.csv", encoding="utf-8-sig") as fh:
        for r in csv.DictReader(fh):
            for k in ("mcap", "A_score", "B_score", "r12", "r24"):
                r[k] = float(r[k]) if r.get(k) not in (None, "") else None
            for k in ("A_raw", "B"):
                r[k] = r.get(k) == "True"
            out.append(r)
    return out


def load_meta():
    p = OUT / "backtest_us_meta.json"
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8"))
    p = OUT / "backtest_us.json"
    return (json.loads(p.read_text(encoding="utf-8")).get("meta") or {}) if p.exists() else {}


def aggregate(rows, meta):
    t0 = time.time()
    for r in rows:   # 경기순환 판정은 지금의 업종 목록·설정으로 다시 한다(재집계 때 규칙이 바뀌었을 수 있음)
        r["cyc"] = sectors.us_cyclical(r.get("sic"))
        r["A"] = bool(r["A_raw"]) and not (C.A_EXCLUDE_CYCLICAL and r["cyc"])
    bench = {}
    for b in BENCH:
        h, _ = prices.fetch_full(b)
        bench[b] = {d.isoformat(): {"r12": fwd_return(h, d, 365), "r24": fwd_return(h, d, 730)} for d in DATES}

    by_date = {}
    for r in rows:
        by_date.setdefault(r["date"], []).append(r)
    per_date, picks = [], {}
    pooled = {g: {"r12": [], "r24": []} for g in GROUPS}
    for d in sorted(by_date):
        lst = sorted(by_date[d], key=lambda r: -r["mcap"])[50:]          # 시총 상위 50 제외
        groups = {
            "ALL": lst,
            "HEALTH": [r for r in lst if r["health"] in ("pass", "provisional")],
            "HEALTH_FAIL": [r for r in lst if r["health"] == "fail"],
            "A": [r for r in lst if r["A"]],
            "A_CYC": [r for r in lst if r["A_raw"] and r["cyc"]],
            "B": [r for r in lst if r["B"]],
        }
        groups["A_TOP"] = sorted(groups["A"], key=lambda r: -(r["A_score"] or 0))[:TOP_N]
        groups["B_TOP"] = sorted(groups["B"], key=lambda r: -(r["B_score"] or 0))[:TOP_N]
        rec = {"date": d, "spy": bench["SPY"][d], "iwm": bench["IWM"][d]}
        for g, members in groups.items():
            for k in ("r12", "r24"):
                vals = [m[k] for m in members]
                rec[f"{g}_{k}"] = summarize(vals, bench["SPY"][d][k])
                pooled[g][k].extend((v, bench["SPY"][d][k]) for v in vals if v is not None)
        per_date.append(rec)
        picks[d] = {g: [{"ticker": m["ticker"], "name": m["name"], "score": m[f"{g[0]}_score"],
                         "mcap": round(m["mcap"]), "r12": m["r12"], "r24": m["r24"]} for m in groups[g]]
                    for g in ("A_TOP", "B_TOP")}

    overall = {}
    for g, d_ in pooled.items():
        overall[g] = {}
        for k, pairs in d_.items():
            if not pairs:
                continue
            vals = [v for v, _ in pairs]
            overall[g][k] = {"n": len(vals), "mean": statistics.mean(vals), "median": statistics.median(vals),
                             "beat_spy": sum(v > b for v, b in pairs if b is not None) / len(pairs),
                             "p_double": sum(v >= 1.0 for v in vals) / len(vals),
                             "p_down30": sum(v <= -0.3 for v in vals) / len(vals)}
        # 기준일별 평균의 평균(날짜 동일 가중) — 한 시점 쏠림 방지
        for k in ("r12", "r24"):
            means = [rec[f"{g}_{k}"]["mean"] for rec in per_date if rec.get(f"{g}_{k}")]
            ex = [rec[f"{g}_{k}"]["excess_mean"] for rec in per_date if rec.get(f"{g}_{k}") and rec[f"{g}_{k}"].get("excess_mean") is not None]
            if means:
                overall[g].setdefault(k, {})["date_avg_mean"] = statistics.mean(means)
                overall[g][k]["date_avg_excess"] = statistics.mean(ex) if ex else None
                overall[g][k]["dates"] = len(means)
                # 기준일별 초과수익의 일관성: SPY 를 이긴 기준일 수, t값(평균 ÷ 표준오차). 24개월은 기간이 겹쳐 t가 과대평가됨
                overall[g][k]["dates_beat"] = sum(1 for e in ex if e > 0)
                overall[g][k]["dates_with_excess"] = len(ex)
                if len(ex) >= 3 and statistics.stdev(ex) > 0:
                    overall[g][k]["t_excess"] = statistics.mean(ex) / (statistics.stdev(ex) / len(ex) ** 0.5)
    for b in BENCH:
        overall[b] = {k: {"date_avg_mean": statistics.mean([bench[b][d.isoformat()][k] for d in DATES if bench[b][d.isoformat()][k] is not None])}
                      for k in ("r12", "r24")}
    meta = {**meta, "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            "rows": len(rows), "dates": [d.isoformat() for d in DATES],
            "cyclical_excluded_from_A": C.A_EXCLUDE_CYCLICAL}
    result = {"meta": meta, "overall": overall, "per_date": per_date, "picks": picks}
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "backtest_us.json").write_text(json.dumps(result, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    (OUT / "backtest_us.md").write_text(to_markdown(result), encoding="utf-8")
    log(f"[BT] 집계 완료 {time.time() - t0:.0f}s → {OUT / 'backtest_us.md'}")
    return result


def _p(v):
    return "-" if v is None else f"{v * 100:+.1f}%"


def _share(v):
    """비율(종목 중 몇 %)은 부호 없이."""
    return "-" if v is None else f"{v * 100:.1f}%"


def to_markdown(res):
    o, meta = res["overall"], res["meta"]
    names = {"ALL": "전체 유니버스(시총 $300M+, 상위 50 제외)", "HEALTH": "재무 관문 통과",
             "HEALTH_FAIL": "재무 관문 탈락(비교용)", "A": "A 숨은 성장 전체",
             "A_TOP": f"A 상위 {TOP_N}", "A_CYC": "(참고) A 조건 충족한 경기순환주 — 제외됨",
             "B": "B 일시적 저평가 전체", "B_TOP": f"B 상위 {TOP_N}",
             "SPY": "S&P 500 (SPY)", "IWM": "러셀 2000 (IWM)"}
    lines = ["# 미국 백테스트 결과(시점 기준)", "",
             f"- 생성 {meta['generated_at']} · 기준일 {len(meta['dates'])}회({meta['dates'][0]} ~ {meta['dates'][-1]}, 6개월 간격)",
             f"- 유니버스 CIK {meta['universe_ciks']:,} → 금융업 제외 {meta['financial_excluded']:,}, 현재 티커 없음 {meta['no_ticker']:,}(생존 편향 원인) → 평가 {meta['companies_evaluated']:,}개 회사, {meta['rows']:,}행",
             "", "## 기준일 평균 수익률(각 기준일 평균을 다시 평균)", "",
             "| 집단 | 12개월 | 12개월 초과(vs SPY) | SPY 이긴 기준일 | t값 | 24개월 | 24개월 초과(vs SPY) | SPY 이긴 기준일 |",
             "|---|---:|---:|---:|---:|---:|---:|---:|"]

    def beat(x):
        return f"{x['dates_beat']}/{x['dates_with_excess']}" if x.get("dates_with_excess") else "-"

    for g in GROUPS + ("SPY", "IWM"):
        x = o.get(g) or {}
        r12, r24 = x.get("r12") or {}, x.get("r24") or {}
        t = r12.get("t_excess")
        lines.append(f"| {names[g]} | {_p(r12.get('date_avg_mean'))} | {_p(r12.get('date_avg_excess'))} | {beat(r12)} | "
                     f"{'-' if t is None else f'{t:.1f}'} | {_p(r24.get('date_avg_mean'))} | {_p(r24.get('date_avg_excess'))} | {beat(r24)} |")
    lines += ["", "t값: 기준일별 초과수익 평균 ÷ 표준오차. 대략 2 이상이면 우연으로 보기 어렵고, 1 안팎이면 우연과 구분이 안 된다."]
    lines += ["", "## 종목 단위(모든 기준일 합산)", "",
              "| 집단 | 표본(12M) | 중앙값 12M | SPY 이긴 비율 | 2배 이상 | -30% 이하 | 표본(24M) | 중앙값 24M | 2배 이상(24M) |",
              "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for g in GROUPS:
        r12, r24 = (o.get(g) or {}).get("r12") or {}, (o.get(g) or {}).get("r24") or {}
        lines.append(f"| {names[g]} | {r12.get('n', 0):,} | {_p(r12.get('median'))} | {_share(r12.get('beat_spy'))} | "
                     f"{_share(r12.get('p_double'))} | {_share(r12.get('p_down30'))} | {r24.get('n', 0):,} | {_p(r24.get('median'))} | {_share(r24.get('p_double'))} |")
    lines += ["", "## 기준일별(12개월)", "", "| 기준일 | SPY | 전체 | 재무통과 | A 상위 | B 상위 | A 수 | B 수 |", "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for rec in res["per_date"]:
        def mm(g):
            s = rec.get(f"{g}_r12")
            return _p(s["mean"]) if s else "-"

        def nn(g):
            s = rec.get(f"{g}_r12")
            return s["n"] if s else 0
        lines.append(f"| {rec['date']} | {_p(rec['spy']['r12'])} | {mm('ALL')} | {mm('HEALTH')} | {mm('A_TOP')} | {mm('B_TOP')} | {nn('A')} | {nn('B')} |")
    lines += ["", "## 한계", "",
              "- 현재 티커가 없는 회사(상장폐지·피인수)는 주가를 받을 수 없어 빠졌다. 모든 집단에 같은 방식이라 '집단 간 비교'가 핵심이다.",
              "- 시총은 공시 주식수 × 분할 역보정 종가로 추정했다. 수익률은 배당 재투자 기준(수정주가)이다.",
              "- 애널리스트 컨센서스·거래비용·세금은 반영하지 않았다. 과거 성과가 미래를 보장하지 않는다."]
    return "\n".join(lines) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--max", type=int, default=None)
    ap.add_argument("--reaggregate", action="store_true", help="수집 없이 저장된 행 CSV 로 다시 집계")
    a = ap.parse_args(argv)
    if a.reaggregate:
        aggregate(load_rows(), load_meta())
    else:
        run(a.max)


if __name__ == "__main__":
    main()
