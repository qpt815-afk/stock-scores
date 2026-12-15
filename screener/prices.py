# -*- coding: utf-8 -*-
"""주가 이력(Yahoo chart API, 수정주가)과 가격 지표."""
import datetime as dt
import math

from . import config, net

CHART = "https://query1.finance.yahoo.com/v8/finance/chart/{sym}"
KR_LIMIT_UP, KR_LIMIT_DN = 1.31, 0.69   # 한국 하루 가격제한 ±30%(호가 단위 반올림 여유 포함)


def is_kr(sym):
    return (sym or "").upper().endswith((".KS", ".KQ"))


def fix_kr_jumps(hist):
    """한국 주가에서 하루 ±30% 가격제한을 넘는 변동은 실제 거래로 생길 수 없다 → Yahoo 가 반영하지 못한
    무상증자·분할·감자 흔적으로 보고, 그 이전 가격(종가·수정가)을 같은 비율로 이어 붙인다(거래량은 반대로)."""
    if len(hist) < 2:
        return hist
    out, f = [], 1.0
    for i in range(len(hist) - 1, -1, -1):
        d, a, c, v = hist[i]
        out.append((d, a * f, c * f, v / f))
        if i > 0 and hist[i - 1][2] > 0:
            r = c / hist[i - 1][2]
            if r > KR_LIMIT_UP or r < KR_LIMIT_DN:
                f *= r
    out.reverse()
    return out


def fetch_history(sym, rng=None, interval="1d"):
    """반환: [(date, adjclose, close, volume)] 오래된→최신. 실패하면 []."""
    rng = rng or config.PRICE_HISTORY_RANGE
    try:
        j = net.get_json(CHART.format(sym=sym), params={"range": rng, "interval": interval,
                                                         "includeAdjustedClose": "true"},
                         kind="prices", allow_404=True, timeout=30)
    except net.FetchError:
        return []
    res = (((j or {}).get("chart") or {}).get("result") or [None])[0]
    if not res:
        return []
    ts = res.get("timestamp") or []
    ind = res.get("indicators") or {}
    quote = (ind.get("quote") or [{}])[0]
    adj = ((ind.get("adjclose") or [{}])[0]).get("adjclose") or quote.get("close") or []
    close = quote.get("close") or []
    vol = quote.get("volume") or []
    out = []
    for i, t in enumerate(ts):
        a = adj[i] if i < len(adj) else None
        c = close[i] if i < len(close) else None
        v = vol[i] if i < len(vol) else None
        if a is None or c is None or (isinstance(a, float) and math.isnan(a)):
            continue
        out.append((dt.datetime.fromtimestamp(t, dt.timezone.utc).date(), float(a), float(c), float(v or 0)))
    return fix_kr_jumps(out) if is_kr(sym) else out


def _period_end():
    """조회 끝 시각 = 내일 0시(UTC). 지금 시각(초)을 넣으면 요청 주소가 매번 달라져 캐시를 못 쓴다."""
    tomorrow = dt.datetime.now(dt.timezone.utc).date() + dt.timedelta(days=1)
    return int(dt.datetime.combine(tomorrow, dt.time(), tzinfo=dt.timezone.utc).timestamp())


def fetch_full(sym, start="2015-01-01", fix=True):
    """백테스트용 장기 이력 + 분할 이벤트. 반환 (rows, splits[(date, ratio)]).
    fix=False 면 한국 종목의 가격 점프 보정(fix_kr_jumps)을 하지 않은 값 — 당시 실제 종가(시총 계산)가 필요할 때."""
    p1 = int(dt.datetime.fromisoformat(start).replace(tzinfo=dt.timezone.utc).timestamp())
    p2 = _period_end()
    try:
        j = net.get_json(CHART.format(sym=sym), params={"period1": p1, "period2": p2, "interval": "1d",
                                                         "includeAdjustedClose": "true", "events": "split"},
                         kind="prices_bt", ttl_hours=24 * 7, allow_404=True, timeout=40)
    except net.FetchError:
        return [], []
    res = (((j or {}).get("chart") or {}).get("result") or [None])[0]
    if not res:
        return [], []
    rows = fetch_history_from_result(res)
    if fix and is_kr(sym):
        rows = fix_kr_jumps(rows)
    splits = []
    for _, s in ((res.get("events") or {}).get("splits") or {}).items():
        try:
            ratio = float(s["numerator"]) / float(s["denominator"])
        except (KeyError, ValueError, ZeroDivisionError):
            continue
        splits.append((dt.datetime.fromtimestamp(int(s["date"]), dt.timezone.utc).date(), ratio))
    splits.sort()
    return rows, splits


def fetch_history_from_result(res):
    ts = res.get("timestamp") or []
    ind = res.get("indicators") or {}
    quote = (ind.get("quote") or [{}])[0]
    adj = ((ind.get("adjclose") or [{}])[0]).get("adjclose") or quote.get("close") or []
    close = quote.get("close") or []
    vol = quote.get("volume") or []
    out = []
    for i, t in enumerate(ts):
        a = adj[i] if i < len(adj) else None
        c = close[i] if i < len(close) else None
        v = vol[i] if i < len(vol) else None
        if a is None or c is None or (isinstance(a, float) and math.isnan(a)) or a <= 0:
            continue
        out.append((dt.datetime.fromtimestamp(t, dt.timezone.utc).date(), float(a), float(c), float(v or 0)))
    return out


def split_factor_after(splits, d):
    """d 이후 분할 비율의 곱(분할 반영된 종가 × 이 값 = 당시 실제 종가)."""
    f = 1.0
    for sd, r in splits:
        if sd > d:
            f *= r
    return f


def price_on_or_after(hist, d, max_gap_days=7):
    for row in hist:
        if row[0] >= d:
            return row if (row[0] - d).days <= max_gap_days else None
    return None


def stats(hist, asof=None):
    """가격 지표. asof(date) 를 주면 그날까지의 데이터만 쓴다."""
    if asof:
        hist = [h for h in hist if h[0] <= asof]
    if len(hist) < 60:
        return None
    adj = [h[1] for h in hist]
    close = [h[2] for h in hist]
    vol = [h[3] for h in hist]
    last_date = hist[-1][0]
    n = len(adj)

    def ma(k):
        return sum(adj[-k:]) / k if n >= k else None

    def ret(days):
        cut = last_date - dt.timedelta(days=days)
        base = None
        for d, a, _, _ in hist:
            if d >= cut:
                base = a
                break
        if base is None or hist[0][0] > cut + dt.timedelta(days=10):
            return None
        return adj[-1] / base - 1

    y1 = [h for h in hist if h[0] >= last_date - dt.timedelta(days=365)]
    y3 = [h for h in hist if h[0] >= last_date - dt.timedelta(days=365 * 3 + 5)]
    hi52 = max(h[1] for h in y1)
    lo52 = min(h[1] for h in y1)
    hi3y = max(h[1] for h in y3)
    lo60 = min(adj[-60:])
    dv20 = sum(c * v for c, v in zip(close[-20:], vol[-20:])) / min(20, n)
    ma20, ma60, ma200 = ma(20), ma(60), ma(200)
    ma20_prev = sum(adj[-25:-5]) / 20 if n >= 25 else None
    return {
        "date": last_date.isoformat(), "close": close[-1], "adj": adj[-1],
        "hi52": hi52, "lo52": lo52, "hi3y": hi3y,
        "drawdown_3y": 1 - adj[-1] / hi3y if hi3y else None,
        "from_lo52": adj[-1] / lo52 - 1 if lo52 else None,
        "from_lo60": adj[-1] / lo60 - 1 if lo60 else None,
        "ma20": ma20, "ma60": ma60, "ma200": ma200,
        "above_ma200": (adj[-1] > ma200) if ma200 else None,
        "ma20_rising": (ma20 > ma20_prev) if (ma20 and ma20_prev) else None,
        "ret_1y": ret(365), "ret_6m": ret(182), "ret_3m": ret(91),
        "dollar_vol_20": dv20,
        "history_years": round((last_date - hist[0][0]).days / 365, 1),
    }
