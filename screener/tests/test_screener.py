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
    monkeypatch.setattr(run, "PUBLISHED_GEMS", tmp_path / "published" / "gems.json")   # 실제 공개본을 읽지 않는다
    monkeypatch.setattr(run, "app_universe", lambda: set())
    monkeypatch.setattr(run, "write_csv", lambda *a, **k: None)
    monkeypatch.setattr(run, "run_us", lambda limit=None, app=None: ({"A": [good], "B": []}, {"listed": 1, "health_pass": 1}, []))
    assert run.main(["--market", "us", "--out", str(tmp_path)]) == 0
    bad = copy.deepcopy(good)
    bad["risks"].append("적중률 80%")
    monkeypatch.setattr(run, "run_us", lambda limit=None, app=None: ({"A": [bad], "B": []}, {"listed": 1, "health_pass": 1}, []))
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


# ── 받지 못한 시장의 목록을 지우지 않는다 (screener/run.py main) ────────────────
# 2026-12-20 주간 실행에서 나스닥 종목 목록이 시간 초과로 실패했는데, 실행은 '성공'으로 끝나고
# us 가 null 인 gems.json 이 커밋돼 앱의 발굴 탭에서 미국 종목이 통째로 사라졌다.
_LAST_WEEK = "2026-12-13T22:40:00+00:00"


def _gem(market, ticker, name):
    """gems.json 에 실리는 후보 한 건(실제 규칙·출력 함수로 만든 것)."""
    return {**_real_candidate(name), "market": market, "ticker": ticker}


def _tracks(gems):
    """시험에서 쓰는 시장 값 → 갈래별 목록. 종목 목록이면 모두 A 갈래이고, {"A": [...], "B": [...]} 로도 줄 수 있다."""
    if isinstance(gems, dict):
        return {"A": list(gems.get("A", [])), "B": list(gems.get("B", []))}
    return {"A": list(gems), "B": []}


def _write_gems(path, run, kr=None, us=None, at=_LAST_WEEK, version=None):
    """지난 실행이 남긴 gems.json 을 흉내 낸다. 시장 값이 None 이면 그 시장은 없다(null)."""
    import json
    d = {"version": version or run.GEMS_VERSION, "generated_at": at, "generated_at_by_market": {},
         "criteria": run.criteria(), "funnel": {}, "kr": None, "us": None, "notes": []}
    for mk, gems in (("kr", kr), ("us", us)):
        if gems is not None:
            d[mk] = _tracks(gems)
            d[mk + "_all_counts"] = {t: len(v) for t, v in d[mk].items()}
            d["funnel"][mk] = {"listed": 5000, "track_a": len(d[mk]["A"])}
            d["generated_at_by_market"][mk] = at
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    return d


def _stub_collect(monkeypatch, run, kr=None, us=None):
    """수집 단계(run_kr·run_us)만 바꿔 끼운다. 값이 예외면 그 시장은 수집 실패, 목록이면 그 종목들이 통과.
    깔때기는 실제 실행처럼 재무 관문 통과 수를 싣는다(통과가 0 이면 main 이 수집 고장으로 본다)."""
    def stub(val):
        def collect(limit=None, app=None):
            if isinstance(val, Exception):
                raise val
            return _tracks(val), {"listed": 5000, "health_pass": 300, "health_provisional": 20}, []
        return collect
    monkeypatch.setattr(run, "app_universe", lambda: set())
    monkeypatch.setattr(run, "write_csv", lambda *a, **k: None)
    monkeypatch.setattr(run, "run_kr", stub(kr))
    monkeypatch.setattr(run, "run_us", stub(us))


def _nasdaq_timeout():
    from screener import net
    return net.FetchError("재시도 소진: https://api.nasdaq.com/api/screener/stocks (Read timed out. (read timeout=90))")


def _tickers(d, mk):
    return [c["ticker"] for c in d[mk]["A"]]


def test_failed_market_keeps_last_published_list(tmp_path, monkeypatch):
    import json
    from screener import run
    published = tmp_path / "gems.json"                     # 저장소 루트의 공개본(주간 워크플로가 올리는 파일)
    monkeypatch.setattr(run, "PUBLISHED_GEMS", published)
    last = _write_gems(published, run, kr=[_gem("kr", "000001.KS", "지난주전자")], us=[_gem("us", "OLDCO", "OldCo")])
    _stub_collect(monkeypatch, run, kr=[_gem("kr", "000002.KS", "이번주전자")], us=_nasdaq_timeout())
    out = tmp_path / "out"

    code = run.main(["--out", str(out)])

    d = json.loads((out / "gems.json").read_text(encoding="utf-8"))
    assert _tickers(d, "us") == ["OLDCO"]                                   # 지난 미국 목록 그대로
    assert d["us_all_counts"] == last["us_all_counts"] and d["funnel"]["us"] == last["funnel"]["us"]
    assert d["generated_at_by_market"]["us"] == _LAST_WEEK                  # 화면의 '갱신' 날짜도 지난 것 그대로
    assert _tickers(d, "kr") == ["000002.KS"]                               # 받은 시장은 새 목록
    assert d["generated_at_by_market"]["kr"] > _LAST_WEEK and d["generated_at"] == d["generated_at_by_market"]["kr"]
    assert code == 4                                                        # 성공(0)으로 끝나지 않는다


def test_kept_list_keeps_its_own_date_when_other_market_is_newer(tmp_path, monkeypatch):
    # 미국을 한 주 못 받은 뒤의 공개본: 한국은 12/13, 미국은 12/06 에 받은 것이다. 미국을 또 못 받아도
    # 미국의 '갱신' 날짜는 12/06 그대로여야 한다(파일 전체의 generated_at 으로 바뀌면 낡은 목록이 새것처럼 보인다).
    import json
    from screener import run
    published = tmp_path / "gems.json"
    monkeypatch.setattr(run, "PUBLISHED_GEMS", published)
    d = _write_gems(published, run, kr=[_gem("kr", "000001.KS", "지난주전자")], us=[_gem("us", "OLDCO", "OldCo")],
                    at="2026-12-06T22:40:00+00:00")
    d["generated_at"] = d["generated_at_by_market"]["kr"] = _LAST_WEEK
    published.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    _stub_collect(monkeypatch, run, kr=[_gem("kr", "000002.KS", "이번주전자")], us=_nasdaq_timeout())
    out = tmp_path / "out"
    assert run.main(["--out", str(out)]) == 4
    got = json.loads((out / "gems.json").read_text(encoding="utf-8"))
    assert _tickers(got, "us") == ["OLDCO"] and got["generated_at_by_market"]["us"] == "2026-12-06T22:40:00+00:00"


def test_failed_market_without_last_list_is_empty_and_still_reported(tmp_path, monkeypatch):
    import json
    from screener import run
    monkeypatch.setattr(run, "PUBLISHED_GEMS", tmp_path / "gems.json")      # 공개본이 아직 없다
    _stub_collect(monkeypatch, run, kr=[_gem("kr", "000002.KS", "이번주전자")], us=_nasdaq_timeout())
    out = tmp_path / "out"
    assert run.main(["--out", str(out)]) == 4
    d = json.loads((out / "gems.json").read_text(encoding="utf-8"))
    assert d["us"] is None and "us" not in d["generated_at_by_market"] and "us" not in d["funnel"]
    assert _tickers(d, "kr") == ["000002.KS"]


def test_failed_market_does_not_reuse_list_of_another_format(tmp_path, monkeypatch):
    # 필드 이름이 다른 옛 형식(version 이 다름)의 목록은 섞지 않는다 — 앱이 읽는 이름과 어긋난다.
    import json
    from screener import run
    published = tmp_path / "gems.json"
    monkeypatch.setattr(run, "PUBLISHED_GEMS", published)
    _write_gems(published, run, us=[_gem("us", "OLDCO", "OldCo")], version="gems-0.2")
    _stub_collect(monkeypatch, run, kr=[_gem("kr", "000002.KS", "이번주전자")], us=_nasdaq_timeout())
    out = tmp_path / "out"
    assert run.main(["--out", str(out)]) == 4
    assert json.loads((out / "gems.json").read_text(encoding="utf-8"))["us"] is None


def test_single_market_run_keeps_other_market_from_published_file(tmp_path, monkeypatch):
    # 새로 받은 저장소(screener/out 없음)에서 한 시장만 다시 돌려도 다른 시장의 공개 목록을 지우지 않는다.
    import json
    from screener import run
    published = tmp_path / "gems.json"
    monkeypatch.setattr(run, "PUBLISHED_GEMS", published)
    _write_gems(published, run, kr=[_gem("kr", "000001.KS", "지난주전자")])    # 미국은 null (2026-12-20 이후 main 의 상태)
    _stub_collect(monkeypatch, run, kr=AssertionError("한국은 돌리지 않는다"), us=[_gem("us", "NEWCO", "NewCo")])
    out = tmp_path / "out"
    assert run.main(["--market", "us", "--out", str(out)]) == 0
    d = json.loads((out / "gems.json").read_text(encoding="utf-8"))
    assert _tickers(d, "kr") == ["000001.KS"] and d["generated_at_by_market"]["kr"] == _LAST_WEEK
    assert _tickers(d, "us") == ["NEWCO"] and d["generated_at_by_market"]["us"] > _LAST_WEEK


def test_last_list_is_the_newer_of_out_folder_and_published_file(tmp_path, monkeypatch):
    # 지난 목록의 출처는 둘이다: 이 PC 의 screener/out(직전 로컬 실행)과 저장소 루트 공개본. 더 새것을 쓴다.
    # (out 폴더만 보면, 오래된 로컬 결과가 그 뒤에 올라온 공개 목록을 되돌려 놓는다.)
    import json
    from screener import run
    published = tmp_path / "gems.json"
    monkeypatch.setattr(run, "PUBLISHED_GEMS", published)
    out = tmp_path / "out"
    _stub_collect(monkeypatch, run, kr=AssertionError("한국은 돌리지 않는다"), us=[_gem("us", "NEWCO", "NewCo")])

    _write_gems(out / "gems.json", run, kr=[_gem("kr", "000001.KS", "옛로컬")], at="2026-12-06T22:40:00+00:00")
    _write_gems(published, run, kr=[_gem("kr", "000002.KS", "공개본")], at=_LAST_WEEK)
    assert run.main(["--market", "us", "--out", str(out)]) == 0
    assert _tickers(json.loads((out / "gems.json").read_text(encoding="utf-8")), "kr") == ["000002.KS"]

    _write_gems(out / "gems.json", run, kr=[_gem("kr", "000003.KS", "새로컬")], at="2026-12-14T03:00:00+00:00")
    assert run.main(["--market", "us", "--out", str(out)]) == 0
    assert _tickers(json.loads((out / "gems.json").read_text(encoding="utf-8")), "kr") == ["000003.KS"]


def test_gems_file_is_unchanged_when_every_market_fails(tmp_path, monkeypatch):
    # 아무 시장도 받지 못하면 gems.json 은 지난 것과 한 글자도 다르지 않다
    # → 주간 워크플로가 내용 없는 'Update gems' 커밋을 만들지 않는다(변경 없음).
    import time
    from screener import run
    published = tmp_path / "gems.json"
    monkeypatch.setattr(run, "PUBLISHED_GEMS", published)
    out = tmp_path / "out"
    _stub_collect(monkeypatch, run, kr=[_gem("kr", "000001.KS", "지난주전자")], us=[_gem("us", "OLDCO", "OldCo")])
    assert run.main(["--out", str(out)]) == 0
    published.write_bytes((out / "gems.json").read_bytes())                 # 워크플로의 cp + 커밋
    (out / "gems.json").unlink()                                            # 다음 주 러너는 새 체크아웃이다
    time.sleep(1.1)                                                         # 생성 시각(초 단위)이 달라질 만큼
    _stub_collect(monkeypatch, run, kr=_nasdaq_timeout(), us=_nasdaq_timeout())
    assert run.main(["--out", str(out)]) == 4
    assert (out / "gems.json").read_bytes() == published.read_bytes()


def test_run_main_reads_last_list_from_repo_root_gems_json():
    # 주간 워크플로는 screener/out/gems.json 을 저장소 루트 gems.json 으로 복사해 커밋한다. '지난 목록'은 그 파일이다.
    # 복사하는 두 경로와 run 이 쓰고 읽는 두 경로가 어긋나면, 받지 못한 시장에 되살릴 목록을 엉뚱한 곳에서 찾는다.
    from pathlib import Path
    from screener import run
    root = Path(__file__).resolve().parents[2]
    wf = (root / ".github" / "workflows" / "gems-weekly.yml").read_text(encoding="utf-8")
    assert "cp screener/out/gems.json gems.json" in wf
    assert run.OUT == root / "screener" / "out" and run.PUBLISHED_GEMS == root / "gems.json"


def test_file_time_is_the_newest_kept_time_when_no_market_was_fetched(tmp_path, monkeypatch):
    # 아무 시장도 받지 못한 날의 generated_at 은 유지한 목록들 가운데 가장 새것의 시각이다(먼저 본 시장의 것이 아니다).
    import json
    from screener import run
    published = tmp_path / "gems.json"
    monkeypatch.setattr(run, "PUBLISHED_GEMS", published)
    d = _write_gems(published, run, kr=[_gem("kr", "000001.KS", "지난주전자")], us=[_gem("us", "OLDCO", "OldCo")])
    d["generated_at_by_market"]["kr"] = "2026-12-06T22:40:00+00:00"          # 한국이 한 주 더 옛것
    published.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    _stub_collect(monkeypatch, run, kr=_nasdaq_timeout(), us=_nasdaq_timeout())
    out = tmp_path / "out"
    assert run.main(["--out", str(out)]) == 4
    got = json.loads((out / "gems.json").read_text(encoding="utf-8"))
    assert got["generated_at"] == _LAST_WEEK
    assert got["generated_at_by_market"] == {"kr": "2026-12-06T22:40:00+00:00", "us": _LAST_WEEK}


def test_kept_list_without_its_own_time_takes_the_file_time(tmp_path, monkeypatch):
    # 시장별 시각이 없는 파일(그 칸이 생기기 전의 파일, 손으로 되살린 파일)의 목록은 파일 전체의 생성 시각으로 친다.
    import json
    from screener import run
    published = tmp_path / "gems.json"
    monkeypatch.setattr(run, "PUBLISHED_GEMS", published)
    d = _write_gems(published, run, us=[_gem("us", "OLDCO", "OldCo")])
    d["generated_at_by_market"] = {}
    published.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    _stub_collect(monkeypatch, run, kr=[_gem("kr", "000002.KS", "이번주전자")], us=_nasdaq_timeout())
    out = tmp_path / "out"
    assert run.main(["--out", str(out)]) == 4
    got = json.loads((out / "gems.json").read_text(encoding="utf-8"))
    assert _tickers(got, "us") == ["OLDCO"] and got["generated_at_by_market"]["us"] == _LAST_WEEK


def test_broken_file_in_the_out_folder_is_ignored(tmp_path, monkeypatch):
    # 출력 폴더에 쓰다 만 gems.json 이 남아 있어도(전원이 꺼진 실행 등) 죽지 않고, 돌리지 않은 시장은 공개본에서 가져온다.
    import json
    from screener import run
    published = tmp_path / "gems.json"
    monkeypatch.setattr(run, "PUBLISHED_GEMS", published)
    _write_gems(published, run, kr=[_gem("kr", "000001.KS", "지난주전자")])
    _stub_collect(monkeypatch, run, us=[_gem("us", "NEWCO", "NewCo")])
    for i, broken in enumerate(['{"version": "gems-0.3", "kr": {"A": [', "[]", ""]):
        out = tmp_path / f"out{i}"
        out.mkdir()
        (out / "gems.json").write_text(broken, encoding="utf-8")
        assert run.main(["--market", "us", "--out", str(out)]) == 0, broken
        got = json.loads((out / "gems.json").read_text(encoding="utf-8"))
        assert _tickers(got, "kr") == ["000001.KS"] and _tickers(got, "us") == ["NEWCO"], broken


def test_failed_market_falls_back_to_the_published_list_not_to_a_local_run(tmp_path, monkeypatch):
    # 받지 못한 시장에 되살리는 것은 공개본(이용자가 지금 보고 있는 목록)뿐이다. 이 PC 의 screener/out 에 남은 직전 실행은
    # --limit 시험이거나 손보던 코드의 결과일 수 있어, 시각이 더 새것이어도 되살리지 않는다.
    import json
    from screener import run
    published = tmp_path / "gems.json"
    monkeypatch.setattr(run, "PUBLISHED_GEMS", published)
    out = tmp_path / "out"
    _write_gems(published, run, kr=[_gem("kr", "000001.KS", "지난주전자")], us=[_gem("us", "OLDCO", "OldCo")])
    _write_gems(out / "gems.json", run, us=[_gem("us", "TRIAL", "Trial Run")], at="2026-12-16T03:00:00+00:00")
    _stub_collect(monkeypatch, run, kr=[_gem("kr", "000002.KS", "이번주전자")], us=_nasdaq_timeout())
    assert run.main(["--out", str(out)]) == 4
    d = json.loads((out / "gems.json").read_text(encoding="utf-8"))
    assert _tickers(d, "us") == ["OLDCO"] and d["generated_at_by_market"]["us"] == _LAST_WEEK


def test_nothing_is_written_when_there_is_no_list_to_publish(tmp_path, monkeypatch):
    # 받은 시장도, 되살릴 지난 목록도 없으면 실을 것이 없다. kr·us 가 모두 null 인 파일을 쓰면 주간 워크플로가 그것으로
    # 공개본을 덮는다(형식을 올린 주에 두 시장이 모두 실패한 경우 등). 파일을 쓰지 않고, 커밋으로 넘어가지 않는 코드로 끝낸다.
    from screener import run
    published = tmp_path / "gems.json"
    monkeypatch.setattr(run, "PUBLISHED_GEMS", published)
    _write_gems(published, run, kr=[_gem("kr", "000001.KS", "지난주전자")], us=[_gem("us", "OLDCO", "OldCo")],
                version="gems-0.2")
    before = published.read_bytes()
    _stub_collect(monkeypatch, run, kr=_nasdaq_timeout(), us=_nasdaq_timeout())
    out = tmp_path / "out"
    assert run.main(["--out", str(out)]) == 5                             # 0(성공)도 4(공개해도 됨)도 아니다
    assert not (out / "gems.json").exists() and published.read_bytes() == before


def test_published_file_with_a_byte_order_mark_is_still_the_last_list(tmp_path, monkeypatch):
    # 공개본을 손으로 고치다 UTF-8 BOM 이 붙어도(브라우저는 그대로 읽는다) 지난 목록으로 쓴다.
    # 읽지 못하면 다음에 수집이 실패한 주에 그 시장이 빈다.
    import json
    from screener import run
    published = tmp_path / "gems.json"
    monkeypatch.setattr(run, "PUBLISHED_GEMS", published)
    _write_gems(published, run, us=[_gem("us", "OLDCO", "OldCo")])
    published.write_bytes(b"\xef\xbb\xbf" + published.read_bytes())
    _stub_collect(monkeypatch, run, kr=[_gem("kr", "000002.KS", "이번주전자")], us=_nasdaq_timeout())
    out = tmp_path / "out"
    assert run.main(["--out", str(out)]) == 4
    assert _tickers(json.loads((out / "gems.json").read_text(encoding="utf-8")), "us") == ["OLDCO"]


def test_published_file_that_cannot_be_used_is_reported(tmp_path, monkeypatch, capsys):
    # 공개본이 있는데 쓰지 못하면(깨짐, 형식이 다름) 그 이유를 로그에 남긴다.
    # '지난 목록이 없어 비워 둔다'만 보여서는 왜 없는지 알 수 없다.
    from screener import run
    published = tmp_path / "gems.json"
    monkeypatch.setattr(run, "PUBLISHED_GEMS", published)
    _stub_collect(monkeypatch, run, kr=[_gem("kr", "000002.KS", "이번주전자")], us=_nasdaq_timeout())
    published.write_text('{"version": ', encoding="utf-8")                   # 깨진 JSON
    assert run.main(["--out", str(tmp_path / "out1")]) == 4
    said = capsys.readouterr().out
    assert any("읽지 못" in ln and str(published) in ln for ln in said.splitlines()), said
    _write_gems(published, run, us=[_gem("us", "OLDCO", "OldCo")], version="gems-0.2")
    assert run.main(["--out", str(tmp_path / "out2")]) == 4
    said = capsys.readouterr().out
    assert any("gems-0.2" in ln and str(published) in ln for ln in said.splitlines()), said


def test_copy_guard_violation_outranks_a_failed_market(tmp_path, monkeypatch):
    # 문구 검사에 걸린 gems.json 은 받지 못한 시장이 있어도 공개하지 않는다.
    # 워크플로는 4 를 커밋하고 3 은 커밋 전에 멈추므로, 둘이 겹치면 3 이어야 한다.
    import copy
    from screener import run
    published = tmp_path / "gems.json"
    monkeypatch.setattr(run, "PUBLISHED_GEMS", published)
    _write_gems(published, run, us=[_gem("us", "OLDCO", "OldCo")])
    bad = copy.deepcopy(_gem("kr", "000002.KS", "이번주전자"))
    bad["risks"].append("적중률 80%")
    _stub_collect(monkeypatch, run, kr=[bad], us=_nasdaq_timeout())
    assert run.main(["--out", str(tmp_path / "out")]) == 3


def test_summary_does_not_say_a_list_was_kept_for_a_market_left_empty(tmp_path, monkeypatch, capsys):
    # 되살릴 지난 목록이 없어 비워 둔 시장을 두고 '지난 목록 그대로'라고 알리면 운영자가 목록이 살아 있다고 오해한다.
    from screener import run
    monkeypatch.setattr(run, "PUBLISHED_GEMS", tmp_path / "gems.json")      # 공개본이 아직 없다
    _stub_collect(monkeypatch, run, kr=[_gem("kr", "000002.KS", "이번주전자")], us=_nasdaq_timeout())
    assert run.main(["--out", str(tmp_path / "out")]) == 4
    summary = [ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("받지 못한 시장")]
    assert len(summary) == 1 and "us" in summary[0] and "그대로" not in summary[0], summary


def test_log_text_the_console_cannot_encode_does_not_stop_the_run(tmp_path, monkeypatch):
    # Windows 에서 출력을 파일·파이프로 돌리면 콘솔 인코딩(cp949)으로 쓴다. 수집 오류 문구에는 응답 본문 일부가 실리므로
    # 그 인코딩에 없는 글자(©, 줄바꿈 없는 공백 등)가 섞일 수 있다. 로그 한 줄 때문에 죽으면 지난 목록을 지키지 못한다.
    import io
    import json
    import sys
    from screener import net, run
    published = tmp_path / "gems.json"
    monkeypatch.setattr(run, "PUBLISHED_GEMS", published)
    _write_gems(published, run, us=[_gem("us", "OLDCO", "OldCo")])
    _stub_collect(monkeypatch, run, kr=[_gem("kr", "000002.KS", "이번주전자")],
                  us=net.FetchError("HTTP 403: <html>\u00a9 2026 Nasdaq,\u00a0Inc.</html>"))
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(io.BytesIO(), encoding="cp949"))
    out = tmp_path / "out"
    assert run.main(["--out", str(out)]) == 4
    assert _tickers(json.loads((out / "gems.json").read_text(encoding="utf-8")), "us") == ["OLDCO"]


def test_any_error_while_collecting_one_market_keeps_its_list_and_publishes_the_other(tmp_path, monkeypatch):
    # '수집 중 예외'는 요청 실패(FetchError)만이 아니다. 시총 조건을 통과한 종목이 너무 적어 상위 컷을 정하지 못하면
    # OverflowError 가, 모양이 바뀐 응답을 읽으면 KeyError 가 난다. 어떤 예외든 그 시장만 지난 목록으로 두고 다른 시장은 올린다.
    import json
    from screener import run
    published = tmp_path / "gems.json"
    monkeypatch.setattr(run, "PUBLISHED_GEMS", published)
    _write_gems(published, run, kr=[_gem("kr", "000001.KS", "지난주전자")], us=[_gem("us", "OLDCO", "OldCo")])
    class Odd(Exception):                                          # 이름을 늘어놓지 않은 종류도 마찬가지다
        pass

    for n, err in enumerate((OverflowError("cannot convert float infinity to integer"), KeyError("cik"),
                             AttributeError("'NoneType' object has no attribute 'get'"),
                             TypeError("'NoneType' object is not subscriptable"),
                             ValueError("could not convert string to float: 'N/A'"), Odd("처음 보는 오류"))):
        _stub_collect(monkeypatch, run, kr=[_gem("kr", "000002.KS", "이번주전자")], us=err)
        out = tmp_path / f"out{n}"
        assert run.main(["--out", str(out)]) == 4, err
        d = json.loads((out / "gems.json").read_text(encoding="utf-8"))
        assert _tickers(d, "us") == ["OLDCO"] and _tickers(d, "kr") == ["000002.KS"], err


def test_market_that_is_empty_in_the_published_file_stays_plainly_empty_when_it_fails_again(tmp_path, monkeypatch, capsys):
    # 2026-12-20 이후 main 의 상태(us: null)에서 미국을 또 받지 못한 실행. 비어 있는 시장을 지난 목록이 있는 시장처럼 다루면
    # 미국 몫의 칸(시각·개수·깔때기)이 새로 생겨 내용 없는 커밋이 나오고, 로그는 목록이 살아 있다고 알린다.
    import json
    from screener import run
    published = tmp_path / "gems.json"
    monkeypatch.setattr(run, "PUBLISHED_GEMS", published)
    _write_gems(published, run, kr=[_gem("kr", "000001.KS", "지난주전자")])    # 미국은 null
    _stub_collect(monkeypatch, run, kr=_nasdaq_timeout(), us=_nasdaq_timeout())
    out = tmp_path / "out"
    assert run.main(["--out", str(out)]) == 4
    d = json.loads((out / "gems.json").read_text(encoding="utf-8"))
    assert d["us"] is None and "us_all_counts" not in d and "us" not in d["funnel"]
    assert d["generated_at_by_market"] == {"kr": _LAST_WEEK} and d["generated_at"] == _LAST_WEEK
    said = capsys.readouterr().out.splitlines()
    gone = [ln for ln in said if ln.startswith("[us] ") and "지난 목록" in ln]
    assert len(gone) == 1 and "없어" in gone[0] and "그대로" not in gone[0], gone      # 목록이 살아 있다고 알리지 않는다
    summary = [ln for ln in said if ln.startswith("받지 못한 시장")]
    assert len(summary) == 1 and "kr(" in summary[0] and "us(" in summary[0], summary
    kr_said, us_said = summary[0].split("kr(")[1].split(")")[0], summary[0].split("us(")[1].split(")")[0]
    assert "그대로" in kr_said and "비어" in us_said and "그대로" not in us_said, summary


def test_failed_market_stays_empty_when_only_a_local_run_has_its_list(tmp_path, monkeypatch):
    # 공개본에 그 시장이 없을 때도(null) 이 PC 의 screener/out 에 남은 직전 실행의 목록을 대신 되살리지 않는다.
    # 그 목록은 --limit 시험의 것일 수 있고, 되살리면 '공개본의 지난 목록'이라는 이름으로 gems.json 에 실린다.
    import json
    from screener import run
    published = tmp_path / "gems.json"
    monkeypatch.setattr(run, "PUBLISHED_GEMS", published)
    out = tmp_path / "out"
    _write_gems(published, run, kr=[_gem("kr", "000001.KS", "지난주전자")])    # 미국은 null
    _write_gems(out / "gems.json", run, us=[_gem("us", "TRIAL", "Trial Run")], at="2026-12-16T03:00:00+00:00")
    _stub_collect(monkeypatch, run, kr=[_gem("kr", "000002.KS", "이번주전자")], us=_nasdaq_timeout())
    assert run.main(["--out", str(out)]) == 4
    d = json.loads((out / "gems.json").read_text(encoding="utf-8"))
    assert d["us"] is None and "us" not in d["generated_at_by_market"] and _tickers(d, "kr") == ["000002.KS"]


def test_failure_log_has_the_lines_the_operator_is_told_to_look_for(tmp_path, monkeypatch, capsys):
    # 자기 점검의 안내(tools/selfcheck.py 의 HINT_GEMS)와 주간 워크플로의 실패 표시는 실행 로그에서 '[us] 실패' 줄을
    # 찾으라고 한다. 그 줄과, 지난 목록을 어떻게 했는지 알리는 줄이 로그에 있어야 한다. 줄 머리와 핵심 낱말만 본다
    # (문장을 다듬어도 깨지지 않게). 자기 점검 쪽 문구는 그쪽 시험(tools/dev/tests/test_selfcheck.py)이 "'[us] 실패'" 로
    # 고정한다. 여기서 그 파일을 읽지 않는 까닭: 안내 문구만 고친 커밋에 주간 발굴이 시험 단계에서 멈추면 안 된다.
    from pathlib import Path
    from screener import run
    root = Path(__file__).resolve().parents[2]
    assert "'실패' 줄" in (root / ".github" / "workflows" / "gems-weekly.yml").read_text(encoding="utf-8")
    published = tmp_path / "gems.json"
    monkeypatch.setattr(run, "PUBLISHED_GEMS", published)
    _write_gems(published, run, kr=[_gem("kr", "000001.KS", "지난주전자")], us=[_gem("us", "OLDCO", "OldCo")])
    _stub_collect(monkeypatch, run, kr=[_gem("kr", "000002.KS", "이번주전자")], us=_nasdaq_timeout())
    assert run.main(["--out", str(tmp_path / "out")]) == 4
    said = capsys.readouterr().out.splitlines()
    assert any(ln.startswith("[us] 실패") for ln in said) and not any(ln.startswith("[kr] 실패") for ln in said)
    kept = [ln for ln in said if ln.startswith("[us] ") and "지난 목록" in ln]
    assert len(kept) == 1 and _LAST_WEEK in kept[0] and "그대로" in kept[0], kept
    summary = [ln for ln in said if ln.startswith("받지 못한 시장")]
    assert len(summary) == 1 and "us(" in summary[0] and "kr(" not in summary[0], summary
    us_said = summary[0].split("us(")[1].split(")")[0]
    assert "그대로" in us_said and "비어" not in us_said, summary


# ── 종목 목록이 비정상으로 작으면 실패로 본다 ───────────────────────────────────
class _FakeResponse:
    def __init__(self, payload, status=200):
        import json
        self._payload, self.status_code, self.text = payload, status, json.dumps(payload)

    def json(self):
        return self._payload


def _fake_transport(monkeypatch, tmp_path, respond):
    """net 의 요청·재시도·캐시 경로는 그대로 타고 전송(requests)만 바꾼다.
    respond(url, params) → 본문(HTTP 200 으로 온다), 상태 코드를 정한 _FakeResponse, 또는 예외. 반환: 실제로 나간 요청 목록."""
    from screener import net
    sent = []

    class Session:
        def get(self, url, params=None, headers=None, timeout=None):
            sent.append((url, params))
            r = respond(url, params)
            if isinstance(r, Exception):
                raise r
            return r if isinstance(r, _FakeResponse) else _FakeResponse(r)

    session = Session()
    monkeypatch.setattr(net, "_session", lambda: session)
    monkeypatch.setattr(net, "CACHE_ROOT", tmp_path / "cache")
    monkeypatch.setattr(net.time, "sleep", lambda s: None)          # 재시도 사이 대기 생략(표준 time.sleep 자체가 바뀐다)
    return sent


def _nasdaq_rows(n):
    return [{"symbol": f"T{i:04d}", "name": f"Test {i} Inc. Common Stock", "lastsale": "$10.00",
             "marketCap": "1000000000.00", "volume": "1000", "sector": "Technology", "industry": "Software",
             "country": "United States", "ipoyear": "2001"} for i in range(n)]


def test_nasdaq_list_error_body_is_a_failure_and_is_not_cached(tmp_path, monkeypatch):
    # 나스닥 목록 API 는 오류일 때도 HTTP 200 에 표 없는 본문을 준다. 그대로 두면 종목 0개로 끝까지 돌아
    # '이번 주 통과 종목 없음'이 공개되고, 그 응답이 캐시에 남아 다시 돌려도 같은 결과가 나온다.
    import pytest
    from screener import net
    sent = _fake_transport(monkeypatch, tmp_path,
                           lambda url, params: {"data": None, "message": "error", "status": {"rCode": 400}})
    with pytest.raises(net.FetchError):
        us_sec.fetch_nasdaq_list()
    first = len(sent)
    assert first >= 1
    with pytest.raises(net.FetchError):
        us_sec.fetch_nasdaq_list()
    assert len(sent) > first                                        # 캐시에서 꺼내지 않고 다시 물었다


def test_nasdaq_list_cut_short_is_a_failure(tmp_path, monkeypatch):
    # 정상 목록은 7천 개 안팎이다. 그 절반에도 못 미치면(3천 개 미만) 잘린 목록으로 본다.
    import pytest
    from screener import net
    size = [25]
    sent = _fake_transport(monkeypatch, tmp_path, lambda url, params: {"data": {"rows": _nasdaq_rows(size[0])}})
    for n, size[0] in enumerate((25, 2999, 2999), 1):
        with pytest.raises(net.FetchError):
            us_sec.fetch_nasdaq_list()
        assert len(sent) == n                                       # 잘린 목록은 캐시에 남기지 않고 매번 다시 묻는다


def test_nasdaq_list_at_the_minimum_size_is_accepted(tmp_path, monkeypatch):
    _fake_transport(monkeypatch, tmp_path, lambda url, params: {"data": {"rows": _nasdaq_rows(3000)}})
    assert len(us_sec.fetch_nasdaq_list()) == 3000


def test_nasdaq_list_request_that_times_out_is_a_failure_after_retries(tmp_path, monkeypatch):
    # 2026-12-20 주간 실행에서 실제로 난 일: 목록 요청이 응답 없이 시간 초과 → 네 번 묻고 실패로 알린다.
    import pytest
    import requests
    from screener import net
    sent = _fake_transport(monkeypatch, tmp_path,
                           lambda url, params: requests.exceptions.ReadTimeout("Read timed out. (read timeout=90)"))
    with pytest.raises(net.FetchError, match="재시도 소진"):
        us_sec.fetch_nasdaq_list()
    assert len(sent) == 4
    with pytest.raises(net.FetchError):
        us_sec.fetch_nasdaq_list()
    assert len(sent) == 8                                           # 실패는 캐시에 남지 않는다


def test_fetch_error_text_is_one_line(tmp_path, monkeypatch):
    # 오류 문구에는 응답 본문의 앞부분이 실린다(차단 페이지의 HTML 등). 줄바꿈이 그대로면 로그 한 줄이 여러 줄로 갈라지고
    # 본문의 줄이 로그의 줄 머리에 온다(GitHub Actions 는 '::' 로 시작하는 로그 줄을 명령으로 읽는다). 문구는 한 줄로 접는다.
    import pytest
    from screener import net

    class Page(_FakeResponse):
        def __init__(self, text, status):
            super().__init__(None, status)
            self.text = text

        def json(self):
            raise ValueError("JSON 이 아니다")

    body = "<html>\r\n<head><title>Access Denied</title></head>\n::notice::x\n\t</html>"
    for status, head in ((403, "HTTP 403"), (200, "재시도 소진")):
        _fake_transport(monkeypatch, tmp_path / str(status), lambda url, params: Page(body, status))
        with pytest.raises(net.FetchError) as e:
            net.get_json("https://api.nasdaq.com/api/analyst/T1/targetprice", kind="nasdaq_fc")
        said = str(e.value)
        assert said.startswith(head) and "Access Denied" in said and "::notice::x" in said, said
        assert said == " ".join(said.split()), said                  # 줄바꿈 · 탭 · 이어진 공백이 없다
    assert str(net.FetchError("a\n  b")) == "a b"


def test_nasdaq_list_of_normal_size_is_parsed_and_cached(tmp_path, monkeypatch):
    sent = _fake_transport(monkeypatch, tmp_path, lambda url, params: {"data": {"rows": _nasdaq_rows(7000)}})
    rows = us_sec.fetch_nasdaq_list()                                # 실제 목록은 7천 개 안팎이다
    assert len(rows) == 7000 and rows[0]["ticker"] == "T0000" and rows[0]["mcap"] == 1e9
    assert len(us_sec.fetch_nasdaq_list()) == len(rows) and len(sent) == 1      # 둘째는 캐시


# ── 애널리스트 자료가 막혀도 실행 시간을 다 쓰지 않는다 (screener/us_sec.py · net.FailStreak) ──
def _nasdaq_reply(data=None, rcode=200, bcode=None):
    """나스닥 애널리스트 API 본문. 이 API 는 오류도 HTTP 200 으로 주고 본문의 status.rCode 로 알린다.
    자료가 없는 종목은 rCode 200 에 data 가 null 이고 bCodeMessage 에 1002(No record found)가 온다."""
    msgs = [{"code": bcode, "errorMessage": "No record found." if bcode == 1002 else "error"}] if bcode else None
    return {"data": data, "message": None, "status": {"rCode": rcode, "bCodeMessage": msgs, "developerMessage": None}}


def _analyst_transport(monkeypatch, outcomes):
    """net.get_json 을 바꿔 끼운다. outcomes 는 호출 순서대로의 결과(예외면 던진다). 다 쓰면 마지막 것을 되풀이.
    반환: 실제로 나간 요청 목록."""
    from screener import net
    sent = []

    def get_json(url, **kw):
        sent.append(url)
        r = outcomes[min(len(sent), len(outcomes)) - 1]
        if isinstance(r, Exception):
            raise r
        return r

    monkeypatch.setattr(net, "get_json", get_json)
    return sent


def test_analyst_requests_stop_after_consecutive_failures(monkeypatch):
    # 나스닥 애널리스트 주소가 응답을 붙잡아 두면 종목마다 재시도가 끝날 때까지 기다린다(약 600건 × 2분).
    # 주간 작업 제한 시간(90분)을 넘기면 한국 목록까지 커밋되지 못한다. 연달아 실패하면 그 실행에서는 더 묻지 않는다.
    from screener import net
    sent = _analyst_transport(monkeypatch, [net.FetchError("재시도 소진: api.nasdaq.com (Read timed out.)")])
    streak = net.FailStreak(limit=6)                                # run_us 가 실행마다 하나 만든다
    got = ([us_sec.analyst_forecast(f"T{i}", streak) for i in range(30)]
           + [us_sec.analyst_coverage(f"T{i}", streak) for i in range(30)])
    assert got == [None] * 60                                       # 호출은 None 을 돌려준다(그만 묻은 실행은 run_us 가 수집 실패로 본다)
    assert len(sent) == 6                                           # 여섯 번 연달아 실패한 뒤로는 요청이 나가지 않는다
    assert (streak.asked, streak.failed, streak.stopped) == (60, 60, True)
    assert "연달아" in streak.why                                   # 로그에 남길 까닭


def test_analyst_failures_that_are_not_consecutive_do_not_stop_requests(monkeypatch):
    from screener import net
    err = net.FetchError("503 api.nasdaq.com")
    ok = _nasdaq_reply({"consensusOverview": {"buy": "3", "hold": "1", "sell": "0", "priceTarget": "$12.50"}})
    sent = _analyst_transport(monkeypatch, [err] * 5 + [ok] + [err] * 5 + [ok])
    streak = net.FailStreak(limit=6)
    got = [us_sec.analyst_coverage(f"T{i}", streak) for i in range(12)]
    assert len(sent) == 12                                          # 중간에 성공이 끼면 끊지 않는다
    assert got[5] == {"n": 4, "target": 12.5} and got[11] == {"n": 4, "target": 12.5}
    assert (streak.asked, streak.failed, streak.stopped) == (12, 10, False)


def test_analyst_requests_stop_when_the_time_budget_runs_out(monkeypatch):
    # 실패가 띄엄띄엄 나면(성공이 사이에 끼면) '연달아 실패' 기준에는 걸리지 않는다. 붙잡힌 요청 한 건이 2분쯤 걸리므로
    # 몇 건에 하나만 그래도 이 단계가 한 시간을 넘겨 주간 작업 제한 시간(90분)에 걸리고, 그러면 한국 목록까지 커밋되지 못한다.
    # 정해 둔 시간을 넘기면 그 실행에서는 더 묻지 않는다.
    from screener import net
    now = [0.0]                                                     # 가짜 시계(초)
    ok = _nasdaq_reply({"consensusOverview": {"buy": "3", "hold": "1", "sell": "0", "priceTarget": "$12.50"}})
    sent = []

    def get_json(url, **kw):
        sent.append(url)
        hung = len(sent) % 3 == 0                                   # 셋에 하나가 붙잡힌다(연달아 실패는 없다)
        now[0] += 137 if hung else 2                                # 붙잡힌 요청은 재시도 끝까지 137초, 정상은 2초
        if hung:
            raise net.FetchError("재시도 소진: api.nasdaq.com (Read timed out.)")
        return ok

    monkeypatch.setattr(net, "get_json", get_json)
    streak = net.FailStreak(limit=6, budget=600, clock=lambda: now[0])
    got = [us_sec.analyst_coverage(f"T{i}", streak) for i in range(60)]
    assert len(sent) == 15                                          # 요청 3건에 141초 → 15번째 뒤(705초)에 600초를 넘긴다
    assert got[15:] == [None] * 45                                  # 그 뒤는 묻지 않고 '받지 못함'으로 센다
    assert (streak.asked, streak.failed, streak.stopped) == (60, 5 + 45, True)
    assert "시간" in streak.why and "연달아" not in streak.why


def test_fail_streak_keeps_the_reason_of_the_first_failed_request():
    # 로그에 남길 까닭은 처음 실패한 요청의 것 하나다(뒤의 실패나, 멈춘 뒤 건너뛴 호출의 것으로 덮어쓰지 않는다).
    import pytest
    from screener import net

    def fail(why):
        raise net.FetchError(why)

    streak = net.FailStreak(limit=2)
    assert streak.first_error is None
    for why in ("재시도 소진: a (Read timed out.)", "HTTP 403 b"):
        with pytest.raises(net.FetchError):
            streak.call(lambda: fail(why))
    with pytest.raises(net.FetchError):
        streak.call(lambda: "묻지 않는다")                            # 멈춘 뒤라 요청 없이 실패한다
    assert streak.stopped and streak.first_error == "재시도 소진: a (Read timed out.)"
    late = net.FailStreak(limit=2, budget=-1)                         # 시간 예산이 이미 지났다: 한 건도 묻지 않는다
    with pytest.raises(net.FetchError):
        late.call(lambda: "묻지 않는다")
    assert late.stopped and late.first_error is None                  # 건너뛴 호출은 '실패한 요청'이 아니다


def test_fail_streak_keeps_the_reason_of_the_last_failed_request_too():
    # 처음 실패가 따로 난 한 건이면 그 까닭만으로는 뒤에서 그만 묻게 만든 실패를 알 수 없다. 마지막으로 실패한 요청의
    # 까닭도 남긴다. 처음 것은 사이에 성공이 끼어도 그대로이고, 건너뛴 호출은 어느 쪽에도 치지 않는다.
    import pytest
    from screener import net

    def fail(why):
        raise net.FetchError(why)

    streak = net.FailStreak(limit=2)
    assert streak.last_error is None
    with pytest.raises(net.FetchError):
        streak.call(lambda: fail("HTTP 400 a"))
    assert (streak.first_error, streak.last_error) == ("HTTP 400 a", "HTTP 400 a")
    assert streak.call(lambda: "ok") == "ok"
    for why in ("재시도 소진: b (Read timed out.)", "재시도 소진: c (Read timed out.)"):
        with pytest.raises(net.FetchError):
            streak.call(lambda: fail(why))
    with pytest.raises(net.FetchError):
        streak.call(lambda: "묻지 않는다")                            # 멈춘 뒤라 요청 없이 실패한다
    assert streak.stopped
    assert (streak.first_error, streak.last_error) == ("HTTP 400 a", "재시도 소진: c (Read timed out.)")


def test_fail_streak_stays_stopped_when_a_call_already_out_succeeds_later():
    # 그만 묻기로 한 뒤, 그때 나가 있던 요청이 성공으로 돌아와도 다시 묻기 시작하지 않는다
    # (다시 묻으면 붙잡힌 요청을 건마다 2분 남짓 더 기다린다).
    import threading
    import pytest
    from screener import net
    streak, gate, started, late = net.FailStreak(limit=2), threading.Event(), threading.Event(), []

    def slow_ok():
        started.set()
        gate.wait(5)
        return "late"

    def fail():
        raise net.FetchError("재시도 소진")

    th = threading.Thread(target=lambda: late.append(streak.call(slow_ok)))
    th.start()
    assert started.wait(5)
    for _ in range(2):
        with pytest.raises(net.FetchError):
            streak.call(fail)
    gate.set()
    th.join(5)
    ran = []
    with pytest.raises(net.FetchError):
        streak.call(lambda: ran.append(1))
    assert late == ["late"] and ran == [] and (streak.asked, streak.failed, streak.stopped) == (4, 3, True)


def test_analyst_error_body_is_a_failure_and_is_not_cached(tmp_path, monkeypatch):
    # 이 API 는 오류도 HTTP 200 으로 준다. 그런 본문을 '의견을 낸 애널리스트 0명'으로 읽으면 모든 종목에 '관심 밖' 표시가
    # 붙고 A 갈래 구성이 달라진 목록이 정상처럼 공개된다. 요청 실패로 세고, 캐시에도 남기지 않는다.
    from screener import net
    sent = _fake_transport(monkeypatch, tmp_path, lambda url, params: _nasdaq_reply(rcode=400, bcode=1001))
    streak = net.FailStreak(limit=6)
    assert us_sec.analyst_coverage("T1", streak) is None            # {"n": 0}(애널리스트 없음)이 아니다
    assert us_sec.analyst_forecast("T1", streak) is None
    assert (streak.asked, streak.failed) == (2, 2)
    first = len(sent)
    assert us_sec.analyst_coverage("T1", streak) is None and len(sent) > first      # 캐시에서 꺼내지 않고 다시 물었다


def test_analyst_404_and_empty_reply_are_failures_and_are_not_cached(tmp_path, monkeypatch):
    # 정상일 때 이 API 는 자료가 없는 종목에도 HTTP 200 과 1002 를 준다(2026-12-15 실행의 응답 599건 가운데 404 는 없었다).
    # 그러니 404 나 빈 본문(null)이 온다면 주소가 바뀌었거나 막힌 것이다. '자료 없는 종목'으로 넘기면 무더기로 와도
    # 받지 못한 건수에 잡히지 않아, 그 자료 없이 판정한 목록이 정상처럼 공개된다.
    from screener import net
    replies = iter([_FakeResponse({}, status=404), None, _FakeResponse({}, status=404)])
    sent = _fake_transport(monkeypatch, tmp_path, lambda url, params: next(replies))
    streak = net.FailStreak(limit=6)
    assert us_sec.analyst_coverage("T1", streak) is None            # 404
    assert us_sec.analyst_forecast("T2", streak) is None            # 본문이 null
    assert (streak.asked, streak.failed) == (2, 2)
    assert us_sec.analyst_coverage("T1", streak) is None and len(sent) == 3         # 404 를 캐시에 남기지 않고 다시 물었다


def test_analyst_reply_is_read_only_when_its_status_says_ok(tmp_path, monkeypatch):
    from screener import net
    overview = {"consensusOverview": {"buy": 3, "hold": 1, "sell": 0, "priceTarget": 12.5}}
    replies = iter([{"data": None}, _nasdaq_reply(overview, rcode=500), _nasdaq_reply(overview)])
    _fake_transport(monkeypatch, tmp_path, lambda url, params: next(replies))
    streak = net.FailStreak(limit=6)
    assert us_sec.analyst_coverage("T1", streak) is None            # status 가 없는 본문
    assert us_sec.analyst_coverage("T1", streak) is None            # 자료가 실려 있어도 rCode 가 200 이 아니면 읽지 않는다
    assert us_sec.analyst_coverage("T1", streak) == {"n": 4, "target": 12.5}
    assert (streak.asked, streak.failed) == (3, 2)


def test_analyst_reply_that_says_ok_without_data_or_the_no_record_code_is_a_failure(tmp_path, monkeypatch):
    # rCode 200 이어도 자료(data)가 없고 '자료 없음'(1002)도 아니면 정상 응답이 아니다. '의견을 낸 애널리스트 0명'으로 읽지 않는다.
    from screener import net
    replies = iter([_nasdaq_reply(), _nasdaq_reply(bcode=1001), _nasdaq_reply([]), _nasdaq_reply(["x"]), _nasdaq_reply("x"),
                    _nasdaq_reply(bcode=1002)])
    sent = _fake_transport(monkeypatch, tmp_path, lambda url, params: next(replies))
    streak = net.FailStreak(limit=6)
    for why in ("data 도 코드도 없다", "1002 가 아닌 코드", "data 가 빈 목록", "data 가 목록", "data 가 글자"):
        assert us_sec.analyst_coverage("T1", streak) is None, why
    assert (streak.asked, streak.failed, len(sent)) == (5, 5, 5)    # 모두 요청 실패로 세고, 캐시에 남기지 않아 매번 다시 물었다
    assert us_sec.analyst_coverage("T1", streak) == {"n": 0, "target": None}


def test_analyst_reply_whose_status_has_another_shape_is_a_failure(tmp_path, monkeypatch):
    # 막힌 날의 본문은 모양부터 다를 수 있다(status 가 글자, bCodeMessage 가 글자 · 글자 목록 · 숫자). 그런 본문을 가리다
    # 오류가 나면 요청 실패로 세어지지 않아 '연달아 실패'에 들지 않는다 → 목록 끝에서 막히기 시작한 날에 그만 묻지 않고,
    # 끝의 종목들이 커버리지 없이 판정된 목록이 그대로 나간다. 모양이 다른 본문도 '정상이 아닌 응답'(요청 실패)이다.
    from screener import net
    odd = [{"data": None, "message": None, "status": "Service Unavailable"},
           {"data": None, "message": None, "status": {"rCode": 200, "bCodeMessage": "No record found."}},
           {"data": None, "message": None, "status": {"rCode": 200, "bCodeMessage": ["No record found."]}},
           {"data": None, "message": None, "status": {"rCode": 200, "bCodeMessage": 1002}}]
    replies = iter(odd)
    sent = _fake_transport(monkeypatch, tmp_path, lambda url, params: next(replies))
    streak = net.FailStreak(limit=len(odd))
    for body in odd:
        assert us_sec.analyst_coverage("T1", streak) is None, body
    assert (streak.asked, streak.failed, len(sent)) == (4, 4, 4)    # 모두 요청 실패로 세고, 캐시에 남기지 않아 매번 다시 물었다
    assert streak.stopped and "연달아 4번" in streak.why             # '연달아 실패'에도 든다


def test_analyst_reply_of_any_other_odd_shape_is_a_failure_too(tmp_path, monkeypatch):
    # 위의 네 본문만이 아니다. status 가 숫자 · 목록 · 참거짓일 때, status 는 표가 아닌데 data 는 표일 때, 본문 자체가 표가
    # 아닐 때, bCodeMessage 가 목록이 아니라 표 하나이거나 빈 목록일 때, status 에 rCode 가 없거나 null 일 때(data 가 차 있든
    # 자료 없음 표가 있든)도 예외 없이 요청 실패로 센다.
    from screener import net
    no_record = {"code": 1002, "errorMessage": "No record found."}
    odd = [{"data": None, "status": 503}, {"data": None, "status": ["x"]}, {"data": None, "status": True},
           {"data": {"consensusOverview": {"buy": 3, "hold": 1, "sell": 0}}, "status": "OK"},
           [], ["x"], "blocked", 7,
           {"data": None, "status": {"rCode": 200, "bCodeMessage": no_record}},
           {"data": None, "status": {"rCode": 200, "bCodeMessage": []}},
           {"data": {"consensusOverview": {"buy": 3, "hold": 1, "sell": 0}}, "status": {}},
           {"data": None, "status": {"bCodeMessage": [no_record]}},
           {"data": None, "status": {"rCode": None, "bCodeMessage": [no_record]}}]
    replies = iter(odd)
    sent = _fake_transport(monkeypatch, tmp_path, lambda url, params: next(replies))
    streak = net.FailStreak(limit=len(odd))
    for body in odd:
        assert us_sec.analyst_coverage("T1", streak) is None, body
    assert (streak.asked, streak.failed, len(sent)) == (len(odd),) * 3      # 모두 요청 실패로 세고 캐시에 남기지 않았다
    assert streak.stopped                                                   # '연달아 실패'에도 든다


def test_analyst_no_record_reply_means_no_coverage_and_is_cached(tmp_path, monkeypatch):
    # 진짜 '자료 없음'(rCode 200 + 1002)은 실패가 아니다. 의견을 낸 애널리스트가 없는 종목이다.
    from screener import net
    sent = _fake_transport(monkeypatch, tmp_path, lambda url, params: _nasdaq_reply(bcode=1002))
    streak = net.FailStreak(limit=6)
    assert us_sec.analyst_coverage("T1", streak) == {"n": 0, "target": None}
    assert us_sec.analyst_forecast("T1", streak) is None
    assert (streak.asked, streak.failed) == (2, 0)
    assert us_sec.analyst_coverage("T1", streak) == {"n": 0, "target": None} and len(sent) == 2     # 셋째 호출은 캐시


def test_analyst_no_record_code_counts_even_when_other_notes_are_not_tables(tmp_path, monkeypatch):
    # bCodeMessage 목록에 표가 아닌 원소가 섞여 있어도 1002(자료 없음)인 표가 있으면 '자료 없음'으로 읽는다.
    # 표가 아닌 원소는 건너뛰므로 원소의 순서에 따라 판정이 달라지지 않는다.
    from screener import net
    no_record = {"code": 1002, "errorMessage": "No record found."}
    replies = iter([{"data": None, "status": {"rCode": 200, "bCodeMessage": notes}}
                    for notes in (["x", no_record], [no_record, 7])])
    _fake_transport(monkeypatch, tmp_path, lambda url, params: next(replies))
    streak = net.FailStreak(limit=6)
    assert us_sec.analyst_coverage("T1", streak) == {"n": 0, "target": None}
    assert us_sec.analyst_coverage("T2", streak) == {"n": 0, "target": None}
    assert (streak.asked, streak.failed) == (2, 0)


# ── 수집 고장이 '정상 결과'처럼 공개되는 길을 막는다 ───────────────────────────
def test_track_that_vanishes_is_treated_as_collection_failure(tmp_path, monkeypatch):
    # 지난주에 12종목이던 갈래가 예외 없이 통째로 비었다(SEC·네이버·주가 응답이 비거나 막힌 날의 모습).
    # '이번 주 통과 종목 없음'으로 공개하지 않고, 수집 고장으로 보아 지난 목록을 그대로 둔다.
    import json
    from screener import run
    published = tmp_path / "gems.json"
    monkeypatch.setattr(run, "PUBLISHED_GEMS", published)
    _write_gems(published, run, kr=[_gem("kr", "000001.KS", "지난주전자")],
                us=[_gem("us", f"OLD{i:02d}", f"Old {i:02d}") for i in range(12)])
    _stub_collect(monkeypatch, run, kr=[_gem("kr", "000002.KS", "이번주전자")], us=[])
    out = tmp_path / "out"
    assert run.main(["--out", str(out)]) == 4
    got = json.loads((out / "gems.json").read_text(encoding="utf-8"))
    assert _tickers(got, "us") == [f"OLD{i:02d}" for i in range(12)]
    assert got["generated_at_by_market"]["us"] == _LAST_WEEK
    assert _tickers(got, "kr") == ["000002.KS"]


def test_b_track_that_vanishes_is_treated_as_collection_failure(tmp_path, monkeypatch):
    # 갈래마다 본다. 주가 원천이 막히면 A 는 남고 B(고점 대비 하락을 보는 갈래)만 통째로 빈다.
    import json
    from screener import run
    published = tmp_path / "gems.json"
    monkeypatch.setattr(run, "PUBLISHED_GEMS", published)
    _write_gems(published, run, us={"A": [_gem("us", "OLDA", "Old A")],
                                    "B": [_gem("us", f"OLD{i:02d}", f"Old {i:02d}") for i in range(12)]})
    _stub_collect(monkeypatch, run, us={"A": [_gem("us", "NEWA", "New A")], "B": []})
    out = tmp_path / "out"
    assert run.main(["--market", "us", "--out", str(out)]) == 4
    got = json.loads((out / "gems.json").read_text(encoding="utf-8"))
    assert _tickers(got, "us") == ["OLDA"] and len(got["us"]["B"]) == 12


def test_small_track_may_become_empty(tmp_path, monkeypatch):
    # 지난주에 두 종목뿐이던 갈래가 비는 것은 있을 수 있는 일이다 → 그대로 공개한다.
    import json
    from screener import run
    published = tmp_path / "gems.json"
    monkeypatch.setattr(run, "PUBLISHED_GEMS", published)
    _write_gems(published, run, us=[_gem("us", "OLD1", "Old 1"), _gem("us", "OLD2", "Old 2")])
    _stub_collect(monkeypatch, run, us=[])
    out = tmp_path / "out"
    assert run.main(["--market", "us", "--out", str(out)]) == 0
    got = json.loads((out / "gems.json").read_text(encoding="utf-8"))
    assert got["us"] == {"A": [], "B": []} and got["generated_at_by_market"]["us"] != _LAST_WEEK


def test_vanish_guard_starts_at_the_documented_size(tmp_path, monkeypatch):
    # 기준은 '지난 목록에 SUSPECT_EMPTY_FROM(10)개 이상': 9개이던 갈래가 비는 것은 받아들이고, 10개부터는 수집 고장으로 본다.
    from screener import run
    published = tmp_path / "gems.json"
    monkeypatch.setattr(run, "PUBLISHED_GEMS", published)
    _stub_collect(monkeypatch, run, us=[])
    for n, code in ((run.SUSPECT_EMPTY_FROM - 1, 0), (run.SUSPECT_EMPTY_FROM, 4)):
        _write_gems(published, run, us=[_gem("us", f"OLD{i:02d}", f"Old {i:02d}") for i in range(n)])
        assert run.main(["--market", "us", "--out", str(tmp_path / f"out{n}")]) == code, n


def test_vanish_guard_compares_with_the_published_list_not_with_a_local_run(tmp_path, monkeypatch):
    # '통째로 빔' 판정의 기준선도 공개본이다. 직전 로컬 실행이 --limit 시험이라 몇 종목뿐이어도 기준선이 낮아지지 않는다.
    import json
    from screener import run
    published = tmp_path / "gems.json"
    monkeypatch.setattr(run, "PUBLISHED_GEMS", published)
    out = tmp_path / "out"
    _write_gems(published, run, us=[_gem("us", f"OLD{i:02d}", f"Old {i:02d}") for i in range(12)])
    _write_gems(out / "gems.json", run, us=[_gem("us", "TRIAL", "Trial Run")], at="2026-12-16T03:00:00+00:00")
    _stub_collect(monkeypatch, run, us=[])
    assert run.main(["--market", "us", "--out", str(out)]) == 4
    assert len(json.loads((out / "gems.json").read_text(encoding="utf-8"))["us"]["A"]) == 12


def test_vanish_guard_counts_the_last_list_itself_when_its_counts_are_missing(tmp_path, monkeypatch):
    # 지난 파일에 갈래별 개수(us_all_counts)가 없어도(손으로 고친 파일 등) 목록 길이로 기준선을 잡는다.
    import json
    from screener import run
    published = tmp_path / "gems.json"
    monkeypatch.setattr(run, "PUBLISHED_GEMS", published)
    d = _write_gems(published, run, us=[_gem("us", f"OLD{i:02d}", f"Old {i:02d}") for i in range(12)])
    del d["us_all_counts"]
    published.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    _stub_collect(monkeypatch, run, us=[])
    out = tmp_path / "out"
    assert run.main(["--market", "us", "--out", str(out)]) == 4
    assert len(json.loads((out / "gems.json").read_text(encoding="utf-8"))["us"]["A"]) == 12


def test_track_that_shrinks_but_is_not_empty_is_published(tmp_path, monkeypatch):
    # '통째로 빔'은 0개가 된 경우만이다. 12종목이던 갈래가 한 종목으로 준 것은 있을 수 있는 일로 보고 그대로 공개한다.
    import json
    from screener import run
    published = tmp_path / "gems.json"
    monkeypatch.setattr(run, "PUBLISHED_GEMS", published)
    _write_gems(published, run, us=[_gem("us", f"OLD{i:02d}", f"Old {i:02d}") for i in range(12)])
    _stub_collect(monkeypatch, run, us=[_gem("us", "NEWCO", "NewCo")])
    out = tmp_path / "out"
    assert run.main(["--market", "us", "--out", str(out)]) == 0
    assert _tickers(json.loads((out / "gems.json").read_text(encoding="utf-8")), "us") == ["NEWCO"]


def test_vanish_guard_has_no_baseline_when_only_a_local_run_has_the_list(tmp_path, monkeypatch):
    # 기준선도 공개본뿐이다. 공개본에 그 시장이 없으면(null) 출력 폴더에 남은 12종목짜리 목록을 기준선으로 삼지 않는다.
    import json
    from screener import run
    published = tmp_path / "gems.json"
    monkeypatch.setattr(run, "PUBLISHED_GEMS", published)
    out = tmp_path / "out"
    _write_gems(published, run, kr=[_gem("kr", "000001.KS", "지난주전자")])    # 미국은 null
    _write_gems(out / "gems.json", run, us=[_gem("us", f"LOC{i:02d}", f"Local {i:02d}") for i in range(12)],
                at="2026-12-16T03:00:00+00:00")
    _stub_collect(monkeypatch, run, us=[])
    assert run.main(["--market", "us", "--out", str(out)]) == 0
    assert json.loads((out / "gems.json").read_text(encoding="utf-8"))["us"] == {"A": [], "B": []}


def _no_stock_passed(limit=None, app=None):
    """예외 없이 끝났지만 재무 관문을 통과한 종목이 하나도 없는 수집 결과(재무 자료 요청이 전부 실패한 날의 모습)."""
    return {"A": [], "B": []}, {"listed": 5000, "health_pass": 0, "health_provisional": 0}, []


def test_market_where_no_stock_passes_the_financial_gate_is_a_collection_failure(tmp_path, monkeypatch):
    # 수천 종목 가운데 재무 관문을 통과(잠정 포함)한 종목이 하나도 없는 결과는 있을 수 없다. 견줄 지난 목록이 없어도
    # (미국이 null 인 공개본, 형식을 올린 직후) '이번 주 통과 종목 없음'으로 공개하지 않는다.
    import json
    from screener import run
    published = tmp_path / "gems.json"
    monkeypatch.setattr(run, "PUBLISHED_GEMS", published)
    _write_gems(published, run, kr=[_gem("kr", "000001.KS", "지난주전자")])    # 미국은 null (2026-12-20 이후 main 의 상태)
    _stub_collect(monkeypatch, run, kr=[_gem("kr", "000002.KS", "이번주전자")])
    monkeypatch.setattr(run, "run_us", _no_stock_passed)
    out = tmp_path / "out"
    assert run.main(["--out", str(out)]) == 4
    d = json.loads((out / "gems.json").read_text(encoding="utf-8"))
    assert d["us"] is None and _tickers(d, "kr") == ["000002.KS"]


def test_market_where_every_passing_stock_is_provisional_is_published(tmp_path, monkeypatch):
    # '재무 관문 통과 0'은 잠정 통과까지 없을 때다. DART 키 없이 돈 한국은 영업현금흐름을 확인하지 못해 통과가 모두 '잠정'이다.
    # 그것을 수집 고장으로 보면 정상으로 받은 한국 목록이 매주 지난 것에 머문다.
    import json
    from screener import run
    published = tmp_path / "gems.json"
    monkeypatch.setattr(run, "PUBLISHED_GEMS", published)
    _write_gems(published, run, kr=[_gem("kr", f"{i:05d}0.KS", f"지난{i:02d}") for i in range(12)])
    _stub_collect(monkeypatch, run)
    monkeypatch.setattr(run, "run_kr", lambda limit=None, app=None: (
        _tracks([_gem("kr", "000990.KS", "이번주전자")]), {"listed": 4335, "health_pass": 0, "health_provisional": 223}, []))
    out = tmp_path / "out"
    assert run.main(["--market", "kr", "--out", str(out)]) == 0
    assert _tickers(json.loads((out / "gems.json").read_text(encoding="utf-8")), "kr") == ["000990.KS"]


def test_trial_run_with_limit_is_not_judged_by_the_emptiness_guards(tmp_path, monkeypatch):
    # --limit 시험 실행은 몇 종목만 보므로 갈래가 비거나 재무 통과가 0 이어도 수집 고장으로 보지 않는다.
    import json
    from screener import run
    published = tmp_path / "gems.json"
    monkeypatch.setattr(run, "PUBLISHED_GEMS", published)
    _write_gems(published, run, us=[_gem("us", f"OLD{i:02d}", f"Old {i:02d}") for i in range(12)])
    _stub_collect(monkeypatch, run)
    monkeypatch.setattr(run, "run_us", _no_stock_passed)
    out = tmp_path / "out"
    assert run.main(["--market", "us", "--limit", "5", "--out", str(out)]) == 0
    assert json.loads((out / "gems.json").read_text(encoding="utf-8"))["us"] == {"A": [], "B": []}


def _stub_us_sources(monkeypatch, run, symbols, exchanges=("NASDAQ",), analyst_fails=(), analyst_reply=None):
    """run_us 가 묻는 원천(나스닥 목록·SEC·주가·애널리스트)을 바꿔 끼운다. 회사마다 재무는 facts_fixture(건전),
    주가 자료는 없다. analyst_fails 에 든 종목의 애널리스트 요청은 실패한다(재시도 소진).
    그 밖의 애널리스트 응답은 analyst_reply(본문, 또는 주소를 받아 본문을 돌려주는 함수), 안 주면 '자료 없음'(정상 응답)이다."""
    from screener import net
    ciks = {f"{i:010d}": s for i, s in enumerate(symbols, 1)}
    monkeypatch.setattr(run.C, "EXCLUDE_APP_UNIVERSE", False)     # 종목 몇 개로는 '시총 상위 50' 컷을 정할 수 없다
    monkeypatch.setattr(run.us_sec, "fetch_nasdaq_list", lambda: [
        {"market": "us", "ticker": s, "name": f"{s} Inc. Common Stock", "price": 10.0, "mcap": 1e9, "volume": 1e6,
         "sector": "Technology", "industry": "", "country": "", "ipo_year": "", "excluded_reason": None}
        for s in symbols])
    monkeypatch.setattr(run.us_sec, "stage1", lambda today=None, log=None: dict.fromkeys(ciks))
    monkeypatch.setattr(run.us_sec, "submissions", lambda cik: {"sic": "3674", "sic_desc": "", "tickers": [ciks[cik]],
                                                                 "exchanges": list(exchanges)})
    monkeypatch.setattr(run.us_sec, "companyfacts", lambda cik: facts_fixture())
    monkeypatch.setattr(run.prices, "fetch_history", lambda ticker: [])

    def get_json(url, **kw):                                      # 애널리스트 두 주소만 이 길로 온다
        if any(f"/{s}/" in url for s in analyst_fails):
            raise net.FetchError(f"재시도 소진: {url} (Read timed out. (read timeout=30))")
        return (analyst_reply(url) if callable(analyst_reply) else analyst_reply) or _nasdaq_reply(bcode=1002)

    monkeypatch.setattr(net, "get_json", get_json)


def test_us_run_survives_null_in_sec_exchanges(monkeypatch):
    # SEC 제출목록의 exchanges 에는 null 이 섞인 회사가 실제로 있다(예: [null, "NYSE", "NYSE"]).
    # 그런 회사 하나 때문에 미국 전체가 죽으면 안 된다.
    from screener import run
    _stub_us_sources(monkeypatch, run, ["TDS"], exchanges=(None, "NYSE", "NYSE"))
    cands, funnel, evaluated = run.run_us()
    assert [e["ticker"] for e in evaluated] == ["TDS"] and funnel["joined"] == 1


def test_us_list_is_not_published_when_analyst_data_is_mostly_missing(monkeypatch):
    # 애널리스트 자료가 통째로 막힌 날: 그 자료 없이 판정하면 A 갈래에 드는 종목과 '관심 밖' 표시가 달라진다.
    # 그런 목록을 정상처럼 내보내지 않고 수집 실패로 알린다(run.main 이 지난 목록을 그대로 둔다).
    import pytest
    from screener import run
    from screener import net
    symbols = [f"S{i:02d}" for i in range(20)]
    _stub_us_sources(monkeypatch, run, symbols, analyst_fails=symbols)
    asked, answer = [], net.get_json
    monkeypatch.setattr(net, "get_json", lambda url, **kw: (asked.append(url), answer(url, **kw))[1])
    with pytest.raises(run.CollectError, match="애널리스트"):
        run.run_us()
    assert len(asked) <= 7, len(asked)        # 40건을 다 묻지 않는다: 연달아 6건 실패 + 그때 나가 있던 요청 하나(워커 2)


def test_us_list_is_not_published_when_analyst_replies_are_error_bodies(monkeypatch):
    # 막힌 날의 응답이 시간 초과가 아니라 HTTP 200 오류 본문으로 올 때도 같다.
    import pytest
    from screener import run
    _stub_us_sources(monkeypatch, run, [f"S{i:02d}" for i in range(20)], analyst_reply=_nasdaq_reply(rcode=403))
    with pytest.raises(run.CollectError, match="애널리스트"):
        run.run_us()


def test_us_run_gives_the_analyst_stage_a_time_budget(monkeypatch):
    # run_us 가 애널리스트 단계에 시간 예산(ANALYST_MAX_SECONDS)을 건다.
    # 예산이 이미 지난 것으로 두면 한 건도 묻지 않고, 받지 못한 자료가 많으므로 수집 실패가 된다.
    import pytest
    from screener import net, run
    _stub_us_sources(monkeypatch, run, [f"S{i:02d}" for i in range(20)])
    asked, answer = [], net.get_json
    monkeypatch.setattr(net, "get_json", lambda url, **kw: (asked.append(url), answer(url, **kw))[1])
    monkeypatch.setattr(run, "ANALYST_MAX_SECONDS", -1, raising=False)
    with pytest.raises(run.CollectError, match="애널리스트"):
        run.run_us()
    assert asked == []


def test_us_list_is_not_published_when_analyst_replies_cannot_be_read(monkeypatch):
    # 정상 표시(rCode 200)는 달고 왔지만 안쪽 모양이 바뀌어 읽다가 오류가 나는 응답도 받지 못한 것으로 센다.
    # 세지 않으면 종목마다 난 오류가 조용히 넘어가(_pmap), 그 자료 없이 판정한 목록이 정상처럼 나간다.
    import pytest
    from screener import run
    odd = _nasdaq_reply({"consensusOverview": ["모양이 바뀜"], "yearlyForecast": {"rows": ["모양이 바뀜"]}})
    _stub_us_sources(monkeypatch, run, [f"S{i:02d}" for i in range(20)], analyst_reply=odd)
    with pytest.raises(run.CollectError, match="애널리스트 자료 40건 중 40건"):
        run.run_us()


def test_unreadable_analyst_replies_are_recorded_in_the_funnel(monkeypatch):
    # 몇 건뿐이면 그 종목만 그 자료 없이 판정하되, 받지 못한 건수에는 넣어 깔때기에 남긴다.
    from screener import run
    odd = _nasdaq_reply({"consensusOverview": ["모양이 바뀜"], "yearlyForecast": {"rows": ["모양이 바뀜"]}})
    _stub_us_sources(monkeypatch, run, [f"S{i:02d}" for i in range(20)],
                     analyst_reply=lambda url: odd if "/S07/" in url else None)
    cands, funnel, evaluated = run.run_us()
    assert (funnel["analyst_asked"], funnel["analyst_failed"]) == (40, 2)


def test_us_list_is_not_published_when_more_than_a_tenth_of_analyst_requests_fail(monkeypatch, capsys):
    # 받지 못한 비율이 열에 하나를 넘으면(여기서는 40건 중 6건, 15%) 연달아 실패하지 않았어도 그 목록은 쓰지 않는다.
    import pytest
    from screener import run
    symbols = [f"S{i:02d}" for i in range(20)]
    _stub_us_sources(monkeypatch, run, symbols, analyst_fails=["S03", "S09", "S15"])
    with pytest.raises(run.CollectError, match="애널리스트 자료 40건 중 6건"):
        run.run_us()
    lines = [ln for ln in capsys.readouterr().out.splitlines() if "받지 못함" in ln]      # 그만 묻지 않은 실패에도 줄이 남는다
    assert len(lines) == 1 and "40건 중 6건" in lines[0] and "처음 실패한 요청" in lines[0], lines


def test_us_list_is_published_when_exactly_a_tenth_of_analyst_requests_fail(monkeypatch):
    # 기준은 '열에 하나를 넘으면'이다. 40건 중 4건(10%)까지는 그 종목만 그 자료 없이 판정한다.
    from screener import run
    _stub_us_sources(monkeypatch, run, [f"S{i:02d}" for i in range(20)], analyst_fails=["S05", "S15"])
    cands, funnel, evaluated = run.run_us()
    assert (funnel["analyst_asked"], funnel["analyst_failed"]) == (40, 4)


def test_us_list_is_published_when_few_analyst_requests_fail(monkeypatch):
    # 한두 종목의 요청 실패는 흔하다 → 그 종목만 그 자료 없이 판정하고, 건수를 깔때기에 남긴다.
    from screener import run
    symbols = [f"S{i:02d}" for i in range(20)]
    _stub_us_sources(monkeypatch, run, symbols, analyst_fails=["S07"])
    cands, funnel, evaluated = run.run_us()
    assert (funnel["analyst_asked"], funnel["analyst_failed"]) == (40, 2)
    assert len(evaluated) == 20


def test_us_list_is_not_published_when_analyst_requests_were_cut_off_by_the_time_budget(monkeypatch):
    # 그만 묻기로 한 실행은 받지 못한 비율이 낮아도 쓰지 않는다. 멈춘 뒤의 요청은 모두 건너뛰므로 빠진 자료가 목록의 끝
    # (시총이 작은 종목. '관심 밖' 표시가 몰린 곳)에 몰린다. 비율만 보면 끝의 한 토막이 통째로 빠진 목록이 정상처럼 나간다.
    import pytest
    from screener import net, run
    _stub_us_sources(monkeypatch, run, [f"S{i:02d}" for i in range(20)])
    asked, answer, real = [], net.get_json, net.FailStreak
    monkeypatch.setattr(net, "get_json", lambda url, **kw: (asked.append(url), answer(url, **kw))[1])
    # 가짜 시계: 40건 가운데 36건이 나간 뒤로는 정해 둔 시간이 지난 것으로 본다 → 남은 서너 건(10% 이하)을 건너뛴다
    monkeypatch.setattr(net, "FailStreak", lambda limit, budget=None: real(
        limit, budget=budget, clock=lambda: 1e9 if len(asked) >= 36 else 0.0))
    with pytest.raises(run.CollectError, match="정해 둔 시간"):
        run.run_us()
    assert 36 <= len(asked) <= 37, len(asked)


def test_us_list_is_not_published_when_analyst_requests_stopped_near_the_end(monkeypatch, capsys):
    # 커버리지 묶음의 끝에서 나스닥이 막히기 시작한 날: 연달아 실패해 그만 묻었고, 받지 못한 것은 열에 하나가 안 된다
    # (160건 중 12~13건). 그래도 끝의 12종목은 커버리지 없이 판정되므로 그 목록은 쓰지 않는다.
    # 끝을 12종목으로 잡은 까닭: 요청이 둘씩 나란히 나가므로, 막히기 직전에 나가 있던 요청 하나가 실패 다섯 건 뒤에 성공으로
    # 돌아오면 연속 수가 0 으로 돌아간다. 어떤 순서에서도 그만 묻게 되는 것은 끝의 실패가 5 + 6 = 11건 이상일 때다.
    import pytest
    from screener import net, run
    symbols = [f"S{i:02d}" for i in range(80)]
    tail = set(symbols[-12:])

    def reply(url):
        if url.endswith("/targetprice") and url.split("/")[-2] in tail:
            raise net.FetchError(f"재시도 소진: {url} (Read timed out. (read timeout=30))")

    _stub_us_sources(monkeypatch, run, symbols, analyst_reply=reply)
    with pytest.raises(run.CollectError, match="연달아 6번"):
        run.run_us()
    # 수집 실패로 끝나는 실행에서도 건수와 까닭이 로그에 남는다(그 주에 다시 돌릴지 판단할 근거다)
    lines = [ln for ln in capsys.readouterr().out.splitlines() if "받지 못함" in ln]
    assert len(lines) == 1 and "160건 중 1" in lines[0] and "연달아 6번" in lines[0], lines
    assert "처음 실패한 요청" in lines[0] and "/targetprice" in lines[0] and "Read timed out" in lines[0], lines


def test_us_run_logs_why_an_analyst_request_failed(monkeypatch, capsys):
    # 건수만 남으면 시간 초과인지 차단(오류 본문)인지 알 수 없어, 다시 돌릴지 판단하려면 손으로 요청해 봐야 한다.
    from screener import run
    _stub_us_sources(monkeypatch, run, [f"S{i:02d}" for i in range(20)], analyst_fails=["S07"])
    run.run_us()
    lines = [ln for ln in capsys.readouterr().out.splitlines() if "받지 못함" in ln]
    assert len(lines) == 1 and "40건 중 2건" in lines[0], lines
    assert "처음 실패한 요청" in lines[0] and "/S07/" in lines[0] and "Read timed out" in lines[0], lines


def test_us_list_is_not_published_when_odd_analyst_replies_pile_up_at_the_end(monkeypatch):
    # 끝에서 막히기 시작한 날의 본문이 시간 초과가 아니라 모양이 다른 본문(status 가 글자)일 때도 같다:
    # 요청 실패로 세어 '연달아 실패'에 들고, 그만 묻은 실행이므로 그 목록은 쓰지 않는다.
    import pytest
    from screener import run
    symbols = [f"S{i:02d}" for i in range(80)]
    tail = set(symbols[-12:])
    odd = {"data": None, "message": None, "status": "Service Unavailable"}
    _stub_us_sources(monkeypatch, run, symbols, analyst_reply=lambda url: (
        odd if url.endswith("/targetprice") and url.split("/")[-2] in tail else None))
    with pytest.raises(run.CollectError, match="연달아 6번"):
        run.run_us()


def test_us_run_logs_the_last_failed_analyst_request_when_it_is_not_the_first(monkeypatch, capsys):
    # 앞에서 따로 실패한 한 건(오류 본문)과 뒤에서 그만 묻게 만든 실패(시간 초과)는 까닭이 다르다. 둘 다 로그에 남긴다.
    import pytest
    from screener import net, run
    symbols = [f"S{i:02d}" for i in range(80)]
    tail = set(symbols[-12:])

    def reply(url):
        if "/S02/earnings-forecast" in url:
            return _nasdaq_reply(rcode=400)
        if url.endswith("/targetprice") and url.split("/")[-2] in tail:
            raise net.FetchError(f"재시도 소진: {url} (Read timed out. (read timeout=30))")

    _stub_us_sources(monkeypatch, run, symbols, analyst_reply=reply)
    with pytest.raises(run.CollectError, match="연달아 6번"):
        run.run_us()
    lines = [ln for ln in capsys.readouterr().out.splitlines() if "받지 못함" in ln]
    assert len(lines) == 1, lines
    first, _, last = lines[0].partition("마지막으로 실패한 요청")
    assert "처음 실패한 요청" in first and "/S02/earnings-forecast" in first and "정상이 아니다" in first, lines
    assert "/targetprice" in last and "Read timed out" in last, lines


def test_us_run_logs_the_reason_once_when_a_single_analyst_request_failed(monkeypatch, capsys):
    # 실패한 요청이 하나뿐이면 처음과 마지막이 같은 요청이다. 같은 까닭을 두 번 적지 않는다.
    from screener import net, run

    def reply(url):
        if "/S07/targetprice" in url:
            raise net.FetchError(f"재시도 소진: {url} (Read timed out. (read timeout=30))")

    _stub_us_sources(monkeypatch, run, [f"S{i:02d}" for i in range(20)], analyst_reply=reply)
    run.run_us()
    lines = [ln for ln in capsys.readouterr().out.splitlines() if "받지 못함" in ln]
    assert len(lines) == 1 and "40건 중 1건" in lines[0] and lines[0].count("/S07/targetprice") == 1, lines
    assert "처음 실패한 요청" in lines[0] and "마지막으로 실패한 요청" not in lines[0], lines


def test_us_run_keeps_the_text_of_an_unread_analyst_reply_on_one_short_line(monkeypatch, capsys):
    # 읽다 난 오류의 문구는 길거나 여러 줄일 수 있다. 로그에는 한 줄로 접어 앞부분만 싣는다
    # (문구의 줄이 로그의 줄 머리에 오지 않게 한다. GitHub Actions 는 '::' 로 시작하는 로그 줄을 명령으로 읽는다).
    from screener import run

    def reply(url):
        if "/S07/targetprice" in url:
            raise RuntimeError("전송 계층에서\n::error::뜻밖의 오류 " + "가" * 500)

    _stub_us_sources(monkeypatch, run, [f"S{i:02d}" for i in range(20)], analyst_reply=reply)
    run.run_us()
    said = capsys.readouterr().out.splitlines()
    assert not any(ln.lstrip().startswith("::") for ln in said), [ln for ln in said if ln.lstrip().startswith("::")]
    lines = [ln for ln in said if "받지 못함" in ln]
    assert len(lines) == 1 and "40건 중 1건" in lines[0], lines
    unread = lines[0].split("처음 읽지 못한 응답: ")[1]
    assert unread.startswith("S07 커버리지 — RuntimeError: 전송 계층에서 ::error::뜻밖의 오류") and len(unread) <= 200, unread


def test_us_run_logs_why_an_analyst_reply_could_not_be_read(monkeypatch, capsys):
    # 응답은 왔는데 안쪽 모양이 달라 읽지 못한 날: 건수만 남으면 다시 돌려도 소용없는 날(코드를 손봐야 하는 날)인지 알 수 없다.
    # 어느 종목의 어느 자료에서 무슨 오류가 났는지, 처음 것을 로그에 남긴다.
    from screener import run
    cases = (("커버리지", "/S07/targetprice", _nasdaq_reply({"consensusOverview": ["buy", 3]})),
             ("컨센서스", "/S07/earnings-forecast", _nasdaq_reply({"yearlyForecast": ["rows"]})))
    for label, path, changed in cases:
        _stub_us_sources(monkeypatch, run, [f"S{i:02d}" for i in range(20)],
                         analyst_reply=lambda url, path=path, changed=changed: changed if path in url else None)
        cands, funnel, evaluated = run.run_us()
        assert (funnel["analyst_asked"], funnel["analyst_failed"]) == (40, 1), label
        lines = [ln for ln in capsys.readouterr().out.splitlines() if "받지 못함" in ln]
        assert len(lines) == 1 and "40건 중 1건" in lines[0], lines
        assert f"처음 읽지 못한 응답: S07 {label}" in lines[0] and "AttributeError" in lines[0], lines
        assert "실패한 요청" not in lines[0], lines                   # 요청은 모두 응답을 받았다


def test_us_run_logs_a_failed_request_and_an_unread_reply_together(monkeypatch, capsys):
    # 실패한 요청과 읽지 못한 응답이 같은 실행에 함께 있으면 둘의 까닭이 모두 남는다(한쪽이 있다고 다른 쪽을 빼지 않는다).
    from screener import net, run

    def reply(url):
        if "/S03/targetprice" in url:
            raise net.FetchError(f"재시도 소진: {url} (Read timed out. (read timeout=30))")
        if "/S07/targetprice" in url:
            return _nasdaq_reply({"consensusOverview": ["buy", 3]})        # 안쪽 모양이 달라 읽다가 오류가 난다

    _stub_us_sources(monkeypatch, run, [f"S{i:02d}" for i in range(40)], analyst_reply=reply)
    run.run_us()
    lines = [ln for ln in capsys.readouterr().out.splitlines() if "받지 못함" in ln]
    assert len(lines) == 1 and "80건 중 2건" in lines[0], lines
    assert "처음 실패한 요청" in lines[0] and "/S03/targetprice" in lines[0], lines
    assert "읽지 못한 응답" in lines[0] and "S07 커버리지" in lines[0] and "AttributeError" in lines[0], lines


def test_us_run_that_stopped_asking_still_logs_the_unread_reply(monkeypatch, capsys):
    # 그만 묻은 실행(수집 실패로 끝난다)에서도 읽지 못한 응답의 까닭은 로그에 남는다.
    import pytest
    from screener import net, run
    symbols = [f"S{i:02d}" for i in range(80)]
    tail = set(symbols[-12:])

    def reply(url):
        if "/S07/earnings-forecast" in url:
            return _nasdaq_reply({"yearlyForecast": ["rows"]})             # 안쪽 모양이 달라 읽다가 오류가 난다
        if url.endswith("/targetprice") and url.split("/")[-2] in tail:
            raise net.FetchError(f"재시도 소진: {url} (Read timed out. (read timeout=30))")

    _stub_us_sources(monkeypatch, run, symbols, analyst_reply=reply)
    with pytest.raises(run.CollectError, match="연달아 6번"):
        run.run_us()
    lines = [ln for ln in capsys.readouterr().out.splitlines() if "받지 못함" in ln]
    assert len(lines) == 1 and "읽지 못한 응답" in lines[0] and "S07 컨센서스" in lines[0], lines


def test_us_run_logs_the_last_failed_request_also_when_it_kept_asking(monkeypatch, capsys):
    # 그만 묻지 않은 실행에서도, 처음과 마지막으로 실패한 요청의 까닭이 다르면 둘 다 남는다.
    from screener import net, run

    def reply(url):
        if "/S02/earnings-forecast" in url:
            return _nasdaq_reply(rcode=400)
        if "/S30/targetprice" in url:
            raise net.FetchError(f"재시도 소진: {url} (Read timed out. (read timeout=30))")

    _stub_us_sources(monkeypatch, run, [f"S{i:02d}" for i in range(40)], analyst_reply=reply)
    run.run_us()
    lines = [ln for ln in capsys.readouterr().out.splitlines() if "받지 못함" in ln]
    assert len(lines) == 1 and "80건 중 2건" in lines[0], lines
    first, sep, last = lines[0].partition("마지막")
    assert sep and "/S02/earnings-forecast" in first and "/S30/targetprice" in last and "Read timed out" in last, lines


def test_first_unread_reply_follows_the_order_of_the_requests_and_hides_keys():
    # '처음'은 요청이 나간 순서의 처음이다: 컨센서스 묶음이 다 끝난 뒤 커버리지 묶음이 나가고, 묶음 안에서는 목록 순서다.
    # 오류 문구에는 주소가 실려 올 수 있으므로 키는 가린다.
    from screener import run
    stage = [({"ticker": f"S{i:02d}"}, None) for i in range(5)]
    none = [None] * 5
    fcs = [None, None, None, KeyError("fc-S03"), KeyError("fc-S04")]
    covs = [None, AttributeError("cov-S01"), None, AttributeError("cov-S03"), None]
    assert run._first_unread(stage, fcs, covs).startswith("S03 컨센서스")
    assert run._first_unread(stage, none, covs).startswith("S01 커버리지")
    assert run._first_unread(stage, none, none) is None
    leaky = [RuntimeError("GET /api/x.json?crtfc_key=abcdef0123456789&corp_code=1 읽기 실패")] + none[1:]
    said = run._first_unread(stage, leaky, none)
    assert "abcdef0123456789" not in said and "crtfc_key=***" in said, said


def test_error_inside_an_analyst_request_is_counted_once(monkeypatch):
    # 요청 '안'에서 난 FetchError 아닌 오류(전송 계층이나 캐시에서 난 뜻밖의 오류)도 받지 못한 것으로 한 번만 센다.
    # 요청 실패로도 세고 읽기 오류로도 세면 건수가 두 배가 되어, 기준 아래인 날을 수집 실패로 본다.
    # 삼켜서 세지 않으면 그 자료 없이 판정한 종목이 건수에서 빠진다.
    from screener import run

    def reply(url):
        if "/S07/" in url:
            raise RuntimeError("전송 계층에서 난 뜻밖의 오류")

    _stub_us_sources(monkeypatch, run, [f"S{i:02d}" for i in range(20)], analyst_reply=reply)
    cands, funnel, evaluated = run.run_us()
    assert (funnel["analyst_asked"], funnel["analyst_failed"]) == (40, 2)


def test_stock_whose_coverage_request_failed_is_not_marked_as_outside_market_attention(monkeypatch):
    # 받지 못한 것과 '의견을 낸 애널리스트 없음'은 다르다. 요청이 실패한 종목에는 '관심 밖' 표시를 붙이지 않는다.
    from screener import run
    _stub_us_sources(monkeypatch, run, [f"S{i:02d}" for i in range(20)], analyst_fails=["S07"])
    seen, real = {}, run.evaluate

    def spy(f, quote, px, extra=None):
        if extra is not None:
            seen[quote["ticker"]] = extra
        return real(f, quote, px, extra)

    monkeypatch.setattr(run, "evaluate", spy)
    run.run_us()
    assert seen["S07"]["uncovered"] is False and seen["S07"]["hidden_note"] is None
    assert seen["S06"]["uncovered"] is True and "애널리스트 없음" in seen["S06"]["hidden_note"]     # 정상 '자료 없음'(1002)


def test_stock_is_marked_as_outside_market_attention_only_up_to_two_analysts(monkeypatch):
    # '관심 밖' 표시의 기준은 의견을 낸 애널리스트 두 명 이하다(앱 안내 문구도 '2명 이하'라고 적는다). 세 명이면 붙이지 않는다.
    from screener import run

    def reply(url):
        for sym, buy in (("S02", "2"), ("S03", "3")):
            if f"/{sym}/targetprice" in url:
                return _nasdaq_reply({"consensusOverview": {"buy": buy, "hold": "0", "sell": "0", "priceTarget": "$12.50"}})

    _stub_us_sources(monkeypatch, run, [f"S{i:02d}" for i in range(20)], analyst_reply=reply)
    seen, real = {}, run.evaluate

    def spy(f, quote, px, extra=None):
        if extra is not None:
            seen[quote["ticker"]] = extra
        return real(f, quote, px, extra)

    monkeypatch.setattr(run, "evaluate", spy)
    run.run_us()
    assert seen["S02"]["uncovered"] is True and "2명" in seen["S02"]["hidden_note"]
    assert seen["S03"]["uncovered"] is False and seen["S03"]["hidden_note"] is None


def test_analyst_requests_go_out_two_at_a_time(monkeypatch):
    # '연달아 6번'으로 그만 묻는 판정과 그 한계(목록 끝의 빠른 실패 10건까지는 지나갈 수 있다), 위 시험들의 요청 수 상한은
    # 애널리스트 요청을 둘씩 나란히 보낸다는 것을 전제로 한다. 늘리면 그때 나가 있던 성공이 연속 수를 되돌리는 일이 늘어
    # 그만 묻기가 그만큼 느슨해진다(기본 실행 순서의 시험으로는 드러나지 않는다).
    from screener import run
    _stub_us_sources(monkeypatch, run, [f"S{i:02d}" for i in range(4)])
    used, real = {}, run._pmap

    def spy(fn, items, workers=8, label=""):
        used[label] = workers
        return real(fn, items, workers=workers, label=label)

    monkeypatch.setattr(run, "_pmap", spy)
    run.run_us()
    assert (used["컨센서스"], used["커버리지"]) == (2, 2), used


def test_collection_failure_thresholds_are_the_documented_ones():
    # 코드의 기준값은 README 가 말하는 숫자와 같이 간다(한쪽만 바꾸면 여기서 걸린다).
    # 애널리스트 단계의 시간 예산은 주간 작업 제한 시간에서 30분은 남겨야 한다: 다른 단계에 20분쯤 쓰고, 예산이 다 됐을 때
    # 나가 있던 요청이 끝나기까지 몇 분 더 걸린다. 넘기면 작업이 통째로 끊겨 받은 시장도 커밋되지 못한다.
    import re
    from pathlib import Path
    from screener import run
    root = Path(__file__).resolve().parents[2]
    readme = (root / "screener" / "README.md").read_text(encoding="utf-8")
    for said in (f"공개본에 {run.SUSPECT_EMPTY_FROM}개 이상 있던 갈래", f"연달아 {run.ANALYST_MAX_FAILS}번 실패",
                 f"{run.ANALYST_MAX_SECONDS // 60}분 넘게", f"받지 못한 비율 {run.ANALYST_MAX_FAIL_SHARE:.0%} 초과",
                 # 그만 묻지 않고 지나갈 수 있는 끝의 빠른 실패: (연달아 기준 - 1) × 나란히 보내는 요청 수(2)
                 f"빠르게 실패한 요청이 {(run.ANALYST_MAX_FAILS - 1) * 2}건 이하"):
        assert said in readme, said
    weekly = (root / ".github" / "workflows" / "gems-weekly.yml").read_text(encoding="utf-8")
    # 작업(job) 수준의 제한만 본다. 단계에 따로 건 제한이나 줄 끝 주석을 더해도 이 시험이 깨지지 않게 한다
    limit_minutes = [int(n) for n in re.findall(r"^    timeout-minutes: (\d+)[ \t]*(?:#.*)?$", weekly, re.M)]
    assert len(limit_minutes) == 1 and run.ANALYST_MAX_SECONDS <= (limit_minutes[0] - 30) * 60, limit_minutes


def test_analyst_request_waits_no_longer_than_planned_for_a_held_reply(tmp_path, monkeypatch):
    # 붙잡힌 요청 한 건은 읽기 제한 30초 × 4회에 재시도 사이 대기(15~19초)를 더해 2분 20초 안쪽이다. 시간 예산(40분)과
    # '연달아 6번'은 이 길이를 전제로 잡았다. 읽기 제한 · 재시도 횟수 · 대기를 늘리면 그만 묻기까지 걸리는 시간도 그만큼 늘어난다.
    import requests
    from screener import net
    timeouts, waits = [], []

    class Session:
        def get(self, url, params=None, headers=None, timeout=None):
            timeouts.append(timeout)
            raise requests.exceptions.ReadTimeout("Read timed out. (read timeout=30)")

    session = Session()
    monkeypatch.setattr(net, "_session", lambda: session)
    monkeypatch.setattr(net, "CACHE_ROOT", tmp_path / "cache")
    monkeypatch.setattr(net, "_throttle", lambda host: None)        # 호스트별 요청 간격은 붙잡힌 요청의 길이와 따로다
    monkeypatch.setattr(net.time, "sleep", waits.append)            # 재시도 사이 대기를 기다리지 않고 적어 둔다
    for ask in (us_sec.analyst_forecast, us_sec.analyst_coverage):
        del timeouts[:], waits[:]
        assert ask("T1") is None
        assert timeouts == [30] * 4, timeouts                       # 네 번 묻고, 번마다 30초까지 기다린다
        assert sum(timeouts) + sum(waits) <= 140, (timeouts, waits)


def test_us_run_result_passes_the_copy_guard_with_its_real_funnel_keys(tmp_path, monkeypatch):
    # 깔때기(funnel)의 키 이름도 문구 검사를 받는다. 성과 성격으로 읽히는 이름(hit·return 등)이 섞이면 실제 실행에서만
    # 종료 코드 3 이 나와 두 시장이 모두 공개되지 못한다. run_us 가 실제로 만드는 깔때기를 main 끝까지 보내 확인한다.
    import json
    from screener import run
    monkeypatch.setattr(run, "PUBLISHED_GEMS", tmp_path / "gems.json")      # 공개본이 아직 없다
    _stub_us_sources(monkeypatch, run, [f"S{i:02d}" for i in range(20)], analyst_fails=["S07"])
    out = tmp_path / "out"
    assert run.main(["--market", "us", "--out", str(out)]) == 0
    funnel = json.loads((out / "gems.json").read_text(encoding="utf-8"))["funnel"]["us"]
    assert (funnel["analyst_asked"], funnel["analyst_failed"]) == (40, 2) and funnel["health_pass"] == 20


def test_candidate_without_debt_ratio_does_not_break_the_market():
    # 부채비율을 확인하지 못한 종목은 '잠정'으로 후보가 될 수 있다. 그 한 종목의 설명 문구를 만들다
    # 죽으면 시장 전체가 죽는다 → 확인한 항목만 적고, 미확인은 주의 문구로 남긴다.
    from screener import run
    f = copy.deepcopy(good_f())
    f["bs"]["debt_ratio_pct"] = None
    px = {"ret_1y": 0.3, "ret_6m": 0.3, "above_ma200": True, "drawdown_3y": 0.1, "date": "2026-12-11"}
    ev = run.evaluate(f, {"mcap": 1500}, px, {})
    assert ev["A"]["ok"], ev["A"]["why_not"]
    row = {"market": "us", "ticker": "TST", "name": "테스트전자", "price": 10.0, "mcap": 1500, "sector": "반도체"}
    c = run.candidate(row, f, ev, "A", {"price_date": "2026-12-11"})
    assert not any("부채비율" in r for r in c["reasons"])
    # 확인한 항목(유동비율·F-점수)은 그대로 적고, 구분점 없이 시작한다
    assert any(r.startswith("유동비율") and "F-점수" in r for r in c["reasons"]), c["reasons"]
    assert any("부채비율 미확인" in r for r in c["risks"])
    # 재무 건전성으로 적을 것이 하나도 없으면(부채·유동성·F-점수 모두 미확인) 빈 줄을 남기지 않는다
    bare = copy.deepcopy(f)
    bare["bs"].update({"current_ratio": None, "quick_pct": None, "cash": None, "debt": None})
    lines = rules.reasons("A", bare, ev["metrics"], {**ev["health"], "fscore": None}, {})
    assert all(ln.strip() for ln in lines) and not any("유동비율" in ln or "F-점수" in ln for ln in lines), lines


def _naver_list_api(totals, empty_pages=(), without_total=False, short=None, shift=None, total_as=None, no_code=None):
    """네이버 종목 목록 API 흉내(100개씩 쪽 넘김). totals={시장: 전체 수}, empty_pages 의 (시장, 쪽)은 빈 채로 온다.
    short={(시장, 쪽): n} 이면 그 쪽은 n 개가 모자란 채로 온다. shift={(시장, 쪽): n} 이면 그 쪽은 n 개 앞의 종목부터 온다
    (쪽을 넘기는 사이 순위가 밀린 것처럼). total_as={(시장, 쪽): 값} 이면 그 쪽은 전체 수를 그 값으로 알려 준다.
    no_code={(시장, 쪽): n} 이면 그 쪽의 앞 n 개는 종목 코드가 빠진 채로 온다(null · 빈 글자 · 키 없음이 번갈아 온다)."""
    def respond(url, params):
        mkt = url.rsplit("/", 1)[-1]
        page, size, total = params["page"], params["pageSize"], totals[mkt]
        back = (shift or {}).get((mkt, page), 0)
        first, last = (page - 1) * size - back, min(page * size, total) - back - (short or {}).get((mkt, page), 0)
        stocks = [] if (mkt, page) in empty_pages else [
            {"itemCode": f"{i:05d}0", "stockName": f"{mkt}종목{i}", "closePrice": "10,000", "marketValue": "5,000",
             "accumulatedTradingValue": "1,000", "stockEndType": "stock", "tradeStopType": {"name": "TRADING"},
             "tradableStatusCode": "ok"} for i in range(first, last)]
        for k, s in enumerate(stocks[:(no_code or {}).get((mkt, page), 0)]):
            if k % 3 == 2:
                del s["itemCode"]                                  # 키 자체가 없다
            else:
                s["itemCode"] = None if k % 3 == 0 else ""         # null · 빈 글자
        said = (total_as or {}).get((mkt, page), total)
        return {"stocks": stocks, **({} if without_total else {"totalCount": said}), "page": page, "pageSize": size}
    return respond


def test_kr_list_is_read_to_the_end(tmp_path, monkeypatch):
    from screener import kr_naver
    sent = _fake_transport(monkeypatch, tmp_path, _naver_list_api({"KOSPI": 250, "KOSDAQ": 130}))
    rows = kr_naver.fetch_list()
    assert [sum(r["exchange"] == m for r in rows) for m in ("KOSPI", "KOSDAQ")] == [250, 130]
    assert len(sent) == 3 + 2


def test_kr_list_cut_short_is_a_failure_and_empty_page_is_not_cached(tmp_path, monkeypatch):
    # 쪽 하나가 빈 채로 오면(HTTP 200) 그 시장의 나머지가 조용히 잘린다 → 잘린 목록으로 판정하지 않는다.
    import pytest
    from screener import kr_naver, net
    sent = _fake_transport(monkeypatch, tmp_path, _naver_list_api({"KOSPI": 250, "KOSDAQ": 130},
                                                               empty_pages={("KOSPI", 2)}))
    with pytest.raises(net.FetchError, match="KOSPI"):
        kr_naver.fetch_list()
    n = len(sent)
    with pytest.raises(net.FetchError):                                # 빈 쪽은 캐시하지 않는다 → 다시 묻는다
        kr_naver.fetch_list()
    assert [p["page"] for _, p in sent[n:]] == [2]                    # 1쪽은 캐시, 빈 2쪽만 다시 요청


def test_kr_list_cut_short_in_the_second_market_is_a_failure(tmp_path, monkeypatch):
    # 시장별로 센다: 앞 시장(KOSPI)을 다 읽었다고 뒤 시장(KOSDAQ)의 잘림이 가려지면 안 된다.
    import pytest
    from screener import kr_naver, net
    _fake_transport(monkeypatch, tmp_path, _naver_list_api({"KOSPI": 250, "KOSDAQ": 130},
                                                        empty_pages={("KOSDAQ", 2)}))
    with pytest.raises(net.FetchError, match="KOSDAQ"):
        kr_naver.fetch_list()


def test_kr_list_tolerates_one_percent_and_no_more(tmp_path, monkeypatch):
    # 쪽을 넘기는 사이 상장·폐지로 전체 수가 조금 달라질 수 있어 1% 까지는 받아들인다. 그보다 모자라면 잘린 목록이다.
    import pytest
    from screener import kr_naver, net
    totals = {"KOSPI": 1000, "KOSDAQ": 130}
    _fake_transport(monkeypatch, tmp_path / "a", _naver_list_api(totals, short={("KOSPI", 10): 10}))
    assert sum(r["exchange"] == "KOSPI" for r in kr_naver.fetch_list()) == 990
    _fake_transport(monkeypatch, tmp_path / "b", _naver_list_api(totals, short={("KOSPI", 10): 11}))
    with pytest.raises(net.FetchError, match="KOSPI"):
        kr_naver.fetch_list()


def test_kr_list_without_total_count_is_a_failure(tmp_path, monkeypatch):
    # 전체 수를 알려 주지 않는 응답(모양이 바뀐 응답)이면 첫 쪽만 읽고 끝난다 → 실패로 알린다.
    import pytest
    from screener import kr_naver, net
    _fake_transport(monkeypatch, tmp_path, _naver_list_api({"KOSPI": 250, "KOSDAQ": 130}, without_total=True))
    with pytest.raises(net.FetchError, match="KOSPI"):
        kr_naver.fetch_list()


def test_kr_list_does_not_list_the_same_stock_twice(tmp_path, monkeypatch):
    # 쪽을 넘기는 사이 시총 순위가 바뀌면(또는 캐시에 남은 쪽과 새로 물은 쪽이 섞이면) 앞 쪽의 끝 종목이 다음 쪽에 또 온다.
    # 그대로 두면 같은 종목을 두 번 판정해 한 갈래에 같은 카드가 둘 실린다. 한 번만 싣는다(밀려나 빠진 한 종목은 1% 허용 안이다).
    from screener import kr_naver
    _fake_transport(monkeypatch, tmp_path, _naver_list_api({"KOSPI": 250, "KOSDAQ": 130}, shift={("KOSPI", 2): 1}))
    rows = kr_naver.fetch_list()
    codes = [r["code"] for r in rows if r["exchange"] == "KOSPI"]
    assert len(codes) == len(set(codes)) == 249
    assert sum(r["exchange"] == "KOSDAQ" for r in rows) == 130        # 시장이 다르면 겹친 것으로 보지 않는다


def test_kr_list_that_repeats_the_same_page_is_a_failure(tmp_path, monkeypatch):
    # 쪽 번호와 상관없이 같은 쪽이 되풀이해 오면 행 수는 전체 수와 맞지만 종목은 첫 쪽뿐이다. 겹친 것을 뺀 수로 판정한다.
    import pytest
    from screener import kr_naver, net
    again = {("KOSPI", p): (p - 1) * 100 for p in range(2, 11)}
    _fake_transport(monkeypatch, tmp_path, _naver_list_api({"KOSPI": 1000, "KOSDAQ": 130}, shift=again))
    with pytest.raises(net.FetchError, match="KOSPI 종목 목록을 끝까지 읽지 못했다: 100개"):
        kr_naver.fetch_list()


def test_kr_list_that_failed_over_repeated_stocks_is_asked_afresh_on_the_next_run(tmp_path, monkeypatch):
    # 겹친 것을 빼니 모자라 수집 실패로 본 목록은, 쪽 하나하나는 온전해(100행 + 전체 수) 모두 캐시에 남는다. 그대로 두면
    # 네이버가 정상으로 돌아온 뒤에도 캐시가 살아 있는 동안(6시간) 다시 돌릴 때마다 요청 없이 같은 실패가 난다.
    # 그렇게 실패한 시장의 쪽은 캐시에서 지운다(받아들인 다른 시장의 쪽은 그대로 둔다).
    import pytest
    from screener import kr_naver, net
    cases = (("first", {"KOSPI": 1000, "KOSDAQ": 130}, "KOSPI",
              [("KOSPI", p) for p in range(1, 11)] + [("KOSDAQ", 1), ("KOSDAQ", 2)]),
             ("second", {"KOSPI": 250, "KOSDAQ": 1000}, "KOSDAQ", [("KOSDAQ", p) for p in range(1, 11)]))
    for name, totals, market, asked_again in cases:
        again = {(market, p): (p - 1) * 100 for p in range(2, 11)}    # 쪽 번호와 상관없이 첫 쪽이 되풀이해 온다
        api = [_naver_list_api(totals, shift=again)]
        sent = _fake_transport(monkeypatch, tmp_path / name, lambda url, params, api=api: api[0](url, params))
        with pytest.raises(net.FetchError, match=market) as e:
            kr_naver.fetch_list()
        n = len(sent)
        api[0] = _naver_list_api(totals)                               # 네이버가 정상으로 돌아왔다
        assert len(kr_naver.fetch_list()) == sum(totals.values()), name
        assert [(u.rsplit("/", 1)[-1], p["page"]) for u, p in sent[n:]] == asked_again, name
        assert "겹친 900개" in str(e.value), e.value                   # 모자란 까닭이 겹침이라는 것이 문구에 남는다


def test_kr_list_that_failed_with_a_repeat_and_an_uncached_page_is_asked_afresh_too(tmp_path, monkeypatch):
    # 겹친 종목이 하나라도 있던 목록이 실패하면, 모자란 까닭이 겹침이 아니어도(빈 쪽) 그 시장에서 읽은 쪽을 모두 지운다
    # (캐시에 남은 쪽과 새로 물을 쪽이 섞이지 않게). 빈 쪽처럼 캐시에 남지 않은 쪽이 끼어 있어도 실패는 FetchError 로 알린다.
    import pytest
    from screener import kr_naver, net
    api = _naver_list_api({"KOSPI": 1000, "KOSDAQ": 130}, shift={("KOSPI", 2): 1}, empty_pages={("KOSPI", 5)})
    sent = _fake_transport(monkeypatch, tmp_path, api)
    with pytest.raises(net.FetchError, match=r"KOSPI .* 399개 .*겹친 1개"):
        kr_naver.fetch_list()
    n = len(sent)
    with pytest.raises(net.FetchError, match="KOSPI"):
        kr_naver.fetch_list()
    assert [(u.rsplit("/", 1)[-1], p["page"]) for u, p in sent[n:]] == [("KOSPI", p) for p in range(1, 6)]


def test_kr_list_accepted_with_a_repeat_keeps_its_cache_and_leaves_the_next_market_alone(tmp_path, monkeypatch):
    # 겹침이 허용 범위 안이라 받아들인 시장의 캐시는 지우지 않는다. 앞 시장의 겹침이 뒤 시장의 실패에 묻어가지도 않는다:
    # 뒤 시장은 겹침 없이 빈 쪽 때문에 실패했으므로 온전한 쪽은 캐시에 남고(빈 쪽만 다시 묻는다) 문구에 '겹친'이 없다.
    import pytest
    from screener import kr_naver, net
    api = _naver_list_api({"KOSPI": 250, "KOSDAQ": 130}, shift={("KOSPI", 2): 1}, empty_pages={("KOSDAQ", 2)})
    sent = _fake_transport(monkeypatch, tmp_path, api)
    with pytest.raises(net.FetchError, match="KOSDAQ") as e:
        kr_naver.fetch_list()
    assert "겹친" not in str(e.value), e.value
    n = len(sent)
    with pytest.raises(net.FetchError, match="KOSDAQ"):
        kr_naver.fetch_list()
    assert [(u.rsplit("/", 1)[-1], p["page"]) for u, p in sent[n:]] == [("KOSDAQ", 2)]


def test_kr_list_rows_without_a_code_are_not_taken_for_one_stock(tmp_path, monkeypatch):
    # 겹친 종목이란 같은 종목 코드가 또 온 것이다. 코드가 빠진 행끼리는 같은 종목이라고 볼 근거가 없으므로 겹친 것으로 세지 않는다.
    # 세면 그런 행이 여럿인 목록이 '겹친 것을 빼니 모자란 목록'이 되어 수집 실패가 된다(그 행들은 어차피 판정에서 빠진다).
    from screener import kr_naver
    _fake_transport(monkeypatch, tmp_path, _naver_list_api({"KOSPI": 250, "KOSDAQ": 130}, no_code={("KOSPI", 1): 5}))
    rows = kr_naver.fetch_list()
    assert sum(r["exchange"] == "KOSPI" for r in rows) == 250
    bare = [r for r in rows if not r["code"]]
    assert len(bare) == 5 and all(r["excluded_reason"] for r in bare), bare


def test_kr_list_rows_without_a_code_are_not_counted_as_repeats_when_the_list_fails(tmp_path, monkeypatch):
    # 코드가 빠진 행(null · 빈 글자 · 키 없음)은 싣기만 하는 것이 아니라 겹친 수에도 넣지 않는다. 넣으면 그런 행이 있던 목록이
    # 다른 까닭(빈 쪽)으로 실패했을 때 온전한 쪽의 캐시까지 지우고 문구에 '겹친 N개'가 붙는다.
    import pytest
    from screener import kr_naver, net
    api = _naver_list_api({"KOSPI": 250, "KOSDAQ": 130}, no_code={("KOSPI", 1): 4, ("KOSDAQ", 1): 3},
                          empty_pages={("KOSDAQ", 2)})
    sent = _fake_transport(monkeypatch, tmp_path, api)
    with pytest.raises(net.FetchError, match="KOSDAQ") as e:
        kr_naver.fetch_list()
    assert "겹친" not in str(e.value), e.value
    n = len(sent)
    with pytest.raises(net.FetchError, match="KOSDAQ"):
        kr_naver.fetch_list()
    assert [(u.rsplit("/", 1)[-1], p["page"]) for u, p in sent[n:]] == [("KOSDAQ", 2)]


def test_kr_list_page_that_is_not_whole_is_not_cached(tmp_path, monkeypatch):
    # 종목이 든 채로 모자라게 온 쪽, 전체 수가 빠진 쪽도 캐시에 남기지 않는다. 남기면 네이버가 정상으로 돌아온 뒤에도
    # 캐시가 살아 있는 동안(6시간) 다시 돌릴 때마다 새 요청 없이 같은 실패가 난다(캐시 폴더를 손으로 지워야 풀린다).
    import pytest
    from screener import kr_naver, net
    totals = {"KOSPI": 250, "KOSDAQ": 130}
    every = [("KOSPI", 1), ("KOSPI", 2), ("KOSPI", 3), ("KOSDAQ", 1), ("KOSDAQ", 2)]
    cases = (("short", "KOSPI", {"short": {("KOSPI", 2): 50}}, [("KOSPI", 2), ("KOSDAQ", 1), ("KOSDAQ", 2)]),
             ("short_last", "KOSDAQ", {"short": {("KOSDAQ", 2): 20}}, [("KOSDAQ", 2)]),     # 마지막 쪽도 '나머지만큼'은 와야 한다
             ("no_total", "KOSPI", {"without_total": True}, every),
             ("zero_total", "KOSPI", {"total_as": {("KOSPI", 1): 0}}, every))               # 종목은 찼는데 전체 수가 0
    for name, market, broken, asked_again in cases:
        api = [_naver_list_api(totals, **broken)]
        sent = _fake_transport(monkeypatch, tmp_path / name, lambda url, params, api=api: api[0](url, params))
        with pytest.raises(net.FetchError, match=market):
            kr_naver.fetch_list()
        n = len(sent)
        api[0] = _naver_list_api(totals)                               # 네이버가 정상으로 돌아왔다
        assert len(kr_naver.fetch_list()) == 380, name
        # 온전하게 받아 둔 쪽만 캐시에서 꺼내고, 온전하지 않았던 쪽은 다시 묻는다
        assert [(u.rsplit("/", 1)[-1], p["page"]) for u, p in sent[n:]] == asked_again, name


def test_kr_list_page_that_came_short_is_asked_again_even_when_the_list_was_accepted(tmp_path, monkeypatch):
    # 1% 허용 안이라 목록은 받아들였어도, 한 종목이라도 모자란 쪽은 캐시에 남기지 않는다(다음 실행에서 그 쪽만 다시 묻는다).
    # 마지막 쪽의 기준은 '나머지만큼'이다: 30종목이 와야 할 쪽에 29종목이 왔으면 모자란 쪽이다.
    from screener import kr_naver
    cases = (("middle", {"KOSPI": 1000, "KOSDAQ": 130}, ("KOSPI", 5), 1129),
             ("last", {"KOSPI": 250, "KOSDAQ": 130}, ("KOSDAQ", 2), 379))
    for name, totals, page, got in cases:
        sent = _fake_transport(monkeypatch, tmp_path / name, _naver_list_api(totals, short={page: 1}))
        assert len(kr_naver.fetch_list()) == got, name
        n = len(sent)
        assert len(kr_naver.fetch_list()) == got, name
        assert [(u.rsplit("/", 1)[-1], p["page"]) for u, p in sent[n:]] == [page], name


# ── 주간 워크플로: 일부 시장 실패(종료 코드 4)는 커밋한 뒤 실패로 표시한다 ────────────
def _workflow_steps(text):
    """워크플로 YAML 의 steps 를 [(이름, 본문)] 으로. CI 에는 YAML 라이브러리가 없어 글자로 나눈다."""
    import re
    body = text.replace("\r\n", "\n").split("\n    steps:\n", 1)[1]
    chunks = re.split(r"(?m)^      - ", body)[1:]
    out = []
    for ch in chunks:
        m = re.search(r"(?m)^(?:name: |        name: )(.+)$", ch)
        out.append((m.group(1).strip() if m else ch.splitlines()[0].strip(), ch))
    return out


def _step_script(chunk):
    """한 step 의 'run: |' 블록(여러 줄 스크립트)."""
    import re
    import textwrap
    m = re.search(r"(?m)^        run: \|\n((?:(?:          .*)?\n)+)", chunk + "\n")
    assert m, "여러 줄 run 블록이 없다:\n" + chunk
    return textwrap.dedent(m.group(1))


def _find_bash():
    """워크플로의 셸 스크립트를 돌려 볼 bash. PATH 에 없으면(Windows 의 PowerShell·cmd) Git for Windows 의 bash 를 찾는다.
    있어도 돌지 않는 것(WSL 을 깔지 않은 Windows 의 System32\\bash.exe)은 뺀다. 없으면 None."""
    import os
    import shutil
    import subprocess
    found = [shutil.which("bash")]
    for var in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)", "LOCALAPPDATA"):
        base = os.environ.get(var)
        if base:
            found.append(os.path.join(base, "Programs" if var == "LOCALAPPDATA" else "", "Git", "bin", "bash.exe"))
    for bash in found:
        if not bash or not os.path.isfile(bash):
            continue
        try:
            if subprocess.run([bash, "-c", "exit 0"], capture_output=True, timeout=60).returncode == 0:
                return bash
        except (OSError, subprocess.SubprocessError):
            pass
    return None


def test_gems_workflow_publishes_partial_result_then_fails(tmp_path):
    # 종료 코드 4(받지 못한 시장이 있음, 지난 목록은 유지)에서는 받은 시장의 새 목록을 커밋하고,
    # 그 뒤 작업을 실패로 끝내 운영자에게 알린다. 3(문구 검사 실패)이나 그 밖의 오류는 지금처럼 커밋 전에 멈춘다.
    import os
    import subprocess
    from pathlib import Path
    import pytest
    wf = (Path(__file__).resolve().parents[2] / ".github" / "workflows" / "gems-weekly.yml").read_text(encoding="utf-8")
    steps = _workflow_steps(wf)
    names = [n for n, _ in steps]
    i_run, i_commit = names.index("발굴 실행"), names.index("gems.json 커밋")
    flag = [i for i, (_, ch) in enumerate(steps) if "if: steps.run.outputs.code == '4'" in ch]
    assert len(flag) == 1 and i_run < i_commit < flag[0], names           # 실행 → 커밋 → 실패 표시 순서
    assert "\n        id: run\n" in steps[i_run][1].replace("\r\n", "\n")
    assert "if:" not in steps[i_commit][1]                                 # 커밋 단계는 조건 없이(앞 단계가 통과하면) 돈다
    assert "continue-on-error" not in wf                                   # 실패한 단계를 넘어가 커밋하는 일이 없다
    bash = _find_bash()
    if not bash:
        pytest.skip("bash 가 없어 건너뜀")

    def run_step(script, exit_code, tmp):
        out = tmp / f"github_output_{exit_code}.txt"
        fake = f"python() {{ return {exit_code}; }}\n"                      # 발굴기 대신 종료 코드만 돌려주는 가짜
        r = subprocess.run([bash, "-e", "-c", fake + script], capture_output=True, text=True, encoding="utf-8",
                           env={**os.environ, "GITHUB_OUTPUT": out.as_posix()})
        return r.returncode, (out.read_text(encoding="utf-8") if out.exists() else "")

    run_script = _step_script(steps[i_run][1])
    assert run_step(run_script, 0, tmp_path) == (0, "code=0\n")
    assert run_step(run_script, 4, tmp_path) == (0, "code=4\n")         # 단계는 통과 → 다음(커밋) 단계가 돈다
    assert run_step(run_script, 3, tmp_path)[0] == 3                      # 문구 검사 실패 → 커밋 안 함
    assert run_step(run_script, 1, tmp_path)[0] == 1                      # 그 밖의 오류 → 커밋 안 함
    assert run_step(run_script, 5, tmp_path)[0] == 5                      # 실을 목록이 없음 → 커밋 안 함
    assert run_step(_step_script(steps[flag[0]][1]), 0, tmp_path)[0] != 0  # 실패 표시 단계는 언제나 실패로 끝난다


def test_gems_workflow_checks_out_current_main_so_a_rerun_does_not_conflict():
    # 한 시장을 받지 못한 실행은 받은 시장을 커밋한 뒤 실패로 끝난다. 그 실행을 깃허브에서 '다시 실행'하면 처음과 같은 커밋을
    # 받아 오는데, 그러면 앞선 시도가 올린 gems.json 과 같은 줄(생성 시각 등)을 서로 다르게 바꿔 커밋 단계의 rebase 가 충돌한다.
    # 그래서 언제나 지금의 main 을 받는다(gems-timing.yml 과 같다). '지난 목록'도 방금 공개된 파일에서 읽게 된다.
    import re
    from pathlib import Path
    wf = (Path(__file__).resolve().parents[2] / ".github" / "workflows" / "gems-weekly.yml").read_text(encoding="utf-8")
    checkout = [ch for _, ch in _workflow_steps(wf) if "actions/checkout@" in ch]
    assert len(checkout) == 1, checkout
    assert re.search(r"(?m)^        with:\n          ref: main\b", checkout[0]), checkout[0]


# ── PR 에서 같은 시험을 미리 돌린다 (.github/workflows/gems-tests.yml) ────────────────
def _workflow_jobs(text):
    """워크플로 YAML 의 jobs 를 {이름: 본문} 으로. CI 에는 YAML 라이브러리가 없어 글자로 나눈다."""
    import re
    parts = re.split(r"(?m)^  ([A-Za-z0-9_-]+):\n", text.replace("\r\n", "\n").split("\njobs:\n", 1)[1])
    return dict(zip(parts[1::2], parts[2::2]))


def test_pr_workflow_runs_the_same_test_steps_as_the_scheduled_jobs():
    # 발굴·타이밍 워크플로는 실행 직전에 단위 시험을 돌린다. 그 시험이 깨진 채 main 에 들어가면 그 주의 발굴(그날의 타이밍
    # 갱신)이 통째로 멈추는데, PR 검사(web-smoke)는 이 시험을 돌리지 않는다. PR 에서 같은 환경·같은 명령으로 미리 돌린다.
    import re
    from pathlib import Path
    wdir = Path(__file__).resolve().parents[2] / ".github" / "workflows"
    pr = (wdir / "gems-tests.yml").read_text(encoding="utf-8")
    # pull_request 아래에 키(paths · branches · types)를 달아 좁히면 발굴 폴더를 건드리지 않은 PR 에서 시험이 빠진다
    assert re.search(r"^on:\n  pull_request:\n  \S", pr, re.M), "PR 마다(조건 없이) 돌아야 한다"
    assert re.search(r"^permissions:\n  contents: read\n", pr, re.M) and "secrets." not in pr and "git push" not in pr
    jobs = _workflow_jobs(pr)
    step = r"^ +run: (pip install .+|python -m pytest .+)$"
    for name, job in (("gems-weekly.yml", "screener"), ("gems-timing.yml", "timing")):
        wf = (wdir / name).read_text(encoding="utf-8")
        cmds = re.findall(step, wf, re.M)
        assert len(cmds) == 2, (name, cmds)                      # 설치 한 줄 + 시험 한 줄
        # 예약 워크플로의 설치·시험 명령을 한 job 안에서 같은 순서로, 같은 러너·같은 파이썬으로 돌린다
        assert re.findall(step, jobs[job], re.M) == cmds, f"{name} 의 설치·시험 명령을 '{job}' job 이 그대로 돌려야 한다"
        for key in (r"^ +runs-on: (.+)$", r'^ +python-version: "([\d.]+)"$'):
            want = re.findall(key, wf, re.M)
            assert len(want) == 1 and re.findall(key, jobs[job], re.M) == want, (name, key)


def test_gems_tests_workflow_also_runs_when_gems_code_lands_on_main():
    # PR 을 거치지 않았거나 시험이 깨진 채 병합된 변경도 다음 예약 실행 전에 드러나야 한다(자기 점검이 main 의 실행 기록을 본다).
    # 봇의 데이터 커밋(gems.json · scores.json 등)에는 돌지 않게 경로를 한정한다.
    import re
    from pathlib import Path
    pr = (Path(__file__).resolve().parents[2] / ".github" / "workflows" / "gems-tests.yml").read_text(encoding="utf-8")
    m = re.search(r"^  push:\n    branches: \[main\]\n    paths:\n((?:      - .+\n)+)", pr, re.M)
    assert m, "main 에 발굴 코드가 들어올 때도 돌아야 한다(경로 한정)"
    paths = re.findall(r'^      - "(.+)"$', m.group(1), re.M)
    # daily-scores.yml: 타이밍 시험(tests/)이 그 워크플로의 이름을 읽는다(gems-timing 의 workflow_run 은 이름으로 묶인다)
    for need in ("screener/**", "tests/**", "*.py", "requirements.txt", "gems.js", ".github/workflows/gems-*.yml",
                 ".github/workflows/daily-scores.yml"):
        assert need in paths, need
    assert not any(q.endswith(".json") or q in ("**", "*") for q in paths), paths     # 데이터 파일만 바뀐 커밋에는 돌지 않는다
