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
    "gp": ["ifrs-full_GrossProfit"],
    "revenue": ["ifrs-full_Revenue"],
}
NAMES = {
    "ocf": ["영업활동현금흐름", "영업활동으로인한현금흐름", "영업활동 현금흐름"],
    "capex": ["유형자산의취득", "유형자산의 취득"],
    "interest": ["이자비용", "금융원가", "금융비용"],   # 금융원가는 환손실 등을 포함해 보수적(이자보상배율이 낮게 나옴)
    "gp": ["매출총이익"],
}
DEBT_KEYWORDS = ("차입금", "사채")
DEBT_EXCLUDE = ("할인발행", "상환할증", "충당", "전환권", "신주인수권", "파생")


def corp_map(key):
    global _corp
    if _corp:
        return _corp
    raw = net.get_bytes(f"{BASE}/corpCode.xml", params={"crtfc_key": key}, kind="dart_corp", suffix=".zip")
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


def _statements(key, corp, year, reprt):
    for fs in ("CFS", "OFS"):
        j = net.get_json(f"{BASE}/fnlttSinglAcntAll.json", kind="dart",
                         params={"crtfc_key": key, "corp_code": corp, "bsns_year": str(year),
                                 "reprt_code": reprt, "fs_div": fs})
        if (j or {}).get("status") == "000" and j.get("list"):
            return j["list"]
    return None


def _pick(items, field, col):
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
                                                     "equity", "gp", "interest")}
            if rec.get("capex") is not None:
                rec["capex"] = abs(rec["capex"])
            if rec.get("interest") is not None:
                rec["interest"] = abs(rec["interest"])
            out["fy"][f"{yy}-{mm}"] = rec
        bs_items, bs_col = items, "thstrm_amount"
    else:
        bs_items, bs_col = None, None
    # 최신 분기 재무상태(유동비율·현금·차입금)
    if latest_q_end and fy_end and latest_q_end > fy_end:
        qy, qm = int(latest_q_end[:4]), latest_q_end[5:7]
        reprt = {"03": "11013", "06": "11012", "09": "11014"}.get(qm)
        if reprt:
            qi = _statements(key, corp, qy, reprt)
            if qi:
                bs_items, bs_col = qi, "thstrm_amount"
    if bs_items:
        for f in ("assets", "ca", "cl", "liabilities", "equity", "cash"):
            out["bs"][f] = _pick(bs_items, f, bs_col)
        out["bs"]["debt"] = _debt(bs_items, bs_col)
    return out
