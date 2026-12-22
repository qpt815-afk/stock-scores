#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
foreign_flow.py — 한국 종목 '외국인 수급' 자동 수집 (네이버 증권 모바일 JSON, 로그인 불필요)
─────────────────────────────────────────────────────────────
m.stock.naver.com/api/stock/{code}/trend 의 일별 '외국인 순매수량'(foreignerPureBuyQuant)으로
최근 5거래일 방향을 판정 → foreign_flow(buy/sell/neutral) → 시장위험·수급 점수 입력.

[2026-10 교체] 예전 소스 finance.naver.com/item/frgn.naver 가 2026-09-10부터
stock.naver.com SPA로 리다이렉트되면서 표가 0행이 됐고, 예외 없이 '0종목'으로 조용히 실패했다.
→ JSON 엔드포인트로 교체하고, 응답이 비정상이면 예외를 내서 engine.py가 실패를 집계·경고하게 함.

· 판정: 최근 5일 중 대부분 순매수(+) → buy / 대부분 순매도(-) → sell / 혼조 → neutral
· max_date(마지막 확정 세션 날짜)보다 뒤의 행은 버림 → 장중 실행 시 미완성 당일 수급 제외
· 같은 응답의 일 거래량(accumulatedTradingVolume)도 남겨 enrich 가 inp 의 naver_volume 에 넣는다 → engine 이 야후 거래량과
  견줘 아직 바뀔 수 있는 값(vol_provisional)인지 판정한다. 마지막 확정 세션이 수급에 들었는지는 flow_includes_td 로 넣는다.
· 한국 6자리 코드만. 미국은 해당 개념 없음 → 건드리지 않음.
· 비공식 엔드포인트라 언제든 바뀔 수 있음 → engine.py가 성공 종목 수를 기록하고
   절반 미만이면 전 종목 중립 처리 + 헬스체크 경고.
"""
import time
from datetime import date
import requests

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
      "Referer": "https://m.stock.naver.com/"}
API = "https://m.stock.naver.com/api/stock/{code}/trend"
DAY_VOLUMES = {}             # 6자리 코드 → {'YYYY-MM-DD': 네이버 일 거래량}. _signal 이 채우고 enrich 가 inp 로 옮긴다


def _classify(vals):
    """최근 외국인 순매수 일별값(최신순) → 'buy'/'sell'/'neutral'/None."""
    vals = [v for v in (vals or []) if v is not None][:5]
    if len(vals) < 3:
        return None
    pos = sum(1 for v in vals if v > 0)
    neg = sum(1 for v in vals if v < 0)
    n = len(vals)
    if pos >= max(3, n - 1):
        return "buy"
    if neg >= max(3, n - 1):
        return "sell"
    return "neutral"


def _num(s):
    """'+614,278' / '-350,942' / '0' → int. 파싱 불가면 None."""
    if s is None:
        return None
    t = str(s).replace(",", "").replace("+", "").strip()
    try:
        return int(t)
    except ValueError:
        return None


def _volumes(rows):
    """trend 행 → {'YYYY-MM-DD': 일 거래량}. 거래량이 없거나 읽을 수 없는 행은 뺀다(수급 판정에는 영향 없음)."""
    out = {}
    for it in rows:
        if not isinstance(it, dict):
            continue
        bd, v = str(it.get("bizdate") or ""), _num(it.get("accumulatedTradingVolume"))
        if len(bd) == 8 and bd.isdigit() and v is not None:
            out[f"{bd[:4]}-{bd[4:6]}-{bd[6:]}"] = v
    return out


def _signal(code, max_date=None):
    """returns (판정, 최근5일 순매수 합, 최신 거래일 iso). 응답 이상이면 예외. 일 거래량은 DAY_VOLUMES[code] 에 남긴다."""
    r = requests.get(API.format(code=code), headers=UA, timeout=15)
    r.raise_for_status()
    rows = r.json()
    if not isinstance(rows, list) or not rows:
        raise ValueError("빈 응답")
    DAY_VOLUMES[code] = _volumes(rows)
    seq = []
    for it in rows:
        bd, v = str(it.get("bizdate") or ""), _num(it.get("foreignerPureBuyQuant"))
        if len(bd) != 8 or not bd.isdigit() or v is None:
            continue
        d = date(int(bd[:4]), int(bd[4:6]), int(bd[6:8]))
        if max_date and d > max_date:
            continue                                # 미확정(장중) 당일 제외
        seq.append((d, v))
    if not seq:
        raise ValueError("유효한 일별 행 없음")
    seq.sort(reverse=True)
    vals = [v for _, v in seq[:5]]
    return _classify(vals), sum(vals), seq[0][0].isoformat()


def enrich(kr_stocks, inp, max_date=None):
    """한국 종목 foreign_flow를 네이버 외국인 수급으로 채운다. 채운 종목 수 반환.
    부가 필드: flow_net5(최근 5일 순매수 합, 감사용), flow_as_of(최신 거래일), flow_includes_td(그 날짜가 max_date 인가 —
    max_date 를 모르면 False). naver_volume(일 거래량)은 수급 판정이 안 돼도 받은 것이 있으면 넣는다."""
    filled = 0
    for s in kr_stocks:
        code = (s.get("ticker") or "").split(".")[0]
        if not code.isdigit():                  # 한국 6자리 숫자 코드만
            continue
        DAY_VOLUMES.pop(code, None)             # 앞선 호출의 기록을 물려받지 않는다(_signal 이 바뀌었거나 실패하면 빈 기록)
        try:
            sig, net5, asof = _signal(code, max_date)
        except Exception as e:
            print(f"  ! 외국인 수급 {code}: {e}")
            sig = None
        volumes = DAY_VOLUMES.pop(code, None)
        if volumes:
            inp[s["ticker"]] = {**inp.get(s["ticker"], {}), "ticker": s["ticker"], "naver_volume": volumes}
        if sig is None:
            continue
        cur = dict(inp.get(s["ticker"], {}))
        cur.update({"ticker": s["ticker"], "foreign_flow": sig, "flow_net5": net5, "flow_as_of": asof,
                    "flow_includes_td": max_date is not None and asof == max_date.isoformat()})
        inp[s["ticker"]] = cur
        filled += 1
        time.sleep(0.2)
    return filled


if __name__ == "__main__":
    import sys
    code = sys.argv[1] if len(sys.argv) > 1 else "005930"
    print(code, _signal(code))
