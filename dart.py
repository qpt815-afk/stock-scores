#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
DART(전자공시) 영업이익 YoY 자동 수집 모듈
─────────────────────────────────────────────
engine.py 가 한국 종목의 op_profit_yoy(영업이익 YoY)를 손입력 없이 채우도록 도와줌.
무료 API 키 필요: https://opendart.fss.or.kr  (인증키 신청 → 40자리 키)
키는 환경변수 DART_API_KEY 로 전달 (GitHub에선 Secrets).

단독 테스트:
  DART_API_KEY=xxxx python3 dart.py 005930      # 삼성전자 영업이익 YoY 출력
"""
import io, os, sys, time, zipfile
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
import requests
from fund_rules import period_end, to_date, yoy_basis, yoy_from_pair

BASE = "https://opendart.fss.or.kr/api"
UA = {"User-Agent": "Mozilla/5.0"}


def load_corp_map(key):
    """종목코드(6자리) → DART corp_code(8자리) 매핑. corpCode.xml(zip) 1회 다운로드.
    requests 의 접속 오류 문구에는 crtfc_key 가 든 요청 주소가 들어가고 호출부는 예외 문구를 그대로 찍는다.
    그래서 오류 종류만 남긴 새 예외로 바꾸고 원인 사슬도 끊는다(from None — 없으면 traceback 에 원래 문구가 찍힌다)."""
    try:
        r = requests.get(f"{BASE}/corpCode.xml", params={"crtfc_key": key}, headers=UA, timeout=60)
    except requests.RequestException as e:
        raise RuntimeError(f"corpCode 접속 실패: {type(e).__name__}") from None
    if "zip" not in (r.headers.get("content-type") or "") and r.content[:2] != b"PK":
        # 본문이 키를 되돌려 줘도 남지 않게, 자르기 전에 가린다
        raise RuntimeError(f"corpCode 응답이 zip이 아님(키 확인): {r.text.replace(key, '***')[:120]}")
    z = zipfile.ZipFile(io.BytesIO(r.content))
    root = ET.fromstring(z.read(z.namelist()[0]))
    m = {}
    for el in root.iter("list"):
        sc = (el.findtext("stock_code") or "").strip()
        cc = (el.findtext("corp_code") or "").strip()
        if sc and len(sc) == 6 and sc.isdigit():
            m[sc] = cc
    return m


def _num(s):
    if s in (None, "", "-"):
        return None
    try:
        return float(s.replace(",", "").strip())
    except (ValueError, AttributeError):
        return None


OP_NAME = "영업이익"
PRETAX_NAME = "법인세차감전순이익"     # '법인세차감전 순이익'(야후 세전이익과 같은 정의)의 공백을 지운 이름


def _norm(name):
    return "".join(str(name or "").split())


def _pick_row(items, name):
    """주요계정 리스트에서 계정명이 name 인 행(공백을 모두 지우고 정확히 같은 것만 — '영업이익(손실)'은 '영업이익'이 아니다).
    연결(CFS) 우선, 없으면 별도(OFS), 그 밖은 첫 행. 없으면 None."""
    cand = [x for x in items if isinstance(x, dict) and _norm(x.get("account_nm")) == name]
    for pref in ("CFS", "OFS"):
        for x in cand:
            if x.get("fs_div") == pref:
                return x
    return cand[0] if cand else None


def _yoy(cur, prev):
    """영업이익 YoY(%). 적자 구간 처리는 fund_rules.yoy_from_pair(한·미 공통 규칙)."""
    return yoy_from_pair(cur, prev)


# 보고서 코드 → 표시용 기간명
REPRT_NAME = {"11011": "사업보고서", "11014": "3분기보고서", "11012": "반기보고서", "11013": "1분기보고서"}


def _row_end(row, year, rc):
    """고른 행의 당기 기간 끝: thstrm_dt('2026.01.01 ~ 2026.09.30')의 '~' 뒤 날짜. 없거나 못 읽으면 보고서 코드의 기간 끝."""
    dt = str((row or {}).get("thstrm_dt") or "")
    d = to_date(dt.split("~")[-1].strip().replace(".", "-")) if "~" in dt else None
    return d.isoformat() if d else period_end(f"{year} {REPRT_NAME[rc]}")


def _report_value(items, year, rc):
    """보고서 하나의 (YoY, 기간명 꼬리, 기간 종료일, 갈래) 또는 None. 금액은 당기·전기(thstrm_amount·frmtrm_amount)만 — 누적
    (*_add_amount)은 쓰지 않는다. 갈래(fund_rules.yoy_basis)는 YoY 를 낸 그 당기·전기 쌍으로 정한다.
    · 정확한 '영업이익' 행이 있으면 그 값(지금과 같다). 금액이 비었으면 None(세전이익으로 대신하지 않는다).
    · 없으면(금융사 '영업이익(손실)') 같은 보고서의 '법인세차감전 순이익', 기간명 꼬리 ' 세전이익'(결정 C-2 권장)."""
    row, tail = _pick_row(items, OP_NAME), ""
    if row is None:
        row, tail = _pick_row(items, PRETAX_NAME), " 세전이익"
    if row is None:
        return None
    cur, prev = _num(row.get("thstrm_amount")), _num(row.get("frmtrm_amount"))
    v = _yoy(cur, prev)
    return None if v is None else (v, tail, _row_end(row, year, rc), yoy_basis(cur, prev))


def latest_op_profit_info(key, corp_code):
    """가장 최근 제출된 보고서(올해 → 작년, 연도마다 사업→3분기→반기→1분기 중 처음 status 000)의 값.
    returns {"yoy", "basis"(값의 갈래 — fund_rules.yoy_basis), "period"('2026 3분기보고서'·'… 세전이익'),
    "period_end"('YYYY-MM-DD'), "fy_month"(12), "note"}.
    그 보고서에서 값을 못 구하면 옛 보고서 값으로 내려가지 않고 yoy None(결정 C-4 권장). 옛 보고서는 값이 있는지만 보고
    note 를 남긴다: 'older' = 옛 보고서에는 값이 있다(실행마다 경고 한 줄로 모은다) · 'none' = 어느 보고서에도 없다(로그 한 줄).
    네트워크 오류·한도 초과(020)·점검(800)·키 오류 등은 note 없이 바로 None(오래된 값을 dart 로 확정하지 않고 이월에 맡긴다)."""
    out = {"yoy": None, "basis": None, "period": None, "period_end": None, "fy_month": None, "note": None}
    cy = date.today().year
    probing = False
    for year in (cy, cy - 1):
        for rc in ("11011", "11014", "11012", "11013"):   # 사업보고서→3분기→반기→1분기
            try:
                j = requests.get(f"{BASE}/fnlttSinglAcnt.json", headers=UA, timeout=30,
                                 params={"crtfc_key": key, "corp_code": corp_code,
                                         "bsns_year": str(year), "reprt_code": rc}).json()
            except Exception:
                return out             # 네트워크 오류 → 이월에 맡김(옛 보고서를 보던 중이면 로그 없이 멈춤)
            st = j.get("status") if isinstance(j, dict) else None
            if st in ("013", "014"):   # 해당 보고서 없음 → 다음(더 이른) 보고서
                continue
            if st != "000":            # 한도 초과·점검·키 오류 등 → 오래된 값을 dart로 확정하지 않음
                return out
            got = _report_value(j.get("list") or [], year, rc)
            if probing:
                if got is not None:
                    out["note"] = "older"
                    return out
                continue
            if got is None:            # 가장 최근 보고서에 값 없음 → None. 옛 보고서에 값이 있는지만 더 본다
                probing = True
                continue
            v, tail, end, basis = got
            out.update({"yoy": v, "basis": basis, "period": f"{year} {REPRT_NAME[rc]}{tail}", "period_end": end,
                        "fy_month": 12})
            return out
    if probing:
        out["note"] = "none"
    return out


def latest_op_profit(key, corp_code):
    """가장 최근 제출된 보고서의 영업이익 YoY와 기간명. returns (yoy|None, '2026 반기보고서'|None).
    연도마다 사업보고서(11011)를 먼저 본다. 예전 순서(3분기→반기→1분기→사업)는 3~5월에
    전년 사업보고서가 나와도 전년 3분기 값을 먼저 집어 4분기 실적이 영구히 반영되지 않았다.
    당해 연도의 사업보고서는 이듬해에야 나오므로 당해에는 자연히 분기 보고서로 내려간다.
    값을 고르는 규칙(세전이익 대체·옛 보고서로 내려가지 않음)은 latest_op_profit_info — 반환 모양만 예전 그대로."""
    info = latest_op_profit_info(key, corp_code)
    return info["yoy"], info["period"]


def latest_op_profit_yoy(key, corp_code):
    """(하위 호환) 가장 최근 보고서의 영업이익 YoY만 반환."""
    return latest_op_profit(key, corp_code)[0]


def enrich(kr_stocks, key, inp):
    """kr_stocks(각 항목 ticker 예: '005930.KS') 의 영업이익 YoY를 inp[ticker]에 채움.
    출처 태그: fund_source='dart', fund_as_of=수집일(KST), fund_period=보고서 기간(금융사는 '… 세전이익'),
    fund_period_end=그 기간 종료일, fund_fy_month=결산월(12), op_profit_yoy_basis=값의 갈래.
    inputs.csv에서 lock=1인 종목은 건드리지 않음. 반환: 실제로 채운 종목 수.
    (개별 실패는 건너뜀 → 이후 직전값 이월·Yahoo 폴백·CSV 순으로 채워짐)
    최신 보고서에 값이 없고 옛 보고서에는 있는 종목은 실행마다 경고 한 줄로 모으고(티커만), 어느 보고서에도 계정이 없는
    종목은 평범한 로그 한 줄. 예외 문구는 찍지 않는다(요청 주소에 인증키가 들어간다)."""
    cmap = load_corp_map(key)
    today = datetime.now(timezone(timedelta(hours=9))).date().isoformat()
    filled, older = 0, []
    for s in kr_stocks:
        cur = inp.get(s["ticker"], {})
        if cur.get("fund_source") == "lock":
            continue
        code6 = s["ticker"].split(".")[0]
        corp = cmap.get(code6)
        if not corp:
            continue
        try:
            info = latest_op_profit_info(key, corp)
        except Exception as e:
            print(f"  ! DART {s['ticker']}: {type(e).__name__}")
            info = {}
        v = info.get("yoy")
        if v is not None:
            row = inp.setdefault(s["ticker"], {})
            row.update({"op_profit_yoy": v, "op_profit_yoy_basis": info.get("basis"), "fund_source": "dart",
                        "fund_as_of": today, "fund_period": info.get("period"),
                        "fund_period_end": info.get("period_end"), "fund_fy_month": info.get("fy_month")})
            filled += 1
        elif info.get("note") == "older":
            older.append(s["ticker"])
        elif info.get("note") == "none":
            print(f"  · DART {s['ticker']}: 어느 보고서에서도 영업이익·세전이익 값을 못 찾음 — 이월·야후로")
        time.sleep(0.2)   # DART 호출 예의상 딜레이
    if older:
        print("::warning::DART 최신 보고서에 영업이익·세전이익 값이 없어 옛 보고서 값을 쓰지 않음(이월·야후로): " + ", ".join(older))
    return filled


if __name__ == "__main__":
    key = os.environ.get("DART_API_KEY")
    if not key:
        sys.exit("환경변수 DART_API_KEY 를 설정하세요.")
    code = sys.argv[1] if len(sys.argv) > 1 else "005930"
    cmap = load_corp_map(key)
    corp = cmap.get(code)
    print(f"종목 {code} → corp_code {corp}")
    v, period = latest_op_profit(key, corp)
    print(f"영업이익 YoY: {v}% ({period})")
