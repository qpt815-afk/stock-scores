# -*- coding: utf-8 -*-
"""한국 시점 백테스트 — '그때 이 규칙을 돌렸다면 1·2년 뒤 어땠나'(미국 backtest_us 와 같은 틀).

방법
- 기준일 D(2019-04 ~ 2025-10, 6개월 간격 14회). 4월 말에는 직전 사업보고서(제출 기한 3월 말)까지,
  10월 말에는 올해 반기보고서(기한 8월 중순)까지만 쓴다. 재무는 DART 재무정보 일괄다운로드 색인(kr_dart_bulk).
- 최근 4분기 = 직전 연간 − 전년 상반기 + 올해 상반기(10월), 직전 연간(4월). 최근 성장률 = 올해 상반기 누적 vs
  전년 상반기(10월), 직전 연간 vs 그 전 연간(4월) — 라이브(네이버 분기 실적)와 같은 계산.
- 연간 3년치: 직전 사업보고서의 당기·전기(같은 기준으로 다시 작성된 값), 그 전 사업보고서의 전기.
- 시총 = D 당시 실제 종가(분할 역보정) × 주식수(지배주주순이익 ÷ 기본 EPS). 자본금 기준 추정과 1.5배 넘게 어긋나면 제외.
  시총 1,000억·거래대금 5억 미만 제외,
  시총 상위 50 은 앱이 이미 보는 종목이라 집계에서 제외. 금융업·외국기업·우선주·스팩은 라이브와 같이 제외.
- 수익률 = Yahoo 수정주가(하루 ±30% 넘는 변동은 반영 안 된 무상증자·분할로 보고 이어 붙임) D→+12·24개월.
  비교: KODEX 200(069500), KODEX 코스닥150(229200), 같은 기준일 전체 유니버스 평균.

  python -m screener.backtest_kr --check        # 색인 검증(주식수·매출을 네이버 현재 값과 대조)
  python -m screener.backtest_kr                # 전체
  python -m screener.backtest_kr --reaggregate  # 저장된 행으로 다시 집계
"""
import argparse
import bisect
import datetime as dt
import json
import math
import random
import statistics
import time

from . import config as C
from . import kr_dart_bulk, kr_naver, prices, sectors
from .backtest_common import DATES, OUT, aggregate, eval_row, fwd_return, load_meta, load_rows
from .run import _pmap, evaluate, log, write_csv

PREFIX = "backtest_kr"
MIN_EPS_FOR_MCAP = 50        # 주당이익이 작으면(원 단위 반올림) 주식수 추정 오차가 커진다
MCAP_TOL = 1.5               # 두 시총 추정이 이 배수 넘게 어긋나면 그 회사·기준일은 평가하지 않는다


def _meta_lines(meta):
    conflict = (f"- 시총: 주당순이익 기준을 자본금 기준(오늘 시총 × 주가 비율 × 자본금 비율)과 대조해 1.5배 넘게 어긋난 "
                f"{meta.get('mcap_conflict_rows', 0):,}행({meta.get('mcap_conflict_companies', 0):,}개 회사)은 이 표에서 뺐다"
                f"(그 행을 넣은 민감도 확인: backtest_kr_incl_conflict.md). 출처 {meta.get('mcap_src', {})}")
    return [conflict, f"- 네이버 보통주 {meta['universe']:,} → 금융업 제외 {meta['financial_excluded']:,}, DART 일괄 재무 없음 "
            f"{meta['no_dart']:,}, 결산월 12월 아님·외화 {meta['non_dec']:,} → 평가 {meta['companies_evaluated']:,}개 회사, {meta['rows']:,}행",
            f"- 재무: DART 재무정보 일괄다운로드 {meta.get('bulk_files', 0)}개 파일(색인 {meta.get('bulk_built_at', '-')})"]


SPEC = {
    "prefix": PREFIX, "title": "한국 백테스트 결과(시점 기준)",
    "bench": [("069500.KS", "KODEX 200 (코스피200)"), ("229200.KS", "KODEX 코스닥150")], "bench_short": "코스피200",
    "universe_label": "전체 유니버스(시총 1,000억+, 상위 50 제외)",
    "cyclical": lambda r: sectors.kr_cyclical(str(r.get("industry_code") or "")),
    "meta_lines": _meta_lines,
    "limits": ["지금 상장된 종목만 대상이다(상장폐지 종목은 Yahoo 주가가 없어 빠짐 → 생존 편향). 모든 집단에 같은 방식이라 '집단 간 비교'가 핵심이다.",
               "과거 시총은 직접 받을 수 없어 추정했다: 그때 실제 종가 × (직전 보고서의 지배주주순이익 ÷ 기본 EPS). 자기주식이 빠져 네이버 시총보다 조금 작다. 자본금으로 따로 구한 추정(오늘 시총 × 주가 비율 × 자본금 비율)과 1.5배 넘게 어긋나면(EPS 공시 오류·신종자본증권 이자 차감 등) 그 행은 뺐다.",
               "시총 상위 50 제외는 금융업을 뺀 뒤의 순위로 했다(라이브는 금융업 포함 상위 55). 그 경계의 대형주는 A의 시총 상한(5조원)에도 걸린다.",
               "재무는 DART 일괄다운로드 파일 기준이다. 파일이 주기적으로 다시 만들어져 나중에 정정된 값이 섞일 수 있다(약한 미래 정보). 결산월 12월 회사만 평가했다.",
               "4월 기준일에는 4분기 단독 실적이 없어 '최근 분기 전년 대비' 항목을 쓰지 않았다(10월은 2분기 3개월로 계산).",
               "수익률은 Yahoo 수정주가(배당 재투자) 기준이다. 비교 지수 ETF 도 같은 기준이다.",
               "증권사 컨센서스·거래비용·세금은 반영하지 않았다. 과거 성과가 미래를 보장하지 않는다."],
}


# ── 기간 재무 → 공통 재무 구조(kr_normalize 와 같은 모양) ──────────────────────
def _ni(rec):
    """지배주주순이익(없으면 당기순이익) — 라이브와 같은 규칙."""
    rec = rec or {}
    return rec.get("ni_owner") if rec.get("ni_owner") is not None else rec.get("ni_total")


def _shares(rec):
    """(주식수 = 순이익 ÷ 기본 EPS, |EPS|). 부호가 다르거나 0 이면 (None, None)."""
    ni, eps = _ni(rec), (rec or {}).get("eps")
    if not ni or not eps or (ni > 0) != (eps > 0):
        return None, None
    return ni / eps, abs(eps)


def _eq_owner(rec):
    rec = rec or {}
    return rec.get("equity_owner") if rec.get("equity_owner") is not None else rec.get("equity")


def _fy_rec(year, cur, begin, price):
    r = {"end": f"{year}-12", "est": False}
    for k in ("revenue", "op", "gp", "ocf", "capex", "assets", "ca", "cl", "liabilities", "equity",
              "interest", "interest_src", "eps", "ni_owner", "ni_total"):
        r[k] = cur.get(k)
    r["ni"] = _ni(cur)
    e_end, e_beg = _eq_owner(cur), _eq_owner(begin)
    eq = (e_end + e_beg) / 2 if (e_end is not None and e_beg is not None) else e_end
    r["roe"] = r["ni"] / eq if (r["ni"] is not None and eq and eq > 0) else None
    lia, equ = cur.get("liabilities"), cur.get("equity")
    r["debt_ratio"] = (lia / equ * 100 if equ > 0 else 1e4) if (lia is not None and equ is not None) else None
    ca, cl = cur.get("ca"), cur.get("cl")
    r["quick_ratio"] = (ca - (cur.get("inventories") or 0)) / cl * 100 if (ca is not None and cl) else None
    eps = cur.get("eps")
    r["per"] = price / eps if (price and eps and eps > 0) else None
    return r


def build_f(cd, d, price_at):
    """색인의 한 회사 + 기준일 → 공통 재무 구조. 쓸 수 있는 보고서가 없으면 None.
    price_at(date) → 그날(직전 거래일) 종가를 기준일 D 의 주식 단위로 맞춘 값(과거 PER 계산용)."""
    y = d.year
    R, H = cd.get("R") or {}, cd.get("H") or {}
    r1, r2 = R.get(str(y - 1)) or {}, R.get(str(y - 2)) or {}
    h = (H.get(str(y)) or {}) if d.month >= 7 else {}
    c1, p1, p2 = r1.get("cur"), r1.get("prev") or {}, r2.get("prev") or {}
    if not c1:
        return None

    def pe(yy):
        return price_at(dt.date(yy, 12, 31))

    fy = []
    if p2:
        fy.append(_fy_rec(y - 3, p2, None, pe(y - 3)))
    if p1:
        fy.append(_fy_rec(y - 2, p1, p2, pe(y - 2)))
    fy.append(_fy_rec(y - 1, c1, p1, pe(y - 1)))
    fy = [r for r in fy if r["revenue"] is not None or r["op"] is not None]
    if not fy:
        return None
    last = fy[-1]

    hc, hp = h.get("cur") or {}, h.get("prev") or {}
    if hc and hp:
        recent = {"label": "올해 누적 6개월", "revenue": hc.get("revenue"), "revenue_prev": hp.get("revenue"),
                  "op": hc.get("op"), "op_prev": hp.get("op"), "ni": _ni(hc), "ni_prev": _ni(hp)}
    elif len(fy) >= 2:
        a, b = fy[-1], fy[-2]
        recent = {"label": "최근 연간", "revenue": a["revenue"], "revenue_prev": b["revenue"],
                  "op": a["op"], "op_prev": b["op"], "ni": a["ni"], "ni_prev": b["ni"]}
    else:
        recent = None

    ttm = {"revenue": last["revenue"], "op": last["op"], "ni": last["ni"]}
    src = "연간"
    if hc and hp and h.get("fs") == r1.get("fs"):       # 연결/별도가 같을 때만 이어 붙인다
        src = "연간−전년상반기+올해상반기"
        for k, get in (("revenue", lambda x: x.get("revenue")), ("op", lambda x: x.get("op")), ("ni", _ni)):
            a, b, c = get(c1), get(hp), get(hc)
            if a is not None and b is not None and c is not None:
                ttm[k] = a - b + c

    q_yoy = {"revenue": None, "op": None}
    c3, p3 = h.get("cur3") or {}, h.get("prev3") or {}
    for k in q_yoy:
        if c3.get(k) is not None and p3.get(k) is not None:
            q_yoy[k] = (c3[k], p3[k])

    b = hc if hc.get("assets") is not None else c1          # 재무상태: 반기말(10월) 또는 직전 연말
    lia, equ, ca, cl = b.get("liabilities"), b.get("equity"), b.get("ca"), b.get("cl")
    bs = {"debt_ratio_pct": (lia / equ * 100 if equ > 0 else 1e4) if (lia is not None and equ is not None) else None,
          "quick_pct": (ca - (b.get("inventories") or 0)) / cl * 100 if (ca is not None and cl) else None,
          "current_ratio": ca / cl if (ca is not None and cl) else None,
          "equity": _eq_owner(b), "assets": b.get("assets"), "debt": b.get("debt"),
          "cash": (b["cash"] + (b.get("sti") or 0)) if b.get("cash") is not None else None}

    sn, _ = _shares(c1)            # 1년 주식수 증가: 같은 보고서의 당기·전기(분할은 전기도 다시 계산돼 있음)
    sp, _ = _shares(p1)
    cands = ([_shares(hc)] if hc else []) + [_shares(c1)]
    msh = next((s for s, e in cands if s and e >= MIN_EPS_FOR_MCAP), None)
    if msh is None:
        ok = [(e, s) for s, e in cands if s]
        msh = max(ok)[1] if ok and max(ok)[0] >= 5 else None
    return {"currency": "KRW", "fy": fy, "fy_est": None, "q": [], "recent": recent, "ttm": ttm, "q_yoy": q_yoy,
            "bs": bs, "shares_now": sn, "shares_prev": sp, "pbr": None,
            "_mcap_shares": msh, "_capital": b.get("capital"), "_fs": r1.get("fs"), "_src": src}


# ── 회사별 행 ──────────────────────────────────────────────────────────────
def latest_capital(cd):
    """가장 최근 재무상태표의 자본금. Y년 사업보고서(Y년 12월말)가 Y년 반기보고서(6월말)보다 최근이다."""
    cands = [((int(y), 2), (rec or {}).get("cur")) for y, rec in (cd.get("R") or {}).items()] + \
            [((int(y), 1), (rec or {}).get("cur")) for y, rec in (cd.get("H") or {}).items()]
    for _, cur in sorted(cands, key=lambda x: x[0], reverse=True):
        if cur and cur.get("capital"):
            return cur["capital"]
    return None


def mcap_estimates(f, raw_close, fixed_close, anchor):
    """(주당순이익 기준, [자본금 기준 후보...]) 시총 추정.
    - 주당순이익 기준 = 당시 실제 종가 × (지배주주순이익 ÷ 기본 EPS). 그때까지 공시된 값만 쓴다.
    - 자본금 기준 = 오늘 시총 × 주가 비율 × (그때 ÷ 최근 자본금). D 이후 주가 보정(분할·무상증자·병합)이
      자본금도 바꿨는지 알 수 없어 두 후보를 낸다: 액면분할·병합(자본금 그대로)이면 보정 주가 비율,
      무상증자·감자(자본금도 같이 변함)이면 실제 주가 비율. 보정이 없으면 두 후보가 같다."""
    m_eps = raw_close * f["_mcap_shares"] if (raw_close and f.get("_mcap_shares")) else None
    caps = []
    if anchor and fixed_close and f.get("_capital") and anchor["capital"]:
        base = anchor["mcap"] / anchor["fixed_last"] * (f["_capital"] / anchor["capital"])
        caps = [base * fixed_close]                       # 액면분할·병합
        if raw_close and abs(math.log(raw_close / fixed_close)) > math.log(1.05):
            caps.append(base * raw_close)                 # 무상증자·감자
    return m_eps, caps


def pick_mcap(m_eps, caps, tol=MCAP_TOL):
    """(시총, 출처). 주당순이익 기준이 자본금 기준 후보 하나와 1.5배 안에서 맞으면 주당순이익 기준을 쓴다 —
    그때까지 공시된 값만 쓰고, 과거 PER(그해 말 주가 ÷ EPS)과 같은 주식수라 'PER 역사 대비'가 어긋나지 않는다.
    어긋나면 (주당순이익 기준, '불일치'): 집계 본표에서는 빼고 민감도 확인에만 쓴다.
    주당순이익 기준이 없으면 자본금 기준(후보가 둘이면 모호해서 쓰지 않음)."""
    if m_eps and caps:
        ok = any(1 / tol <= m_eps / c <= tol for c in caps)
        return (m_eps, "EPS(자본금 확인)") if ok else (m_eps, "불일치")
    if m_eps:
        return m_eps, "EPS"
    if len(caps) == 1:
        return caps[0], "자본금"
    return None, "없음"


def company_rows(item):
    r, ic, sector, cd = item
    hist_raw, splits = prices.fetch_full(r["ticker"], fix=False)     # 시총: 점프 보정 전 실제 종가
    if len(hist_raw) < 260:
        return []
    hist = prices.fix_kr_jumps(hist_raw)                               # 수익률·가격 지표: 보정한 값
    dates = [h[0] for h in hist_raw]
    cyc = sectors.kr_cyclical(ic)
    anchor = None
    if r.get("mcap") and latest_capital(cd) and hist[-1][2]:
        anchor = {"mcap": r["mcap"], "fixed_last": hist[-1][2], "capital": latest_capital(cd)}
    out = []
    for d in DATES:
        if hist_raw[0][0] > d - dt.timedelta(days=400):      # 상장 1년 미만
            continue
        px = prices.stats(hist, asof=d)
        if not px or (d - dt.date.fromisoformat(px["date"])).days > 7:
            continue
        sf = prices.split_factor_after(splits, d)

        def price_at(t, sf=sf):
            i = bisect.bisect_right(dates, t) - 1
            if i < 0 or (t - dates[i]).days > 7:
                return None
            return hist_raw[i][2] * sf

        f = build_f(cd, d, price_at)
        if not f:
            continue
        raw_close = price_at(d)
        if not raw_close:
            continue
        m_eps, caps = mcap_estimates(f, raw_close, px["close"], anchor)
        mcap, msrc = pick_mcap(m_eps, caps)
        if not mcap:
            continue
        if mcap < C.KR_MIN_MCAP_EOK * 1e8 or px["dollar_vol_20"] < C.KR_MIN_TRADING_VALUE_EOK * 1e8:
            continue
        # 경기순환 업종 제외는 집계 단계에서 한다(제외한 종목의 성과도 비교하려고)
        ev = evaluate(f, {"mcap": mcap, "price": raw_close}, px, {})
        out.append(eval_row(ev, f, {
            "code": r["code"], "ticker": r["ticker"], "name": r["name"], "date": d.isoformat(), "mcap": mcap,
            "exchange": r.get("exchange"), "industry_code": ic, "sector": sector, "cyc": cyc,
            "fs": f["_fs"], "ttm_src": f["_src"], "mcap_src": msrc, "mcap_eps": m_eps,
            "mcap_cap": min(caps, key=lambda c: abs(math.log(m_eps / c))) if (caps and m_eps) else (caps[0] if caps else None),
            "r12": fwd_return(hist, d, 365), "r24": fwd_return(hist, d, 730)}))
    return out


def _universe(max_companies=None):
    rows = [r for r in kr_naver.fetch_list() if not r.get("excluded_reason")]
    if max_companies:
        rows = rows[:max_companies]
    summ = _pmap(kr_naver.fetch_summary, [r["code"] for r in rows], workers=6, label="업종")
    try:
        industries = kr_naver.fetch_industries()
    except Exception:  # noqa: BLE001
        industries = {}
    out = []
    for r, s in zip(rows, summ):
        ic = "" if isinstance(s, Exception) else str((s or {}).get("industry_code") or "")
        out.append((r, ic, industries.get(ic, "")))
    return out


def run(max_companies=None):
    t0 = time.time()
    idx = kr_dart_bulk.load_index()
    comp = idx["companies"]
    log(f"[BT-KR] DART 일괄 색인: 회사 {len(comp):,} · 파일 {len(idx.get('files', []))}개 · {idx.get('built_at')}")
    uni = _universe(max_companies)
    work, fin, no_dart, non_dec = [], 0, 0, 0
    for r, ic, sector in uni:
        if ic in C.KR_EXCLUDE_INDUSTRY:
            fin += 1
            continue
        cd = comp.get(r["code"])
        if not cd:
            no_dart += 1
            continue
        if cd.get("fye") != "12" or cd.get("currency", "KRW") not in ("", "KRW", "원"):
            non_dec += 1
            continue
        work.append((r, ic, sector, cd))
    log(f"  네이버 보통주 {len(uni):,} · 금융업 제외 {fin} · DART 일괄 재무 없음 {no_dart} · 12월 결산 아님·외화 {non_dec} · 대상 {len(work):,}")
    res = _pmap(company_rows, work, workers=4, label="회사")
    rows = [x for r in res if not isinstance(r, Exception) for x in r]
    errs = [r for r in res if isinstance(r, Exception)]
    log(f"  평가 행 {len(rows):,} · 오류 {len(errs)}")
    for e in errs[:5]:
        log(f"    오류 예: {str(e)[:120]}")
    OUT.mkdir(parents=True, exist_ok=True)
    write_csv(OUT / f"{PREFIX}_rows.csv", rows)
    meta = {"seconds_fetch": round(time.time() - t0), "universe": len(uni), "financial_excluded": fin,
            "no_dart": no_dart, "non_dec": non_dec, "companies_evaluated": len(work), "errors": len(errs),
            "bulk_files": len(idx.get("files", [])), "bulk_built_at": idx.get("built_at")}
    (OUT / f"{PREFIX}_meta.json").write_text(json.dumps(meta), encoding="utf-8")
    return aggregate_kr(rows, meta)


def aggregate_kr(rows, meta):
    """본표: 두 시총 추정이 어긋난 행을 뺀다. 민감도: 그 행도 주당순이익 기준 시총으로 넣어 따로 집계."""
    src = {}
    for x in rows:
        src[x.get("mcap_src") or "-"] = src.get(x.get("mcap_src") or "-", 0) + 1
    bad = [x for x in rows if x.get("mcap_src") == "불일치"]
    by_date = {}
    for x in bad:
        by_date[x["date"]] = by_date.get(x["date"], 0) + 1
    ratios = []
    for x in bad:
        try:
            ratios.append(float(x["mcap_eps"]) / float(x["mcap_cap"]))
        except (TypeError, ValueError, ZeroDivisionError):
            pass
    hi = sum(v > 1 for v in ratios)
    meta = {**meta, "mcap_src": src, "mcap_conflict_rows": len(bad),
            "mcap_conflict_companies": len({x["code"] for x in bad}),
            "mcap_conflict_by_date": dict(sorted(by_date.items())),
            "mcap_conflict_eps_higher": hi, "mcap_conflict_eps_lower": len(ratios) - hi}
    log(f"  시총 출처 {src} · 불일치 {len(bad):,}행({meta['mcap_conflict_companies']}개 회사; "
        f"주당순이익 기준이 더 큼 {hi} / 더 작음 {len(ratios) - hi}) · 기준일별 {meta['mcap_conflict_by_date']}")
    main = [x for x in rows if x.get("mcap_src") != "불일치"]
    res = aggregate(main, meta, SPEC)
    sens = aggregate(rows, meta, {**SPEC, "prefix": PREFIX + "_incl_conflict",
                                  "title": "한국 백테스트 — 민감도 확인: 두 시총 추정이 어긋난 행 포함(주당순이익 기준 시총)",
                                  "meta_lines": lambda m: [f"- 두 시총 추정이 1.5배 넘게 어긋난 {m.get('mcap_conflict_rows', 0):,}행도 "
                                                           "주당순이익 기준 시총으로 넣었다(본표는 backtest_kr.md)."] + _meta_lines(m)[1:]})
    res["sensitivity"] = {g: (sens["overall"].get(g) or {}).get("r12") for g in ("ALL", "HEALTH", "A", "A_TOP", "B", "B_TOP")}
    return res


# ── 색인 검증 ──────────────────────────────────────────────────────────────
def _split_adjust(ticker, t):
    """t 이후 주식수 변화 배율(분할 10:1 → 10). Yahoo 가 기록한 분할 × 기록 안 된 가격 점프(무상증자·분할·병합)."""
    raw, splits = prices.fetch_full(ticker, fix=False)
    if len(raw) < 60:
        return None
    fixed = prices.fix_kr_jumps(raw)
    i = bisect.bisect_right([h[0] for h in raw], t) - 1
    if i < 0 or not raw[i][2]:
        return None
    return prices.split_factor_after(splits, t) * raw[i][2] / fixed[i][2]


def check(sample=400, seed=7):
    """(1) 주식수 추정(2025 연간 지배주주순이익 ÷ EPS)을 네이버 현재 상장주식수(시총÷주가)와 대조.
        2025년 사업보고서(2026년 3월) 이후의 분할·병합은 주가 이력으로 되돌려 비교한다.
    (2) 2024·2025 연간 매출·영업이익을 네이버 연간 실적과 대조(표본, 네이버 억 단위 반올림 감안).
    결과는 로그와 out/backtest_kr_check.json."""
    comp = kr_dart_bulk.load_index()["companies"]
    rows = [r for r in kr_naver.fetch_list() if not r.get("excluded_reason")]
    cands = []
    for r in rows:
        cd = comp.get(r["code"])
        if not cd or not r.get("price") or not r.get("mcap"):
            continue
        s, e = _shares(((cd.get("R") or {}).get("2025") or {}).get("cur"))
        if s:
            cands.append((r, s, e))
    t = dt.date(2026, 3, 31)
    adjs = _pmap(lambda x: _split_adjust(x[0]["ticker"], t), cands, workers=4, label="주가(분할 확인)")
    ratios = []
    for (r, s, e), adj in zip(cands, adjs):
        nav = r["mcap"] / r["price"]
        a = None if isinstance(adj, Exception) or not adj else adj
        ratios.append({"code": r["code"], "name": r["name"], "eps": e, "ratio_raw": s / nav,
                       "ratio": (s * a / nav) if a else None, "corp_action": bool(a and abs(a - 1) > 0.05)})

    def share(lo, hi, xs):
        return sum(lo <= v <= hi for v in xs) / len(xs) if xs else None

    raw = [x["ratio_raw"] for x in ratios]
    adj = [x["ratio"] for x in ratios if x["ratio"] is not None]
    big = [x["ratio"] for x in ratios if x["ratio"] is not None and x["eps"] >= MIN_EPS_FOR_MCAP]
    out = {"shares": {"n": len(raw), "median_raw": statistics.median(raw) if raw else None,
                      "within_10pct_raw": share(0.9, 1.1, raw), "n_adj": len(adj),
                      "median": statistics.median(adj) if adj else None,
                      "within_10pct": share(0.9, 1.1, adj), "within_20pct": share(0.8, 1.2, adj),
                      "within_10pct_eps50": share(0.9, 1.1, big),
                      "corp_actions_2026": sum(x["corp_action"] for x in ratios),
                      "worst": sorted([x for x in ratios if x["ratio"] is not None],
                                      key=lambda x: abs(math.log(max(x["ratio"], 1e-9))), reverse=True)[:20]}}
    sh = out["shares"]
    log(f"[CHECK] 주식수(2025 연간 EPS 기반 ÷ 네이버 현재): n={sh['n']:,} · 그대로 ±10% 이내 {sh['within_10pct_raw']:.1%} → "
        f"2026년 분할·병합 반영 후 중앙값 {sh['median']:.3f} · ±10% 이내 {sh['within_10pct']:.1%} · ±20% 이내 {sh['within_20pct']:.1%} "
        f"(|EPS|≥{MIN_EPS_FOR_MCAP}원: ±10% 이내 {sh['within_10pct_eps50'] or 0:.1%}) · 2026년 분할·병합 회사 {sh['corp_actions_2026']}")

    rnd = random.Random(seed)
    pick = [r for r in rows if r["code"] in comp]
    pick = rnd.sample(pick, min(sample, len(pick)))
    fins = _pmap(kr_naver.fetch_fin, [r["code"] for r in pick], workers=6, label="네이버 실적")
    cmp_ = {"revenue": [], "op": []}
    bad = []
    for r, fin in zip(pick, fins):
        if isinstance(fin, Exception) or not fin:
            continue
        ann = {x["end"]: x for x in fin.get("annual", []) if not x.get("est")}
        for yy in ("2024", "2025"):
            rec = ((comp[r["code"]].get("R") or {}).get(yy) or {}).get("cur") or {}
            nv = ann.get(f"{yy}-12") or {}
            for k, nk in (("revenue", "매출액"), ("op", "영업이익")):
                a, b = rec.get(k), nv.get(nk)
                if a is None or b is None:
                    continue
                ok = abs(a - b) <= max(0.03 * max(abs(a), abs(b)), 0.6e8)     # 네이버는 억 단위 반올림
                cmp_[k].append(ok)
                if not ok and len(bad) < 20:
                    bad.append({"code": r["code"], "name": r["name"], "year": yy, "item": k, "dart": a, "naver": b,
                                "fs": (comp[r["code"]].get("R") or {}).get(yy, {}).get("fs")})
    out["fin"] = {k: {"n": len(v), "match": (sum(v) / len(v)) if v else None} for k, v in cmp_.items()}
    out["fin"]["mismatch_examples"] = bad
    log(f"[CHECK] 연간 실적 대조(표본 {len(pick)}개, 3% 또는 0.6억 이내): 매출 {out['fin']['revenue']['match'] or 0:.1%} "
        f"(n={out['fin']['revenue']['n']}) · 영업이익 {out['fin']['op']['match'] or 0:.1%} (n={out['fin']['op']['n']})")
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"{PREFIX}_check.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--max", type=int, default=None)
    ap.add_argument("--check", action="store_true", help="색인 검증만")
    ap.add_argument("--reaggregate", action="store_true", help="수집 없이 저장된 행 CSV 로 다시 집계")
    a = ap.parse_args(argv)
    if a.check:
        check()
    elif a.reaggregate:
        aggregate_kr(load_rows(PREFIX), load_meta(PREFIX))
    else:
        run(a.max)


if __name__ == "__main__":
    main()
