# -*- coding: utf-8 -*-
"""미국: 종목 목록(나스닥 트레이더 종목 디렉터리) + Yahoo 시세 · 시총 · 애널리스트 예상.

2026-12 까지는 api.nasdaq.com(스크리너 목록 · 애널리스트)에서 받았다. 그곳은 깃허브 러너의 요청에 응답하지 않는다:
2026-12-20 주간 실행에서 목록 요청이 시간 초과로 실패했고, 12-24 에 러너에서 요청 방식 다섯 가지(requests · curl,
운영 헤더 · 브라우저 헤더 전체, HTTP/1.1 · HTTP/2)를 시험해 모두 실패했다(HTTP/1.1 은 시간 초과, HTTP/2 는 즉시 끊김).
주간 발굴이 러너에서 끝까지 돌 수 있게, 러너에서 응답하는 곳으로 바꿨다.

Yahoo 의 시세(v7 quote) · 요약(quoteSummary)은 쿠키와 crumb 이 있어야 응답한다(주가 이력을 받는 차트 API 는 필요 없다).
"""
import datetime as dt
import threading
from urllib.parse import quote

import requests

from . import net, us_sec

COOKIE = "https://fc.yahoo.com"          # 쪽 자체는 404 지만 응답에 쿠키가 실려 온다
CRUMB = "https://query1.finance.yahoo.com/v1/test/getcrumb"
CRUMB_TRIES = 3
CRUMB_MAX_LEN = 40                       # 실제 crumb 은 11자 안팎이다

SYMDIR = "https://www.nasdaqtrader.com/dynamic/symdir/{name}"
SYMDIR_FILES = (("nasdaqlisted.txt", "Symbol"), ("otherlisted.txt", "ACT Symbol"))     # (파일, 종목 기호가 든 열)
SYMDIR_END = "File Creation Time"        # 두 파일의 끝줄. 없으면 전송이 중간에 끊긴 파일이다
SYMDIR_MIN_ROWS = 3000                   # 파일마다. 정상은 5,500 · 7,700행 안팎이다

QUOTE = "https://query1.finance.yahoo.com/v7/finance/quote"
QUOTE_FIELDS = "quoteType,marketCap,regularMarketPrice,regularMarketVolume,longName,shortName"
QUOTE_BATCH = 200                        # 한 번에 묻는 종목 수(1,000개까지 응답하는 것을 확인했다. 주소 길이를 생각해 넉넉히 줄였다)
QUOTE_MIN_SHARE = 0.97                   # 시세를 물은 종목 가운데 응답이 온 비율이 이에 못 미치면 수집 실패(정상은 거의 전부)
MCAP_MIN_SHARE = 0.90                    # 응답이 온 보통주 가운데 시총이 실린 비율이 이에 못 미치면 수집 실패(정상은 99% 남짓)

# 모듈을 주소에 적는다(매개변수로 넘기지 않는다): 실패 로그의 주소에서 어느 자료를 묻다 실패했는지 읽힌다
SUMMARY = "https://query2.finance.yahoo.com/v10/finance/quoteSummary/{sym}?modules={module}"

_auth_lock = threading.Lock()
_auth = {"session": None, "crumb": None}


def _reset_auth():
    """받아 둔 쿠키 · crumb 을 버린다(시험용. 실행 중에는 부르지 않는다)."""
    with _auth_lock:
        _auth.update(session=None, crumb=None)


def _is_crumb(text):
    """crumb 처럼 생겼는가. 쿠키가 거절되면 JSON 이, 막힌 날에는 안내 쪽(HTML)이 온다. 그런 본문을 실어 보내지 않는다."""
    return bool(text) and len(text) <= CRUMB_MAX_LEN and not any(ch in '<{"' or ch.isspace() for ch in text)


def auth(stale=None):
    """Yahoo 쿠키를 가진 세션과 crumb. 한 실행에서 한 번 받아 함께 쓴다(crumb 은 그것을 받은 쿠키에 묶여 있다).
    stale 에 거절당한 crumb 을 주면 새로 받는다. 다만 그 사이 다른 요청이 이미 새로 받았으면 그것을 돌려준다."""
    with _auth_lock:
        if _auth["crumb"] and _auth["crumb"] != stale:
            return _auth["session"], _auth["crumb"]
        last = None
        for i in range(CRUMB_TRIES):
            session = requests.Session()                 # 번마다 새 쿠키로 받아 본다
            try:
                session.get(COOKIE, headers=net._headers_for("fc.yahoo.com"), timeout=20)
                r = session.get(CRUMB, headers=net._headers_for("query1.finance.yahoo.com"), timeout=20)
            except requests.RequestException as e:
                last = e
            else:
                text = (r.text or "").strip()
                if r.status_code == 200 and _is_crumb(text):
                    _auth.update(session=session, crumb=text)
                    return session, text
                last = f"HTTP {r.status_code} {(r.text or '')[:120]}"
            net.time.sleep(2 * (i + 1))
        raise net.FetchError(f"Yahoo crumb 을 받지 못했다: {CRUMB} ({last})")


def _get(url, params=None, **kw):
    """쿠키 세션과 crumb 을 붙여 net.get_json 으로 묻는다. crumb 이 거절되면(HTTP 401) 한 번 새로 받아 다시 묻는다.
    crumb 은 캐시 열쇠에 넣지 않는다(실행마다 바뀐다)."""
    session, crumb = auth()
    try:
        return net.get_json(url, params=params, session=session, volatile={"crumb": crumb}, **kw)
    except net.FetchError as e:
        if not str(e).startswith("HTTP 401"):
            raise
    session, crumb = auth(stale=crumb)
    return net.get_json(url, params=params, session=session, volatile={"crumb": crumb}, **kw)


# ── 종목 디렉터리 ──────────────────────────────────────────────────────────
def _symdir_rows(raw, key):
    """종목 디렉터리 파일 본문 → 행 목록 [{열 이름: 값}]. 온전한 파일이 아니면 None:
    끝줄(File Creation Time)이 없거나, 표 머리에 쓰는 열(종목 기호 key · Security Name · ETF · Test Issue)이 없거나,
    읽을 수 있는 행이 SYMDIR_MIN_ROWS 에 못 미친다. 열 수가 표 머리와 다른 줄은 읽을 수 없는 줄로 보고 세지 않는다."""
    lines = [ln for ln in raw.decode("utf-8", errors="replace").splitlines() if ln.strip()]
    if len(lines) < 2 or not lines[-1].startswith(SYMDIR_END):
        return None
    head = [h.strip() for h in lines[0].split("|")]
    if not {key, "Security Name", "ETF", "Test Issue"} <= set(head):
        return None
    rows = [dict(zip(head, cols)) for cols in (ln.split("|") for ln in lines[1:-1]) if len(cols) == len(head)]
    return rows if len(rows) >= SYMDIR_MIN_ROWS else None


def symbol_directory():
    """미국 거래소에 상장된 증권 전체: [{"symbol", "security"(증권 이름), "etf"}]. 시험용 종목(Test Issue)은 뺀다.
    nasdaqlisted.txt(나스닥 상장)와 otherlisted.txt(NYSE · NYSE American 등)를 차례로 싣는다.
    파일이 온전하지 않으면 FetchError 로 수집 실패를 알리고(run.main 이 지난 목록을 그대로 둔다), 캐시에도 남기지 않는다."""
    out = []
    for name, key in SYMDIR_FILES:
        url = SYMDIR.format(name=name)
        raw = net.get_bytes(url, kind="us_symdir", suffix=".txt", cache_if=lambda b, key=key: _symdir_rows(b, key) is not None)
        rows = _symdir_rows(raw, key)
        if rows is None:
            raise net.FetchError(f"종목 디렉터리가 온전하지 않다(끝줄이 없거나, 표 머리가 다르거나, {SYMDIR_MIN_ROWS:,}행 미만): "
                                 f"{url} {raw[:160].decode('utf-8', errors='replace')}")
        out += [{"symbol": r[key].strip(), "security": r["Security Name"].strip(), "etf": r["ETF"].strip() == "Y"}
                for r in rows if r["Test Issue"].strip() != "Y"]
    return out


# ── 시세 · 시총 ────────────────────────────────────────────────────────────
def _quote_rows(j):
    """Yahoo 시세 응답이 정상이면 그 안의 시세 목록, 아니면 None(예외를 내지 않는다).
    거절된 요청은 모양이 다른 본문({"finance": {"error": ...}})으로 온다. 빈 목록도 정상으로 보지 않는다."""
    qr = j.get("quoteResponse") if isinstance(j, dict) else None
    if not isinstance(qr, dict) or qr.get("error") is not None:
        return None
    rows = qr.get("result")
    return rows if isinstance(rows, list) and rows else None


def _num(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _asked_quotes(rows, asked):
    """시세 목록에서 물은 종목의 것만(묻지 않은 종목 · 읽을 수 없는 원소는 버린다)."""
    want = set(asked)
    return [q for q in rows if isinstance(q, dict) and isinstance(q.get("symbol"), str) and q["symbol"] in want]


def _with_cap(quotes_):
    """(보통주 시세 수, 그 가운데 시총이 실린 수)."""
    equities = [q for q in quotes_ if q.get("quoteType") == "EQUITY"]
    return len(equities), sum(1 for q in equities if _num(q.get("marketCap")))


def _batch_whole(j, asked):
    """이 묶음의 응답을 캐시에 둬도 되는가: 정상 모양이고, 물은 종목의 QUOTE_MIN_SHARE 이상이 왔고, 온 보통주의
    MCAP_MIN_SHARE 이상에 시총이 실렸다. 모자라게 온 묶음을 캐시에 두면, 수집 실패 뒤 다시 돌려도 캐시가 살아 있는 동안
    같은 응답을 꺼내 같은 실패가 난다."""
    rows = _quote_rows(j)
    if rows is None:
        return False
    mine = _asked_quotes(rows, asked)
    equities, capped = _with_cap(mine)
    return len(mine) >= len(asked) * QUOTE_MIN_SHARE and capped >= equities * MCAP_MIN_SHARE


def quotes(tickers):
    """{티커: Yahoo 시세}. QUOTE_BATCH 개씩 묶어 묻는다. 응답이 정상 모양이 아닌 묶음이 있으면 FetchError(캐시하지 않는다).
    Yahoo 가 모르는 종목은 응답에서 빠진다(빠진 것이 많은지는 부른 쪽이 본다. 모자라게 온 묶음은 캐시하지 않는다)."""
    out = {}
    for i in range(0, len(tickers), QUOTE_BATCH):
        asked = tickers[i:i + QUOTE_BATCH]
        j = _get(QUOTE, params={"symbols": ",".join(asked), "fields": QUOTE_FIELDS},
                 kind="yahoo_quote", timeout=40, cache_if=lambda d, asked=asked: _batch_whole(d, asked))
        rows = _quote_rows(j)
        if rows is None:
            raise net.FetchError(f"Yahoo 시세 응답이 정상이 아니다: {QUOTE} {str(j)[:200]}")
        out.update((q["symbol"], q) for q in _asked_quotes(rows, asked))
    return out


def fetch_list(log=None):
    """미국 상장 종목 목록(run.run_us 가 읽는 행): 종목 디렉터리의 증권(ETF 제외)에 Yahoo 의 시세 · 시총 · 이름을 붙인다.
    보통주가 아닌 것에는 excluded_reason 을 단다: 종목 기호에 $ 등이 든 것(우선주)은 '기타 증권', 증권 이름으로 가려지는
    워런트 · 유닛 · 권리 · 예탁증서 · 채권과 Yahoo 가 주식(EQUITY)이 아니라고 하는 것(ETN)은 '보통주 아님'.
    티커는 SEC 제출목록 · Yahoo 와 같은 표기다(종류주 BF.B → BF-B). 업종 · 국가 · 상장연도는 이 수집원에 없어 빈 값이다
    (업종은 run_us 가 SEC 의 SIC 로 정한다).
    온전하지 않은 날에는 FetchError 로 수집 실패를 알린다: 종목 디렉터리가 온전하지 않거나, 시세가 물은 종목의
    QUOTE_MIN_SHARE 에 못 미치게 왔거나, 시총이 실린 시세가 MCAP_MIN_SHARE 에 못 미친다.
    그 기준 안에서 시세나 시총이 빠진 종목은 값이 빈 채로 남아 run_us 의 시총 하한에서 빠진다. 몇 종목이 그랬는지는
    log(한 줄을 받는 함수)로 알린다(수집 실패로 끝나는 날에도 알린다)."""
    rows, seen = [], set()
    for d in symbol_directory():
        if d["etf"]:
            continue                                     # 예전 목록(주식 스크리너)에도 ETF 는 없었다
        ticker = us_sec.norm_ticker(d["symbol"])
        if ticker in seen:
            continue
        seen.add(ticker)
        if not d["symbol"] or any(ch in d["symbol"] for ch in "$^ "):
            reason = "기타 증권"
        elif us_sec._NON_COMMON.search(d["security"]):
            reason = "보통주 아님"
        else:
            reason = None
        rows.append({"market": "us", "ticker": ticker,
                     # 나스닥 상장 파일의 이름은 '회사 - 증권 종류' 꼴이다. Yahoo 에 이름이 없을 때만 이 이름이 남는다
                     "name": us_sec.clean_name(d["security"].rsplit(" - ", 1)[0]),
                     "price": None, "mcap": None, "volume": None, "sector": "", "industry": "", "country": "",
                     "ipo_year": "", "excluded_reason": reason})
    asked = [r["ticker"] for r in rows if not r["excluded_reason"]]
    got = quotes(asked)
    equities, capped = _with_cap(got.values())
    if log:
        log(f"  종목 디렉터리 {len(rows):,}행(ETF 제외) · 시세를 물은 {len(asked):,}종목 가운데 {len(got):,}종목 응답 · "
            f"응답이 온 보통주 {equities:,}종목 가운데 시총이 실린 것 {capped:,}종목")
    if len(got) < len(asked) * QUOTE_MIN_SHARE:
        raise net.FetchError(f"Yahoo 시세가 물은 {len(asked):,}종목 가운데 {len(got):,}종목만 왔다"
                             f"({QUOTE_MIN_SHARE:.0%} 에 못 미친다. 정상은 거의 전부다)")
    if not equities or capped < equities * MCAP_MIN_SHARE:
        raise net.FetchError(f"Yahoo 시세 {equities:,}종목 가운데 시총이 실린 것이 {capped:,}종목뿐이다"
                             f"({MCAP_MIN_SHARE:.0%} 에 못 미친다. 정상은 99% 남짓이다)")
    for r in rows:
        q = got.get(r["ticker"])                         # 제외한 행은 묻지 않았으므로 시세도 없다
        if not q:
            continue
        if q.get("quoteType") != "EQUITY":
            r["excluded_reason"] = "보통주 아님"
            continue
        r.update(name=q.get("longName") or q.get("shortName") or r["name"], price=_num(q.get("regularMarketPrice")),
                 mcap=_num(q.get("marketCap")), volume=_num(q.get("regularMarketVolume")))
    return rows


# ── 애널리스트 자료 ────────────────────────────────────────────────────────
_SUMMARY_NEEDS = {"earningsTrend": ("trend", list), "financialData": ("numberOfAnalystOpinions", dict)}
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _module(j, module):
    """Yahoo 요약(quoteSummary) 응답이 정상이면 그 안의 module 표, 아니면 None.
    정상은 error 가 null 이고 result 가 표 하나짜리 목록이며, 그 표에 module 이 표로 들어 있는 것이다. 거기에 더해
    earningsTrend 는 기간 목록(trend)이, financialData 는 의견 수 칸(numberOfAnalystOpinions)이 있어야 한다:
    애널리스트가 없는 종목도 이 칸들은 빈 값으로 온다. 칸이 없으면 응답의 모양이 바뀐 것이지 '자료 없음'이 아니다.
    예외를 내지 않는다: 여기서 오류가 나면 요청 실패로 세어지지 않아 '연달아 실패'(net.FailStreak)에 들지 않는다."""
    qs = j.get("quoteSummary") if isinstance(j, dict) else None
    if not isinstance(qs, dict) or qs.get("error") is not None:
        return None
    result = qs.get("result")
    if not isinstance(result, list) or len(result) != 1 or not isinstance(result[0], dict):
        return None
    m = result[0].get(module)
    key, kind = _SUMMARY_NEEDS[module]
    return m if isinstance(m, dict) and isinstance(m.get(key), kind) else None


def _summary(sym, module, streak):
    """한 종목의 요약 자료 한 가지. streak(net.FailStreak)를 주면 그만 묻기로 한 뒤로는 요청 없이 FetchError 를 낸다.
    정상이 아닌 응답(오류가 실린 본문, 모양이 다른 본문, 빈 본문)과 404 는 '자료 없음'으로 읽지 않고 요청 실패로 센다.
    캐시에도 남기지 않는다."""
    url = SUMMARY.format(sym=quote(sym, safe=""), module=module)

    def get():
        j = _get(url, kind="yahoo_qs", timeout=30, cache_if=lambda d: _module(d, module) is not None)
        m = _module(j, module)
        if m is None:
            raise net.FetchError(f"Yahoo 애널리스트 응답이 정상이 아니다: {url} {str(j)[:200]}")
        return m
    return streak.call(get) if streak else get()


def forget_analyst(symbols):
    """이 종목들의 애널리스트 응답을 캐시에서 지운다. run_us 가 그 자료를 통째로 빈 것으로 본 날에 쓴다: 값이 빈 응답도
    하나하나는 정상 모양이라 캐시에 남는데, 그대로 두면 캐시가 사는 동안 다시 돌려도 요청 없이 같은 응답을 꺼내 같은 실패가 난다."""
    for sym in symbols:
        for module in _SUMMARY_NEEDS:
            net.cache_path("yahoo_qs", SUMMARY.format(sym=quote(sym, safe=""), module=module)).unlink(missing_ok=True)


def _raw(cell):
    """Yahoo 의 숫자 칸({"raw": 2.865, "fmt": "2.87"})의 값. 값이 없는 칸은 빈 표({})로 온다 → None(칸이 아예 없을 때도).
    값이 있는데 읽을 수 없는 칸(열쇠 이름이 바뀜 · 숫자가 아님)은 '없음'으로 읽지 않고 오류를 낸다. 그렇게 읽으면 모든 종목이
    '예상치 없음' · '의견을 낸 애널리스트 0명'이 되고 받지 못한 건수에도 잡히지 않아, 그 목록이 정상처럼 공개된다."""
    if cell is None or cell == {}:
        return None
    raw = cell.get("raw")
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ValueError(f"숫자 칸의 모양이 다르다: {str(cell)[:80]}")
    return raw


def _fy_label(end):
    """회계연도 끝 날짜('2027-12-31') → 'Dec 2027'(화면 문구 '애널리스트 Dec 2027 EPS … 예상'에 쓰인다). 읽을 수 없으면 None."""
    try:
        d = dt.date.fromisoformat(str(end)[:10])
    except ValueError:
        return None
    return f"{_MONTHS[d.month - 1]} {d.year}"


def analyst_forecast(sym, streak=None):
    """애널리스트 연간 EPS 컨센서스. 반환 {fy0, eps0, fy1, eps1, n_est, up, down} 또는 None(예상치가 없거나 요청 실패).
    0 은 진행 중인 회계연도(Yahoo 의 0y), 1 은 그다음 회계연도(+1y)다.
    애널리스트가 없는 종목에도 두 해의 칸은 온다(값만 빈다). 두 해 가운데 하나가 없거나 예상치 칸(avg)이 없으면 응답의 모양이
    바뀐 것이라 '예상치 없음'으로 읽지 않고 오류를 낸다(run_us 가 '읽지 못한 응답'으로 세고 까닭을 로그에 남긴다)."""
    try:
        m = _summary(sym, "earningsTrend", streak)
    except net.FetchError:
        return None
    by = {t.get("period"): t for t in m["trend"]}
    y0, y1 = by["0y"], by["+1y"]
    est0, est1 = y0["earningsEstimate"], y1["earningsEstimate"]
    eps0, eps1 = _raw(est0["avg"]), _raw(est1["avg"])
    if eps0 is None and eps1 is None:
        return None
    fy0, fy1 = _fy_label(y0.get("endDate")), _fy_label(y1.get("endDate"))
    if (eps0 is not None and fy0 is None) or (eps1 is not None and fy1 is None):
        # 연도 표기는 화면 문구에 그대로 들어간다. 읽지 못한 채 실으면 '애널리스트 None EPS … 예상'이 공개된다
        raise ValueError(f"예상 EPS 는 있는데 회계연도 끝 날짜를 읽을 수 없다: {y0.get('endDate')!r} · {y1.get('endDate')!r}")
    rev = y0.get("epsRevisions") or {}
    return {"fy0": fy0, "eps0": eps0, "fy1": fy1, "eps1": eps1,
            "n_est": int(_raw(est0.get("numberOfAnalysts")) or 0),
            "up": int(_raw(rev.get("upLast30days")) or 0), "down": int(_raw(rev.get("downLast30days")) or 0)}


def analyst_coverage(sym, streak=None):
    """의견을 낸 애널리스트 수와 평균 목표가. 애널리스트가 없는 종목은 n=0, 요청 실패면 None."""
    try:
        m = _summary(sym, "financialData", streak)
    except net.FetchError:
        return None
    return {"n": int(_raw(m["numberOfAnalystOpinions"]) or 0), "target": _raw(m.get("targetMeanPrice"))}
