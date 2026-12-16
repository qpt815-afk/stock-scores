# -*- coding: utf-8 -*-
"""순수 함수 단위 테스트: 기간 계산, SEC 파싱, 재무 관문, A/B 판정."""
import copy

from screener import normalize, periods, rules, us_sec


# ── 기간(한국 네이버 분기) ────────────────────────────────────────────────
def _q(end, rev, op=None):
    return {"end": end, "revenue": rev, "op": op if op is not None else rev / 10, "est": False}


FY = [{"end": "2024-12", "revenue": 400.0, "op": 40.0, "est": False},
      {"end": "2025-12", "revenue": 500.0, "op": 50.0, "est": False}]
Q = [_q("2025-09", 120), _q("2025-12", 140), _q("2026-03", 150), _q("2026-06", 160), _q("2026-09", 170)]


def test_ytd_uses_fy_minus_q4_when_prior_quarters_missing():
    cur, prev, months = periods.ytd(FY, Q, "revenue")
    assert months == 9
    assert cur == 150 + 160 + 170
    assert prev == 500 - 140          # 2025 연간 − 2025-12 분기 = 2025 1~3분기


def test_ytd_same_quarters_when_available():
    q = [_q("2025-03", 100), _q("2025-06", 110), _q("2025-09", 120), _q("2025-12", 170), _q("2026-03", 130),
         _q("2026-06", 140)]
    cur, prev, months = periods.ytd(FY, q, "revenue")
    assert months == 6 and cur == 270 and prev == 210


def test_ytd_full_year_when_latest_quarter_is_fy_end():
    q = Q[:2]
    assert periods.ytd(FY, q, "revenue") == (500.0, 400.0, 12)


def test_ttm_requires_contiguous_quarters():
    assert periods.ttm(Q, "revenue") == 140 + 150 + 160 + 170
    broken = [Q[0], Q[1], Q[3], Q[4]]
    assert periods.ttm(broken, "revenue") is None


def test_latest_quarter_yoy():
    assert periods.latest_quarter_yoy(Q, "revenue") == (170, 120)


# ── SEC companyfacts 파싱 ────────────────────────────────────────────────
def _f(start, end, val, filed, fp="Q", form="10-Q"):
    d = {"end": end, "val": val, "filed": filed, "fp": fp, "form": form}
    if start:
        d["start"] = start
    return d


def facts_fixture():
    rev = [  # FY2024, 2025 분기·누적 혼합, Q4 는 연간−9개월로 유도돼야 함
        _f("2024-01-01", "2024-12-31", 1000, "2025-02-20", "FY", "10-K"),
        _f("2025-01-01", "2025-03-31", 300, "2025-05-01"),
        _f("2025-01-01", "2025-06-30", 620, "2025-08-01"),     # 6M 누적만 → Q2 = 320
        _f("2025-04-01", "2025-06-30", 320, "2025-08-01"),
        _f("2025-01-01", "2025-09-30", 960, "2025-11-01"),     # 9M → Q3 = 340
        _f("2025-01-01", "2025-12-31", 1320, "2026-02-20", "FY", "10-K"),  # Q4 = 360
        _f("2024-01-01", "2024-03-31", 230, "2024-05-01"),
        _f("2024-04-01", "2024-06-30", 240, "2024-08-01"),
        _f("2024-07-01", "2024-09-30", 250, "2024-11-01"),
        _f("2024-01-01", "2024-09-30", 720, "2024-11-01"),
        _f("2025-01-01", "2025-03-31", 305, "2026-05-01"),     # 나중에 정정된 값(최신 제출 우선)
    ]
    op = [_f(s, e, v // 10, fl, fp, fm) for s, e, v, fl, fp, fm in
          [(x.get("start"), x["end"], x["val"], x["filed"], x["fp"], x["form"]) for x in rev]]
    bs = lambda tag_vals: [_f(None, e, v, fl, "FY", "10-K") for e, v, fl in tag_vals]
    return {"facts": {"us-gaap": {
        "Revenues": {"units": {"USD": rev}},
        "OperatingIncomeLoss": {"units": {"USD": op}},
        "NetIncomeLoss": {"units": {"USD": [dict(x, val=x["val"] * 0.8) for x in op]}},
        "NetCashProvidedByUsedInOperatingActivities": {"units": {"USD": [
            _f("2024-01-01", "2024-12-31", 90, "2025-02-20", "FY", "10-K"),
            _f("2025-01-01", "2025-12-31", 140, "2026-02-20", "FY", "10-K")]}},
        "Assets": {"units": {"USD": bs([("2024-12-31", 2000, "2025-02-20"), ("2025-12-31", 2300, "2026-02-20")])}},
        "Liabilities": {"units": {"USD": bs([("2024-12-31", 800, "2025-02-20"), ("2025-12-31", 700, "2026-02-20")])}},
        "StockholdersEquity": {"units": {"USD": bs([("2024-12-31", 1200, "2025-02-20"), ("2025-12-31", 1600, "2026-02-20")])}},
        "AssetsCurrent": {"units": {"USD": bs([("2025-12-31", 900, "2026-02-20")])}},
        "LiabilitiesCurrent": {"units": {"USD": bs([("2025-12-31", 300, "2026-02-20")])}},
    }, "dei": {"EntityCommonStockSharesOutstanding": {"units": {"shares": [
        _f(None, "2025-02-10", 100, "2025-02-20"), _f(None, "2026-02-10", 103, "2026-02-20")]}}}}}


def test_quarterize_derives_missing_quarters():
    dur = us_sec.durations(us_sec.collect(facts_fixture()["facts"]["us-gaap"], ["Revenues"]))
    q = us_sec.quarterize(dur)
    assert q["2025-03-31"] == 305          # 정정값
    assert q["2025-06-30"] == 320
    assert q["2025-09-30"] == 960 - 620
    assert q["2025-12-31"] == 1320 - 960
    assert q["2024-12-31"] == 1000 - 720


def test_normalize_ttm_and_balance_sheet():
    n = us_sec.normalize(facts_fixture())
    rc = n["recent"]
    assert rc["end"] == "2025-12-31"
    assert rc["revenue"] == 305 + 320 + 340 + 360
    assert rc["revenue_prev"] == 230 + 240 + 250 + 280
    assert n["bs"]["equity"] == 1600 and n["bs"]["liabilities"] == 700
    assert n["shares_now"] == 103 and n["shares_prev"] == 100
    assert [r["end"] for r in n["fy"]] == ["2024-12-31", "2025-12-31"]


def test_normalize_point_in_time_ignores_later_filings():
    n = us_sec.normalize(facts_fixture(), asof="2025-12-01")
    assert n["fy"][-1]["end"] == "2024-12-31"
    assert n["recent"]["end"] == "2025-09-30"
    assert n["recent"]["revenue"] == 300 + 320 + 340 + (1000 - 720)   # 정정 전 값 300


# ── 규칙 ─────────────────────────────────────────────────────────────────
def good_f():
    f = normalize.us_normalize(facts_fixture())
    return f


def test_health_pass_for_strong_company():
    f = good_f()
    m = rules.metrics(f, {"mcap": 5000}, None)
    h = rules.health(f, m)
    names = {g[0]: g[1] for g in h["gates"]}
    assert names["부채비율"] is True             # 700/1600 = 44%
    assert names["단기 지급능력"] is True          # 3.0배
    assert names["영업이익 흑자"] is True
    assert names["영업현금흐름"] is True
    assert h["status"] in ("pass", "provisional")


def test_health_fails_on_high_debt():
    f = good_f()
    f = copy.deepcopy(f)
    f["bs"]["debt_ratio_pct"] = 180
    m = rules.metrics(f, {"mcap": 5000}, None)
    assert rules.health(f, m)["status"] == "fail"


def test_health_fails_on_negative_ttm_op():
    f = copy.deepcopy(good_f())
    f["ttm"]["op"] = -5
    m = rules.metrics(f, {"mcap": 5000}, None)
    assert dict((g[0], g[1]) for g in rules.health(f, m)["gates"])["영업이익 흑자"] is False


def test_track_a_growth_and_valuation():
    f = good_f()
    m = rules.metrics(f, {"mcap": 1500}, {"ret_1y": 0.3, "above_ma200": True, "drawdown_3y": 0.1})
    ok, score, why = rules.track_a(m)
    # 매출 TTM +32.5%, 영업이익 +32.5%, 시총/영업이익 = 1500/132.5 ≈ 11.3
    assert ok, why
    assert score > 30
    m2 = rules.metrics(f, {"mcap": 9000}, None)    # 시총/영업이익 68배 → 탈락
    assert not rules.track_a(m2)[0]


def test_track_b_requires_drawdown_and_quality():
    f = good_f()
    m = rules.metrics(f, {"mcap": 1500}, {"drawdown_3y": 0.5, "from_lo60": 0.1})
    ok, score, why = rules.track_b(m)
    assert not ok and any("3년 연속" in w for w in why)    # 연간이 2개뿐 → 3년 연속 흑자 확인 불가


def test_kr_normalize_from_naver_shape():
    fin = {"annual": [
        {"key": "202312", "end": "2023-12", "est": False, "매출액": 300e8, "영업이익": 30e8, "지배주주순이익": 25e8,
         "ROE": 10.0, "부채비율": 50.0, "당좌비율": 150.0, "EPS": 2500.0, "PER": 12.0},
        {"key": "202412", "end": "2024-12", "est": False, "매출액": 400e8, "영업이익": 40e8, "지배주주순이익": 32e8,
         "ROE": 12.0, "부채비율": 45.0, "당좌비율": 160.0, "EPS": 3200.0, "PER": 11.0},
        {"key": "202512", "end": "2025-12", "est": False, "매출액": 500e8, "영업이익": 55e8, "지배주주순이익": 44e8,
         "ROE": 14.0, "부채비율": 40.0, "당좌비율": 170.0, "EPS": 4400.0, "PER": 10.0},
        {"key": "202612", "end": "2026-12", "est": True, "매출액": 650e8, "영업이익": 75e8, "지배주주순이익": None}],
        "quarter": [{"key": k.replace("-", ""), "end": k, "est": False, "매출액": v * 1e8, "영업이익": v * 0.12e8,
                     "지배주주순이익": v * 0.1e8, "부채비율": 38.0, "당좌비율": 180.0}
                    for k, v in [("2025-09", 120), ("2025-12", 140), ("2026-03", 150), ("2026-06", 160), ("2026-09", 170)]]}
    f = normalize.kr_normalize(fin, {"pbr": 1.2})
    assert f["recent"]["label"] == "올해 누적 9개월"
    assert abs(f["recent"]["revenue"] - 480e8) < 1 and abs(f["recent"]["revenue_prev"] - 360e8) < 1
    assert f["fy_est"]["end"] == "2026-12"
    assert f["bs"]["debt_ratio_pct"] == 38.0 and f["bs"]["quick_pct"] == 180.0
    m = rules.metrics(f, {"mcap": 600e8}, None)
    assert abs(m["fwd_op_g"] - (75 / 55 - 1)) < 1e-9
    assert abs(m["roe_avg3"] - 0.12) < 1e-9


# ── 백테스트 도우미 ──────────────────────────────────────────────────────
def test_split_factor_and_forward_return():
    import datetime as dt
    from screener import backtest_us, prices
    d0 = dt.date(2021, 1, 4)
    hist = [(d0 + dt.timedelta(days=i), 100.0 + i * 0.1, 50.0, 1000.0) for i in range(0, 800)]
    splits = [(dt.date(2022, 6, 1), 2.0), (dt.date(2020, 1, 1), 3.0)]
    assert prices.split_factor_after(splits, dt.date(2021, 6, 1)) == 2.0
    assert prices.split_factor_after(splits, dt.date(2019, 6, 1)) == 6.0
    r = backtest_us.fwd_return(hist, dt.date(2021, 2, 1), 365)
    start = 100.0 + 28 * 0.1
    end = 100.0 + (28 + 365) * 0.1
    assert abs(r - (end / start - 1)) < 1e-9
    assert backtest_us.fwd_return(hist, dt.date(2023, 1, 1), 365) is None   # 이력 끝 이후


# ── 업종 · 경기순환주 ────────────────────────────────────────────────────
def test_sector_mapping_and_cyclical():
    from screener import sectors
    assert sectors.us_sector("3674") == "반도체·전자부품"
    assert sectors.us_sector("7372") == "소프트웨어·IT 서비스"
    assert sectors.us_sector("", fallback="x") == "x"
    assert sectors.us_cyclical("1311") and sectors.us_cyclical("4412") and sectors.us_cyclical("3312")
    assert not sectors.us_cyclical("3674") and not sectors.us_cyclical(None)
    assert sectors.kr_cyclical("304") and not sectors.kr_cyclical("278")


def test_track_a_excludes_cyclical():
    f = good_f()
    m = rules.metrics(f, {"mcap": 1500}, {"ret_1y": 0.3, "above_ma200": True, "drawdown_3y": 0.1})
    assert rules.track_a(m, {})[0]
    ok, _, why = rules.track_a(m, {"cyclical": True})
    assert not ok and any("경기순환" in w for w in why)


def test_fix_kr_jumps_back_adjusts_unadjusted_bonus_issue():
    import datetime as dt
    from screener import prices
    d = dt.date(2025, 1, 1)
    # 1:1 무상증자 미반영: 10000 → 5100(−49%) 은 가격제한(±30%)을 넘으므로 기업행위로 본다
    raw = [(d + dt.timedelta(days=i), c, c, 100.0) for i, c in enumerate([9800, 10000, 5100, 5200])]
    fixed = prices.fix_kr_jumps(raw)
    assert abs(fixed[1][2] - 5100) < 1e-6 and abs(fixed[0][2] - 9800 * 0.51) < 1e-6
    assert abs(fixed[0][3] - 100 / 0.51) < 1e-6           # 거래량은 반대로 → 거래대금 유지
    assert fixed[2][2] == 5100 and fixed[3][2] == 5200      # 이후 구간은 그대로
    normal = [(d + dt.timedelta(days=i), c, c, 1.0) for i, c in enumerate([100, 129, 91])]   # 제한폭 안
    assert prices.fix_kr_jumps(normal) == normal


def test_sec_ignores_proxy_statement_values():
    # 위임장(DEF 14A)의 '보수 대비 성과' 표가 순이익을 천 단위로 잘못 태깅 — 10-K 보다 늦게 제출돼도 무시해야 한다
    def fact(val, filed, form, start="2024-01-01", end="2024-12-31"):
        return {"start": start, "end": end, "val": val, "filed": filed, "form": form}
    facts = {"facts": {"us-gaap": {
        "NetIncomeLoss": {"units": {"USD": [fact(78_522_000, "2025-02-27", "10-K"), fact(78_522, "2025-04-20", "DEF 14A")]}},
        "Revenues": {"units": {"USD": [fact(271_000_000, "2025-02-27", "10-K")]}},
        "OperatingIncomeLoss": {"units": {"USD": [fact(90_000_000, "2025-02-27", "10-K")]}},
    }}}
    n = us_sec.normalize(facts)
    assert n["fy"][-1]["ni"] == 78_522_000


def test_dart_interest_prefers_interest_paid_over_finance_costs():
    from screener import kr_dart
    items = [
        {"sj_div": "CIS", "account_id": "ifrs-full_FinanceCosts", "account_nm": "금융원가", "thstrm_amount": "16150015108"},
        {"sj_div": "CF", "account_id": "ifrs-full_InterestPaidClassifiedAsOperatingActivities",
         "account_nm": "이자의지급", "thstrm_amount": "-412638766"},
    ]
    assert kr_dart._interest(items, "thstrm_amount") == (412638766.0, "이자 지급액")
    only_fc = items[:1]
    assert kr_dart._interest(only_fc, "thstrm_amount") == (16150015108.0, "금융원가(보수적)")
    with_ie = items + [{"sj_div": "CIS", "account_id": "-", "account_nm": "이자비용", "thstrm_amount": "500000000"}]
    assert kr_dart._interest(with_ie, "thstrm_amount") == (500000000.0, "이자비용")


def test_dart_short_term_deposits_only_from_balance_sheet():
    from screener import kr_dart
    items = [
        {"sj_div": "CF", "account_id": "-", "account_nm": "단기금융상품", "thstrm_amount": "999"},
        {"sj_div": "BS", "account_id": "ifrs-full_ShorttermDepositsNotClassifiedAsCashEquivalents",
         "account_nm": "단기금융상품", "thstrm_amount": "27669146979"},
    ]
    assert kr_dart._pick(items, "sti", "thstrm_amount") == 27669146979.0


def _kr_f():
    return {"fy": [{"end": "2024-12", "revenue": 69.7e9, "op": 10.2e9},
                   {"end": "2025-12", "revenue": 100.3e9, "op": 17.7e9}],
            "bs": {"debt_ratio_pct": 19.0, "quick_pct": 300.0, "current_ratio": None,
                   "equity": None, "cash": None, "debt": None}}


def test_apply_dart_attaches_matching_years_and_counts_deposits_as_cash():
    f = _kr_f()
    dart = {"fy": {"2025-12": {"ocf": 18.6e9, "interest": 5e7, "interest_src": "이자 지급액",
                               "_check": {"revenue": 100314289873.0, "op": 17744519813.0}},
                   "2024-12": {"ocf": 4.7e9, "_check": {"revenue": 69664082922.0, "op": None}}},
            "bs": {"cash": 2.4e9, "sti": 27.7e9, "debt": 2.6e9, "ca": 56.4e9, "cl": 10.6e9}}
    normalize.apply_dart(f, dart)
    assert f["dart_mismatch"] is False
    assert f["fy"][-1]["ocf"] == 18.6e9 and f["fy"][-1]["interest_src"] == "이자 지급액"
    assert "_check" not in f["fy"][-1]
    assert f["bs"]["cash"] == 2.4e9 + 27.7e9
    assert abs(f["bs"]["current_ratio"] - 56.4 / 10.6) < 1e-9


def test_apply_dart_skips_when_statements_do_not_match_naver():
    # 네이버는 연결, DART 는 별도처럼 매출이 크게 다르면 붙이지 않는다
    f = _kr_f()
    dart = {"fy": {"2025-12": {"ocf": 1e9, "_check": {"revenue": 60e9, "op": 5e9}}},
            "bs": {"cash": 1e9, "debt": 0.0, "ca": 1.0, "cl": 1.0}}
    normalize.apply_dart(f, dart)
    assert f["dart_mismatch"] is True
    assert "ocf" not in f["fy"][-1]
    assert f["bs"]["cash"] is None and f["bs"]["current_ratio"] is None


def test_fetch_errors_hide_api_keys():
    from screener import net
    e = net.FetchError("재시도 소진: x (Max retries exceeded with url: /api/a.json?crtfc_key=abcdef0123456789&corp_code=1)")
    assert "abcdef0123456789" not in str(e) and "crtfc_key=***" in str(e)


# ── 한국 백테스트: DART 일괄다운로드 파일 → 색인 → 시점 재무 ──────────────────
_KR_HEAD = "재무제표종류\t종목코드\t회사명\t시장구분\t업종\t업종명\t결산월\t결산기준일\t보고서종류\t통화\t항목코드\t항목명\t"


def _kr_zip(folder, name, kind_rows, value_head, asof, report):
    """일괄다운로드 형식(탭 구분, cp949)의 가짜 zip. kind_rows: [(재무제표종류, 항목코드, 항목명, [금액...])]"""
    import zipfile
    lines = [_KR_HEAD + "\t".join(value_head) + "\t"]
    for kind, aid, nm, vals in kind_rows:
        lines.append("\t".join([kind, "[123450]", "가나전자", "코스닥시장상장법인", "264", "통신장비", "12", asof,
                                report, "KRW", aid, nm] + [f"{v:,}" if isinstance(v, (int, float)) else v for v in vals]) + "\t")
    with zipfile.ZipFile(folder / name, "w") as z:
        z.writestr(name.replace(".zip", "_연결.txt"), ("\r\n".join(lines) + "\r\n").encode("cp949"))


def _kr_bulk_files(folder):
    bs_c, pl_c, cf_c = ("재무상태표, 유동/비유동법-연결재무제표", "손익계산서, 기능별 분류 - 연결재무제표",
                        "현금흐름표, 간접법 - 연결재무제표")
    bs_o = "재무상태표, 유동/비유동법-별도재무제표"
    bs_c24, pl_c24 = "재무상태표, 유동/비유동법 - 연결", "손익계산서, 기능별 분류 - 연결"     # 2024년 이후 표기
    _kr_zip(folder, "2023_4Q_BS_20240101000000.zip", [
        (bs_c, "ifrs-full_Assets", "자산총계", [1000e8, 900e8, ""]),
        (bs_c, "ifrs-full_CurrentAssets", "유동자산", [600e8, 500e8, ""]),
        (bs_c, "ifrs-full_Inventories", "재고자산", [100e8, 90e8, ""]),
        (bs_c, "ifrs-full_CashAndCashEquivalents", "현금및현금성자산", [150e8, 120e8, ""]),
        (bs_c, "entity00123_udf_BS_1", "단기금융상품", [50e8, 40e8, ""]),
        (bs_c, "ifrs-full_CurrentLiabilities", "유동부채", [300e8, 280e8, ""]),
        (bs_c, "ifrs-full_ShorttermBorrowings", "단기차입금", [100e8, 80e8, ""]),
        (bs_c, "dart_LongTermBorrowingsGross", "장기차입금", [200e8, 220e8, ""]),
        (bs_c, "entity00123_udf_BS_2", "사채할인발행차금", [-5e8, -6e8, ""]),
        (bs_c, "ifrs-full_Liabilities", "부채총계", [400e8, 380e8, ""]),
        (bs_c, "ifrs-full_EquityAttributableToOwnersOfParent", "지배기업의 소유주에게 귀속되는 자본", [550e8, 480e8, ""]),
        (bs_c, "ifrs-full_Equity", "자본총계", [600e8, 520e8, ""]),
        (bs_c, "ifrs-full_IssuedCapital", "자본금", [50e8, 50e8, ""]),
        (bs_c, "ifrs-full_OtherReserves", "기타적립금", [1e8, 1e8, ""]),
        (bs_o, "ifrs-full_Assets", "자산총계", [700e8, 650e8, ""]),
    ], ["당기", "전기", "전전기"], "2023-12-31", "사업보고서")
    _kr_zip(folder, "2023_4Q_PL_20240101000000.zip", [
        (pl_c, "ifrs_Revenue", "매출액", [500e8, 400e8, ""]),             # 옛 파일의 접두어(ifrs_)
        (pl_c, "dart_OperatingIncomeLoss", "영업이익", [100e8, 80e8, ""]),
        (pl_c, "ifrs-full_ProfitLoss", "당기순이익", [70e8, 55e8, ""]),
        (pl_c, "ifrs-full_ProfitLossAttributableToOwnersOfParent", "지배기업의 소유주에게 귀속되는 당기순이익", [60e8, 50e8, ""]),
        (pl_c, "ifrs-full_BasicEarningsLossPerShare", "기본주당이익", [600, 500, ""]),
    ], ["당기", "전기", "전전기"], "2023-12-31", "사업보고서")
    _kr_zip(folder, "2023_4Q_CF_20240101000000.zip", [
        (cf_c, "ifrs-full_CashFlowsFromUsedInOperatingActivities", "영업활동현금흐름", [90e8, 70e8, ""]),
        (cf_c, "ifrs-full_PurchaseOfPropertyPlantAndEquipment", "유형자산의 취득", [-30e8, -25e8, ""]),
        (cf_c, "ifrs-full_InterestPaidClassifiedAsOperatingActivities", "이자의 지급", [-2e8, -2e8, ""]),
    ], ["당기", "전기", "전전기"], "2023-12-31", "사업보고서")
    _kr_zip(folder, "2024_2Q_BS_20240901000000.zip", [
        (bs_c24, "ifrs-full_Assets", "자산총계", [1100e8, 1000e8, ""]),
        (bs_c, "ifrs-full_CurrentAssets", "유동자산", [650e8, 600e8, ""]),
        (bs_c, "ifrs-full_CurrentLiabilities", "유동부채", [320e8, 300e8, ""]),
        (bs_c, "ifrs-full_CashAndCashEquivalents", "현금및현금성자산", [400e8, 150e8, ""]),
        (bs_c, "ifrs-full_ShorttermBorrowings", "단기차입금", [90e8, 100e8, ""]),
        (bs_c, "ifrs-full_Liabilities", "부채총계", [420e8, 400e8, ""]),
        (bs_c, "ifrs-full_Equity", "자본총계", [680e8, 600e8, ""]),
        (bs_c, "entity00123_udf_BS_9", "자본금", [55e8, 50e8, ""]),
    ], ["당기 반기말", "전기말", "전전기말"], "2024-06-30", "반기보고서")
    _kr_zip(folder, "2024_2Q_PL_20240901000000.zip", [
        (pl_c24, "ifrs-full_Revenue", "매출액", [180e8, 330e8, 110e8, 200e8, 500e8, 400e8]),
        (pl_c, "dart_OperatingIncomeLoss", "영업이익", [40e8, 75e8, 20e8, 40e8, 100e8, 80e8]),
        (pl_c, "ifrs-full_ProfitLossAttributableToOwnersOfParent", "지배기업의 소유주에게 귀속되는 당기순이익",
         [30e8, 55e8, 15e8, 28e8, 60e8, 50e8]),
        (pl_c, "ifrs-full_BasicEarningsLossPerShare", "기본주당이익", [300, 550, 150, 280, 600, 500]),
    ], ["당기 반기 3개월", "당기 반기 누적", "전기 반기 3개월", "전기 반기 누적", "전기", "전전기"], "2024-06-30", "반기보고서")
    _kr_zip(folder, "2024_2Q_CF_20240901000000.zip", [
        (cf_c, "ifrs-full_CashFlowsFromUsedInOperatingActivities", "영업활동현금흐름", [50e8, 30e8, 90e8, 70e8]),
    ], ["당기 반기", "전기 반기", "전기", "전전기"], "2024-06-30", "반기보고서")


def test_dart_bulk_value_columns():
    from screener.kr_dart_bulk import value_col
    assert [value_col(h, False) for h in ("당기", "전기", "전전기")] == ["cur", "prev", None]
    assert [value_col(h, True) for h in ("당기반기3개월", "당기반기누적", "전기반기3개월", "전기반기누적", "전기", "전전기")] == \
        ["cur3", "cur", "prev3", "prev", None, None]
    assert [value_col(h, True) for h in ("당기반기말", "전기말", "당기반기", "전기반기")] == ["cur", None, "cur", "prev"]


def test_dart_bulk_index_reads_consolidated_statements(tmp_path):
    from screener import kr_dart_bulk
    _kr_bulk_files(tmp_path)
    idx = kr_dart_bulk.build_index(tmp_path, tmp_path / "idx.json.gz", log=lambda *a: None)
    c = kr_dart_bulk.load_index(tmp_path / "idx.json.gz")["companies"]["123450"]
    assert idx["companies"]["123450"]["fye"] == "12" and c["name"] == "가나전자"
    r = c["R"]["2023"]
    assert r["fs"] == "CFS"                                      # 연결이 있으면 별도(자산 700억)는 쓰지 않는다
    assert r["cur"]["assets"] == 1000e8 and r["prev"]["assets"] == 900e8
    assert r["cur"]["sti"] == 50e8                               # 회사 고유 코드라도 계정명으로 찾는다
    assert r["cur"]["debt"] == 300e8                             # 단기+장기 차입금, 사채할인발행차금은 제외
    assert r["cur"]["eps"] == 600 and r["cur"]["ni_owner"] == 60e8 and r["cur"]["capex"] == 30e8
    assert r["cur"]["interest"] == 2e8 and r["cur"]["interest_src"] == "이자 지급액"
    h = c["H"]["2024"]
    assert h["cur"]["revenue"] == 330e8 and h["prev"]["revenue"] == 200e8      # 반기 누적
    assert h["cur3"]["revenue"] == 180e8 and h["prev3"]["revenue"] == 110e8    # 2분기 3개월
    assert h["cur"]["assets"] == 1100e8 and "assets" not in h.get("prev", {})  # 반기보고서의 '전기말'은 쓰지 않음
    assert h["cur"]["ocf"] == 50e8 and h["prev"]["ocf"] == 30e8


def test_backtest_kr_builds_point_in_time_financials(tmp_path):
    import datetime as dt
    from screener import backtest_kr, kr_dart_bulk
    from screener.run import evaluate
    _kr_bulk_files(tmp_path)
    kr_dart_bulk.build_index(tmp_path, tmp_path / "idx.json.gz", log=lambda *a: None)
    cd = kr_dart_bulk.load_index(tmp_path / "idx.json.gz")["companies"]["123450"]
    f = backtest_kr.build_f(cd, dt.date(2024, 10, 31), lambda t: 10000.0)
    assert [r["end"] for r in f["fy"]] == ["2022-12", "2023-12"]          # 직전 사업보고서의 전기·당기
    assert f["ttm"]["revenue"] == 500e8 - 200e8 + 330e8                   # 연간 − 전년 상반기 + 올해 상반기
    assert f["ttm"]["ni"] == 60e8 - 28e8 + 55e8                           # 지배주주순이익 기준
    assert f["recent"]["label"] == "올해 누적 6개월" and f["recent"]["revenue_prev"] == 200e8
    assert f["q_yoy"]["revenue"] == (180e8, 110e8)
    assert f["bs"]["cash"] == 400e8 and f["bs"]["debt"] == 90e8          # 재무상태는 반기말
    assert abs(f["bs"]["debt_ratio_pct"] - 420 / 680 * 100) < 1e-9
    assert f["shares_now"] == 60e8 / 600 and f["shares_prev"] == 50e8 / 500
    assert f["_mcap_shares"] == 55e8 / 550                                 # 최신(반기 누적) EPS 로 시총 주식수
    assert f["_capital"] == 55e8                                           # 그때(반기말) 자본금
    assert backtest_kr.latest_capital(cd) == 55e8                          # 가장 최근 재무상태표
    assert abs(f["fy"][-1]["roe"] - 60e8 / ((550e8 + 480e8) / 2)) < 1e-12  # 지배주주 자본 평균
    assert abs(f["fy"][-1]["quick_ratio"] - (600e8 - 100e8) / 300e8 * 100) < 1e-9
    assert f["fy"][-1]["per"] == 10000.0 / 600
    april = backtest_kr.build_f(cd, dt.date(2024, 4, 30), lambda t: 10000.0)
    assert april["recent"]["label"] == "최근 연간" and april["ttm"]["revenue"] == 500e8
    assert april["q_yoy"] == {"revenue": None, "op": None} and april["bs"]["cash"] == 150e8 + 50e8
    assert backtest_kr.build_f(cd, dt.date(2023, 4, 28), lambda t: 1.0) is None   # 그때는 2022 사업보고서가 없음
    ev = evaluate(f, {"mcap": 10000.0 * f["_mcap_shares"], "price": 10000.0}, None, {})
    gates = {n: ok for n, ok, _ in ev["health"]["gates"]}
    assert gates["부채비율"] is True and gates["이자 부담"] is True and gates["주식수 희석"] is True
    from screener.run import candidate
    c = candidate({"market": "kr", "ticker": "123450.KQ", "code": "123450", "name": "테스트"}, f, ev, "A", {})
    assert "score" not in c and c["name"] == "테스트"                       # 앱용 후보에는 점수를 싣지 않는다


def test_full_history_cache_key_is_stable_within_a_day():
    # 조회 끝 시각이 초 단위로 바뀌면 요청 주소가 매번 달라져 캐시를 못 쓴다
    from screener import prices
    a, b = prices._period_end(), prices._period_end()
    assert a == b and a % 86400 == 0


def test_raw_close_keeps_unrecorded_split_for_market_cap():
    # Yahoo 가 모르는 10:1 분할: 실제 종가(시총용)는 그대로, 수익률용 값만 이어 붙인다
    import datetime as dt
    from screener import prices
    d0 = dt.date(2024, 1, 2)
    raw = [(d0 + dt.timedelta(days=i), p, p, 100.0) for i, p in enumerate([10000.0, 10100.0, 1010.0, 1020.0])]
    fixed = prices.fix_kr_jumps(raw)
    assert raw[0][2] == 10000.0                     # 분할 전 실제 종가
    assert abs(fixed[0][2] - 1000.0) < 1e-6         # 이어 붙인 값(분할 후 단위)
    assert abs(fixed[-1][1] / fixed[0][1] - 1.02) < 1e-9


def test_backtest_kr_market_cap_estimates_cross_check():
    from screener import backtest_kr as bk
    f = {"_mcap_shares": 1_000_000, "_capital": 5e8}            # D 당시: 100만 주, 자본금 5억, 종가 10만 원 → 1,000억
    # D 이후 10:1 액면분할(자본금 그대로) + 유상증자로 주식·자본금 2배 → 오늘 2,000만 주 × 1만 원
    split = {"mcap": 2000e8, "fixed_last": 10000.0, "capital": 10e8}
    m_eps, caps = bk.mcap_estimates(f, 100000.0, 10000.0, split)
    assert m_eps == 1000e8 and caps == [1000e8, 10000e8]          # 후보: 액면분할 가정(맞음), 무상증자 가정
    assert bk.pick_mcap(m_eps, caps) == (1000e8, "EPS(자본금 확인)")
    # D 이후 1:1 무상증자(주가 보정 + 자본금 2배) → 오늘 200만 주 × 5만 원. 보정 주가 비율만 쓰면 이중으로 줄어든다
    bonus = {"mcap": 1000e8, "fixed_last": 50000.0, "capital": 10e8}
    m_eps, caps = bk.mcap_estimates(f, 100000.0, 50000.0, bonus)
    assert caps == [500e8, 1000e8] and bk.pick_mcap(m_eps, caps) == (1000e8, "EPS(자본금 확인)")
    # 보정 없음 → 후보 하나. EPS 기준이 3배(신종자본증권 이자 차감 등)면 불일치로 표시
    m_eps, caps = bk.mcap_estimates({"_mcap_shares": 3_000_000, "_capital": 5e8}, 100000.0, 100000.0,
                                    {"mcap": 1000e8, "fixed_last": 100000.0, "capital": 5e8})
    assert caps == [1000e8] and bk.pick_mcap(m_eps, caps) == (3000e8, "불일치")
    assert bk.pick_mcap(None, [800e8]) == (800e8, "자본금")
    assert bk.pick_mcap(None, [800e8, 1600e8]) == (None, "없음")    # 어느 가정이 맞는지 모름
    assert bk.pick_mcap(1000e8, []) == (1000e8, "EPS")
    assert bk.mcap_estimates({"_mcap_shares": None, "_capital": None}, 1.0, 1.0, split) == (None, [])


def test_eps_falls_back_to_common_and_continuing_lines():
    from screener.dart_accounts import _eps
    it = lambda aid, nm, v: {"sj_div": "CIS", "account_id": aid, "account_nm": nm, "cur": v}
    # 회사 고유 코드의 '보통주 기본 및 희석주당이익'(우선주 줄은 무시)
    assert _eps([it("entity1_udf_pref", "우선주 기본 및 희석주당이익", "2,958"),
                 it("entity1_udf_common", "보통주 기본 및 희석주당이익", "2,908")], "cur") == 2908
    # 합계 줄이 없으면 계속영업 + 중단영업
    assert _eps([it("ifrs-full_BasicEarningsLossPerShareFromContinuingOperations", "계속영업기본주당이익(손실)", "1,000"),
                 it("ifrs-full_BasicEarningsLossPerShareFromDiscontinuedOperations", "중단영업기본주당이익(손실)", "(100)")],
                "cur") == 900
    assert _eps([it("ifrs-full_BasicEarningsLossPerShareFromContinuingOperations", "계속영업기본주당이익", "700")], "cur") == 700
    # 합계 줄이 있으면 그것(머리글 줄 '주당이익'은 값이 없어 건너뜀)
    assert _eps([it("ifrs-full_EarningsPerShareAbstract", "주당이익", ""),
                 it("ifrs-full_BasicEarningsLossPerShare", "기본주당이익", "1,419"),
                 it("ifrs-full_BasicEarningsLossPerShareFromContinuingOperations", "계속영업기본주당이익", "2,147")],
                "cur") == 1419
    assert _eps([{"sj_div": "BS", "account_id": "x", "account_nm": "기본주당이익", "cur": "5"}], "cur") is None


def test_gems_lists_all_candidates_by_name_without_ranking(tmp_path):
    from screener import preview, report, run

    def cand(name, ticker, status="pass"):
        return {"market": "kr", "ticker": ticker, "code": ticker[:6], "name": name, "sector": "반도체", "track": "A",
                "health_status": status, "cyclical": False, "uncovered": False, "price": 1000, "mcap": 2e11,
                "currency": "KRW", "metrics": {"rev_g": 0.3, "op_g": 0.4, "mcap_to_op": 9.0, "peg": 0.5, "roe_last": 0.12,
                                               "debt_ratio_pct": 40.0, "drawdown_3y": 0.1, "price_chg_1y": 0.2, "roe_avg3": 0.1},
                "gates": [{"name": "부채비율", "ok": True, "desc": "40%"}], "reasons": ["매출 +30%"], "risks": [],
                "fin_period": "2025-12", "recent_period": "2026-09", "price_date": "2026-12-11"}
    cands = {"A": [cand(f"회사{i:02d}", f"{i:06d}.KQ") for i in range(20, 0, -1)] + [cand("가나다", "000999.KS", "provisional")],
             "B": []}
    out = run._list(cands)
    assert len(out["A"]) == 21                                              # 15개로 자르지 않는다
    assert [c["name"] for c in out["A"]][:3] == ["가나다", "회사01", "회사02"]  # 이름순(재무 확인 상태와도 무관)
    res = {"version": run.GEMS_VERSION, "generated_at": "2026-12-13T00:00:00+00:00", "criteria": {}, "funnel": {},
           "kr": out, "us": None}
    report.write(res, tmp_path / "r.html")
    preview.write(res, tmp_path / "p.html")
    html = (tmp_path / "r.html").read_text(encoding="utf-8")
    assert "점수" not in html and "조건 충족 21종목(이름순)" in html
    p = (tmp_path / "p.html").read_text(encoding="utf-8")
    assert "c.score" not in p and "이름순(순위 아님)" in p


# ── 성과 표시 금지 · 금칙어 (screener/copy_guard.py) ─────────────────────────
def test_copy_guard_words_and_exceptions():
    from screener import copy_guard as g
    words = lambda s: sorted(w for _, w, _ in g.find_words(s))
    assert words("1년 수익률 +20%") == sorted(["수익률", "수익"])
    assert words("백테스트 결과 초과수익") == sorted(["백테스트", "초과수익", "수익"])
    assert words("적중률·승률") == sorted(["적중", "승률"])
    assert words("종목 추천") == ["추천"] and words("급등주 1위") == sorted(["급등", "1위"])
    assert words("AI 가 고른 종목") == ["AI"] and words("MAIN·AIR") == []
    assert words("3년 연속 흑자에 수익성이 좋던 회사") == []          # 수익성 = 회계 용어
    assert words("실적 전망이 불확실") == []                       # 불확실 ≠ 확실
    assert words("1년 주가 변동 -12% · 3년 고점 대비 35% 하락") == []


def test_copy_guard_rejects_performance_keys():
    from screener import copy_guard as g
    bad = {"criteria": {"A_MAX_1Y_RETURN": 2.0}, "kr": {"A": [{"metrics": {"ret_1y": 0.1}, "excess_return": 0.1,
                                                                    "hit_rate": 0.6, "win_rate": 0.5, "backtest": {}}]}}
    errs = g.check_result(bad)
    for k in ("A_MAX_1Y_RETURN", "ret_1y", "excess_return", "hit_rate", "win_rate", "backtest"):
        assert any(e.endswith(k) for e in errs), k
    ok = {"criteria": {"A_MAX_1Y_PRICE_CHG": 2.0}, "metrics": {"price_chg_1y": 0.1, "fcf_yield": 0.02, "drawdown_3y": 0.3,
                                                               "op_turnaround": False, "rev_g": 0.2}}
    assert g.check_result(ok) == []
    # 종목 이름 같은 고유명사는 검사하지 않는다(gems.json 에서도, HTML 에서도)
    assert g.check_result({"kr": {"A": [{"name": "파수AI", "sector": "AI 소프트웨어"}]}}) == []
    assert g.check_html("<b>파수AI</b>", {"파수AI"}) == [] and g.check_html("<b>AI 선정</b>", {"파수AI"})


def _output_source_strings(mod):
    """출력물을 만드는 모듈의 문자열 상수(독스트링·주석 제외). f-string 의 고정 부분도 포함."""
    import ast
    import inspect
    tree = ast.parse(inspect.getsource(mod))
    docs = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.ClassDef)) and node.body and \
                isinstance(node.body[0], ast.Expr) and isinstance(getattr(node.body[0], "value", None), ast.Constant):
            docs.add(id(node.body[0].value))
    return [n.value for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs]


def test_output_templates_have_no_banned_words():
    # 앱·리포트에 나가는 문구 틀(선정 이유·주의점·관문 설명·리포트·미리보기·notes)에 금칙어가 없어야 한다.
    from screener import copy_guard as g, preview, report, rules, run
    for mod in (rules, report, preview, run):
        hits = [(s[:60], w) for s in _output_source_strings(mod) for _, w, _ in g.find_words(s)]
        assert hits == [], (mod.__name__, hits)


def _real_candidate(name="테스트전자", ret_1y=1.5):
    """실제 규칙(rules)과 출력 함수(run.candidate)로 만든 후보 하나."""
    from screener import run
    f = good_f()
    px = {"ret_1y": ret_1y, "ret_6m": 0.3, "above_ma200": True, "drawdown_3y": 0.1, "date": "2026-12-11"}
    ev = run.evaluate(f, {"mcap": 1500}, px, {})
    assert ev["A"]["ok"], ev["A"]["why_not"]
    row = {"market": "us", "ticker": "TST", "name": name, "price": 10.0, "mcap": 1500, "sector": "반도체"}
    return run.candidate(row, f, ev, "A", {"price_date": "2026-12-11"})


def test_gems_candidate_uses_price_change_not_return():
    from screener import copy_guard as g
    c = _real_candidate()
    assert "price_chg_1y" in c["metrics"] and "ret_1y" not in c["metrics"] and "ret_6m" not in c["metrics"]
    assert any("1년 주가 변동" in r for r in c["risks"])           # +150% → '기대가 이미 일부 반영' 주의 문구
    assert g.check_result(c) == []


def test_written_outputs_pass_copy_guard(tmp_path):
    from screener import copy_guard as g, preview, report, run
    res = {"version": run.GEMS_VERSION, "generated_at": "2026-12-13T00:00:00+00:00", "criteria": run.criteria(),
           "funnel": {"us": {"listed": 10, "track_a": 1}}, "kr": None,
           "us": {"A": [_real_candidate("파수AI")], "B": []},
           "notes": ["규칙 기반 선별 결과이며 투자 권유가 아닙니다. 원금 손실이 날 수 있습니다."]}
    report.write(res, tmp_path / "report.html")
    preview.write(res, tmp_path / "app_preview.html")
    assert g.check_outputs(res, [tmp_path / "report.html", tmp_path / "app_preview.html"]) == []
    html = (tmp_path / "report.html").read_text(encoding="utf-8")
    assert "1년 주가 변동" in html and "수익률" not in html and "백테스트" not in html
    assert "원금 손실" in html and "투자 권유가 아닙니다" in html
    p = (tmp_path / "app_preview.html").read_text(encoding="utf-8")
    assert "price_chg_1y" in p and "ret_1y" not in p and "원금 손실" in p
    # 심은 위반은 잡는다
    bad = copy.deepcopy(res)
    bad["us"]["A"][0]["reasons"].append("편입 뒤 1년 수익률 +40%")
    report.write(bad, tmp_path / "report.html")
    errs = g.check_outputs(bad, [tmp_path / "report.html"])
    assert any("gems.json" in e for e in errs) and any("report.html" in e for e in errs)


def test_run_main_fails_before_publishing_on_violation(tmp_path, monkeypatch):
    from screener import run
    good = _real_candidate()
    monkeypatch.setattr(run, "app_universe", lambda: set())
    monkeypatch.setattr(run, "write_csv", lambda *a, **k: None)
    monkeypatch.setattr(run, "run_us", lambda limit=None, app=None: ({"A": [good], "B": []}, {"listed": 1}, []))
    assert run.main(["--market", "us", "--out", str(tmp_path)]) == 0
    bad = copy.deepcopy(good)
    bad["risks"].append("적중률 80%")
    monkeypatch.setattr(run, "run_us", lambda limit=None, app=None: ({"A": [bad], "B": []}, {"listed": 1}, []))
    assert run.main(["--market", "us", "--out", str(tmp_path)]) == 3     # 워크플로의 '발굴 실행' 단계가 실패 → 커밋 안 함


def test_gems_workflow_commits_only_gems_json():
    # 주간 워크플로는 gems.json 하나만 저장소에 올린다(백테스트 결과·리포트·감사표는 올리지 않는다).
    import re
    from pathlib import Path
    wf = (Path(__file__).resolve().parents[2] / ".github" / "workflows" / "gems-weekly.yml").read_text(encoding="utf-8")
    adds = re.findall(r"^\s*git add (.+)$", wf, re.M)
    assert adds == ["gems.json"], adds
    assert re.findall(r"^\s*cp (.+)$", wf, re.M) == ["screener/out/gems.json gems.json"]
    assert "git add -A" not in wf and "git add ." not in wf and "git commit -a" not in wf
    assert "backtest" not in wf


def test_app_gems_tab_copy_and_wiring():
    # 앱·웹 '발굴' 탭(gems.js)의 사용자 문구도 발굴기 출력과 같은 금칙어 검사를 통과하고,
    # 웹 정본(index.html)과 앱 사본(capacitor-app/www)이 탭을 같은 방식으로 붙인다.
    import re
    from pathlib import Path
    from screener import copy_guard
    root = Path(__file__).resolve().parents[2]
    src = (root / "gems.js").read_text(encoding="utf-8")
    code = re.sub(r"/\*.*?\*/", "", src, flags=re.S)                 # 원칙 설명 주석은 검사 대상이 아니다
    code = re.sub(r"(?m)^\s*//.*$|\s//\s.*$", "", code)
    assert copy_guard.find_words(code) == []
    for key in ("score", "rank", "ret_1y", "return"):                    # 순위·점수·성과 필드를 읽지 않는다
        assert not re.search(r"\b(c|m)\." + key + r"\b", code), key
    assert "window.MSGems = { Tab: Tab, Icon: Icon }" in src
    for page in (root / "index.html", root / "capacitor-app" / "www" / "index.html"):
        html = page.read_text(encoding="utf-8")
        assert '<script src="ping.js"></script>\n<script src="gems.js"></script>' in html.replace("\r\n", "\n"), page
        assert 'React.createElement(window.MSGems.Tab, { market: market, nonce: gemsNonce })' in html, page
        assert 'onClick: () => setTab("gems")' in html, page
    assert (root / "capacitor-app" / "www" / "gems.js").read_text(encoding="utf-8") == src   # 앱 사본은 정본 그대로
    gen = (root / "capacitor-app" / "scripts" / "make-app-html.js").read_text(encoding="utf-8")
    assert '["privacy.html", "sw.js", "gems.js"]' in gen
    # 매수 타이밍 점수(gems_timing.json, 점수 탭과 같은 엔진)는 같은 곳에서 받아 카드에 붙이기만 한다.
    # 목록의 순서는 바꾸지 않는다: 정렬은 이름순·시총순 두 가지 그대로다.
    assert 'var TIMING_URL = GEMS_URL.replace(/gems\\.json$/, "gems_timing.json");' in src
    assert '[["name", "이름순"], ["mcap", "시총순"]].map' in src
    assert "tmap[c.ticker]" in src
    # 카드를 펼치면 점수 탭과 같은 차트(index.html 의 CandleChart)를 보여 준다. 다른 사이트로 내보내는 링크는 두지 않는다.
    urls = re.findall(r"https?://[^\s\"']+", code)
    assert urls and all(u.startswith("https://raw.githubusercontent.com/qpt815-afk/stock-scores/") for u in urls), urls
    assert "_blank" not in code
    assert 'var CANDLES_URL = GEMS_URL.replace(/gems\\.json$/, "gems_candles.json");' in src
    assert "window.MSChart && window.MSChart.CandleChart" in code
    for page in (root / "index.html", root / "capacitor-app" / "www" / "index.html"):
        html = page.read_text(encoding="utf-8")
        assert "\nfunction CandleChart({ ohlc }) {" in html.replace("\r\n", "\n"), page
        assert "window.MSChart = { CandleChart };" in html, page


def test_gems_timing_tag_text():
    # 카드의 타이밍 표시: 점수 탭의 게이트 이름을 그대로 쓰고, 검토제외·데이터대기는 점수 없이 보여 준다.
    import re
    import shutil
    import subprocess
    from pathlib import Path
    import pytest
    node = shutil.which("node")
    if not node:
        pytest.skip("node 가 없어 건너뜀")
    src = (Path(__file__).resolve().parents[2] / "gems.js").read_text(encoding="utf-8")
    m = re.search(r"function timingTag\(tm\) \{.*?\n  \}", src, re.S)
    assert m, "gems.js 에 timingTag 함수가 없다"
    js = m.group(0) + """
var cases = [
  [null, null],
  [{total: 72, gate: "ok", label: "기준충족"}, ["타이밍 72점 · 기준충족", "ok"]],
  [{total: 58, gate: "risk", label: "손절폭과대"}, ["타이밍 58점 · 손절폭과대", "risk"]],
  [{total: 0, gate: "exclude", label: "검토제외"}, ["타이밍 검토제외", "exclude"]],
  [{total: null, gate: "pending", label: "데이터대기"}, ["타이밍 데이터대기", "pending"]],
  [{total: 64, gate: null, label: null}, ["타이밍 64점 · 대기", "below"]],
];
var bad = cases.filter(function (c) {
  var r = timingTag(c[0]);
  return JSON.stringify(r ? [r.text, r.gate] : null) !== JSON.stringify(c[1]);
});
if (bad.length) { console.log(JSON.stringify(bad)); process.exit(1); }
"""
    r = subprocess.run([node, "-e", js], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stdout + r.stderr


def test_gems_url_app_uses_remote_list():
    # 안드로이드 앱은 https://localhost(포트 없음)로 열린다. 이것을 로컬 미리보기로 착각하면
    # 앱에 없는 gems.json 을 찾다가 '준비 중'만 띄운다(2026-12-15 에뮬레이터에서 발견).
    import re
    import shutil
    import subprocess
    from pathlib import Path
    import pytest
    node = shutil.which("node")
    if not node:
        pytest.skip("node 가 없어 건너뜀")
    src = (Path(__file__).resolve().parents[2] / "gems.js").read_text(encoding="utf-8")
    m = re.search(r"function gemsUrl\(loc, isNative\) \{.*?\n  \}", src, re.S)
    assert m, "gems.js 에 gemsUrl 함수가 없다"
    js = m.group(0) + """
var R = "https://raw.githubusercontent.com/qpt815-afk/stock-scores/main/gems.json";
var cases = [
  [{hostname: "localhost", port: "8765"}, false, "gems.json"],      // 로컬 미리보기
  [{hostname: "127.0.0.1", port: "8765"}, false, "gems.json"],
  [{hostname: "localhost", port: ""}, true, R],                     // 안드로이드 앱
  [{hostname: "localhost", port: ""}, false, R],                    // 포트 없는 localhost 도 원격
  [{hostname: "localhost", port: "8765"}, true, R],                 // 네이티브면 언제나 원격
  [{hostname: "qpt815-afk.github.io", port: ""}, false, R],         // 웹
];
var bad = cases.filter(function (c) { return gemsUrl(c[0], c[1]) !== c[2]; });
if (bad.length) { console.log(JSON.stringify(bad)); process.exit(1); }
"""
    r = subprocess.run([node, "-e", js], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


def test_sw_keeps_data_json_out_of_cache():
    # 점수·캔들·발굴·타이밍·발굴 차트 데이터는 매번 ?t= 를 붙여 받으므로, 서비스워커가 캐시에 넣으면 주소마다 따로 쌓여
    # 버전 이름이 바뀔 때까지 지워지지 않는다(앱에서는 열 때마다 저장 공간이 늘어남, 2026-12-16 발견).
    # 데이터는 네트워크로만 받고, 앱 셸(페이지·아이콘·gems.js 등)만 캐시한다.
    import re
    import shutil
    import subprocess
    from pathlib import Path
    import pytest
    root = Path(__file__).resolve().parents[2]
    src = (root / "sw.js").read_text(encoding="utf-8")
    assert (root / "capacitor-app" / "www" / "sw.js").read_text(encoding="utf-8") == src   # 앱 사본은 정본 그대로
    m = re.search(r"^const DATA = (/.+/);$", src, re.M)
    assert m, "sw.js 에 데이터 주소 규칙(const DATA)이 없다"
    assert "if (DATA.test(e.request.url))" in src
    node = shutil.which("node")
    if not node:
        pytest.skip("node 가 없어 건너뜀")
    js = "var DATA = " + m.group(1) + """;
var R = "https://raw.githubusercontent.com/qpt815-afk/stock-scores/main/";
var cases = [
  [R + "scores.json?t=1", true], [R + "candles.json?t=1", true], [R + "gems.json?t=1", true],
  [R + "gems_timing.json?t=1", true], [R + "gems_candles.json?t=1", true], ["http://localhost:8765/gems.json?t=1", true],
  ["https://qpt815-afk.github.io/stock-scores/manifest.json", false],
  ["https://qpt815-afk.github.io/stock-scores/gems.js", false],
  ["https://qpt815-afk.github.io/stock-scores/index.html", false],
];
var bad = cases.filter(function (c) { return DATA.test(c[0]) !== c[1]; });
if (bad.length) { console.log(JSON.stringify(bad)); process.exit(1); }
"""
    r = subprocess.run([node, "-e", js], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
