# -*- coding: utf-8 -*-
"""한국 보강: DART(전자공시) 전체 재무제표로 영업현금흐름·자산·유동비율·차입금·이자비용을 채운다.

키: 환경변수 DART_API_KEY 또는 screener/.secrets/dart_api_key.txt (커밋되지 않음)
호출: 회사당 2회(최근 사업보고서 1회 + 최신 분기보고서 1회). DART 일일 한도 20,000회.
"""
import io
import xml.etree.ElementTree as ET
import zipfile

from . import net
from .dart_accounts import BS_ONLY, IDS, NAMES, _debt, _interest, _num, _pick  # noqa: F401 (테스트·외부 호환)

BASE = "https://opendart.fss.or.kr/api"
_corp = {}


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
