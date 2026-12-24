#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
us_earnings.py — 미국 종목 영업이익 YoY 자동 채우기 (무료, API 키 불필요)
─────────────────────────────────────────────────────────────
DART(한국)와 같은 역할의 '미국판'. inputs.csv에 op_profit_yoy 값이 없는
미국 종목을 야후 재무 타임시리즈 API에서 자동으로 받아 채운다.

· 우선순위: 영업이익(Operating Income) → 세전이익(Pretax) → 순이익(Net)
   - 은행·보험은 '영업이익' 항목 자체가 없어 세전이익으로 자동 폴백.
· YoY는 '전년 동(同)분기' 기준으로 날짜를 맞춰 계산 → 누락 분기 방어.
· 네트워크/파싱 실패는 조용히 건너뜀 → 이후 직전값 이월·CSV 폴백 순으로 채워짐,
   파이프라인 전체는 절대 깨지지 않음.
· 우선순위(출처 태그 fund_source 기준): 자동 수집(dart·yahoo)이 이미 채운 종목과
   inputs.csv에서 lock=1로 고정한 종목만 건너뛴다. CSV 수동값(csv)은 덮어쓴다.
   (예전엔 'CSV에 값이 있으면 무조건 건너뜀'이라 미국 대형주 8종목이 6월 값에 3개월 넘게 고정됐음)
· 적자 구간 YoY는 fund_rules.yoy_from_pair(한·미 공통 규칙).
· 값의 갈래(op_profit_yoy_basis, fund_rules.yoy_basis)도 함께 남긴다. 999·-99 로 자르면 'capped_high'·'capped_low'.
· 기간 종료일(fund_period_end = 마지막 asOfDate)과 결산월(fund_fy_month = 최근 연간 asOfDate 의 달)도 함께 남긴다.
   결산월은 요청에만 더한 연간 항목 1개로 읽는다(YoY 에는 쓰지 않는다).
· engine.carry_fundamentals 가 남긴 다시 받기 표시(fund_refetch)가 있으면 자동 수집값(dart·yahoo·carry)도 다시 받고,
   야후 기간 종료일이 더 늦을 때만 바꾼다(값으로 판단하지 않는다). 낡음 판정은 engine 에서만 한다.
"""
import requests, time
from datetime import date, datetime, timedelta, timezone
from fund_rules import period_end, to_date, yoy_basis, yoy_from_pair

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
TS = "https://query1.finance.yahoo.com/ws/fundamentals-timeseries/v1/finance/timeseries/{sym}"
YOY_TYPES = ["quarterlyOperatingIncome", "quarterlyPretaxIncome", "quarterlyNetIncome"]   # YoY 를 고르는 순서
ANNUAL_TYPE = "annualNetIncome"            # 결산월만 읽는다(라벨이 없어 YoY 대체값으로 쓰이지 않는다)
REQUEST_TYPES = YOY_TYPES + [ANNUAL_TYPE]  # 요청 목록
FY_MONTH = {}                              # 티커 → 결산월(1~12). _fetch_yoy 가 남기고 enrich 가 inp 의 fund_fy_month 로 옮긴다
YOY_BASIS = {}                             # 티커 → 값의 갈래. _fetch_yoy 가 남기고 enrich 가 inp 의 op_profit_yoy_basis 로 옮긴다


def _d(s):
    y, m, dd = map(int, s.split("-"))
    return date(y, m, dd)


def _pair(arr):
    """arr: [(asOfDate, value)] → (최근 분기 asOfDate, 그 값, 전년 동분기 값) 또는 (None, None, None)."""
    arr = sorted(arr)
    if len(arr) < 2:
        return None, None, None
    last_d, last_v = arr[-1]
    target = date(_d(last_d).year - 1, _d(last_d).month, 15)
    best, gap = None, 9999
    for d, v in arr[:-1]:
        g = abs((_d(d) - target).days)
        if g < gap:
            gap, best = g, (d, v)
    if not best or gap > 60:                        # 전년 동분기를 못 찾으면
        best = arr[-5] if len(arr) >= 5 else None    # 위치상 4분기 전으로 폴백
    if not best:
        return None, None, None
    return last_d, last_v, best[1]


def _yoy(arr):
    """arr: [(asOfDate, value)] → (YoY%, 최근 분기 asOfDate) (전년 동분기 대비) 또는 (None, None)."""
    last_d, cur, prev = _pair(arr)
    if last_d is None:
        return None, None
    return yoy_from_pair(cur, prev), last_d


def _fy_month(arr):
    """연간 시계열 [(asOfDate, 값)] → 마지막 asOfDate 의 달(결산월). 없거나 못 읽으면 None."""
    try:
        return _d(sorted(arr)[-1][0]).month if arr else None
    except Exception:
        return None


def _fetch_yoy(ticker):
    """(YoY%, '2026-09-30 분기 영업이익') 또는 (None, None). 결산월은 FY_MONTH[ticker], 값의 갈래는 YOY_BASIS[ticker] 에
    남긴다(반환 모양은 그대로)."""
    FY_MONTH.pop(ticker, None)
    YOY_BASIS.pop(ticker, None)
    params = {"symbol": ticker, "type": ",".join(REQUEST_TYPES),
              "period1": int(time.time()) - 3600 * 24 * 900,
              "period2": int(time.time())}
    res = requests.get(TS.format(sym=ticker), headers=UA, params=params, timeout=20).json()
    by = {}
    for r in res["timeseries"]["result"]:            # 결과 순서는 요청과 상관없다 — meta.type 으로 읽는다
        ty = r["meta"]["type"][0]
        by[ty] = [(o["asOfDate"], o["reportedValue"]["raw"])
                  for o in r.get(ty, []) if o and o.get("reportedValue")]
    fy = _fy_month(by.get(ANNUAL_TYPE))
    if fy is not None:
        FY_MONTH[ticker] = fy
    for ty in YOY_TYPES:                             # 영업이익 → 세전 → 순이익 순
        out, last_d = _yoy(by.get(ty, []))
        if out is not None:
            _, cur, prev = _pair(by.get(ty, []))     # 값을 낸 바로 그 당기·전기 쌍
            YOY_BASIS[ticker] = yoy_basis(cur, prev)
            label = {"quarterlyOperatingIncome": "영업이익", "quarterlyPretaxIncome": "세전이익",
                     "quarterlyNetIncome": "순이익"}[ty]
            return out, f"{last_d} 분기 {label}"
    return None, None


AUTO_SOURCES = ("dart", "yahoo", "lock", "carry")   # 자동 수집·수동 고정·직전 값 이월 → 건너뜀(다시 받기 표시가 없으면)
REFETCH_SOURCES = ("dart", "yahoo", "carry")         # 다시 받기 표시(fund_refetch)를 따르는 출처 — 수동 고정(lock)은 다시 받지 않는다


def _end_of(c):
    """값의 기간 종료일 'YYYY-MM-DD': fund_period_end, 없으면 fund_period 문자열에서(발굴 탭 이월값에는 이 필드가 없다)."""
    d = to_date(c.get("fund_period_end"))
    return d.isoformat() if d else period_end(c.get("fund_period"))


def enrich(us_stocks, inp):
    """자동 수집값이 없는 종목의 영업이익 YoY를 야후로 채운다(CSV 수동값은 덮어씀). 채운(바꾼) 종목 수 반환.
    한국 종목에도 DART가 못 채운 종목의 폴백으로 쓰인다(engine.py).
    다시 받기 표시(fund_refetch)가 있는 dart·yahoo·carry 값은 야후로 다시 받아, 야후 기간 종료일이 지금 값보다 늦을 때만
    출처에 딸린 값을 모두 야후 것으로 바꾼다(fund_origin 은 지운다). 바꾸지 않으면(실패·같은 기간·옛 기간·지금 기간 모름)
    지금 값을 둔다. 어느 쪽이든 표시는 지운다."""
    today = datetime.now(timezone(timedelta(hours=9))).date().isoformat()
    filled = 0
    for s in us_stocks:
        t = (s.get("ticker") or "").strip()
        if not t:
            continue
        cur = inp.get(t, {})
        refetch = bool(cur.get("fund_refetch")) and cur.get("fund_source") in REFETCH_SOURCES
        if cur.get("fund_source") in AUTO_SOURCES and not refetch:
            continue
        FY_MONTH.pop(t, None)                        # 바꿔치기된 _fetch_yoy 가 옛 기록을 물려받지 않게
        YOY_BASIS.pop(t, None)
        try:
            y, period = _fetch_yoy(t)
        except Exception as e:
            print(f"  ! US earnings {t}: {e}")
            y, period = None, None
        fy = FY_MONTH.pop(t, None)
        basis = YOY_BASIS.pop(t, None)
        end = period_end(period)
        if refetch:
            mine = _end_of(cur)
            if y is None or end is None or mine is None or end <= mine:
                cur = dict(cur)
                cur.pop("fund_refetch", None)        # 지금 값을 둔다(같은 기간이면 지금 값 — DART 우선)
                inp[t] = cur
                if y is not None:
                    time.sleep(0.3)
                continue
        if y is None:
            continue
        whole = round(y)
        y = max(-99, min(999, whole))                # 극단값 정리
        if y != whole:                               # 잘랐다 — 화면이 '+999% 이상'·'-99% 이하' 로 쓴다(9번 보완)
            basis = "capped_high" if whole > y else "capped_low"
        cur = dict(cur)
        for k in ("fund_origin", "fund_refetch"):    # 이월값을 바꾸면 원출처 'dart' 가 남지 않게(build_row 가 'yahoo' 로 채운다)
            cur.pop(k, None)
        cur.update({"ticker": t, "op_profit_yoy": y, "op_profit_yoy_basis": basis, "fund_source": "yahoo",
                    "fund_as_of": today, "fund_period": period, "fund_period_end": end, "fund_fy_month": fy})
        cur.setdefault("foreign_flow", "neutral")
        inp[t] = cur
        filled += 1
        time.sleep(0.3)
    return filled
