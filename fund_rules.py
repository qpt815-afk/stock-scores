#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fund_rules.py — 영업이익 YoY 공통 규칙 (한국 DART · 미국/한국 Yahoo 공용)
─────────────────────────────────────────────────────────────
두 수집 모듈이 적자 구간을 서로 다르게 처리하던 문제를 없애기 위해 한 곳에서 정의한다.
(이전: Yahoo는 전기 적자일 때 |전기|로 나눠 '적자 축소'가 +수백%로 펀더 만점이 됨)

실적 기간 낡음(4번): 값의 기간 종료일 E → 다음 분기 끝 N(E + 3개월의 말일) → N 이 결산월이면 연간(사업보고서·10-K),
아니면 분기 일수를 더한 날이 다음 보고서 기한. 기준일 > 기한 + 여유 7일이면 낡음. 기준일(그 시장의 확정 세션)은
부르는 쪽(engine)이 넘긴다 — 이 모듈은 시계를 읽지 않는다.
"""
import datetime as _dt
import re

GRACE_DAYS = 7      # 여유: 민법 이연·5영업일 연장·10-Q 연장·야후 반영 지연을 흡수(계획서 4번)
# (시장, 늦은 쪽 기한?) → (분기 일수, 연간 일수). 시총 상위 유니버스·상장 1년 이상은 한국 45/90 · 미국 40/60일(대형 가속 신고자),
# 그 밖(발굴 종목·신규 상장)은 늦은 쪽 — 한국 60/90(신규 상장 연결 최초 2개 사업연도) · 미국 45/90일(비가속 신고자).
DUE_DAYS = {("kr", False): (45, 90), ("us", False): (40, 60), ("kr", True): (60, 90), ("us", True): (45, 90)}
REPORT_END = {"1분기보고서": (3, 31), "반기보고서": (6, 30), "3분기보고서": (9, 30), "사업보고서": (12, 31)}   # DART 보고서 → 기간 끝(12월 결산)
_ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DART_RE = re.compile(r"^\s*(\d{4})\s+(1분기보고서|반기보고서|3분기보고서|사업보고서)(?:\s|$)")   # '2026 3분기보고서'(+ ' 세전이익')
_YAHOO_RE = re.compile(r"^\s*(\d{4}-\d{2}-\d{2})\s+분기(?:\s|$)")                                  # '2026-09-30 분기 영업이익'


def yoy_from_pair(cur, prev):
    """영업이익 YoY(%).
    · 전기 > 0  : 일반 증감률 (cur-prev)/prev×100
    · 전기 <= 0 : 적자 기준의 비율은 의미가 없으므로 범주값으로 처리
        흑자 전환(cur>0)        → 100.0  (최상위 펀더 구간)
        적자 확대(cur<prev)     → -50.0
        적자 축소·유지          → 0.0
    """
    if cur is None or prev is None:
        return None
    if prev > 0:
        return round((cur - prev) / prev * 100, 1)
    if cur > 0:
        return 100.0
    if cur < prev:
        return -50.0
    return 0.0


def yoy_basis(cur, prev):
    """yoy_from_pair(cur, prev) 가 어느 갈래로 값을 냈는지 — 행의 op_profit_yoy_basis(9번 보완 9-2). 값이 None 이면 None.
    · 전기 > 0  : 'rate' (일반 증감률)
    · 전기 <= 0 : 'turnaround'(당기 > 0, 100.0) · 'loss_widened'(당기 < 전기, -50.0) · 'loss_narrowed'(그 밖, 0.0)
    두 함수의 갈래는 늘 같아야 한다(시험이 0·음수·None 을 섞은 격자로 확인). 야후 값을 자른 'capped_high'·'capped_low' 는
    us_earnings.enrich 가 붙인다."""
    if cur is None or prev is None:
        return None
    if prev > 0:
        return "rate"
    if cur > 0:
        return "turnaround"
    if cur < prev:
        return "loss_widened"
    return "loss_narrowed"


def to_date(v):
    """date·datetime·'YYYY-MM-DD' → datetime.date. 그 밖(None·빈 값·다른 형식·없는 날짜)은 None."""
    if isinstance(v, _dt.datetime):
        return v.date()
    if isinstance(v, _dt.date):
        return _dt.date(v.year, v.month, v.day)
    if isinstance(v, str) and _ISO_RE.match(v.strip()):
        try:
            return _dt.date.fromisoformat(v.strip())
        except ValueError:
            return None
    return None


def period_end(fund_period):
    """fund_period 문자열의 기간 종료일 'YYYY-MM-DD'. 두 형식을 읽는다:
    DART '2026 3분기보고서'(+ ' 세전이익') → 보고서 기간 끝(12월 결산), 야후 '2026-09-30 분기 영업이익' → 그 날짜.
    수동 입력·수동 고정·모르는 문자열은 None."""
    if not isinstance(fund_period, str):
        return None
    m = _DART_RE.match(fund_period)
    if m:
        mo, dd = REPORT_END[m.group(2)]
        return _dt.date(int(m.group(1)), mo, dd).isoformat()
    m = _YAHOO_RE.match(fund_period)
    d = to_date(m.group(1)) if m else None
    return d.isoformat() if d else None


def _month_end(y, m):
    return _dt.date(y, 12, 31) if m == 12 else _dt.date(y, m + 1, 1) - _dt.timedelta(days=1)


def next_quarter_end(end):
    """기간 종료일 E → 다음 분기 끝 N = E + 3개월(그 달 말일)."""
    m = end.month + 3
    return _month_end(end.year + (m - 1) // 12, (m - 1) % 12 + 1)


def due_date(end, fy_month=None, market="kr", late=True):
    """다음 보고서 기한 'YYYY-MM-DD'. end = 기간 종료일(date 또는 'YYYY-MM-DD'), fy_month = 결산월(1~12, 모르면 None →
    연간 기한: 틀려도 늦게 잡는 쪽), late = 늦은 쪽 기한(유니버스·상장 1년 이상이 아님). 주말·공휴일로 미루지 않는다(여유 7일이 흡수).
    읽을 수 없으면 None."""
    e = to_date(end)
    days = DUE_DAYS.get((market, bool(late)))
    if e is None or days is None:
        return None
    fy = fy_month if isinstance(fy_month, int) and not isinstance(fy_month, bool) and 1 <= fy_month <= 12 else None
    n = next_quarter_end(e)
    return (n + _dt.timedelta(days=days[1] if fy is None or n.month == fy else days[0])).isoformat()


def is_stale(due, ref):
    """낡음: 기준일 ref > 기한 due + 여유 7일. 기한이나 기준일을 모르면 False(판정 생략)."""
    d, r = to_date(due), to_date(ref)
    return bool(d and r and r > d + _dt.timedelta(days=GRACE_DAYS))


if __name__ == "__main__":
    for c, p, want in [(120, 100, 20.0), (-5, 100, -105.0), (50, -100, 100.0),
                       (-150, -100, -50.0), (-40, -100, 0.0), (-100, -100, 0.0), (10, 0, 100.0)]:
        got = yoy_from_pair(c, p)
        assert got == want, (c, p, got, want)
    for e, fy, mk, late, want in [("2026-06-30", 12, "kr", False, "2026-11-14"), ("2026-07-31", 1, "us", False, "2026-12-10"),
                                  ("2026-07-31", 10, "us", False, "2026-12-30"), ("2026-07-31", None, "us", True, "2027-01-29")]:
        assert due_date(e, fy, mk, late) == want, (e, fy, mk, late, want)
    assert period_end("2026 3분기보고서 세전이익") == "2026-09-30" and period_end("2026-07-31 분기 영업이익") == "2026-07-31"
    assert not is_stale("2026-11-14", _dt.date(2026, 11, 21)) and is_stale("2026-11-14", _dt.date(2026, 11, 22))
    print("fund_rules OK")
