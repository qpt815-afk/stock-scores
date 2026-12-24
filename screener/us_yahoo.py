# -*- coding: utf-8 -*-
"""미국: 종목 목록(나스닥 트레이더 종목 디렉터리) + Yahoo 시세 · 시총 · 애널리스트 예상.

2026-12 까지는 api.nasdaq.com(스크리너 목록 · 애널리스트)에서 받았다. 그곳은 깃허브 러너의 요청에 응답하지 않는다:
2026-12-20 주간 실행에서 목록 요청이 시간 초과로 실패했고, 12-24 에 러너에서 요청 방식 다섯 가지(requests · curl,
운영 헤더 · 브라우저 헤더 전체, HTTP/1.1 · HTTP/2)를 시험해 모두 실패했다(HTTP/1.1 은 시간 초과, HTTP/2 는 즉시 끊김).
주간 발굴이 러너에서 끝까지 돌 수 있게, 러너에서 응답하는 곳으로 바꿨다.

Yahoo 의 시세(v7 quote) · 요약(quoteSummary)은 쿠키와 crumb 이 있어야 응답한다(주가 이력을 받는 차트 API 는 필요 없다).
"""
import threading

import requests

from . import net

COOKIE = "https://fc.yahoo.com"          # 쪽 자체는 404 지만 응답에 쿠키가 실려 온다
CRUMB = "https://query1.finance.yahoo.com/v1/test/getcrumb"
CRUMB_TRIES = 3
CRUMB_MAX_LEN = 40                       # 실제 crumb 은 11자 안팎이다

SYMDIR = "https://www.nasdaqtrader.com/dynamic/symdir/{name}"
SYMDIR_FILES = (("nasdaqlisted.txt", "Symbol"), ("otherlisted.txt", "ACT Symbol"))     # (파일, 종목 기호가 든 열)
SYMDIR_END = "File Creation Time"        # 두 파일의 끝줄. 없으면 전송이 중간에 끊긴 파일이다
SYMDIR_MIN_ROWS = 3000                   # 파일마다. 정상은 5,500 · 7,700행 안팎이다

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
