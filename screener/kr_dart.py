# -*- coding: utf-8 -*-
"""한국 보강: DART(전자공시) 전체 재무제표로 영업현금흐름·자산·유동비율·차입금·이자비용을 채운다.

키: 환경변수 DART_API_KEY 또는 screener/.secrets/dart_api_key.txt (커밋되지 않음)
호출: 회사당 2회(최근 사업보고서 1회 + 최신 분기보고서 1회). DART 일일 한도 20,000회.
"""
import io
import xml.etree.ElementTree as ET
import zipfile

from . import net

BASE = "https://opendart.fss.or.kr/api"
_corp = {}

# account_id 우선, 없으면 계정명 키워드
IDS = {
    "ocf": ["ifrs-full_CashFlowsFromUsedInOperatingActivities"],
    "capex": ["ifrs-full_PurchaseOfPropertyPlantAndEquipment"],
    "assets": ["ifrs-full_Assets"],
    "ca": ["ifrs-full_CurrentAssets"],
    "cl": ["ifrs-full_CurrentLiabilities"],
    "liabilities": ["ifrs-full_Liabilities"],
    "equity": ["ifrs-full_Equity"],
    "cash": ["ifrs-full_CashAndCashEquivalents"],
    "sti": ["ifrs-full_ShorttermDepositsNotClassifiedAsCashEquivalents"],   # 단기금융상품(정기예금 등)
    "gp": ["ifrs-full_GrossProfit"],
    "revenue": ["ifrs-full_Revenue"],
    "op": ["dart_OperatingIncomeLoss", "ifrs-full_ProfitLossFromOperatingActivities"],
    "interest": ["ifrs-full_InterestExpense"],
    "interest_paid": ["ifrs-full_InterestPaidClassifiedAsOperatingActivities",
                      "ifrs-full_InterestPaidClassifiedAsFinancingActivities"],
    "finance_costs": ["ifrs-full_FinanceCosts"],
}
NAMES = {
    "ocf": ["영업활동현금흐름", "영업활동으로인한현금흐름", "영업활동 현금흐름"],
    "capex": ["유형자산의취득", "유형자산의 취득"],
    "sti": ["단기금융상품", "단기금융자산", "단기투자자산"],
    "revenue": ["매출액", "수익(매출액)", "영업수익"],
    "op": ["영업이익", "영업이익(손실)"],
    "interest": ["이자비용"],
    "interest_paid": ["이자의지급", "이자지급", "이자지급(영업)", "이자의 지급"],
    "finance_costs": ["금융원가", "금융비용"],
    "gp": ["매출총이익"],
}
BS_ONLY = {"sti"}   # 이름이 현금흐름표 항목과 겹치지 않게 재무상태표에서만 찾는다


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
DEBT_KEYWORDS = ("차입금", "사채")
DEBT_EXCLUDE = ("할인발행", "상환할증", "충당", "전환권", "신주인수권", "파생")


def corp_map(key):
    global _corp
    if _corp:
        return _corp
    raw = net.get_bytes(f"{BASE}/corpCode.xml", params={"crtfc_key": key}, kind="dart_corp", suffix=".zip",
                        cache_if=lambda b: b[:2] == b"PK")     # 키 오류 응답은 캐시하지 않는다
    if raw[:2] != b"PK":
        raise RuntimeError("DART corpCode 응답이 zip 이 아님(키 확인 필요)")
    z = zipfile.ZipFile(io.BytesIO(raw))
    root = ET.fromstring(z.read(z.namelist()[0]))
    m = {}
    for el in root.iter("list"):
        sc = (el.findtext("stock_code") or "").strip()
        cc = (el.findtext("corp_code") or "").strip()
        if sc and len(sc) == 6:
            m[sc] = cc
    _corp = m
    return m


def _num(s):
    if s in (None, "", "-"):
        return None
    try:
        return float(str(s).replace(",", "").strip())
    except ValueError:
        return None


OK_STATUS = ("000", "013")    # 정상, 조회된 데이터 없음 — 나머지(한도 초과·키 오류·점검 등)는 오류로 올린다


def _statements(key, corp, year, reprt):
    for fs in ("CFS", "OFS"):
        j = net.get_json(f"{BASE}/fnlttSinglAcntAll.json", kind="dart",
                         params={"crtfc_key": key, "corp_code": corp, "bsns_year": str(year),
                                 "reprt_code": reprt, "fs_div": fs},
                         cache_if=lambda d: (d or {}).get("status") in OK_STATUS)
        st = (j or {}).get("status")
        if st not in OK_STATUS:
            raise RuntimeError(f"DART 상태 {st} {(j or {}).get('message', '')}"[:80])
        if st == "000" and j.get("list"):
            return j["list"]
    return None


def _pick(items, field, col):
    if field in BS_ONLY:
        items = [it for it in items if it.get("sj_div") == "BS"]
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


def _debt(items, col):
    tot, seen = 0.0, False
    for it in items:
        if it.get("sj_div") != "BS":
            continue
        nm = (it.get("account_nm") or "").replace(" ", "")
        if any(k in nm for k in DEBT_KEYWORDS) and not any(x in nm for x in DEBT_EXCLUDE):
            v = _num(it.get(col))
            if v is not None:
                tot += v
                seen = True
    return tot if seen else 0.0


def enrich(key, code, fy_end=None, latest_q_end=None):
    """반환 {'fy': {'2025-12': {...}, '2024-12': {...}}, 'bs': {...}} 또는 None."""
    corp = corp_map(key).get(code)
    if not corp:
        return None
    from datetime import date
    out = {"fy": {}, "bs": {}}
    y0 = int(fy_end[:4]) if fy_end else date.today().year - 1
    items, year = None, None
    for y in (y0, y0 - 1):
        items = _statements(key, corp, y, "11011")
        if items:
            year = y
            break
    if items:
        mm = fy_end[5:7] if fy_end else "12"
        for col, yy in (("thstrm_amount", year), ("frmtrm_amount", year - 1)):
            rec = {f: _pick(items, f, col) for f in ("ocf", "capex", "assets", "ca", "cl", "liabilities",
                                                     "equity", "gp")}
            rec["interest"], rec["interest_src"] = _interest(items, col)
            if rec.get("capex") is not None:
                rec["capex"] = abs(rec["capex"])
            # 네이버 연간 값과 맞춰 보기 위한 확인용(연결/별도·회계연도 어긋남 방지) — 붙이지는 않는다
            rec["_check"] = {"revenue": _pick(items, "revenue", col), "op": _pick(items, "op", col)}
            out["fy"][f"{yy}-{mm}"] = rec
    # 재무상태는 최신 연도 사업보고서(또는 아래의 최신 분기)만 쓴다 — 한 해 전 보고서로 대체된 경우 2년 묵은 값이 된다
    bs_items, bs_col = (items, "thstrm_amount") if (items and year == y0) else (None, None)
    # 최신 분기 재무상태(유동비율·현금·차입금)
    if latest_q_end and fy_end and latest_q_end > fy_end:
        qy, qm = int(latest_q_end[:4]), latest_q_end[5:7]
        reprt = {"03": "11013", "06": "11012", "09": "11014"}.get(qm)
        if reprt:
            qi = _statements(key, corp, qy, reprt)
            if qi:
                bs_items, bs_col = qi, "thstrm_amount"
    if bs_items:
        for f in ("assets", "ca", "cl", "liabilities", "equity", "cash", "sti"):
            out["bs"][f] = _pick(bs_items, f, bs_col)
        out["bs"]["debt"] = _debt(bs_items, bs_col)
    return out
