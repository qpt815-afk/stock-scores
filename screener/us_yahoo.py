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
