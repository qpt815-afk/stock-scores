# -*- coding: utf-8 -*-
"""미국: 나스닥 전 종목 목록 + SEC EDGAR XBRL(공식 공시 재무).

흐름
1) frames API(개념 하나 × 기간 하나 = 전 회사)로 CIK 단위 1차 거름(가볍다)
2) 통과한 CIK 만 submissions 로 티커·업종(SIC) 확인 → 나스닥 목록과 티커로 합침
3) 합쳐진 회사만 companyfacts 를 받아 정확한 연간·분기·TTM·재무상태를 계산
companyfacts 의 각 값에는 제출일(filed)이 있어, asof 를 주면 그날까지 공시된 값만 쓴다(백테스트용).
"""
import datetime as dt
import re

from . import net

FRAMES = "https://data.sec.gov/api/xbrl/frames/{tax}/{tag}/{unit}/{per}.json"
SUBM = "https://data.sec.gov/submissions/CIK{cik:010d}.json"
FACTS = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"
NASDAQ = "https://api.nasdaq.com/api/screener/stocks"

# ── 태그(앞쪽이 우선) ──────────────────────────────────────────────────────
DUR_TAGS = {
    "revenue": ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax",
                "RevenueFromContractWithCustomerIncludingAssessedTax", "SalesRevenueNet",
                "SalesRevenueGoodsNet", "SalesRevenueServicesNet"],
    "op": ["OperatingIncomeLoss"],
    "ni": ["NetIncomeLoss", "ProfitLoss", "NetIncomeLossAvailableToCommonStockholdersBasic"],
    "ocf": ["NetCashProvidedByUsedInOperatingActivities",
            "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"],
    "capex": ["PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets"],
    "gp": ["GrossProfit"],
    "cogs": ["CostOfRevenue", "CostOfGoodsAndServicesSold", "CostOfGoodsSold"],
    "interest": ["InterestExpense", "InterestExpenseNonoperating", "InterestExpenseDebt",
                 "InterestAndDebtExpense", "InterestExpenseOperating", "InterestPaidNet"],
    "wshares": ["WeightedAverageNumberOfDilutedSharesOutstanding"],
    # 영업이익 태그가 없는 회사용 대체: 매출−총비용, 또는 세전이익+이자비용
    "costs": ["CostsAndExpenses"],
    "pretax": ["IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
               "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments",
               "IncomeLossFromContinuingOperationsBeforeIncomeTaxesDomestic"],
}
INST_TAGS = {
    "assets": ["Assets"],
    "liabilities": ["Liabilities"],
    "equity": ["StockholdersEquity"],
    "equity_total": ["StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
                     "StockholdersEquity"],
    "ca": ["AssetsCurrent"],
    "cl": ["LiabilitiesCurrent"],
    "cash": ["CashAndCashEquivalentsAtCarryingValue",
             "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents", "Cash"],
    "sti": ["ShortTermInvestments", "MarketableSecuritiesCurrent", "AvailableForSaleSecuritiesDebtSecuritiesCurrent"],
    "ltd_total": ["LongTermDebt", "LongTermDebtAndCapitalLeaseObligations"],
    "ltd_nc": ["LongTermDebtNoncurrent", "LongTermDebtAndCapitalLeaseObligationsNoncurrent",
               "LongTermNotesPayable", "ConvertibleNotesPayable", "ConvertibleDebtNoncurrent", "SeniorNotes"],
    "ltd_c": ["LongTermDebtCurrent", "LongTermDebtAndCapitalLeaseObligationsCurrent", "ConvertibleNotesPayableCurrent"],
    "stb": ["ShortTermBorrowings", "CommercialPaper", "LinesOfCreditCurrent", "NotesPayableCurrent"],
}
UNIT_FOR = {"wshares": "shares"}


def _d(s):
    return dt.date.fromisoformat(s[:10])


def _days(s, e):
    return (_d(e) - _d(s)).days


# ── companyfacts 파싱(순수 함수) ────────────────────────────────────────────
def _proxy_form(form):
    """위임장·정보서(DEF 14A, PRE 14A, DEFM14C 등). '보수 대비 성과' 표의 순이익이 천·백만 단위로 잘못
    태깅된 경우가 있고, 10-K 보다 늦게 제출돼 '최신 제출값'으로 뽑히므로 재무 수치에서 뺀다."""
    form = (form or "").upper()
    return "14A" in form or "14C" in form


def collect(tax, tags, unit="USD"):
    """여러 태그의 사실을 (tag 우선순위, fact) 목록으로."""
    out = []
    for pri, tag in enumerate(tags):
        node = (tax or {}).get(tag)
        if not node:
            continue
        for f in (node.get("units") or {}).get(unit, []):
            if f.get("val") is None or _proxy_form(f.get("form")):
                continue
            out.append((pri, f))
    return out


def durations(items, asof=None):
    """(start,end) → val. 같은 기간은 우선 태그, 그다음 최신 제출값. asof 이후 제출분은 무시."""
    best = {}
    for pri, f in items:
        if "start" not in f:
            continue
        if asof and f.get("filed", "9999") > asof:
            continue
        k = (f["start"], f["end"])
        cand = (pri, _neg_date(f.get("filed", "")), f["val"])
        if k not in best or cand < best[k]:
            best[k] = cand
    return {k: v[2] for k, v in best.items()}


def instants(items, asof=None):
    best = {}
    for pri, f in items:
        if "start" in f:
            continue
        if asof and f.get("filed", "9999") > asof:
            continue
        k = f["end"]
        cand = (pri, _neg_date(f.get("filed", "")), f["val"])
        if k not in best or cand < best[k]:
            best[k] = cand
    return {k: v[2] for k, v in best.items()}


def _neg_date(s):
    """최신 제출이 먼저 오도록 정렬 키(문자열 날짜를 음수화)."""
    try:
        return -_d(s).toordinal()
    except ValueError:
        return 0


def quarterize(dur):
    """기간 값 → 분기 단독값 {end: val}. 3개월 값이 없으면 누적값 차이(6M−3M, 9M−6M, FY−9M)로 만든다."""
    q = {}
    by_start = {}
    for (s, e), v in dur.items():
        n = _days(s, e)
        if 80 <= n <= 100:
            q.setdefault(e, v)
        if 80 <= n <= 380:
            by_start.setdefault(s, []).append((n, e, v))
    for s, lst in by_start.items():
        lst.sort()
        for (n1, e1, v1), (n2, e2, v2) in zip(lst, lst[1:]):
            if 80 <= n2 - n1 <= 100 and e2 not in q:
                q[e2] = v2 - v1
    return q


def fy_values(dur):
    """연간(350~380일) 값 {end: val}."""
    out = {}
    for (s, e), v in dur.items():
        if 350 <= _days(s, e) <= 380:
            out[e] = v
    return out


def _near(inst, end, tol=10):
    if not inst:
        return None
    if end in inst:
        return inst[end]
    de = _d(end)
    best = None
    for k, v in inst.items():
        dd = abs((_d(k) - de).days)
        if dd <= tol and (best is None or dd < best[0]):
            best = (dd, v)
    return best[1] if best else None


def _latest(inst, asof_date=None):
    if not inst:
        return None, None
    k = max(inst)
    return k, inst[k]


def _ttm(qmap, end):
    """end 로 끝나는 4개 분기 합. 분기 간격이 맞지 않으면 None."""
    if end not in qmap:
        return None
    ends = sorted(e for e in qmap if _d(e) <= _d(end))
    if len(ends) < 4:
        return None
    last4 = ends[-4:]
    if last4[-1] != end:
        return None
    for a, b in zip(last4, last4[1:]):
        if not (75 <= (_d(b) - _d(a)).days <= 105):
            return None
    return sum(qmap[e] for e in last4)


def _year_before(keys, end, tol=25):
    target = _d(end) - dt.timedelta(days=365)
    best = None
    for k in keys:
        dd = abs((_d(k) - target).days)
        if dd <= tol and (best is None or dd < best[0]):
            best = (dd, k)
    return best[1] if best else None


def normalize(facts_json, asof=None):
    """companyfacts → 공통 재무 구조(금액 USD).

    반환 dict:
      fy: [{end, revenue, op, ni, ocf, capex, gp, interest, assets, liabilities, equity, ca, cl, ltd, shares}] 오래된→최신(최대 4)
      q:  [{end, revenue, op, ni}] 최신 8개
      recent: {label, revenue, revenue_prev, op, op_prev, ni, ni_prev}  (TTM vs 1년 전 TTM)
      bs: 최신 재무상태 {end, assets, liabilities, equity, ca, cl, cash, debt, ...}
      shares_now, shares_prev
    """
    facts = (facts_json or {}).get("facts") or {}
    usg = facts.get("us-gaap") or {}
    dei = facts.get("dei") or {}
    dur = {k: durations(collect(usg, t, UNIT_FOR.get(k, "USD")), asof) for k, t in DUR_TAGS.items()}
    dur["interest"] = {k: abs(v) for k, v in dur["interest"].items()}
    # 영업이익 보완: 같은 기간에 영업이익이 없으면 매출−총비용, 그것도 없으면 세전이익+이자비용
    op = dict(dur["op"])
    for k in set(dur["revenue"]) | set(dur["pretax"]):
        if k in op:
            continue
        if k in dur["revenue"] and k in dur["costs"]:
            op[k] = dur["revenue"][k] - dur["costs"][k]
        elif k in dur["pretax"]:
            op[k] = dur["pretax"][k] + dur["interest"].get(k, 0)
    dur["op"] = op
    inst = {k: instants(collect(usg, t), asof) for k, t in INST_TAGS.items()}
    sh = instants(collect(dei, ["EntityCommonStockSharesOutstanding"], "shares"), asof)

    fyv = {k: fy_values(v) for k, v in dur.items()}
    ends = sorted(set(fyv["revenue"]) | set(fyv["op"]) | set(fyv["ni"]))
    # 1년 간격이 아닌 겹치는 기간(결산월 변경 등)은 뒤의 것만 남긴다
    clean = []
    for e in ends:
        if clean and (_d(e) - _d(clean[-1])).days < 300:
            clean[-1] = e
        else:
            clean.append(e)
    fy = []
    for e in clean[-4:]:
        rec = {"end": e}
        for k in ("revenue", "op", "ni", "ocf", "capex", "gp", "cogs", "interest", "wshares"):
            rec[k] = fyv[k].get(e)
        if rec["gp"] is None and rec["revenue"] is not None and rec["cogs"] is not None:
            rec["gp"] = rec["revenue"] - rec["cogs"]
        for k in ("assets", "liabilities", "equity", "equity_total", "ca", "cl", "ltd_total", "ltd_nc"):
            rec[k] = _near(inst[k], e)
        if rec["equity"] is None:
            rec["equity"] = rec["equity_total"]
        fy.append(rec)

    qm = {k: quarterize(dur[k]) for k in ("revenue", "op", "ni")}
    qends = sorted(set(qm["revenue"]) | set(qm["op"]) | set(qm["ni"]))
    q = [{"end": e, "revenue": qm["revenue"].get(e), "op": qm["op"].get(e), "ni": qm["ni"].get(e)}
         for e in qends[-8:]]

    recent = None
    for e in reversed(qends):
        r_cur = {k: _ttm(qm[k], e) for k in ("revenue", "op", "ni")}
        if r_cur["revenue"] is None and r_cur["op"] is None:
            continue
        pe = _year_before(qends, e)
        r_prev = {k: (_ttm(qm[k], pe) if pe else None) for k in ("revenue", "op", "ni")}
        recent = {"label": "최근 4분기", "end": e,
                  "revenue": r_cur["revenue"], "revenue_prev": r_prev["revenue"],
                  "op": r_cur["op"], "op_prev": r_prev["op"],
                  "ni": r_cur["ni"], "ni_prev": r_prev["ni"]}
        break
    if recent is None and len(fy) >= 1:
        a, b = fy[-1], (fy[-2] if len(fy) >= 2 else {})
        recent = {"label": "최근 연간", "end": a["end"],
                  "revenue": a.get("revenue"), "revenue_prev": b.get("revenue"),
                  "op": a.get("op"), "op_prev": b.get("op"),
                  "ni": a.get("ni"), "ni_prev": b.get("ni")}
    # 최근 연간보다 오래된 TTM 이면 연간을 쓴다
    if recent and fy and _d(recent["end"]) < _d(fy[-1]["end"]):
        a, b = fy[-1], (fy[-2] if len(fy) >= 2 else {})
        recent = {"label": "최근 연간", "end": a["end"],
                  "revenue": a.get("revenue"), "revenue_prev": b.get("revenue"),
                  "op": a.get("op"), "op_prev": b.get("op"),
                  "ni": a.get("ni"), "ni_prev": b.get("ni")}

    bs_end, _ = _latest(inst["assets"])
    bs = {"end": bs_end}
    if bs_end:
        for k in inst:
            bs[k] = _near(inst[k], bs_end, tol=5)
        if bs.get("equity") is None:
            bs["equity"] = bs.get("equity_total")
    debt = None
    if bs_end:
        lt = bs.get("ltd_total")
        alt = None
        if bs.get("ltd_nc") is not None or bs.get("ltd_c") is not None:
            alt = (bs.get("ltd_nc") or 0) + (bs.get("ltd_c") or 0)
        cands = [x for x in (lt, alt) if x is not None]
        if cands:
            debt = max(cands)
        if bs.get("stb") is not None:
            debt = (debt or 0) + bs["stb"]
    bs["debt"] = debt

    sh_end, sh_now = _latest(sh)
    sh_prev = None
    if sh_end:
        pk = _year_before(list(sh), sh_end, tol=70)
        sh_prev = sh.get(pk) if pk else None
    if sh_now is None or sh_prev is None:
        ws = [r.get("wshares") for r in fy]
        if len(ws) >= 2 and ws[-1] and ws[-2]:
            sh_now, sh_prev = ws[-1], ws[-2]
    return {"fy": fy, "q": q, "recent": recent, "bs": bs,
            "shares_now": sh_now, "shares_prev": sh_prev, "currency": "USD"}


# ── 네트워크 ───────────────────────────────────────────────────────────────
def frame_map(tax, tag, unit, per):
    j = net.get_json(FRAMES.format(tax=tax, tag=tag, unit=unit, per=per), kind="frames", allow_404=True)
    out = {}
    for d in (j or {}).get("data", []):
        out[int(d["cik"])] = (d["val"], d.get("end"), d.get("entityName"))
    return out


def _quarter_instants(today, n=4, lag_days=40):
    """오늘 기준으로 공시가 나왔을 법한 최근 분기말 instant 기간들(최신 먼저)."""
    out = []
    y, q = today.year, (today.month - 1) // 3 + 1
    while len(out) < n:
        q -= 1
        if q == 0:
            y, q = y - 1, 4
        qe = dt.date(y, 3 * q, 1)
        qe = (qe.replace(day=28) + dt.timedelta(days=4))
        qe = qe - dt.timedelta(days=qe.day)
        if (today - qe).days >= lag_days:
            out.append(f"CY{y}Q{q}I")
    return out


def stage1(today=None, log=print):
    """frames 로 CIK 단위 1차 거름. 반환 {cik: {...}}"""
    today = today or dt.date.today()
    inst_pers = _quarter_instants(today)
    ann = [f"CY{today.year - 1}", f"CY{today.year - 2}"]

    def merged(tax, tags, unit, pers):
        res = {}
        for per in pers:
            for tag in tags:
                for cik, v in frame_map(tax, tag, unit, per).items():
                    res.setdefault(cik, v)
        return res

    assets = merged("us-gaap", ["Assets"], "USD", inst_pers)
    equity = merged("us-gaap", ["StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
                                "StockholdersEquity"], "USD", inst_pers)
    op = merged("us-gaap", ["OperatingIncomeLoss"], "USD", ann)
    ni = merged("us-gaap", ["NetIncomeLoss"], "USD", ann)
    ocf = merged("us-gaap", ["NetCashProvidedByUsedInOperatingActivities"], "USD", ann)
    rev = merged("us-gaap", DUR_TAGS["revenue"][:4], "USD", ann)
    log(f"  frames: assets {len(assets)}, equity {len(equity)}, op {len(op)}, ocf {len(ocf)}, rev {len(rev)}")
    out = {}
    for cik, (a, _, name) in assets.items():
        e = (equity.get(cik) or (None,))[0]
        if not e or e <= 0:
            continue
        if (a - e) / e > 1.5:          # 느슨한 부채비율 150%
            continue
        o = (op.get(cik) or (None,))[0]
        n = (ni.get(cik) or (None,))[0]
        if not ((o is not None and o > 0) or (o is None and n is not None and n > 0)):
            continue
        c = (ocf.get(cik) or (None,))[0]
        if c is not None and c <= 0:
            continue
        r = (rev.get(cik) or (None,))[0]
        if r is not None and r < 30e6:
            continue
        out[cik] = {"name": name}
    return out


def submissions(cik):
    j = net.get_json(SUBM.format(cik=cik), kind="submissions", allow_404=True) or {}
    return {
        "cik": cik, "name": j.get("name"), "tickers": j.get("tickers") or [],
        "exchanges": j.get("exchanges") or [], "sic": j.get("sic") or "",
        "sic_desc": j.get("sicDescription") or "", "fye": j.get("fiscalYearEnd"),
        "category": j.get("category"), "entity_type": j.get("entityType"),
    }


def companyfacts(cik):
    return net.get_json(FACTS.format(cik=cik), kind="companyfacts", allow_404=True, timeout=90)


def norm_ticker(t):
    return re.sub(r"[./]", "-", (t or "").upper().strip())


_NON_COMMON = re.compile(r"\b(warrants?|units?|rights?|preferred|depositary|notes?|debentures?|"
                         r"subordinated|trust preferred|%|when issued|beneficial interest)\b", re.I)
_NAME_TAIL = re.compile(r"[\s,]+(class [a-z]\s+)?((non[- ]?voting|subordinate voting)\s+)?"
                        r"(common stock|common shares|ordinary shares|shares)(\s*\(.*\))?\s*$", re.I)


def clean_name(name):
    """표시용 회사명: 'Deckers Outdoor Corporation Common Stock' → 'Deckers Outdoor Corporation'."""
    s = _NAME_TAIL.sub("", (name or "").strip())
    return s or (name or "")


def _f(s):
    try:
        return float(str(s).replace("$", "").replace(",", "").strip())
    except (ValueError, TypeError):
        return None


def _analyst_ok(j):
    """나스닥 애널리스트 응답이 정상인가. 이 API 는 오류도 HTTP 200 으로 주고 본문의 status.rCode 로 알린다.
    정상은 rCode 200 이다. 자료가 없는 종목은 data 가 null 이고 bCodeMessage 에 1002(No record found)가 온다.
    모양이 다른 본문(status 가 표가 아닌 것, data 가 표가 아닌데 bCodeMessage 가 목록이 아니거나 그 안에 1002 인 표가 없는 것)도
    정상이 아니다. 목록에 섞인 표가 아닌 원소는 건너뛴다(1002 인 표가 하나라도 있으면 '자료 없음'이다). 예외를 내지 않는다:
    여기서 오류가 나면 요청 실패로 세어지지 않아 '연달아 실패'(net.FailStreak)에 들지 않는다."""
    status = j.get("status") if isinstance(j, dict) else None
    if not isinstance(status, dict) or status.get("rCode") != 200:
        return False
    if isinstance(j.get("data"), dict):
        return True
    notes = status.get("bCodeMessage")
    return isinstance(notes, list) and any(isinstance(m, dict) and m.get("code") == 1002 for m in notes)


def _analyst_json(url, streak):
    """애널리스트 자료 한 건. streak(net.FailStreak)를 주면 그만 묻기로 한 뒤로는 요청 없이 FetchError 를 낸다.
    오류 본문(HTTP 200 인데 정상 응답이 아닌 것), 빈 본문, 404 는 '자료 없음'으로 읽지 않고 요청 실패로 센다.
    캐시에도 남기지 않는다. 정상일 때 이 API 는 자료가 없는 종목에도 200 과 1002 를 준다."""
    def get():
        j = net.get_json(url, kind="nasdaq_fc", timeout=30, cache_if=_analyst_ok)
        if not _analyst_ok(j):
            raise net.FetchError(f"나스닥 애널리스트 응답이 정상이 아니다: {url} {str(j)[:200]}")
        return j
    return streak.call(get) if streak else get()


def analyst_forecast(sym, streak=None):
    """나스닥 애널리스트 연간 EPS 컨센서스. 반환 {fy0, eps0, fy1, eps1, n_est, up, down} 또는 None."""
    try:
        j = _analyst_json(f"https://api.nasdaq.com/api/analyst/{sym}/earnings-forecast", streak)
    except net.FetchError:
        return None
    rows = ((((j or {}).get("data") or {}).get("yearlyForecast")) or {}).get("rows") or []
    if not rows:
        return None
    r0 = rows[0]
    r1 = rows[1] if len(rows) > 1 else {}
    return {"fy0": r0.get("fiscalEnd"), "eps0": _f(r0.get("consensusEPSForecast")),
            "fy1": r1.get("fiscalEnd"), "eps1": _f(r1.get("consensusEPSForecast")),
            "n_est": int(_f(r0.get("noOfEstimates")) or 0),
            "up": int(_f(r0.get("up")) or 0), "down": int(_f(r0.get("down")) or 0)}


def analyst_coverage(sym, streak=None):
    """의견을 낸 애널리스트 수(매수+보유+매도)와 평균 목표가. 데이터가 없으면 n=0, 요청 실패면 None."""
    try:
        j = _analyst_json(f"https://api.nasdaq.com/api/analyst/{sym}/targetprice", streak)
    except net.FetchError:
        return None
    co = ((j or {}).get("data") or {}).get("consensusOverview") or {}
    n = sum(int(_f(co.get(k)) or 0) for k in ("buy", "hold", "sell"))
    return {"n": n, "target": _f(co.get("priceTarget"))}


NASDAQ_MIN_ROWS = 3000   # 정상 목록은 7천 개 안팎이다. 이보다 훨씬 적으면 오류 응답이거나 잘린 목록이다


def _nasdaq_rows(j):
    return ((j or {}).get("data") or {}).get("rows") or []


def fetch_nasdaq_list():
    j = net.get_json(NASDAQ, params={"tableonly": "true", "download": "true"}, kind="nasdaq_list",
                     timeout=90, cache_if=lambda d: len(_nasdaq_rows(d)) >= NASDAQ_MIN_ROWS)
    rows = _nasdaq_rows(j)
    if len(rows) < NASDAQ_MIN_ROWS:
        # 이 API 는 오류일 때도 HTTP 200 에 표 없는 본문을 준다. 빈 목록으로 끝까지 돌면 '통과 종목 없음'이 공개되므로
        # 수집 실패로 알린다(run.main 이 지난 목록을 그대로 둔다). 이런 응답은 캐시에도 남기지 않는다.
        raise net.FetchError(f"나스닥 종목 목록이 {len(rows)}개뿐이다(정상은 수천 개): {str(j)[:200]}")
    out = []
    for r in rows:
        sym = (r.get("symbol") or "").strip()
        name = r.get("name") or ""
        row = {"market": "us", "ticker": sym, "name": name, "price": _f(r.get("lastsale")),
               "mcap": _f(r.get("marketCap")), "volume": _f(r.get("volume")),
               "sector": r.get("sector") or "", "industry": r.get("industry") or "",
               "country": r.get("country") or "", "ipo_year": r.get("ipoyear") or ""}
        reason = None
        if not sym or "^" in sym or " " in sym:
            reason = "기타 증권"
        elif _NON_COMMON.search(name):
            reason = "보통주 아님"
        row["excluded_reason"] = reason
        out.append(row)
    return out
