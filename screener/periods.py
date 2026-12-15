# -*- coding: utf-8 -*-
"""기간 계산 도우미(한국 네이버 분기 목록용): TTM·누적(YTD) 비교."""


def _ym(s):
    y, m = s[:7].split("-")
    return int(y), int(m)


def months_between(a, b):
    (ya, ma), (yb, mb) = _ym(a), _ym(b)
    return (yb - ya) * 12 + (mb - ma)


def shift(s, months):
    y, m = _ym(s)
    t = y * 12 + (m - 1) + months
    return f"{t // 12:04d}-{t % 12 + 1:02d}"


def actual(recs):
    return [r for r in recs if not r.get("est")]


def ttm(q, field):
    """최근 4개 실적 분기 합. 분기가 3개월 간격으로 이어지지 않으면 None."""
    qa = [r for r in actual(q) if r.get(field) is not None]
    if len(qa) < 4:
        return None
    last4 = qa[-4:]
    for a, b in zip(last4, last4[1:]):
        if months_between(a["end"], b["end"]) != 3:
            return None
    return sum(r[field] for r in last4)


def ytd(fy, q, field):
    """올해 누적 vs 작년 같은 기간 누적. 반환 (cur, prev, months) 또는 None.

    예) 마지막 연간 2025-12, 최신 분기 2026-09 →
        cur = 2026-03+06+09, prev = 2025 연간 − 2025-12 분기
    """
    fa = [r for r in actual(fy) if r.get(field) is not None]
    qa = actual(q)
    if not fa or not qa:
        return None
    qmap = {r["end"]: r.get(field) for r in qa}
    last_fy = fa[-1]
    latest = qa[-1]["end"]
    gap = months_between(last_fy["end"], latest)
    if gap <= 0:
        if len(fa) >= 2 and months_between(fa[-2]["end"], last_fy["end"]) == 12:
            return last_fy[field], fa[-2][field], 12
        return None
    if gap % 3 != 0 or gap > 12:
        return None
    cur_ends = [shift(latest, -3 * i) for i in range(gap // 3)]
    if any(qmap.get(e) is None for e in cur_ends):
        return None
    cur = sum(qmap[e] for e in cur_ends)
    if gap == 12:
        return cur, last_fy[field], 12
    prev_ends = [shift(e, -12) for e in cur_ends]
    if all(qmap.get(e) is not None for e in prev_ends):
        return cur, sum(qmap[e] for e in prev_ends), gap
    tail = [shift(last_fy["end"], -3 * i) for i in range((12 - gap) // 3)]
    if any(qmap.get(e) is None for e in tail):
        return None
    return cur, last_fy[field] - sum(qmap[e] for e in tail), gap


def latest_quarter_yoy(q, field):
    """최신 분기 vs 1년 전 같은 분기. (cur, prev) 또는 None."""
    qa = actual(q)
    if not qa:
        return None
    qmap = {r["end"]: r.get(field) for r in qa}
    last = qa[-1]["end"]
    cur, prev = qmap.get(last), qmap.get(shift(last, -12))
    if cur is None or prev is None:
        return None
    return cur, prev
