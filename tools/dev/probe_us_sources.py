# -*- coding: utf-8 -*-
"""임시 진단(가지 claude/us-source-probe 전용. main 에 넣지 않는다).

깃허브 러너에서 발굴 미국편의 수집원이 응답하는지 본다. 2026-12-20 주간 실행에서 나스닥 종목 목록 요청이
시간 초과(90초 × 4회)로 실패한 것이 매번 그런지, 요청하는 쪽(클라이언트 · 헤더)에 따라 달라지는지,
그리고 미국 수집의 나머지 단계(SEC · Yahoo)와 대신 쓸 만한 곳이 러너에서 열리는지를 한 번에 확인한다.

  python tools/dev/probe_us_sources.py nasdaq <req-prod|req-full|curl-h2-prod|curl-h2-full|curl-h1-full>
  python tools/dev/probe_us_sources.py alt
  python tools/dev/probe_us_sources.py scale

아무것도 쓰거나 커밋하지 않는다. 결과는 로그에 한 줄씩, 마지막에 RESULT 로 시작하는 JSON 한 줄. 종료 코드는 늘 0.
"""
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import quote

import requests

REPO = Path(__file__).resolve().parents[2]
# screener/config.py 의 값 그대로(운영 코드가 보내는 것과 같은 요청을 재현한다)
BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
SEC_UA = "MaesuScoutScreener/0.1"
PROD = {"User-Agent": BROWSER_UA, "Accept": "application/json, text/plain, */*"}
FULL = {**PROD, "Accept-Language": "en-US,en;q=0.9", "Origin": "https://www.nasdaq.com",
        "Referer": "https://www.nasdaq.com/", "Cache-Control": "no-cache", "Pragma": "no-cache"}

LIST_SMALL = "https://api.nasdaq.com/api/screener/stocks?tableonly=true&limit=25&offset=0"
LIST_FULL = "https://api.nasdaq.com/api/screener/stocks?tableonly=true&download=true"
FC = "https://api.nasdaq.com/api/analyst/{sym}/earnings-forecast"
TP = "https://api.nasdaq.com/api/analyst/{sym}/targetprice"


def log(*a):
    print(*a, flush=True)


def gems_us_tickers():
    try:
        d = json.loads((REPO / "gems.json").read_text(encoding="utf-8"))
        return sorted({c["ticker"] for t in ("A", "B") for c in (d.get("us") or {}).get(t) or []})
    except (OSError, ValueError, KeyError, TypeError):
        return []


def req_get(url, headers, timeout, session=None):
    t0 = time.monotonic()
    try:
        r = (session or requests).get(url, headers=headers, timeout=timeout)
    except requests.RequestException as e:
        return {"ok": False, "sec": round(time.monotonic() - t0, 1), "err": f"{type(e).__name__}: {str(e)[:140]}"}
    return {"ok": True, "status": r.status_code, "sec": round(time.monotonic() - t0, 1),
            "bytes": len(r.content), "text": r.text}


def curl_get(url, headers, timeout, http1=False):
    fd, tmp = tempfile.mkstemp(suffix=".body")
    os.close(fd)
    args = ["curl", "-sS", "-m", str(timeout), "--compressed", "-o", tmp,
            "-w", "%{http_code} %{http_version} %{time_total} %{size_download}"]
    if http1:
        args.append("--http1.1")
    for k, v in headers.items():
        args += ["-H", f"{k}: {v}"]
    args.append(url)
    t0 = time.monotonic()
    p = subprocess.run(args, capture_output=True, text=True)
    sec = round(time.monotonic() - t0, 1)
    try:
        text = Path(tmp).read_text(encoding="utf-8", errors="replace")
    except OSError:
        text = ""
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    parts = (p.stdout or "").split()
    if p.returncode != 0 or len(parts) < 4:
        return {"ok": False, "sec": sec, "err": f"curl exit {p.returncode}: {(p.stderr or '').strip()[:140]}"}
    return {"ok": True, "status": int(parts[0]), "http": parts[1], "sec": sec, "bytes": int(float(parts[3])), "text": text}


def brief(res, kind):
    """응답 한 건을 한 줄 요약으로. kind: list | analyst | raw"""
    if not res["ok"]:
        return {"ok": False, "sec": res["sec"], "err": res["err"]}
    out = {"ok": res["status"] == 200, "status": res["status"], "sec": res["sec"], "bytes": res["bytes"]}
    if "http" in res:
        out["http"] = res["http"]
    try:
        j = json.loads(res["text"])
    except ValueError:
        out["ok"] = False
        out["body"] = " ".join(res["text"][:120].split())
        return out
    if kind == "list":
        data = (j or {}).get("data") or {}
        rows = data.get("rows") or ((data.get("table") or {}).get("rows")) or []
        out["rows"] = len(rows)
        out["rCode"] = ((j or {}).get("status") or {}).get("rCode")
        if rows:
            out["keys"] = sorted(rows[0].keys())[:14]
        out["ok"] = out["ok"] and len(rows) > 0
    elif kind == "analyst":
        st = (j or {}).get("status") or {}
        out["rCode"] = st.get("rCode")
        out["has_data"] = isinstance((j or {}).get("data"), dict)
        codes = [m.get("code") for m in (st.get("bCodeMessage") or []) if isinstance(m, dict)]
        if codes:
            out["bCodes"] = codes
        out["ok"] = out["ok"] and st.get("rCode") == 200
    return out


def probe_nasdaq(variant):
    use_curl = variant.startswith("curl")
    headers = FULL if variant.endswith("full") else PROD
    http1 = "h1" in variant
    session = None if use_curl else requests.Session()

    def get(url, timeout):
        if use_curl:
            return curl_get(url, headers, timeout, http1=http1)
        return req_get(url, headers, timeout, session=session)

    result = {"variant": variant}
    log(f"[{variant}] client={'curl' if use_curl else 'requests ' + requests.__version__} "
        f"headers={'FULL' if headers is FULL else 'PROD'} http1={http1}")
    # 1) 운영과 같은 요청(전 종목 목록). 운영은 timeout 90초 × 4회였다. 여기서는 한 번만 본다
    result["list_full"] = brief(get(LIST_FULL, 90), "list")
    log(f"[{variant}] list_full  {json.dumps(result['list_full'], ensure_ascii=False)}")
    time.sleep(1)
    result["list_small"] = brief(get(LIST_SMALL, 40), "list")
    log(f"[{variant}] list_small {json.dumps(result['list_small'], ensure_ascii=False)}")
    time.sleep(1)
    result["fc_AAPL"] = brief(get(FC.format(sym="AAPL"), 30), "analyst")
    log(f"[{variant}] fc AAPL    {json.dumps(result['fc_AAPL'], ensure_ascii=False)}")
    time.sleep(0.5)
    result["tp_AAPL"] = brief(get(TP.format(sym="AAPL"), 30), "analyst")
    log(f"[{variant}] tp AAPL    {json.dumps(result['tp_AAPL'], ensure_ascii=False)}")
    # 2) 애널리스트 자료를 연달아 물을 때(운영은 종목 300개 안팎 × 2). 첫 요청이 됐을 때만 15종목을 본다
    burst = {"asked": 0, "ok": 0, "fail": 0, "slowest": 0.0, "first_err": None}
    if result["fc_AAPL"]["ok"] or result["tp_AAPL"]["ok"]:
        streak = 0
        for sym in gems_us_tickers()[:15]:
            for label, url in (("fc", FC), ("tp", TP)):
                time.sleep(0.35)
                b = brief(get(url.format(sym=sym), 20), "analyst")
                burst["asked"] += 1
                burst["slowest"] = max(burst["slowest"], b["sec"])
                if b["ok"]:
                    burst["ok"] += 1
                    streak = 0
                else:
                    burst["fail"] += 1
                    streak += 1
                    if burst["first_err"] is None:
                        burst["first_err"] = f"{sym} {label}: {json.dumps(b, ensure_ascii=False)[:200]}"
                if streak >= 4:
                    break
            if streak >= 4:
                burst["stopped"] = "연달아 4번 실패"
                break
    result["analyst_burst"] = burst
    log(f"[{variant}] burst      {json.dumps(burst, ensure_ascii=False)}")
    return result


def _line(name, res, extra=None):
    out = {"ok": bool(res.get("ok")) and res.get("status") == 200, "sec": res.get("sec")}
    if res.get("ok"):
        out["status"], out["bytes"] = res["status"], res["bytes"]
    else:
        out["err"] = res.get("err")
    if extra:
        out.update(extra)
    log(f"[alt] {name:28s} {json.dumps(out, ensure_ascii=False)}")
    return out


def _json(res):
    try:
        return json.loads(res["text"]) if res.get("ok") else None
    except ValueError:
        return None


def probe_alt():
    result = {}
    sec_h = {"User-Agent": SEC_UA, "Accept-Encoding": "gzip, deflate"}

    # ── SEC(운영 코드가 쓰는 곳. 러너에서는 12/20 에 이 단계까지 가 보지 못했다) ──
    r = req_get("https://data.sec.gov/api/xbrl/frames/us-gaap/Assets/USD/CY2026Q3I.json", sec_h, 60)
    j = _json(r)
    result["sec_frames_assets"] = _line("sec frames Assets Q3I", r, {"n": len((j or {}).get("data") or [])})
    time.sleep(0.3)
    r = req_get("https://data.sec.gov/submissions/CIK0000320193.json", sec_h, 40)
    j = _json(r)
    result["sec_submissions"] = _line("sec submissions AAPL", r, {"tickers": (j or {}).get("tickers"),
                                                                 "exchanges": (j or {}).get("exchanges")})
    time.sleep(0.3)
    r = req_get("https://data.sec.gov/api/xbrl/companyfacts/CIK0000320193.json", sec_h, 90)
    j = _json(r)
    dei = sorted(((j or {}).get("facts") or {}).get("dei") or {})
    result["sec_companyfacts"] = _line("sec companyfacts AAPL", r, {"dei_tags": dei[:6]})
    time.sleep(0.3)
    # ── SEC 로 종목 목록 · 주식 수를 대신할 수 있는가 ──
    r = req_get("https://www.sec.gov/files/company_tickers_exchange.json", sec_h, 60)
    j = _json(r)
    rows = (j or {}).get("data") or []
    ex = {}
    for row in rows:
        ex[str(row[3])] = ex.get(str(row[3]), 0) + 1
    result["sec_tickers_exchange"] = _line("sec company_tickers_exchange", r,
                                           {"fields": (j or {}).get("fields"), "n": len(rows), "by_exchange": ex})
    time.sleep(0.3)
    for per in ("CY2026Q3I", "CY2026Q2I"):
        r = req_get(f"https://data.sec.gov/api/xbrl/frames/dei/EntityCommonStockSharesOutstanding/shares/{per}.json", sec_h, 60)
        j = _json(r)
        result[f"sec_frames_shares_{per}"] = _line(f"sec frames shares {per}", r, {"n": len((j or {}).get("data") or [])})
        time.sleep(0.3)

    # ── 나스닥 트레이더 종목 디렉터리(공개 배포 파일) ──
    for name in ("nasdaqlisted.txt", "otherlisted.txt"):
        r = req_get(f"https://www.nasdaqtrader.com/dynamic/symdir/{name}", {"User-Agent": SEC_UA}, 40)
        text = r.get("text") or ""
        lines = text.splitlines()
        result[f"nasdaqtrader_{name}"] = _line(f"nasdaqtrader {name}", r,
                                               {"lines": len(lines), "head": lines[0][:110] if lines else None,
                                                "tail": lines[-1][:60] if lines else None})
        time.sleep(0.3)

    # ── Yahoo(운영의 점수 갱신 로봇이 러너에서 매일 쓰는 곳) ──
    yh = dict(PROD)
    r = req_get("https://query1.finance.yahoo.com/v8/finance/chart/AAPL?range=5d&interval=1d", yh, 30)
    j = _json(r)
    meta = ((((j or {}).get("chart") or {}).get("result") or [{}])[0] or {}).get("meta") or {}
    result["yahoo_chart"] = _line("yahoo chart AAPL", r, {"price": meta.get("regularMarketPrice")})
    time.sleep(0.3)
    r = req_get("https://query1.finance.yahoo.com/ws/fundamentals-timeseries/v1/finance/timeseries/AAPL"
                "?type=quarterlyDilutedAverageShares,trailingMarketCap,quarterlyMarketCap"
                f"&period1=1700000000&period2={int(time.time())}", yh, 30)
    j = _json(r)
    types = []
    for it in (((j or {}).get("timeseries") or {}).get("result") or []):
        t = ((it.get("meta") or {}).get("type") or [None])[0]
        vals = it.get(t) or []
        last = vals[-1] if vals else None
        types.append({"type": t, "n": len(vals), "last": (last or {}).get("asOfDate"),
                      "val": ((last or {}).get("reportedValue") or {}).get("raw")})
    result["yahoo_timeseries"] = _line("yahoo timeseries AAPL", r, {"series": types})
    time.sleep(0.3)
    # 쿠키 + crumb 이 필요한 quoteSummary(애널리스트 예상치 · 의견 수 · 시총)
    s = requests.Session()
    crumb = None
    try:
        s.get("https://fc.yahoo.com", headers=yh, timeout=20)
    except requests.RequestException as e:
        log(f"[alt] yahoo cookie: {type(e).__name__}")
    r = req_get("https://query1.finance.yahoo.com/v1/test/getcrumb", yh, 20, session=s)
    if r.get("ok") and r["status"] == 200 and r["text"] and "<" not in r["text"] and len(r["text"]) < 40:
        crumb = r["text"].strip()
    result["yahoo_crumb"] = _line("yahoo crumb", r, {"got": bool(crumb)})
    qs = {"asked": 0, "ok": 0, "with_eps_est": 0, "with_n_opinions": 0, "with_mcap": 0, "first_err": None}
    if crumb:
        for sym in ["AAPL"] + gems_us_tickers()[:11]:
            time.sleep(0.4)
            r = req_get(f"https://query2.finance.yahoo.com/v10/finance/quoteSummary/{sym}"
                        f"?modules=earningsTrend,financialData,price&crumb={quote(crumb, safe='')}", yh, 30, session=s)
            qs["asked"] += 1
            j = _json(r)
            res0 = ((((j or {}).get("quoteSummary") or {}).get("result")) or [None])[0]
            if not (r.get("ok") and r["status"] == 200 and res0):
                if qs["first_err"] is None:
                    qs["first_err"] = f"{sym}: status={r.get('status')} {r.get('err') or (r.get('text') or '')[:120]}"
                continue
            qs["ok"] += 1
            trend = ((res0.get("earningsTrend") or {}).get("trend")) or []
            if any(((t.get("earningsEstimate") or {}).get("avg") or {}).get("raw") is not None
                   for t in trend if t.get("period") in ("0y", "+1y")):
                qs["with_eps_est"] += 1
            if ((res0.get("financialData") or {}).get("numberOfAnalystOpinions") or {}).get("raw") is not None:
                qs["with_n_opinions"] += 1
            if ((res0.get("price") or {}).get("marketCap") or {}).get("raw") is not None:
                qs["with_mcap"] += 1
            if sym == "AAPL":
                qs["sample_AAPL"] = {
                    "trend": [{"period": t.get("period"), "end": t.get("endDate"),
                               "eps_avg": ((t.get("earningsEstimate") or {}).get("avg") or {}).get("raw"),
                               "n": ((t.get("earningsEstimate") or {}).get("numberOfAnalysts") or {}).get("raw")}
                              for t in trend if t.get("period") in ("0y", "+1y")],
                    "n_opinions": ((res0.get("financialData") or {}).get("numberOfAnalystOpinions") or {}).get("raw"),
                    "mcap": ((res0.get("price") or {}).get("marketCap") or {}).get("raw")}
        # 여러 종목 시세 · 시총을 한 번에(v7 quote)
        time.sleep(0.4)
        syms = ",".join(gems_us_tickers()[:40])
        r = req_get(f"https://query1.finance.yahoo.com/v7/finance/quote?symbols={syms}&crumb={quote(crumb, safe='')}",
                    yh, 30, session=s)
        j = _json(r)
        got = (((j or {}).get("quoteResponse") or {}).get("result")) or []
        result["yahoo_quote_batch"] = _line("yahoo v7 quote x40", r,
                                            {"n": len(got), "with_mcap": sum(1 for q in got if q.get("marketCap")),
                                             "with_shares": sum(1 for q in got if q.get("sharesOutstanding"))})
    result["yahoo_quote_summary"] = qs
    log(f"[alt] {'yahoo quoteSummary x12':28s} {json.dumps(qs, ensure_ascii=False)}")
    return result


# ── 2차: 새 수집원을 전 종목 규모로(자료 모양 · 누락 · 속도) ─────────────────────────────
SYMDIR = "https://www.nasdaqtrader.com/dynamic/symdir/{name}"
YQ_FIELDS = ("symbol,quoteType,marketCap,sharesOutstanding,regularMarketPrice,regularMarketVolume,regularMarketTime,"
             "averageDailyVolume3Month,longName,shortName,fullExchangeName,exchange,currency,financialCurrency")


def parse_symdir(text, kind):
    """나스닥 트레이더 종목 디렉터리 한 파일 → 행 목록. kind: nasdaq | other"""
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return [], None
    head = lines[0].split("|")
    out, stamp = [], None
    for ln in lines[1:]:
        if ln.startswith("File Creation Time"):
            stamp = ln.split("|")[0]
            continue
        cols = ln.split("|")
        r = dict(zip(head, cols))
        if kind == "nasdaq":
            out.append({"symbol": r.get("Symbol", ""), "name": r.get("Security Name", ""), "exch": "NASDAQ",
                        "etf": r.get("ETF", ""), "test": r.get("Test Issue", ""), "fin": r.get("Financial Status", ""),
                        "cat": r.get("Market Category", "")})
        else:
            out.append({"symbol": r.get("ACT Symbol", ""), "name": r.get("Security Name", ""), "exch": r.get("Exchange", ""),
                        "etf": r.get("ETF", ""), "test": r.get("Test Issue", ""), "cqs": r.get("CQS Symbol", ""),
                        "nq": r.get("NASDAQ Symbol", "")})
    return out, stamp


def _dist(rows, key):
    d = {}
    for r in rows:
        d[r.get(key) or ""] = d.get(r.get(key) or "", 0) + 1
    return dict(sorted(d.items(), key=lambda kv: -kv[1])[:12])


def yahoo_session():
    s = requests.Session()
    try:
        s.get("https://fc.yahoo.com", headers=PROD, timeout=20)
    except requests.RequestException:
        pass
    r = req_get("https://query1.finance.yahoo.com/v1/test/getcrumb", PROD, 20, session=s)
    crumb = r["text"].strip() if (r.get("ok") and r["status"] == 200 and r["text"] and "<" not in r["text"]
                                  and len(r["text"]) < 40) else None
    return s, crumb, r


def yq(s, crumb, symbols, fields=YQ_FIELDS, timeout=40):
    url = (f"https://query1.finance.yahoo.com/v7/finance/quote?symbols={quote(','.join(symbols), safe=',')}"
           + (f"&fields={fields}" if fields else "") + f"&crumb={quote(crumb, safe='')}")
    r = req_get(url, PROD, timeout, session=s)
    j = _json(r)
    got = (((j or {}).get("quoteResponse") or {}).get("result")) if isinstance(j, dict) else None
    return r, (got if isinstance(got, list) else None)


def _trim_summary(res0):
    """quoteSummary 한 건에서 쓸 부분만(로그에 남겨 시험 자료의 모양을 잡는다)."""
    if not isinstance(res0, dict):
        return res0
    et = [{"period": t.get("period"), "endDate": t.get("endDate"), "growth": t.get("growth"),
           "earningsEstimate": {k: (t.get("earningsEstimate") or {}).get(k) for k in ("avg", "numberOfAnalysts", "yearAgoEps", "growth")},
           "epsRevisions": {k: (t.get("epsRevisions") or {}).get(k) for k in ("upLast30days", "downLast30days")}}
          for t in ((res0.get("earningsTrend") or {}).get("trend") or [])]
    fd = res0.get("financialData") or {}
    rt = ((res0.get("recommendationTrend") or {}).get("trend") or [None])[0]
    return {"earningsTrend": {"trend": et, "maxAge": (res0.get("earningsTrend") or {}).get("maxAge")},
            "financialData": {k: fd.get(k) for k in ("numberOfAnalystOpinions", "targetMeanPrice", "recommendationKey",
                                                    "currentPrice", "financialCurrency")},
            "recommendationTrend0": rt}


def _raw(d, *path):
    for k in path:
        d = (d or {}).get(k) if isinstance(d, dict) else None
    return (d or {}).get("raw") if isinstance(d, dict) else None


def probe_scale():
    from screener import us_sec   # 보통주 판별 정규식(_NON_COMMON) · 티커 정규화는 운영 코드의 것을 쓴다
    result = {}
    # ── A. 종목 디렉터리 ──
    rows = []
    for name, kind in (("nasdaqlisted.txt", "nasdaq"), ("otherlisted.txt", "other")):
        r = req_get(SYMDIR.format(name=name), {"User-Agent": SEC_UA}, 60)
        got, stamp = parse_symdir(r.get("text") or "", kind) if r.get("ok") else ([], None)
        log(f"[scale] {name}: status={r.get('status')} rows={len(got)} stamp={stamp} etf={_dist(got, 'etf')} "
            f"test={_dist(got, 'test')} exch={_dist(got, 'exch')}"
            + (f" fin={_dist(got, 'fin')} cat={_dist(got, 'cat')}" if kind == "nasdaq" else ""))
        for x in got[:3]:
            log(f"[scale]   sample {json.dumps(x, ensure_ascii=False)}")
        odd = [x for x in got if not x["symbol"].isalnum()]
        log(f"[scale]   기호가 섞인 심볼 {len(odd)}개: " + json.dumps([(x['symbol'], x.get('cqs'), x.get('nq'), x['name'][:50]) for x in odd[:14]], ensure_ascii=False))
        for pat in ("Warrant", "Unit", "Right", "Preferred", "Depositary", "Notes", "%", "Ordinary Shares", "Class B", "Common Units",
                    "Limited Partner", "Trust", "Fund"):
            hit = [x for x in got if pat.lower() in x["name"].lower()]
            log(f"[scale]   이름에 '{pat}' {len(hit)}개: " + json.dumps([(x['symbol'], x['name'][:70], x['etf']) for x in hit[:2]], ensure_ascii=False))
        rows += got
    want = {"BRK.A", "BRK.B", "BF.B", "GOOG", "GOOGL", "AAON", "BELFA", "BELFB", "LZB", "NVR", "FCX", "SCCO"}
    for x in rows:
        if x["symbol"] in want:
            log(f"[scale]   known {json.dumps(x, ensure_ascii=False)}")
    live = [x for x in rows if x["test"] != "Y" and x["symbol"]]
    non_etf = [x for x in live if x["etf"] != "Y"]
    common = [x for x in non_etf if not us_sec._NON_COMMON.search(x["name"]) and "$" not in x["symbol"] and " " not in x["symbol"]]
    result["symdir"] = {"rows": len(rows), "live": len(live), "non_etf": len(non_etf), "common_by_name": len(common)}
    log(f"[scale] symdir {json.dumps(result['symdir'])}")
    dup = {}
    for x in common:
        dup[x["symbol"]] = dup.get(x["symbol"], 0) + 1
    log(f"[scale]   두 파일에 겹치는 심볼 {sum(1 for v in dup.values() if v > 1)}개")

    # ── B. Yahoo 시세 · 시총(여러 종목을 한 번에) ──
    s, crumb, r = yahoo_session()
    log(f"[scale] yahoo crumb: status={r.get('status')} got={bool(crumb)} err={r.get('err')}")
    if not crumb:
        result["yahoo"] = "crumb 을 받지 못함"
        return result
    ysym = lambda t: us_sec.norm_ticker(t)          # BRK.B → BRK-B
    syms = sorted({ysym(x["symbol"]) for x in common})
    name_by = {ysym(x["symbol"]): x["name"] for x in common}
    # 한 번에 몇 종목까지 받는가
    for n in (50, 200, 500, 1000):
        t0 = time.monotonic()
        r, got = yq(s, crumb, syms[:n])
        log(f"[scale] yahoo quote batch {n}: status={r.get('status')} n={None if got is None else len(got)} "
            f"sec={round(time.monotonic() - t0, 1)} bytes={r.get('bytes')} err={r.get('err') or ('' if got is not None else (r.get('text') or '')[:150])}")
        time.sleep(0.5)
    quotes, bad, t0, size = {}, 0, time.monotonic(), 200
    for i in range(0, len(syms), size):
        time.sleep(0.25)
        r, got = yq(s, crumb, syms[i:i + size])
        if got is None:
            bad += 1
            if bad <= 3:
                log(f"[scale]   batch {i // size} 실패: status={r.get('status')} {r.get('err') or (r.get('text') or '')[:150]}")
            continue
        for q in got:
            quotes[q.get("symbol")] = q
    sec_all = round(time.monotonic() - t0, 1)
    missing = [t for t in syms if t not in quotes]
    qt, ex, cur = {}, {}, {}
    for q in quotes.values():
        qt[q.get("quoteType")] = qt.get(q.get("quoteType"), 0) + 1
        ex[q.get("fullExchangeName")] = ex.get(q.get("fullExchangeName"), 0) + 1
        cur[q.get("currency")] = cur.get(q.get("currency"), 0) + 1
    eq = [q for q in quotes.values() if q.get("quoteType") == "EQUITY"]
    result["yahoo_quotes"] = {
        "asked": len(syms), "got": len(quotes), "failed_batches": bad, "sec": sec_all, "quoteType": qt, "exchange": ex, "currency": cur,
        "equity": len(eq), "equity_with_mcap": sum(1 for q in eq if q.get("marketCap")),
        "equity_with_price": sum(1 for q in eq if q.get("regularMarketPrice")),
        "equity_mcap_ge_300m": sum(1 for q in eq if (q.get("marketCap") or 0) >= 300e6),
        "missing": len(missing), "missing_sample": missing[:40]}
    log(f"[scale] yahoo quotes {json.dumps(result['yahoo_quotes'], ensure_ascii=False)}")
    no_mcap = [q.get("symbol") for q in eq if not q.get("marketCap")]
    log(f"[scale]   EQUITY 인데 시총 없는 것 {len(no_mcap)}개: {no_mcap[:30]}")
    noneq = [(q.get("symbol"), q.get("quoteType"), (name_by.get(q.get("symbol")) or "")[:50]) for q in quotes.values() if q.get("quoteType") != "EQUITY"]
    log(f"[scale]   EQUITY 아닌 것 {len(noneq)}개 표본: {json.dumps(noneq[:14], ensure_ascii=False)}")
    top = sorted(eq, key=lambda q: -(q.get("marketCap") or 0))[:62]
    log(f"[scale]   시총 상위 60번째 ${(top[59].get('marketCap') if len(top) > 59 else None)} 상위 8: "
        + json.dumps([(q['symbol'], round((q.get('marketCap') or 0) / 1e9)) for q in top[:8]]))
    for t in ("AAON", "BRK-B"):
        r, got = yq(s, crumb, [t], fields=None)
        log(f"[scale]   전체 필드 {t}: {json.dumps((got or [None])[0], ensure_ascii=False)[:2600]}")
        time.sleep(0.3)

    # ── C. 12/15 공개 목록과 견주기(시총 · 이름) ──
    try:
        gems = json.loads((REPO / "gems.json").read_text(encoding="utf-8"))
        old = {c["ticker"]: c for t in ("A", "B") for c in (gems.get("us") or {}).get(t) or []}
    except (OSError, ValueError):
        old = {}
    for t, c in sorted(old.items()):
        q = quotes.get(ysym(t)) or {}
        ratio = round((q.get("marketCap") or 0) / c["mcap"], 3) if c.get("mcap") else None
        log(f"[scale]   cmp {t:6s} mcap×{ratio} px {c.get('price')}→{q.get('regularMarketPrice')} | 지난 이름 '{c.get('name')}' | "
            f"디렉터리 '{(name_by.get(ysym(t)) or '')[:60]}' | yahoo long '{q.get('longName')}' short '{q.get('shortName')}' | {q.get('fullExchangeName')}")

    # ── D. Yahoo 애널리스트 자료(quoteSummary) — 지금 목록 47종목 + 다른 종목 60개 ──
    big = sorted((q for q in eq if (q.get("marketCap") or 0) >= 300e6), key=lambda q: q["symbol"])
    others = [q["symbol"] for q in big[:: max(1, len(big) // 60)] if q["symbol"] not in old][:60]
    stats = {"asked": 0, "http200": 0, "with_result": 0, "eps_both": 0, "n_opinions": 0, "status": {}, "first_err": None}
    t0 = time.monotonic()
    dump = {"AAON", "BELFA", "EZPW", "LZB"}
    for sym in sorted(old) + others + ["ZZZZZZ"]:
        time.sleep(0.2)
        r = req_get(f"https://query2.finance.yahoo.com/v10/finance/quoteSummary/{ysym(sym)}"
                    f"?modules=earningsTrend,financialData,recommendationTrend&crumb={quote(crumb, safe='')}", PROD, 30, session=s)
        stats["asked"] += 1
        st = r.get("status") if r.get("ok") else "ERR"
        stats["status"][str(st)] = stats["status"].get(str(st), 0) + 1
        j = _json(r)
        res0 = ((((j or {}).get("quoteSummary") or {}).get("result")) or [None])[0] if isinstance(j, dict) else None
        if st == 200:
            stats["http200"] += 1
        if sym == "ZZZZZZ":
            log(f"[scale]   없는 종목 ZZZZZZ: status={st} body={(r.get('text') or r.get('err') or '')[:300]}")
            continue
        if not res0:
            if stats["first_err"] is None:
                stats["first_err"] = f"{sym}: status={st} {(r.get('text') or r.get('err') or '')[:200]}"
            if sym in old:
                log(f"[scale]   qs {sym:6s} 결과 없음: status={st} {(r.get('text') or r.get('err') or '')[:160]}")
            continue
        stats["with_result"] += 1
        tr = {t.get("period"): t for t in ((res0.get("earningsTrend") or {}).get("trend") or [])}
        e0, e1 = _raw(tr.get("0y"), "earningsEstimate", "avg"), _raw(tr.get("+1y"), "earningsEstimate", "avg")
        nop = _raw(res0.get("financialData"), "numberOfAnalystOpinions")
        if e0 is not None and e1 is not None:
            stats["eps_both"] += 1
        if nop is not None:
            stats["n_opinions"] += 1
        if sym in old:
            c = old[sym]
            rt = ((res0.get("recommendationTrend") or {}).get("trend") or [{}])[0] or {}
            rec_n = sum(int(rt.get(k) or 0) for k in ("strongBuy", "buy", "hold", "sell", "strongSell"))
            was = [x for x in (c.get("reasons") or []) + (c.get("risks") or []) if "애널리스트" in x]
            log(f"[scale]   qs {sym:6s} n_opinions={nop} rec_n={rec_n} 0y=({(tr.get('0y') or {}).get('endDate')}, {e0}, n={_raw(tr.get('0y'), 'earningsEstimate', 'numberOfAnalysts')}) "
                f"+1y=({(tr.get('+1y') or {}).get('endDate')}, {e1}, n={_raw(tr.get('+1y'), 'earningsEstimate', 'numberOfAnalysts')}) "
                f"g={None if not (e0 and e1 and e0 > 0) else round(e1 / e0 - 1, 3)} | 지난 목록: uncovered={c.get('uncovered')} {was}")
        if sym in dump:
            log(f"[scale]   raw {sym}: {json.dumps(_trim_summary(res0), ensure_ascii=False)}")
    stats["sec"] = round(time.monotonic() - t0, 1)
    result["yahoo_summary"] = stats
    log(f"[scale] yahoo quoteSummary {json.dumps(stats, ensure_ascii=False)}")
    return result


# ── 3차: Yahoo 응답의 가장자리 모양(애널리스트 없는 종목 · crumb 오류) + 운영 규모(300건) ───────────
def _keys(d):
    return sorted(d.keys()) if isinstance(d, dict) else type(d).__name__


def probe_shapes():
    from screener import us_sec
    result = {}
    rows = []
    for name, kind in (("nasdaqlisted.txt", "nasdaq"), ("otherlisted.txt", "other")):
        r = req_get(SYMDIR.format(name=name), {"User-Agent": SEC_UA}, 60)
        rows += parse_symdir(r.get("text") or "", kind)[0] if r.get("ok") else []
    common = [x for x in rows if x["test"] != "Y" and x["etf"] != "Y" and x["symbol"]
              and not us_sec._NON_COMMON.search(x["name"]) and "$" not in x["symbol"] and " " not in x["symbol"]]
    syms = sorted({us_sec.norm_ticker(x["symbol"]) for x in common})

    # 쿠키 없이 · 틀린 crumb 으로 물으면 무엇이 오는가(실패를 가려내는 데 쓴다)
    bare = requests.Session()
    r = req_get("https://query1.finance.yahoo.com/v1/test/getcrumb", PROD, 20, session=bare)
    log(f"[shape] 쿠키 없이 getcrumb: status={r.get('status')} body={(r.get('text') or r.get('err') or '')[:200]!r}")
    r = req_get("https://query2.finance.yahoo.com/v10/finance/quoteSummary/AAPL?modules=financialData", PROD, 20, session=requests.Session())
    log(f"[shape] crumb 없이 quoteSummary: status={r.get('status')} body={(r.get('text') or r.get('err') or '')[:240]!r}")
    r = req_get("https://query1.finance.yahoo.com/v7/finance/quote?symbols=AAPL", PROD, 20, session=requests.Session())
    log(f"[shape] crumb 없이 quote: status={r.get('status')} body={(r.get('text') or r.get('err') or '')[:240]!r}")

    s = requests.Session()
    try:
        r0 = s.get("https://fc.yahoo.com", headers=PROD, timeout=20)
        log(f"[shape] fc.yahoo.com: status={r0.status_code} 쿠키 이름={sorted(c.name for c in s.cookies)} "
            f"도메인={sorted({c.domain for c in s.cookies})}")
    except requests.RequestException as e:
        log(f"[shape] fc.yahoo.com: {type(e).__name__}: {str(e)[:120]}")
    r = req_get("https://query1.finance.yahoo.com/v1/test/getcrumb", PROD, 20, session=s)
    crumb = r["text"].strip() if (r.get("ok") and r["status"] == 200 and r["text"] and "<" not in r["text"] and len(r["text"]) < 40) else None
    log(f"[shape] getcrumb: status={r.get('status')} len={len(r.get('text') or '')} got={bool(crumb)} "
        f"모양={''.join('a' if ch.isalpha() else '9' if ch.isdigit() else ch for ch in (crumb or ''))!r}")
    if not crumb:
        return {"crumb": False}
    r = req_get("https://query2.finance.yahoo.com/v10/finance/quoteSummary/AAPL?modules=financialData&crumb=WRONGcrumb1", PROD, 20, session=s)
    log(f"[shape] 틀린 crumb quoteSummary: status={r.get('status')} body={(r.get('text') or r.get('err') or '')[:240]!r}")
    r = req_get("https://query1.finance.yahoo.com/v7/finance/quote?symbols=AAPL&crumb=WRONGcrumb1", PROD, 20, session=s)
    log(f"[shape] 틀린 crumb quote: status={r.get('status')} body={(r.get('text') or r.get('err') or '')[:240]!r}")
    # 같은 crumb 을 다른 세션(쿠키 없음)에서 쓰면
    r = req_get(f"https://query2.finance.yahoo.com/v10/finance/quoteSummary/AAPL?modules=financialData&crumb={quote(crumb, safe='')}",
                PROD, 20, session=requests.Session())
    log(f"[shape] 맞는 crumb + 쿠키 없는 세션: status={r.get('status')} body={(r.get('text') or r.get('err') or '')[:200]!r}")

    # 시세 · 시총(필드 지정) — epsCurrentYear · epsForward 도 오는가
    quotes = {}
    fields = YQ_FIELDS + ",epsCurrentYear,epsForward,averageAnalystRating"
    for i in range(0, len(syms), 200):
        time.sleep(0.25)
        r, got = yq(s, crumb, syms[i:i + 200], fields=fields)
        for q in got or []:
            quotes[q.get("symbol")] = q
    eq = [q for q in quotes.values() if q.get("quoteType") == "EQUITY" and (q.get("marketCap") or 0) >= 300e6]
    log(f"[shape] 시총 3억달러 이상 보통주 {len(eq)}개 · epsForward 있음 {sum(1 for q in eq if q.get('epsForward') is not None)} · "
        f"epsCurrentYear 있음 {sum(1 for q in eq if q.get('epsCurrentYear') is not None)} · "
        f"averageAnalystRating 있음 {sum(1 for q in eq if q.get('averageAnalystRating'))} · longName 없음 {sum(1 for q in eq if not q.get('longName'))}")
    log(f"[shape] 필드 지정 응답의 키: {_keys(eq[0]) if eq else None}")
    one = [q for q in eq if q.get("symbol") in ("BRK-B", "BF-B", "GOOG")]
    log(f"[shape] 종류주 표본: {json.dumps([(q['symbol'], q.get('longName'), q.get('marketCap'), q.get('fullExchangeName')) for q in one], ensure_ascii=False)}")

    # 애널리스트 자료가 없는 종목의 본문 모양
    none = sorted((q for q in eq if q.get("epsForward") is None and not q.get("averageAnalystRating")), key=lambda q: -q["marketCap"])
    log(f"[shape] 예상치도 의견도 없는 종목 {len(none)}개. 큰 것부터: {[q['symbol'] for q in none[:12]]}")
    mods = "earningsTrend,financialData,recommendationTrend"
    for q in none[:6] + [x for x in eq if x.get("symbol") in ("PLPC", "PBYI")]:
        time.sleep(0.2)
        r = req_get(f"https://query2.finance.yahoo.com/v10/finance/quoteSummary/{q['symbol']}?modules={mods}&crumb={quote(crumb, safe='')}",
                    PROD, 30, session=s)
        j = _json(r)
        qs_ = (j or {}).get("quoteSummary") if isinstance(j, dict) else None
        res0 = ((qs_ or {}).get("result") or [None])[0]
        if not isinstance(res0, dict):
            log(f"[shape]   {q['symbol']}: status={r.get('status')} body={(r.get('text') or r.get('err') or '')[:260]!r}")
            continue
        fd = res0.get("financialData") or {}
        log(f"[shape]   {q['symbol']}: status={r.get('status')} error={(qs_ or {}).get('error')} 모듈={_keys(res0)} "
            f"financialData.numberOfAnalystOpinions={fd.get('numberOfAnalystOpinions')!r} targetMeanPrice={fd.get('targetMeanPrice')!r} "
            f"recommendationKey={fd.get('recommendationKey')!r} currentPrice={fd.get('currentPrice')!r} "
            f"trend={json.dumps([{'period': t.get('period'), 'endDate': t.get('endDate'), 'avg': (t.get('earningsEstimate') or {}).get('avg'), 'n': (t.get('earningsEstimate') or {}).get('numberOfAnalysts')} for t in ((res0.get('earningsTrend') or {}).get('trend') or [])], ensure_ascii=False)} "
            f"rec0={json.dumps(((res0.get('recommendationTrend') or {}).get('trend') or [None])[0])}")
    # 기초 자료가 아예 없는 증권(워런트 등)에 물으면
    odd = [us_sec.norm_ticker(x["symbol"]) for x in rows if x["test"] != "Y" and "warrant" in x["name"].lower() and x["symbol"].isalnum()][:2]
    for sym in odd:
        time.sleep(0.2)
        r = req_get(f"https://query2.finance.yahoo.com/v10/finance/quoteSummary/{sym}?modules={mods}&crumb={quote(crumb, safe='')}", PROD, 30, session=s)
        log(f"[shape]   워런트 {sym}: status={r.get('status')} body={(r.get('text') or r.get('err') or '')[:300]!r}")

    # 운영 규모: 300종목을 설정된 간격(0.15초)으로 둘씩 나란히
    from concurrent.futures import ThreadPoolExecutor
    import threading
    pick = [q["symbol"] for q in sorted(eq, key=lambda q: q["symbol"])[:: max(1, len(eq) // 300)]][:300]
    lock, nxt, stat = threading.Lock(), [0.0], {"asked": 0, "status": {}, "with_result": 0, "slowest": 0.0, "first_bad": None}

    def one_call(sym):
        with lock:
            now = time.monotonic()
            wait = nxt[0] - now
            nxt[0] = max(now, nxt[0]) + 0.15
        if wait > 0:
            time.sleep(wait)
        r = req_get(f"https://query2.finance.yahoo.com/v10/finance/quoteSummary/{sym}?modules={mods}&crumb={quote(crumb, safe='')}", PROD, 30, session=s)
        j = _json(r)
        ok = bool((((j or {}).get("quoteSummary") or {}).get("result") or [None])[0]) if isinstance(j, dict) else False
        with lock:
            stat["asked"] += 1
            st = str(r.get("status") if r.get("ok") else "ERR")
            stat["status"][st] = stat["status"].get(st, 0) + 1
            stat["with_result"] += ok
            stat["slowest"] = max(stat["slowest"], r.get("sec") or 0)
            if not ok and stat["first_bad"] is None:
                stat["first_bad"] = f"{sym}: status={st} {(r.get('text') or r.get('err') or '')[:200]}"
    t0 = time.monotonic()
    with ThreadPoolExecutor(max_workers=2) as ex:
        list(ex.map(one_call, pick))
    stat["sec"] = round(time.monotonic() - t0, 1)
    result["volume_300"] = stat
    log(f"[shape] quoteSummary {len(pick)}건(0.15초 간격 · 2개씩): {json.dumps(stat, ensure_ascii=False)}")
    return result


def main(argv):
    mode = argv[1] if len(argv) > 1 else ""
    try:
        if mode == "nasdaq":
            result = probe_nasdaq(argv[2])
        elif mode == "alt":
            result = probe_alt()
        elif mode == "scale":
            sys.path.insert(0, str(REPO))
            result = probe_scale()
        elif mode == "shapes":
            sys.path.insert(0, str(REPO))
            result = probe_shapes()
        else:
            log(__doc__)
            return 0
    except Exception as e:  # noqa: BLE001 — 진단은 어디서 멈췄는지만 남기고 끝낸다
        import traceback
        log("probe 예외:\n" + traceback.format_exc())
        result = {"mode": mode, "crashed": f"{type(e).__name__}: {e}"}
    log("RESULT " + json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
