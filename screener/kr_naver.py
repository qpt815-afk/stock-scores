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

LIST_MIN_SHARE = 0.99    # 읽은 종목 수가 네이버가 알려 준 전체 수의 이 비율에 못 미치면 잘린 목록으로 본다
LIST_PAGE_SIZE = 100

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


def _page_whole(d, page):
    """목록 한 쪽이 온전한가: 종목이 있고, 전체 수를 알려 주며, 그 쪽에 있어야 할 만큼(꽉 찬 쪽은 100개,
    마지막 쪽은 나머지) 들어 있다."""
    stocks, total = (d or {}).get("stocks") or [], (d or {}).get("totalCount")
    return (bool(stocks) and isinstance(total, int) and total > 0
            and len(stocks) >= min(LIST_PAGE_SIZE, total - (page - 1) * LIST_PAGE_SIZE))


def _list_query(page):
    return {"page": page, "pageSize": LIST_PAGE_SIZE}


def fetch_list():
    """KOSPI·KOSDAQ 전 종목(보통주만). 반환: dict 리스트."""
    out = []
    for mkt in ("KOSPI", "KOSDAQ"):
        url = LIST_URL.format(mkt=mkt)
        page, total, start, seen, dup = 1, None, len(out), set(), 0
        while True:
            # 온전하지 않은 쪽(빈 쪽, 모자란 쪽, 전체 수가 빠진 쪽)은 캐시에 남기지 않아 다시 돌리면 새로 묻는다.
            # 남기면 아래에서 수집 실패로 본 응답이 캐시가 살아 있는 동안 요청 없이 되풀이된다
            j = net.get_json(url, params=_list_query(page), kind="naver_list",
                             cache_if=lambda d, page=page: _page_whole(d, page))
            stocks = j.get("stocks") or []
            total = j.get("totalCount") or total
            for s in stocks:
                code = s.get("itemCode") or ""
                # 쪽을 넘기는 사이 시총 순위가 바뀌거나, 캐시에 남은 쪽과 새로 물은 쪽이 섞이면 같은 종목이 두 번 온다 → 한 번만 싣는다.
                # 코드가 빠진 행끼리는 같은 종목이라고 볼 근거가 없으므로 겹친 것으로 세지 않는다
                if code and code in seen:
                    dup += 1
                    continue
                seen.add(code)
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
            if not stocks or page * LIST_PAGE_SIZE >= (total or 0):
                break
            page += 1
        # 쪽 하나가 빈 채로 오거나 전체 수가 빠진 응답이면 그 시장의 나머지가 조용히 잘린다.
        # 잘린 목록으로 판정하면 줄어든 목록이 정상처럼 공개되므로 수집 실패로 알린다.
        got = len(out) - start                    # 겹친 종목은 위에서 뺐다(같은 쪽이 되풀이해 온 목록을 걸러 낸다)
        if not total or got < total * LIST_MIN_SHARE:
            if dup:
                # 겹친 것을 빼니 모자란 목록은 쪽 하나하나는 온전해 모두 캐시에 남았다. 그대로 두면 캐시가 사는 동안 다시 돌려도
                # 요청 없이 같은 실패가 난다 → 이 시장에서 읽은 쪽을 캐시에서 지워 다음 실행이 새로 묻게 한다.
                # 겹침이 하나라도 있었으면 모자란 까닭을 가리지 않고 지운다(캐시에 없는 쪽이 끼어 있어도 된다.
                # 캐시에 남은 쪽과 새로 물은 쪽이 섞이지 않게 한다)
                for p in range(1, page + 1):
                    net.cache_path("naver_list", url, _list_query(p)).unlink(missing_ok=True)
            raise net.FetchError(f"{mkt} 종목 목록을 끝까지 읽지 못했다: {got}개 / 네이버가 알려 준 전체 {total}개"
                                 + (f" (겹친 {dup}개는 뺐다)" if dup else ""))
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
