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
import datetime as dt
import json
import time

from . import config as C
from . import net, normalize, prices, sectors, us_sec
from .backtest_common import DATES, OUT, aggregate, eval_row, fwd_return, load_meta, load_rows  # noqa: F401 (fwd_return: 테스트·외부 호환)
from .run import FIN_SECTOR_SIC, _pmap, evaluate, log, write_csv

PREFIX = "backtest_us"
UNIVERSE_PERIODS = ["CY2018Q4I", "CY2019Q4I", "CY2020Q4I", "CY2021Q4I", "CY2022Q4I", "CY2023Q4I", "CY2024Q4I"]
BENCH = ["SPY", "IWM"]


def _meta_lines(meta):
    return [f"- 유니버스 CIK {meta['universe_ciks']:,} → 금융업 제외 {meta['financial_excluded']:,}, "
            f"현재 티커 없음 {meta['no_ticker']:,}(생존 편향 원인) → 평가 {meta['companies_evaluated']:,}개 회사, {meta['rows']:,}행"]


SPEC = {
    "prefix": PREFIX, "title": "미국 백테스트 결과(시점 기준)",
    "bench": [("SPY", "S&P 500 (SPY)"), ("IWM", "러셀 2000 (IWM)")], "bench_short": "SPY",
    "universe_label": "전체 유니버스(시총 $300M+, 상위 50 제외)",
    "cyclical": lambda r: sectors.us_cyclical(r.get("sic")),
    "meta_lines": _meta_lines,
    "limits": ["현재 티커가 없는 회사(상장폐지·피인수)는 주가를 받을 수 없어 빠졌다. 모든 집단에 같은 방식이라 '집단 간 비교'가 핵심이다.",
               "시총은 공시 주식수 × 분할 역보정 종가로 추정했다. 수익률은 배당 재투자 기준(수정주가)이다.",
               "애널리스트 컨센서스·거래비용·세금은 반영하지 않았다. 과거 성과가 미래를 보장하지 않는다."],
}


def universe_ciks(min_assets=20e6):
    """과거 여러 연말 중 한 번이라도 자산 ≥ $20M 이었던 CIK. 기준을 낮게 둬서
    '나중에 커진 회사만 들어가는' 선택 편향을 줄인다(시총 하한은 각 기준일에 따로 적용)."""
    ciks = {}
    for per in UNIVERSE_PERIODS:
        for cik, (val, _, name) in us_sec.frame_map("us-gaap", "Assets", "USD", per).items():
            if val and val >= min_assets:
                ciks.setdefault(cik, name)
    return ciks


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
        row = eval_row(ev, f, {"cik": cik, "ticker": tk, "name": sb.get("name"), "date": d.isoformat(), "mcap": mcap,
                               "sic": sic, "sector": sectors.us_sector(sic), "cyc": cyc,
                               "r12": fwd_return(hist, d, 365), "r24": fwd_return(hist, d, 730)})
        out.append(row)
    return out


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
    write_csv(OUT / f"{PREFIX}_rows.csv", rows)          # 집계 전에 먼저 저장(재집계용)
    meta = {"seconds_fetch": round(time.time() - t0), "universe_ciks": len(ciks), "no_ticker": no_ticker,
            "financial_excluded": fin, "companies_evaluated": len(work), "errors": errs}
    (OUT / f"{PREFIX}_meta.json").write_text(json.dumps(meta), encoding="utf-8")
    return aggregate(rows, meta, SPEC)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--max", type=int, default=None)
    ap.add_argument("--reaggregate", action="store_true", help="수집 없이 저장된 행 CSV 로 다시 집계")
    a = ap.parse_args(argv)
    if a.reaggregate:
        aggregate(load_rows(PREFIX), load_meta(PREFIX), SPEC)
    else:
        run(a.max)


if __name__ == "__main__":
    main()
