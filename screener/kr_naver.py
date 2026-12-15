# -*- coding: utf-8 -*-
"""한국: 네이버 증권 모바일 API 로 전 종목 목록과 재무(연간·분기·컨센서스)를 가져온다.

- 목록: m.stock.naver.com/api/stocks/marketValue/{KOSPI|KOSDAQ}
- 재무: m.stock.naver.com/api/stock/{code}/finance/{annual|quarter}  (금액 단위 억원)
- 요약: m.stock.naver.com/api/stock/{code}/integration  (52주 고저, 컨센서스 목표가 등)
금액은 모두 원(KRW)으로 바꿔 저장한다.
"""
import re

from . import net

EOK = 1e8
LIST_URL = "https://m.stock.naver.com/api/stocks/marketValue/{mkt}"
FIN_URL = "https://m.stock.naver.com/api/stock/{code}/finance/{period}"
INT_URL = "https://m.stock.naver.com/api/stock/{code}/integration"

# 이름으로 거르는 비영업 종목
_EXCLUDE_NAME = re.compile(r"스팩|SPAC|리츠|REIT|인프라투융자|선박투자|ETN|ETF", re.I)


def num(s):
    """'1,234' → 1234.0, '-'·''·None·'N/A' → None."""
    if s is None:
        return None
    if isinstance(s, (int, float)):
        return float(s)
    t = str(s).replace(",", "").replace("배", "").replace("원", "").replace("%", "").strip()
    if t in ("", "-", "N/A", "NaN"):
        return None
    try:
        return float(t)
    except ValueError:
        return None


def fetch_list():
    """KOSPI·KOSDAQ 전 종목(보통주만). 반환: dict 리스트."""
    out = []
    for mkt in ("KOSPI", "KOSDAQ"):
        page, total = 1, None
        while True:
            j = net.get_json(LIST_URL.format(mkt=mkt), params={"page": page, "pageSize": 100},
                             kind="naver_list")
            stocks = j.get("stocks") or []
            total = j.get("totalCount") or total
            for s in stocks:
                code = s.get("itemCode") or ""
                name = s.get("stockName") or ""
                row = {
                    "market": "kr", "exchange": mkt, "code": code, "name": name,
                    "ticker": f"{code}.{'KS' if mkt == 'KOSPI' else 'KQ'}",
                    "price": num(s.get("closePrice")),
                    "mcap": (num(s.get("marketValue")) or 0) * EOK,                 # 억원 → 원
                    "trading_value_today": (num(s.get("accumulatedTradingValue")) or 0) * 1e6,  # 백만원 → 원
                    "end_type": s.get("stockEndType"),
                    "trade_stop": ((s.get("tradeStopType") or {}).get("name")),
                    "tradable": s.get("tradableStatusCode"),
                }
                row["excluded_reason"] = exclusion_reason(row)
                out.append(row)
            if not stocks or page * 100 >= (total or 0):
                break
            page += 1
    return out


def exclusion_reason(row):
    from . import config
    code, name = row["code"], row["name"]
    if row.get("end_type") != "stock":
        return "주식 아님"
    if not re.fullmatch(r"\d{5}0", code or ""):
        return "우선주·기타"
    if config.KR_EXCLUDE_FOREIGN and code.startswith("9"):
        return "외국기업(국내 상장)"
    if _EXCLUDE_NAME.search(name or ""):
        return "스팩·리츠 등"
    if row.get("trade_stop") not in (None, "TRADING"):
        return "거래정지"
    if row.get("tradable") not in (None, "ok"):
        return "거래제한"
    return None


def _parse_fin(j):
    """네이버 finance JSON → [{'key':'202512','end':'2025-12','est':bool, '매출액':원, ...}] (오래된→최신)."""
    fi = (j or {}).get("financeInfo") or {}
    cols = fi.get("trTitleList") or []
    rows = fi.get("rowList") or []
    out = []
    for c in cols:
        key = c.get("key") or ""
        if not re.fullmatch(r"\d{6}", key):
            continue
        rec = {"key": key, "end": f"{key[:4]}-{key[4:]}", "est": c.get("isConsensus") == "Y"}
        for r in rows:
            v = num(((r.get("columns") or {}).get(key) or {}).get("value"))
            rec[r.get("title")] = v
        out.append(rec)
    out.sort(key=lambda x: x["key"])
    return out


AMOUNT_ROWS = ("매출액", "영업이익", "당기순이익", "지배주주순이익")


def fetch_fin(code):
    """연간·분기 재무. 금액은 원 단위로 변환."""
    res = {}
    for period in ("annual", "quarter"):
        j = net.get_json(FIN_URL.format(code=code, period=period), kind="naver_fin", allow_404=True)
        recs = _parse_fin(j)
        for r in recs:
            for k in AMOUNT_ROWS:
                if r.get(k) is not None:
                    r[k] = r[k] * EOK
        res[period] = recs
    return res


def fetch_industries():
    """네이버 업종 번호 → 업종명."""
    out, page = {}, 1
    while True:
        j = net.get_json("https://m.stock.naver.com/api/stocks/industry", params={"page": page, "pageSize": 100},
                         kind="naver_list", ttl_hours=24 * 30) or {}
        groups = j.get("groups") or []
        for g in groups:
            out[str(g.get("no"))] = g.get("name")
        if len(groups) < 100:
            break
        page += 1
    return out


def fetch_summary(code):
    """52주 고저·PER·PBR·컨센서스(목표가·투자의견)·업종코드."""
    j = net.get_json(INT_URL.format(code=code), kind="naver_fin", allow_404=True) or {}
    info = {t.get("code"): t.get("value") for t in (j.get("totalInfos") or [])}
    cons = j.get("consensusInfo") or {}
    return {
        "hi52": num(info.get("highPriceOf52Weeks")),
        "lo52": num(info.get("lowPriceOf52Weeks")),
        "per": num(info.get("per")),
        "pbr": num(info.get("pbr")),
        "cns_per": num(info.get("cnsPer")),
        "dividend_yield": num(info.get("dividendYieldRatio")),
        "foreign_rate": num(info.get("foreignRate")),
        "industry_code": j.get("industryCode"),
        "target_price": num(cons.get("priceTargetMean")),
        "recomm_mean": num(cons.get("recommMean")),
        "consensus_date": cons.get("createDate"),
        "research_count": len(j.get("researches") or []),
    }
