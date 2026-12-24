# -*- coding: utf-8 -*-
"""규칙: 재무 건전성 하드 게이트 → A(숨은 성장)·B(일시적 저평가 우량) 판정·점수·이유·주의점.

입력 f(공통 재무 구조)는 kr_normalize / us_normalize 가 만든다. 모든 함수는 순수 함수다.
"""
from . import config as C


# ── 작은 도우미 ────────────────────────────────────────────────────────────
def growth(cur, prev):
    """증가율. 기준이 0 이하면 None(흑자전환 여부는 turnaround 로 따로 본다)."""
    if cur is None or prev is None or prev <= 0:
        return None
    return cur / prev - 1


def turnaround(cur, prev):
    return cur is not None and prev is not None and prev <= 0 < cur


def lin(x, x0, x1, pts):
    """x 가 x0 이면 0점, x1 이면 pts 점(사이 선형, 바깥은 고정). x0>x1 도 된다."""
    if x is None:
        return 0.0
    if x0 == x1:
        return pts if x >= x1 else 0.0
    t = (x - x0) / (x1 - x0)
    return max(0.0, min(1.0, t)) * pts


def pct(x, digits=0):
    if x is None:
        return "-"
    if x >= 3:
        return "+300% 이상(전년 기저 작음)"
    return f"{x * 100:+.{digits}f}%"


def money(v, cur):
    if v is None:
        return "-"
    if cur == "KRW":
        eok = v / 1e8
        if abs(eok) >= 10000:
            return f"{eok / 10000:,.1f}조원"
        return f"{eok:,.0f}억원"
    if abs(v) >= 1e9:
        return f"${v / 1e9:,.1f}B"
    return f"${v / 1e6:,.0f}M"


def _get(rec, k):
    return None if rec is None else rec.get(k)


# ── 지표 계산 ──────────────────────────────────────────────────────────────
def metrics(f, quote, px):
    fy = f.get("fy") or []
    last = fy[-1] if fy else {}
    prev = fy[-2] if len(fy) >= 2 else {}
    last3 = fy[-3:]
    rc = f.get("recent") or {}
    ttm = f.get("ttm") or {}
    mcap = quote.get("mcap")
    m = {"currency": f.get("currency")}

    m["rev_g"] = growth(rc.get("revenue"), rc.get("revenue_prev"))
    m["op_g"] = growth(rc.get("op"), rc.get("op_prev"))
    m["op_turnaround"] = turnaround(rc.get("op"), rc.get("op_prev"))
    m["recent_label"] = rc.get("label")
    m["rev_g_fy"] = growth(last.get("revenue"), prev.get("revenue"))
    m["rev_g_fy_prev"] = growth(prev.get("revenue"), (fy[-3] if len(fy) >= 3 else {}).get("revenue"))
    m["op_g_fy"] = growth(last.get("op"), prev.get("op"))
    qy = f.get("q_yoy") or {}
    m["q_rev_g"] = growth(*qy["revenue"]) if qy.get("revenue") else None
    m["q_op_g"] = growth(*qy["op"]) if qy.get("op") else None

    est = f.get("fy_est")
    m["fwd_op_g"] = growth(_get(est, "op"), last.get("op")) if est else None
    m["fwd_rev_g"] = growth(_get(est, "revenue"), last.get("revenue")) if est else None
    m["fwd_label"] = (est or {}).get("end")
    fe = f.get("fwd_eps") or {}
    m["fwd_eps_g"] = growth(fe.get("eps1"), fe.get("eps0"))
    m["fwd_eps_label"] = fe.get("fy1")
    m["n_analysts"] = fe.get("n_est") if fe else None
    price = quote.get("price")
    m["fwd_pe"] = price / fe["eps1"] if (price and fe.get("eps1") and fe["eps1"] > 0) else None

    ttm_op = ttm.get("op")
    ttm_rev = ttm.get("revenue")
    ttm_ni = ttm.get("ni")
    m["ttm_op"], m["ttm_rev"], m["ttm_ni"] = ttm_op, ttm_rev, ttm_ni
    m["mcap"] = mcap
    m["mcap_to_op"] = mcap / ttm_op if (mcap and ttm_op and ttm_op > 0) else None
    m["op_per"] = m["mcap_to_op"] / C.TAX_ADJ if m["mcap_to_op"] else None
    m["per"] = mcap / ttm_ni if (mcap and ttm_ni and ttm_ni > 0) else None
    eq = (f.get("bs") or {}).get("equity")
    m["pbr"] = f.get("pbr") if f.get("pbr") is not None else (mcap / eq if (mcap and eq and eq > 0) else None)
    m["op_margin_ttm"] = ttm_op / ttm_rev if (ttm_op is not None and ttm_rev) else None
    m["op_margin_fy_prev"] = (prev.get("op") / prev["revenue"]) if (prev.get("op") is not None and prev.get("revenue")) else None
    m["op_margin_fy"] = (last.get("op") / last["revenue"]) if (last.get("op") is not None and last.get("revenue")) else None

    # PEG: 영업이익 기준 PER ÷ 성장률(%). 성장률은 예상 > 최근 > 연간 순, 50% 상한(기저효과 완화)
    g = None
    for cand in (m["fwd_op_g"], m["fwd_eps_g"], m["op_g"], m["op_g_fy"]):
        if cand is not None and cand > 0:
            g = cand
            break
    m["peg_growth"] = g
    m["peg"] = m["op_per"] / (min(g, 0.5) * 100) if (m["op_per"] and g) else None

    roes = [r.get("roe") for r in last3 if r.get("roe") is not None]
    if not roes:  # 미국: ROE 를 직접 계산
        roes = [r["ni"] / r["equity"] for r in last3
                if r.get("ni") is not None and r.get("equity") and r["equity"] > 0]
    m["roe_last"] = roes[-1] if roes else None
    m["roe_avg3"] = sum(roes) / len(roes) if roes else None
    ops = [r.get("op") for r in last3]
    m["op_list"] = ops
    m["loss_years"] = sum(1 for o in ops if o is not None and o <= 0)
    known_ops = [o for o in ops if o is not None]
    m["op_avg3"] = sum(known_ops) / len(known_ops) if known_ops else None
    margins = [r["op"] / r["revenue"] for r in last3 if r.get("op") is not None and r.get("revenue")]
    m["op_margin_avg3"] = sum(margins) / len(margins) if margins else None
    m["op_keep"] = (ttm_op / m["op_avg3"]) if (ttm_op is not None and m["op_avg3"] and m["op_avg3"] > 0) else None
    m["op_stability"] = (min(known_ops) / max(known_ops)) if (len(known_ops) >= 3 and max(known_ops) > 0) else None

    # 자기 과거 대비 PER(한국 네이버 연도별 PER)
    pers = [r.get("per") for r in last3 if r.get("per") and r.get("per") > 0]
    m["per_hist_avg"] = sum(pers) / len(pers) if len(pers) >= 2 else None
    m["per_vs_hist"] = (m["per"] / m["per_hist_avg"]) if (m["per"] and m["per_hist_avg"]) else None

    ocf, capex = last.get("ocf"), last.get("capex")
    m["ocf_last"] = ocf
    m["fcf"] = (ocf - (capex or 0)) if ocf is not None else None
    m["fcf_yield"] = (m["fcf"] / mcap) if (m["fcf"] is not None and mcap) else None

    if px:
        for k in ("drawdown_3y", "ret_1y", "ret_6m", "ret_3m", "above_ma200", "from_lo60",
                  "ma20_rising", "dollar_vol_20", "hi3y", "history_years"):
            m[k] = px.get(k)
    return m


# ── 재무 건전성 게이트 ─────────────────────────────────────────────────────
def fscore(f):
    """피오트로스키 F-점수. 반환 (점수, 평가한 항목 수, 항목별 결과)."""
    fy = f.get("fy") or []
    if len(fy) < 2:
        return None, 0, {}
    a, b = fy[-1], fy[-2]
    res = {}

    def ratio(x, y):
        return x / y if (x is not None and y) else None

    res["순이익 흑자"] = (a["ni"] > 0) if a.get("ni") is not None else None
    res["영업현금흐름 흑자"] = (a["ocf"] > 0) if a.get("ocf") is not None else None
    roa_a, roa_b = ratio(a.get("ni"), a.get("assets")), ratio(b.get("ni"), b.get("assets"))
    if roa_a is None and a.get("roe") is not None and b.get("roe") is not None:
        res["수익성 개선"] = a["roe"] > b["roe"]
    else:
        res["수익성 개선"] = (roa_a > roa_b) if (roa_a is not None and roa_b is not None) else None
    res["이익의 질(현금>이익)"] = (a["ocf"] > a["ni"]) if (a.get("ocf") is not None and a.get("ni") is not None) else None
    def ltd(r):
        return r.get("ltd_total") if r.get("ltd_total") is not None else r.get("ltd_nc")

    has_ltd = ltd(a) is not None or ltd(b) is not None
    if has_ltd and a.get("assets") and b.get("assets"):
        res["레버리지 감소"] = (ltd(a) or 0) / a["assets"] <= (ltd(b) or 0) / b["assets"]
    elif a.get("debt_ratio") is not None and b.get("debt_ratio") is not None:
        res["레버리지 감소"] = a["debt_ratio"] <= b["debt_ratio"]
    elif f.get("currency") == "USD" and a.get("assets") and b.get("assets"):
        res["레버리지 감소"] = True     # 미국: 장기차입금 태그가 두 해 모두 없으면 무차입으로 본다
    else:
        res["레버리지 감소"] = None
    cr_a, cr_b = ratio(a.get("ca"), a.get("cl")), ratio(b.get("ca"), b.get("cl"))
    if cr_a is not None and cr_b is not None:
        res["유동성 개선"] = cr_a > cr_b
    elif a.get("quick_ratio") is not None and b.get("quick_ratio") is not None:
        res["유동성 개선"] = a["quick_ratio"] > b["quick_ratio"]
    else:
        res["유동성 개선"] = None
    sn, sp = f.get("shares_now"), f.get("shares_prev")
    res["신주 발행 없음"] = (sn <= sp * 1.02) if (sn and sp) else None
    gm_a, gm_b = ratio(a.get("gp"), a.get("revenue")), ratio(b.get("gp"), b.get("revenue"))
    if gm_a is None or gm_b is None:   # 매출총이익이 없으면 영업이익률로 대신
        gm_a, gm_b = ratio(a.get("op"), a.get("revenue")), ratio(b.get("op"), b.get("revenue"))
    res["마진 개선"] = (gm_a > gm_b) if (gm_a is not None and gm_b is not None) else None
    at_a, at_b = ratio(a.get("revenue"), a.get("assets")), ratio(b.get("revenue"), b.get("assets"))
    res["자산회전율 개선"] = (at_a > at_b) if (at_a is not None and at_b is not None) else None
    known = [v for v in res.values() if v is not None]
    if not known:
        return None, 0, res
    return sum(known) * 9 / len(known), len(known), res


def health(f, m):
    """재무 건전성 게이트. 반환 {status: pass|provisional|fail, gates: [(이름, True/False/None, 설명)], fscore}"""
    gates = []
    bs = f.get("bs") or {}
    fy = f.get("fy") or []
    last = fy[-1] if fy else {}
    cur = f.get("currency")

    dr = bs.get("debt_ratio_pct")
    gates.append(("부채비율", None if dr is None else dr <= C.MAX_DEBT_RATIO_PCT,
                  "-" if dr is None else f"{dr:.0f}% (기준 ≤{C.MAX_DEBT_RATIO_PCT}%)"))

    qk, cr = bs.get("quick_pct"), bs.get("current_ratio")
    min_cr = C.US_MIN_CURRENT_RATIO if cur == "USD" else C.MIN_CURRENT_RATIO_ALT
    parts, oks = [], []
    if qk is not None:
        parts.append(f"당좌비율 {qk:.0f}%(≥{C.KR_MIN_QUICK_RATIO_PCT}%)")
        oks.append(qk >= C.KR_MIN_QUICK_RATIO_PCT)
    if cr is not None:
        parts.append(f"유동비율 {cr:.2f}배(≥{min_cr})")
        oks.append(cr >= min_cr)
    gates.append(("단기 지급능력", (any(oks) if oks else None), " 또는 ".join(parts) if parts else "-"))

    op_last, op_ttm = last.get("op"), m.get("ttm_op")
    prof_ok = None
    if op_last is not None and op_ttm is not None:
        prof_ok = op_last > 0 and op_ttm > 0 and m["loss_years"] <= C.MAX_LOSS_YEARS_IN_3
    elif op_last is not None:
        prof_ok = False if op_last <= 0 else None
    gates.append(("영업이익 흑자", prof_ok,
                  f"최근 연간 {money(op_last, cur)} · 최근 4분기 {money(op_ttm, cur)} · 3년 중 적자 {m['loss_years']}년"))

    ocf = last.get("ocf")
    gates.append(("영업현금흐름", None if ocf is None else ocf > 0,
                  "미확인" if ocf is None else f"{money(ocf, cur)}"))

    # 이자 부담: 순현금이면 통과, 아니면 이자보상배율
    cash, debt = bs.get("cash"), bs.get("debt")
    intr = last.get("interest")
    rev_last = last.get("revenue")
    if debt is not None and cash is not None and cash >= debt:
        gates.append(("이자 부담", True, "순현금(현금 ≥ 차입금)"))
    elif intr is not None and op_last is not None:
        if rev_last and intr < rev_last * 0.005:
            gates.append(("이자 부담", True, "이자비용 미미(매출의 0.5% 미만)"))
        else:
            cov = op_last / intr if intr > 0 else None
            src = last.get("interest_src")
            gates.append(("이자 부담", None if cov is None else cov >= C.MIN_INTEREST_COVERAGE,
                          "-" if cov is None else f"이자보상배율 {cov:.1f}배 (기준 ≥{C.MIN_INTEREST_COVERAGE:.0f})"
                          + (f" · {src} 기준" if src and src != "이자비용" else "")))
    elif debt is not None and debt == 0:
        gates.append(("이자 부담", True, "차입금 없음"))
    elif debt is not None and bs.get("assets") and debt / bs["assets"] < 0.05:
        gates.append(("이자 부담", True, "차입금이 자산의 5% 미만"))
    elif debt is None and intr is None and cur == "USD":
        gates.append(("이자 부담", True, "차입금·이자비용 공시 없음(무차입 추정)"))
    else:
        gates.append(("이자 부담", None, "미확인"))

    sn, sp = f.get("shares_now"), f.get("shares_prev")
    sg = (sn / sp - 1) if (sn and sp) else None
    gates.append(("주식수 희석", None if sg is None else sg <= C.MAX_SHARE_GROWTH,
                  "-" if sg is None else f"1년 {sg * 100:+.1f}% (기준 ≤{C.MAX_SHARE_GROWTH * 100:.0f}%)"))

    fs, n_eval, fs_items = fscore(f)
    if fs is None or n_eval < 6:
        gates.append(("F-점수", None, f"평가 항목 부족({n_eval}/9)"))
    else:
        gates.append(("F-점수", fs >= C.MIN_FSCORE, f"{fs:.1f}/9 (평가 {n_eval}항목, 기준 ≥{C.MIN_FSCORE})"))

    vals = [g[1] for g in gates]
    if any(v is False for v in vals):
        status = "fail"
    elif all(v is True for v in vals):
        status = "pass"
    else:
        status = "provisional"
    return {"status": status, "gates": gates, "fscore": fs, "fscore_items": fs_items,
            "fscore_n": n_eval, "share_growth": sg}


# ── A. 숨은 성장주 ─────────────────────────────────────────────────────────
def track_a(m, extra=None):
    """반환 (해당 여부, 점수, 탈락 사유 목록)."""
    extra = extra or {}
    why_not = []
    cap = C.A_MAX_MCAP_KRW if m.get("currency") == "KRW" else C.A_MAX_MCAP_USD
    small = C.SMALL_MCAP_KRW if m.get("currency") == "KRW" else C.SMALL_MCAP_USD
    if m.get("mcap") and m["mcap"] > cap:
        why_not.append(f"시총 {money(m['mcap'], m.get('currency'))} — 이미 큰 회사(A는 {money(cap, m.get('currency'))} 이하)")
    rev_g = m["rev_g"] if m["rev_g"] is not None else m["rev_g_fy"]
    if rev_g is None or rev_g < C.A_MIN_REV_GROWTH:
        why_not.append(f"매출 증가율 {pct(rev_g)} < {C.A_MIN_REV_GROWTH * 100:.0f}%")
    op_ok = (m["op_g"] is not None and m["op_g"] >= C.A_MIN_OP_GROWTH) or \
            (m["op_turnaround"] and (m["op_margin_ttm"] or 0) >= 0.05)
    if not op_ok:
        why_not.append(f"영업이익 증가율 {pct(m['op_g'])} < {C.A_MIN_OP_GROWTH * 100:.0f}%")
    if m["mcap_to_op"] is None or m["mcap_to_op"] > C.A_MAX_MCAP_TO_OP:
        why_not.append(f"시총/영업이익 {_x(m['mcap_to_op'])} > {C.A_MAX_MCAP_TO_OP:.0f}배")
    if m["peg"] is not None and m["peg"] > C.A_MAX_PEG:
        why_not.append(f"PEG {m['peg']:.2f} > {C.A_MAX_PEG}")
    if m.get("ret_1y") is not None and m["ret_1y"] > C.A_MAX_1Y_PRICE_CHG:
        why_not.append(f"1년 주가 변동 {pct(m['ret_1y'])} — 이미 많이 오름")
    if C.A_EXCLUDE_CYCLICAL and extra.get("cyclical"):
        why_not.append("경기순환 업종(원자재·해운 등) — 이익 증가가 업황 덕일 수 있어 성장주에서 제외")
    score = (
        lin(rev_g, 0.10, 0.50, 15) + lin(m["op_g"] if m["op_g"] is not None else (0.5 if m["op_turnaround"] else None), 0.10, 0.80, 15)
        + (5 if (m["rev_g_fy"] or 0) >= 0.10 and (m["rev_g_fy_prev"] or 0) >= 0.10 else 0)
        + lin(m["fwd_op_g"] if m["fwd_op_g"] is not None else m.get("fwd_eps_g"), 0.05, 0.40, 5)
        + lin(m["mcap_to_op"], C.A_MAX_MCAP_TO_OP, 8, 15) + lin(m["peg"], C.A_MAX_PEG, 0.4, 15)
        + lin(m["roe_last"], 0.05, 0.25, 8)
        + lin((m["op_margin_ttm"] or 0) - (m["op_margin_fy_prev"] or 0) if m["op_margin_ttm"] is not None and m["op_margin_fy_prev"] is not None else None, -0.02, 0.05, 7)
        + (3 if extra.get("uncovered") else 0) + (2 if (m.get("mcap") or 0) <= small else 0)   # 아직 덜 알려짐 가점
    )
    return (not why_not), score, why_not


# ── B. 일시적 저평가 우량주 ───────────────────────────────────────────────
def track_b(m):
    why_not = []
    if m["loss_years"] > 0 or len([o for o in m["op_list"] if o is not None]) < 3:
        why_not.append("최근 3년 연속 영업흑자 아님")
    if m["roe_avg3"] is None or m["roe_avg3"] < C.B_MIN_AVG_ROE:
        why_not.append(f"3년 평균 ROE {pct(m['roe_avg3'])} < {C.B_MIN_AVG_ROE * 100:.0f}%")
    dd = m.get("drawdown_3y")
    if dd is None or dd < C.B_MIN_DRAWDOWN:
        why_not.append(f"3년 고점 대비 하락 {'-' if dd is None else f'{dd * 100:.0f}%'} < {C.B_MIN_DRAWDOWN * 100:.0f}%")
    if m["op_keep"] is None or m["op_keep"] < C.B_MIN_OP_KEEP:
        why_not.append(f"최근 4분기 영업이익이 3년 평균의 {'-' if m['op_keep'] is None else f'{m['op_keep'] * 100:.0f}%'} (기준 ≥{C.B_MIN_OP_KEEP * 100:.0f}%)")
    if m["mcap_to_op"] is None or m["mcap_to_op"] > C.B_MAX_MCAP_TO_OP:
        why_not.append(f"시총/영업이익 {_x(m['mcap_to_op'])} > {C.B_MAX_MCAP_TO_OP:.0f}배")
    hist_discount = lin(m["per_vs_hist"], 1.0, 0.5, 8) if m["per_vs_hist"] is not None else lin(m["fcf_yield"], 0.03, 0.10, 8)
    recov = 0.0
    if (m["op_g"] is not None and m["op_g"] > 0) or m["op_turnaround"]:
        recov += 5
    if m["fwd_op_g"] is not None and m["fwd_op_g"] > 0:
        recov += 5
    elif m.get("fwd_eps_g") is not None and m["fwd_eps_g"] > 0:
        recov += 5
    elif m["q_op_g"] is not None and m["q_op_g"] > 0:
        recov += 5
    score = (
        lin(m["roe_avg3"], 0.08, 0.25, 12) + lin(m["op_margin_avg3"], 0.05, 0.25, 10) + lin(m["op_stability"], 0.3, 0.8, 8)
        + lin(dd, 0.35, 0.70, 15) + lin(m["mcap_to_op"], C.B_MAX_MCAP_TO_OP, 5, 12) + hist_discount
        + lin(m["op_keep"], 0.5, 1.2, 10) + recov
        + (3 if (m.get("from_lo60") or 0) >= 0.05 else 0) + (2 if m.get("ma20_rising") else 0)
    )
    return (not why_not), score, why_not


def health_points(f, m, h):
    dr = (f.get("bs") or {}).get("debt_ratio_pct")
    fs = h.get("fscore")
    return lin(dr, C.MAX_DEBT_RATIO_PCT, 20, 5) + lin(fs, C.MIN_FSCORE, 9, 5)


def _x(v):
    return "-" if v is None else f"{v:.1f}배"


# ── 이유·주의점(사람이 읽는 문장) ─────────────────────────────────────────
def reasons(track, f, m, h, extra):
    cur = f.get("currency")
    out = []
    lab = m.get("recent_label") or "최근"
    if track == "A":
        out.append(f"매출 {pct(m['rev_g'] if m['rev_g'] is not None else m['rev_g_fy'])} · 영업이익 "
                   f"{'흑자전환' if m['op_turnaround'] else pct(m['op_g'])} ({lab} 전년 대비)")
        if m["fwd_op_g"] is not None:
            out.append(f"컨센서스 {m['fwd_label']} 영업이익 {pct(m['fwd_op_g'])} 예상")
        if m.get("fwd_eps_g") is not None:
            out.append(f"애널리스트 {m['fwd_eps_label']} EPS {pct(m['fwd_eps_g'])} 예상"
                       + (f" (선행 PER {m['fwd_pe']:.1f}배)" if m.get("fwd_pe") else ""))
        out.append(f"시총/영업이익 {_x(m['mcap_to_op'])}" + (f" · PEG {m['peg']:.2f}" if m["peg"] else ""))
        if m["op_margin_ttm"] is not None and m["op_margin_fy_prev"] is not None:
            out.append(f"영업이익률 {m['op_margin_fy_prev'] * 100:.1f}% → {m['op_margin_ttm'] * 100:.1f}%")
    else:
        out.append(f"3년 고점 대비 {m['drawdown_3y'] * 100:.0f}% 하락 · 3년 평균 ROE {m['roe_avg3'] * 100:.0f}%")
        out.append(f"최근 4분기 영업이익이 3년 평균의 {m['op_keep'] * 100:.0f}% 유지")
        out.append(f"시총/영업이익 {_x(m['mcap_to_op'])}" +
                   (f" · PER 자기 평균의 {m['per_vs_hist'] * 100:.0f}%" if m["per_vs_hist"] else "") +
                   (f" · FCF/시총 {m['fcf_yield'] * 100:.1f}%" if m["fcf_yield"] is not None and cur == "USD" else ""))
    bs = f.get("bs") or {}
    dr = bs.get("debt_ratio_pct")
    liq_s = ""
    if bs.get("current_ratio") is not None:
        liq_s = f" · 유동비율 {bs['current_ratio']:.1f}배"
    elif bs.get("quick_pct") is not None:
        liq_s = f" · 당좌비율 {bs['quick_pct']:.0f}%"
    if bs.get("cash") is not None and bs.get("debt") is not None and bs["cash"] >= bs["debt"]:
        liq_s += " · 순현금"
    # 부채비율을 확인하지 못한 종목(잠정 후보)은 그 항목을 적지 않는다. '미확인'은 주의 문구(risks)에 남는다
    sound = ((f"부채비율 {dr:.0f}%" if dr is not None else "") + liq_s
             + (f" · F-점수 {h['fscore']:.0f}/9" if h.get("fscore") is not None else "")).removeprefix(" · ")
    if sound:
        out.append(sound)
    if extra.get("hidden_note"):
        out.append(extra["hidden_note"])
    return out


def risks(track, f, m, h, extra):
    out = []
    for name, ok, desc in h["gates"]:
        if ok is None:
            out.append(f"{name} 미확인" if desc in ("-", "미확인", "") else f"{name} 미확인({desc})")
    if h.get("fscore") is not None and h["fscore"] < 5:
        out.append(f"F-점수 {h['fscore']:.1f}/9 — 작년보다 재무 지표가 나빠진 항목이 많음")
    if m.get("dollar_vol_20") is not None and extra.get("low_liquidity"):
        out.append("거래대금이 적어 매매 시 가격 영향이 클 수 있음")
    if m["ttm_ni"] is not None and m["ttm_op"] and m["ttm_op"] > 0 and m["ttm_ni"] > m["ttm_op"] * 1.5:
        out.append("순이익이 영업이익보다 훨씬 큼 — 일회성 이익 가능성")
    if m["q_op_g"] is not None and m["q_op_g"] < -0.1:
        out.append(f"최근 분기 영업이익 전년 대비 {pct(m['q_op_g'])}")
    if track == "A":
        if m.get("above_ma200") is False:
            out.append("주가가 200일선 아래 — 시장이 아직 반응하지 않았거나 하락 추세")
        if m.get("ret_1y") is not None and m["ret_1y"] > 1.0:
            out.append(f"최근 1년 주가 변동 {pct(m['ret_1y'])} — 기대가 이미 일부 반영")
        if m["peg"] is None:
            out.append("PEG 계산 불가(성장률 기준 없음)")
    else:
        if extra.get("cyclical"):
            out.append("경기순환 업종(원자재·해운 등) — 하락이 업황 사이클 때문이면 이익이 더 줄 수 있음")
        if m.get("from_lo60") is not None and m["from_lo60"] < 0.03:
            out.append("최근 60일 최저가 근처 — 하락이 끝났다는 신호는 아직 없음")
        if m["fwd_op_g"] is not None and m["fwd_op_g"] < 0:
            out.append(f"컨센서스는 올해 영업이익 {pct(m['fwd_op_g'])} 예상")
        if m.get("fwd_eps_g") is not None and m["fwd_eps_g"] < 0:
            out.append(f"애널리스트는 {m['fwd_eps_label']} EPS {pct(m['fwd_eps_g'])} 예상")
    if m.get("history_years") is not None and m["history_years"] < 2.5:
        out.append(f"상장 이력 짧음(약 {m['history_years']}년)")
    return out
