# -*- coding: utf-8 -*-
"""시장별 원자료 → rules.py 가 쓰는 공통 재무 구조."""
from . import periods, us_sec

KR_MAP = {"매출액": "revenue", "영업이익": "op", "당기순이익": "ni_total", "지배주주순이익": "ni_owner",
          "ROE": "roe", "부채비율": "debt_ratio", "당좌비율": "quick_ratio", "EPS": "eps", "PER": "per",
          "BPS": "bps", "PBR": "pbr", "유보율": "retention", "주당배당금": "dps"}


def _kr_rec(r):
    out = {"end": r["end"], "est": r.get("est", False)}
    for k, v in KR_MAP.items():
        out[v] = r.get(k)
    out["ni"] = out["ni_owner"] if out["ni_owner"] is not None else out["ni_total"]
    for pk in ("roe", "debt_ratio", "quick_ratio"):   # 네이버 % 값 → 비율은 roe 만 소수로
        pass
    if out["roe"] is not None:
        out["roe"] = out["roe"] / 100
    return out


def kr_normalize(fin, summary=None, dart=None):
    """네이버 재무(+선택: DART 보강) → 공통 구조. 금액 KRW."""
    ann = [_kr_rec(r) for r in fin.get("annual", [])]
    qtr = [_kr_rec(r) for r in fin.get("quarter", [])]
    fy = [r for r in ann if not r["est"] and (r["revenue"] is not None or r["op"] is not None)]
    est = None
    if fy:
        later = [r for r in ann if r["est"] and r["end"] > fy[-1]["end"]]
        est = later[0] if later else None
    q = [r for r in qtr if not r["est"]]

    recent = None
    yr = periods.ytd(fy, q, "revenue")
    yo = periods.ytd(fy, q, "op")
    yn = periods.ytd(fy, q, "ni")
    if yr or yo:
        months = (yr or yo)[2]
        recent = {"label": f"올해 누적 {months}개월" if months < 12 else "최근 연간",
                  "revenue": yr[0] if yr else None, "revenue_prev": yr[1] if yr else None,
                  "op": yo[0] if yo else None, "op_prev": yo[1] if yo else None,
                  "ni": yn[0] if yn else None, "ni_prev": yn[1] if yn else None}
    elif len(fy) >= 2:
        a, b = fy[-1], fy[-2]
        recent = {"label": "최근 연간", "revenue": a["revenue"], "revenue_prev": b["revenue"],
                  "op": a["op"], "op_prev": b["op"], "ni": a["ni"], "ni_prev": b["ni"]}

    ttm = {k: periods.ttm(q, k) for k in ("revenue", "op", "ni")}
    if fy:
        for k in ttm:
            if ttm[k] is None:
                ttm[k] = fy[-1].get(k)

    q_yoy = {k: periods.latest_quarter_yoy(q, k) for k in ("revenue", "op")}

    # 재무상태: 최신 분기 값 우선, 없으면 최근 연간
    def latest_val(field):
        for r in reversed(q):
            if r.get(field) is not None:
                return r[field]
        for r in reversed(fy):
            if r.get(field) is not None:
                return r[field]
        return None

    bs = {"debt_ratio_pct": latest_val("debt_ratio"),
          "quick_pct": latest_val("quick_ratio"), "current_ratio": None,
          "equity": None, "cash": None, "debt": None}

    # 주식수: 지배주주순이익 ÷ EPS (연도별) → 1년 증가율
    shares = []
    for r in fy[-2:]:
        if r.get("ni_owner") and r.get("eps") and r["eps"] != 0 and (r["ni_owner"] > 0) == (r["eps"] > 0):
            shares.append(r["ni_owner"] / r["eps"])
        else:
            shares.append(None)
    sn = shares[-1] if len(shares) == 2 else None
    sp = shares[0] if len(shares) == 2 else None

    f = {"currency": "KRW", "fy": fy, "fy_est": est, "q": q, "recent": recent, "ttm": ttm,
         "q_yoy": q_yoy, "bs": bs, "shares_now": sn, "shares_prev": sp,
         "pbr": (summary or {}).get("pbr")}
    if dart:
        apply_dart(f, dart)
    return f


def _close(a, b, tol):
    return a is not None and b is not None and abs(a - b) <= tol * max(abs(a), abs(b), 1.0)


def dart_matches(rec, check):
    """DART 값이 네이버의 같은 연도 값과 같은 재무제표(연결/별도)·같은 회계연도인지. 비교할 값이 없으면 True."""
    rv, op = (check or {}).get("revenue"), (check or {}).get("op")
    if rv is not None and rec.get("revenue") is not None:
        return _close(rv, rec["revenue"], 0.03)       # 네이버는 억 단위 반올림
    if op is not None and rec.get("op") is not None:
        return _close(op, rec["op"], 0.05)
    return True


def apply_dart(f, dart):
    """DART 연간 보강값(영업현금흐름·자산·유동자산·부채·이자비용 등)을 연도별로 붙인다.
    네이버 값과 매출(없으면 영업이익)이 어긋나는 연도는 붙이지 않고, 하나라도 어긋나면 재무상태도 쓰지 않는다."""
    by_end = {r["end"]: r for r in f["fy"]}
    mismatch = False
    for end, vals in (dart.get("fy") or {}).items():
        rec = by_end.get(end)
        if not rec:
            continue
        if not dart_matches(rec, vals.get("_check")):
            mismatch = True
            continue
        for k, v in vals.items():
            if v is not None and not k.startswith("_"):
                rec[k] = v
    f["dart_mismatch"] = mismatch
    if mismatch:
        return
    bs = dart.get("bs") or {}
    for k in ("debt", "equity", "assets"):
        if bs.get(k) is not None:
            f["bs"][k] = bs[k]
    if bs.get("cash") is not None:
        f["bs"]["cash"] = bs["cash"] + (bs.get("sti") or 0)      # 미국과 같이 단기금융상품을 현금성으로
    if bs.get("ca") is not None and bs.get("cl"):
        f["bs"]["current_ratio"] = bs["ca"] / bs["cl"]
    if dart.get("shares_now") and dart.get("shares_prev"):
        f["shares_now"], f["shares_prev"] = dart["shares_now"], dart["shares_prev"]


def us_normalize(facts_json, asof=None):
    """SEC companyfacts → 공통 구조. 금액 USD."""
    n = us_sec.normalize(facts_json, asof=asof)
    fy = n["fy"]
    rc = n["recent"] or {}
    ttm = {"revenue": rc.get("revenue"), "op": rc.get("op"), "ni": rc.get("ni")}
    if fy:
        for k in ttm:
            if ttm[k] is None:
                ttm[k] = fy[-1].get(k)
    q = n["q"]
    q_yoy = {}
    if q:
        last = q[-1]
        for k in ("revenue", "op"):
            prevs = [r for r in q[:-1] if 340 <= (_date(last["end"]) - _date(r["end"])).days <= 390]
            if prevs and last.get(k) is not None and prevs[-1].get(k) is not None:
                q_yoy[k] = (last[k], prevs[-1][k])
    bs = n["bs"]
    eq = bs.get("equity_total") or bs.get("equity")
    liab = bs.get("liabilities")
    if liab is None and bs.get("assets") is not None and eq is not None:
        liab = bs["assets"] - eq
    dr = (liab / eq * 100) if (liab is not None and eq and eq > 0) else (9999 if (eq is not None and eq <= 0) else None)
    cr = (bs["ca"] / bs["cl"]) if (bs.get("ca") is not None and bs.get("cl")) else None
    cash = None
    if bs.get("cash") is not None:
        cash = bs["cash"] + (bs.get("sti") or 0)
    out_bs = {"debt_ratio_pct": dr, "quick_pct": None, "current_ratio": cr, "equity": bs.get("equity") or eq,
              "cash": cash, "debt": bs.get("debt"), "assets": bs.get("assets"), "end": bs.get("end")}
    return {"currency": "USD", "fy": fy, "fy_est": None, "q": q, "recent": n["recent"], "ttm": ttm,
            "q_yoy": q_yoy, "bs": out_bs, "shares_now": n["shares_now"], "shares_prev": n["shares_prev"],
            "pbr": None}


def _date(s):
    import datetime as dt
    return dt.date.fromisoformat(s[:10])
