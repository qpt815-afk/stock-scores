# -*- coding: utf-8 -*-
"""DART 재무제표 계정 찾기(표준 라이브러리만 사용).

API 응답(kr_dart)과 일괄다운로드 TXT(kr_dart_bulk)가 같은 표와 같은 규칙으로 계정을 찾도록 한곳에 둔다.
항목 형식: {"sj_div": "BS"|"IS"|"CIS"|"CF", "account_id": 항목코드, "account_nm": 항목명, <열 이름>: 금액}
"""

# account_id 우선, 없으면 계정명(공백 무시) 일치
IDS = {
    "ocf": ["ifrs-full_CashFlowsFromUsedInOperatingActivities"],
    "capex": ["ifrs-full_PurchaseOfPropertyPlantAndEquipment"],
    "assets": ["ifrs-full_Assets"],
    "ca": ["ifrs-full_CurrentAssets"],
    "cl": ["ifrs-full_CurrentLiabilities"],
    "liabilities": ["ifrs-full_Liabilities"],
    "equity": ["ifrs-full_Equity"],
    "equity_owner": ["ifrs-full_EquityAttributableToOwnersOfParent"],
    "capital": ["ifrs-full_IssuedCapital"],                                  # 자본금(발행주식 × 액면)
    "cash": ["ifrs-full_CashAndCashEquivalents"],
    "sti": ["ifrs-full_ShorttermDepositsNotClassifiedAsCashEquivalents"],   # 단기금융상품(정기예금 등)
    "inventories": ["ifrs-full_Inventories"],
    "gp": ["ifrs-full_GrossProfit"],
    "revenue": ["ifrs-full_Revenue"],
    "op": ["dart_OperatingIncomeLoss", "ifrs-full_ProfitLossFromOperatingActivities"],
    "ni_total": ["ifrs-full_ProfitLoss"],
    "ni_owner": ["ifrs-full_ProfitLossAttributableToOwnersOfParent"],
    "eps": ["ifrs-full_BasicEarningsLossPerShare"],
    "eps_cont": ["ifrs-full_BasicEarningsLossPerShareFromContinuingOperations"],
    "eps_disc": ["ifrs-full_BasicEarningsLossPerShareFromDiscontinuedOperations"],
    "interest": ["ifrs-full_InterestExpense"],
    "interest_paid": ["ifrs-full_InterestPaidClassifiedAsOperatingActivities",
                      "ifrs-full_InterestPaidClassifiedAsFinancingActivities"],
    "finance_costs": ["ifrs-full_FinanceCosts"],
}
NAMES = {
    "ocf": ["영업활동현금흐름", "영업활동으로인한현금흐름", "영업활동 현금흐름"],
    "capex": ["유형자산의취득", "유형자산의 취득"],
    "sti": ["단기금융상품", "단기금융자산", "단기투자자산"],
    "inventories": ["재고자산"],
    "capital": ["자본금"],
    "equity_owner": ["지배기업의소유주에게귀속되는자본", "지배기업소유주지분", "지배기업의소유주지분"],
    "revenue": ["매출액", "수익(매출액)", "영업수익"],
    "op": ["영업이익", "영업이익(손실)"],
    "ni_total": ["당기순이익", "당기순이익(손실)", "반기순이익", "반기순이익(손실)"],
    "ni_owner": ["지배기업의소유주에게귀속되는당기순이익", "지배기업의소유주에게귀속되는당기순이익(손실)",
                 "지배기업소유주지분", "지배기업의소유주지분"],
    "eps": ["기본주당이익", "기본주당이익(손실)", "기본주당순이익", "기본주당순이익(손실)",
            "보통주기본주당이익", "보통주기본주당이익(손실)", "보통주기본주당순이익", "보통주기본주당순이익(손실)",
            # 기본·희석이 같아 한 줄로 쓰는 회사, 회사 고유 코드로 보통주 줄을 따로 쓰는 회사(삼성전기·LG 등)
            "기본및희석주당이익", "기본및희석주당이익(손실)", "기본및희석주당순이익", "기본및희석주당순이익(손실)",
            "기본및희석주당손익", "기본및희석주당순손익", "기본주당손익", "기본주당순손익",
            "보통주기본및희석주당이익", "보통주기본및희석주당이익(손실)", "보통주기본및희석주당순이익",
            "보통주기본및희석주당손익", "보통주기본/희석주당순이익", "보통주기본/희석주당이익",
            "기본/희석주당순이익", "기본/희석주당이익",
            "주당이익", "주당이익(손실)", "주당순이익", "주당순이익(손실)", "주당손익", "주당순손익"],
    # 합계 줄 없이 계속영업·중단영업으로만 쓰는 회사(HDC현대산업개발 등): 둘을 더한다
    "eps_cont": ["계속영업기본주당이익(손실)", "계속영업기본주당이익", "계속영업기본주당순이익(손실)",
                 "계속영업기본주당순이익", "계속영업기본및희석주당이익(손실)", "계속영업기본및희석주당이익",
                 "계속영업기본주당순손익", "계속영업기본주당손익", "보통주기본및희석주당계속영업이익",
                 "보통주기본및희석주당계속영업손익"],
    "eps_disc": ["중단영업기본주당이익(손실)", "중단영업기본주당이익", "중단영업기본주당순이익(손실)",
                 "중단영업기본및희석주당이익(손실)", "중단영업기본및희석주당이익", "중단영업기본주당순손익",
                 "중단영업기본주당손익"],
    "interest": ["이자비용"],
    "interest_paid": ["이자의지급", "이자지급", "이자지급(영업)", "이자의 지급"],
    "finance_costs": ["금융원가", "금융비용"],
    "gp": ["매출총이익"],
}
# 이름이 다른 재무제표 항목과 겹치는 계정은 찾을 재무제표를 한정한다
BS_ONLY = {"sti", "inventories", "equity_owner", "capital"}     # '지배기업소유주지분'은 자본에도, 순이익 귀속에도 쓰인다
IS_ONLY = {"ni_total", "ni_owner", "eps", "eps_cont", "eps_disc"}
DEBT_KEYWORDS = ("차입금", "사채")
DEBT_EXCLUDE = ("할인발행", "상환할증", "충당", "전환권", "신주인수권", "파생")


def _num(s):
    if s in (None, "", "-"):
        return None
    if isinstance(s, (int, float)):
        return float(s)
    t = str(s).replace(",", "").strip()
    neg = t.startswith("(") and t.endswith(")")
    if neg:
        t = t[1:-1]
    try:
        v = float(t)
    except ValueError:
        return None
    return -v if neg else v


def _pick(items, field, col):
    if field in BS_ONLY:
        items = [it for it in items if it.get("sj_div") == "BS"]
    elif field in IS_ONLY:
        items = [it for it in items if it.get("sj_div") in ("IS", "CIS")]
    for aid in IDS.get(field, []):
        for it in items:
            if it.get("account_id") == aid:
                v = _num(it.get(col))
                if v is not None:
                    return v
    for nm in NAMES.get(field, []):
        for it in items:
            if (it.get("account_nm") or "").replace(" ", "") == nm.replace(" ", ""):
                v = _num(it.get(col))
                if v is not None:
                    return v
    return None


def _eps(items, col):
    """기본 주당이익(보통주). 합계 줄이 없으면 계속영업 + 중단영업(없으면 0)."""
    v = _pick(items, "eps", col)
    if v is not None:
        return v
    c = _pick(items, "eps_cont", col)
    if c is None:
        return None
    return c + (_pick(items, "eps_disc", col) or 0)


def _interest(items, col):
    """이자비용. 손익계산서의 '이자비용'이 따로 없는 회사가 많아, 그다음은 현금흐름표의 '이자 지급액'을 쓴다.
    금융원가는 환손실·평가손실까지 섞여 이자보상배율을 크게 낮추므로(피에스케이: 금융원가 161억 vs 이자 지급 4억)
    둘 다 없을 때만 쓰고, 그때는 보수적인 값이라는 표시를 남긴다."""
    v = _pick(items, "interest", col)
    if v is not None:
        return abs(v), "이자비용"
    v = _pick(items, "interest_paid", col)
    if v is not None:
        return abs(v), "이자 지급액"
    v = _pick(items, "finance_costs", col)
    if v is not None:
        return abs(v), "금융원가(보수적)"
    return None, None


def is_debt_name(nm):
    nm = (nm or "").replace(" ", "")
    return any(k in nm for k in DEBT_KEYWORDS) and not any(x in nm for x in DEBT_EXCLUDE)


def _debt(items, col):
    tot, seen = 0.0, False
    for it in items:
        if it.get("sj_div") != "BS":
            continue
        if is_debt_name(it.get("account_nm")):
            v = _num(it.get(col))
            if v is not None:
                tot += v
                seen = True
    return tot if seen else 0.0
