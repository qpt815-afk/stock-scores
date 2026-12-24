# -*- coding: utf-8 -*-
"""임시 진단 6차(가지 claude/us-source-probe 전용. main 에 넣지 않는다).

5차 실행(51534276621)에서 Yahoo 시세에 시총이 실리지 않은 보통주가 84종목이었다(같은 날 2차 실행에서는 28종목).
그 사이에 실제 회사(WMK)의 시총이 빠져 그 종목이 시총 하한에서 조용히 탈락했다. 어떤 종목의 시총이 빠지는지,
다시 물으면 돌아오는지, 다른 칸(주식 수)이나 다른 주소로 채울 수 있는지 본다.

  python tools/dev/probe_mcap_gaps.py [결과를 남길 폴더]

아무것도 커밋하지 않는다(캐시는 임시 폴더). 마지막에 RESULT 로 시작하는 JSON 한 줄. 종료 코드는 늘 0.
"""
import json
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from screener import net, us_yahoo  # noqa: E402

WIDE = ("quoteType,marketCap,sharesOutstanding,regularMarketPrice,regularMarketTime,marketState,"
        "fullExchangeName,typeDisp,longName,shortName,financialCurrency,currency")
SUMMARY3 = "https://query2.finance.yahoo.com/v10/finance/quoteSummary/{sym}?modules=price,summaryDetail,defaultKeyStatistics"


def log(*a):
    print("[gaps]", *a, flush=True)


def fresh_cache():
    net.CACHE_ROOT = Path(tempfile.mkdtemp(prefix="mcap-gaps-"))        # 캐시가 응답을 대신하지 않게


def no_cap(quotes_):
    return sorted(s for s, q in quotes_.items() if q.get("quoteType") == "EQUITY" and not us_yahoo._num(q.get("marketCap")))


def ask(symbols, fields=None, url=us_yahoo.QUOTE):
    """이 종목들만 한 번 더 묻는다(캐시하지 않는다). {종목: 시세}."""
    out = {}
    for i in range(0, len(symbols), us_yahoo.QUOTE_BATCH):
        part = symbols[i:i + us_yahoo.QUOTE_BATCH]
        params = {"symbols": ",".join(part)}
        if fields:
            params["fields"] = fields
        j = us_yahoo._get(url, params=params, kind="probe_gaps", timeout=40, cache_if=lambda d: False)
        for q in us_yahoo._quote_rows(j) or []:
            if isinstance(q, dict) and q.get("symbol") in part:
                out[q["symbol"]] = q
    return out


def capped(quotes_):
    return sum(1 for q in quotes_.values() if us_yahoo._num(q.get("marketCap")))


def main():
    outdir = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    res = {"utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    fresh_cache()
    seen = {}
    whole = us_yahoo.quotes

    def spy(tickers):
        got = whole(tickers)
        seen.update(asked=list(tickers), got=got)
        return got

    us_yahoo.quotes = spy
    try:
        us_yahoo.fetch_list(log=log)                                    # 운영 코드가 묻는 그대로
    except net.FetchError as e:
        log(f"fetch_list 실패: {e}")
    finally:
        us_yahoo.quotes = whole
    if not seen:
        print("RESULT " + json.dumps({**res, "error": "시세를 받지 못했다"}, ensure_ascii=False), flush=True)
        return 0
    asked, first = seen["asked"], seen["got"]
    gaps1, missing1 = no_cap(first), sorted(set(asked) - set(first))
    res.update(asked=len(asked), got=len(first), no_cap_first=len(gaps1), not_returned_first=missing1[:20])
    log(f"1차: 물은 {len(asked)} · 온 {len(first)} · 시총 없는 보통주 {len(gaps1)} · 오지 않은 종목 {missing1[:20]}")
    states = {}
    for q in first.values():
        states[q.get("marketState")] = states.get(q.get("marketState"), 0) + 1
    log(f"   marketState(운영 필드에는 없어 대개 None): {states}")
    for s in gaps1:
        q = first[s]
        log(f"   시총 없음 {s:7} 가격 {q.get('regularMarketPrice')} 거래량 {q.get('regularMarketVolume')} "
            f"이름 {q.get('longName') or q.get('shortName')!r}")

    # 전체를 한 번 더(캐시 없이): 빠지는 종목이 요청마다 달라지는가
    fresh_cache()
    try:
        second = whole(asked)
        gaps2 = no_cap(second)
        res.update(no_cap_second=len(gaps2), both=len(set(gaps1) & set(gaps2)),
                   only_first=sorted(set(gaps1) - set(gaps2))[:40], only_second=sorted(set(gaps2) - set(gaps1))[:40])
        log(f"2차(전체 다시): 시총 없는 보통주 {len(gaps2)} · 두 번 다 없는 것 {res['both']} · "
            f"1차에만 {res['only_first']} · 2차에만 {res['only_second']}")
    except net.FetchError as e:
        gaps2 = []
        log(f"2차 실패: {e}")

    gaps = sorted(set(gaps1) | set(gaps2))
    if gaps:
        tries, wide = {}, {}
        for name, kw in (("같은 필드로 그 종목만", {"fields": us_yahoo.QUOTE_FIELDS}),
                         ("주식 수 등 필드를 넓혀", {"fields": WIDE}),
                         ("필드 지정 없이", {}),
                         ("query2 주소로", {"fields": WIDE, "url": us_yahoo.QUOTE.replace("query1", "query2")})):
            try:
                got = ask(gaps, **kw)
                with_shares = sum(1 for q in got.values() if us_yahoo._num(q.get("sharesOutstanding")))
                tries[name] = {"got": len(got), "with_cap": capped(got), "with_shares": with_shares}
                log(f"다시 묻기({name}): 온 {len(got)}/{len(gaps)} · 시총 실림 {capped(got)} · 주식 수 실림 {with_shares}")
                if "넓혀" in name:
                    wide = got
            except net.FetchError as e:
                tries[name] = {"error": str(e)[:200]}
                log(f"다시 묻기({name}) 실패: {e}")
        res["retries"] = tries
        ms = {}
        for q in wide.values():
            key = f"{q.get('marketState')}|{q.get('typeDisp')}|{q.get('fullExchangeName')}"
            ms[key] = ms.get(key, 0) + 1
        log(f"   시총 없는 종목의 상태|종류|거래소: {ms}")
        for s in gaps:
            q = wide.get(s) or {}
            px, sh = us_yahoo._num(q.get("regularMarketPrice")), us_yahoo._num(q.get("sharesOutstanding"))
            log(f"   {s:7} 시총 {q.get('marketCap')} · 주식 수 {q.get('sharesOutstanding')} · 가격×주식 수 "
                f"{round(px * sh / 1e6) if px and sh else None}백만 · 시각 {q.get('regularMarketTime')} · {q.get('marketState')} · "
                f"{q.get('typeDisp')} · {q.get('fullExchangeName')}")
        # 잠깐 뒤에 다시
        time.sleep(45)
        try:
            later = ask(gaps, fields=us_yahoo.QUOTE_FIELDS)
            res["after_45s"] = {"got": len(later), "with_cap": capped(later)}
            log(f"45초 뒤 다시: 온 {len(later)}/{len(gaps)} · 시총 실림 {capped(later)}")
        except net.FetchError as e:
            log(f"45초 뒤 실패: {e}")
        # 요약 주소(quoteSummary)에는 시총이 있는가 — 가격이 큰 것부터 몇 종목
        big = sorted(gaps, key=lambda s: -(us_yahoo._num((wide.get(s) or {}).get("regularMarketPrice")) or 0))[:8]
        found = {}
        for s in big + [x for x in ("WMK",) if x not in big]:
            try:
                j = us_yahoo._get(SUMMARY3.format(sym=s), kind="probe_gaps", timeout=30, cache_if=lambda d: False)
                r = ((j.get("quoteSummary") or {}).get("result") or [{}])[0]
                found[s] = {"price.marketCap": (r.get("price") or {}).get("marketCap"),
                            "summaryDetail.marketCap": (r.get("summaryDetail") or {}).get("marketCap"),
                            "sharesOutstanding": (r.get("defaultKeyStatistics") or {}).get("sharesOutstanding"),
                            "quoteType": (r.get("price") or {}).get("quoteType")}
            except net.FetchError as e:
                found[s] = {"error": str(e)[:160]}
            log(f"   요약 {s}: {json.dumps(found[s], ensure_ascii=False)[:300]}")
        res["summary"] = {s: ("error" not in v and bool((v.get("price.marketCap") or {}).get("raw"))) for s, v in found.items()}
    wmk = first.get("WMK")
    log(f"WMK 1차 시세: {json.dumps(wmk, ensure_ascii=False)[:300] if wmk else None}")
    if outdir:
        outdir.mkdir(parents=True, exist_ok=True)
        (outdir / "mcap_gaps.json").write_text(json.dumps({"result": res, "no_cap_first": gaps1, "no_cap_second": gaps2},
                                                          ensure_ascii=False, indent=1), encoding="utf-8")
    print("RESULT " + json.dumps(res, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
