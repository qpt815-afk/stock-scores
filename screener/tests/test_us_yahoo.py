# -*- coding: utf-8 -*-
"""미국 수집원(나스닥 트레이더 종목 디렉터리 + Yahoo) 단위 시험과, 그 수집에 쓰는 net.get_json 인자의 시험.

응답 모양은 2026-12-24 에 깃허브 러너에서 실제로 받은 것을 따른다. 그날 api.nasdaq.com 은 러너의 요청에 응답하지
않았고(HTTP/1.1 은 시간 초과, HTTP/2 는 즉시 끊김), 여기서 쓰는 세 곳은 응답했다.
"""
import pytest

from screener import config, net
from screener.tests.test_screener import _FakeResponse, _fake_transport


@pytest.fixture(autouse=True)
def _fresh_yahoo_auth():
    """받아 둔 Yahoo 쿠키 · crumb 은 모듈에 남는다. 시험마다 비우고 시작한다."""
    from screener import us_yahoo
    us_yahoo._reset_auth()
    yield
    us_yahoo._reset_auth()


# ── net.get_json: 쿠키 세션과, 캐시 열쇠에 넣지 않는 매개변수 ────────────────
def test_volatile_params_are_sent_but_do_not_change_the_cache_key(tmp_path, monkeypatch):
    # Yahoo 의 crumb 은 실행마다 바뀐다. 캐시 열쇠에 들어가면 받아 둔 자료를 실행마다 다시 묻게 되고,
    # 한 실행 안에서도 crumb 을 새로 받은 뒤에는 이미 받은 자료를 다시 묻는다.
    sent = _fake_transport(monkeypatch, tmp_path, lambda url, params: {"n": len(params)})
    first = net.get_json("https://example.com/a", params={"x": "1"}, volatile={"crumb": "aaa"}, kind="t")
    again = net.get_json("https://example.com/a", params={"x": "1"}, volatile={"crumb": "bbb"}, kind="t")
    assert first == again == {"n": 2}
    assert sent == [("https://example.com/a", {"x": "1", "crumb": "aaa"})]     # 둘째는 캐시. 첫 요청에는 둘 다 실려 나갔다
    assert net.get_json("https://example.com/a", params={"x": "2"}, volatile={"crumb": "bbb"}, kind="t") == {"n": 2}
    assert len(sent) == 2                                                    # 열쇠에 드는 매개변수가 다르면 다시 묻는다


def test_volatile_params_alone_are_sent(tmp_path, monkeypatch):
    sent = _fake_transport(monkeypatch, tmp_path, lambda url, params: {"ok": True})
    net.get_json("https://example.com/only", volatile={"crumb": "aaa"}, kind="t")
    assert sent == [("https://example.com/only", {"crumb": "aaa"})]


def test_given_session_is_used_instead_of_the_shared_one(tmp_path, monkeypatch):
    # crumb 은 그것을 받은 쿠키에 묶여 있다. 그 쿠키를 가진 세션으로 보내지 않으면 Yahoo 는 401(Invalid Crumb)을 준다.
    shared = _fake_transport(monkeypatch, tmp_path, lambda url, params: {"via": "shared"})
    mine = []

    class Session:
        def get(self, url, params=None, headers=None, timeout=None):
            mine.append(url)
            return _FakeResponse({"via": "mine"})

    assert net.get_json("https://example.com/b", kind="t", session=Session()) == {"via": "mine"}
    assert mine == ["https://example.com/b"] and shared == []
    assert net.get_json("https://example.com/c", kind="t") == {"via": "shared"}     # 주지 않으면 지금처럼 공용 세션


def test_fetch_error_hides_the_crumb():
    # requests 의 연결 오류 문구에는 쿼리 문자열까지 실린다. crumb 도 키처럼 가린다.
    e = net.FetchError("재시도 소진: x (Max retries exceeded with url: /v10/finance/quoteSummary/T1?modules=financialData&crumb=AbCdEf12345)")
    assert "AbCdEf12345" not in str(e) and "crumb=***" in str(e)


def test_symbol_directory_host_is_asked_with_the_identifying_user_agent(tmp_path, monkeypatch):
    # 공개 배포 파일을 받는 곳(나스닥 트레이더)에는 브라우저를 흉내 내지 않고, SEC 에 보내는 것과 같은 식별용 UA 를 보낸다.
    # 러너에서 응답을 확인한 것도 이 UA 다.
    seen = {}

    class Session:
        def get(self, url, params=None, headers=None, timeout=None):
            seen[url] = headers
            r = _FakeResponse({})
            r.content = b"x"
            return r

    session = Session()
    monkeypatch.setattr(net, "_session", lambda: session)
    monkeypatch.setattr(net, "CACHE_ROOT", tmp_path / "cache")
    monkeypatch.setattr(net, "_throttle", lambda host: None)        # 호스트별 요청 간격은 이 시험이 보는 것이 아니다
    net.get_bytes("https://www.nasdaqtrader.com/dynamic/symdir/nasdaqlisted.txt", kind="t")
    net.get_json("https://query1.finance.yahoo.com/v8/finance/chart/T1", kind="t")
    assert seen["https://www.nasdaqtrader.com/dynamic/symdir/nasdaqlisted.txt"]["User-Agent"] == config.SEC_USER_AGENT
    assert seen["https://query1.finance.yahoo.com/v8/finance/chart/T1"]["User-Agent"] == config.BROWSER_USER_AGENT


# ── Yahoo 인증: 쿠키를 받고 crumb 을 받아, 한 실행에서 함께 쓴다 ─────────────
INVALID_CRUMB = {"finance": {"result": None, "error": {"code": "Unauthorized", "description": "Invalid Crumb"}}}
INVALID_COOKIE = '{"finance":{"result":null,"error":{"code":"Unauthorized","description":"Invalid Cookie"}}}'


class _YahooSite:
    """Yahoo 를 대신한다: us_yahoo.auth 가 여는 세션(requests.Session)을 바꿔 끼운다. 실제 Yahoo 처럼 군다.
    - 쿠키 주소는 404 를 주면서 그 세션에 쿠키를 준다.
    - crumb 주소는 쿠키가 없는 세션에는 401(Invalid Cookie)을, 있는 세션에는 crumb_replies 의 (상태 코드, 본문)을 차례로 준다
      (다 쓰면 마지막 것). 200 으로 준 crumb 은 그 세션에 묶인다.
    - 자료 요청은 crumb 이 그 세션에 묶인 것이 아니거나 revoked 에 든 것이면 401(Invalid Crumb)을 준다. 아니면
      respond(url, params) 가 답한다: 본문(HTTP 200), 상태 코드를 정한 _FakeResponse, 또는 예외.
    asked: 온 요청 목록. 쿠키 · crumb 요청은 주소만, 자료 요청은 (주소, 매개변수)."""

    def __init__(self, monkeypatch, tmp_path, crumb_replies, respond=None, crumb_takes=0.0):
        import threading
        from screener import us_yahoo
        site, self.asked, self.revoked, issued = self, [], set(), {}

        class Reply:
            def __init__(self, status, text):
                self.status_code, self.text = status, text

        class Session:
            def __init__(self):
                self.cookie = False

            def get(self, url, params=None, headers=None, timeout=None):
                if url == us_yahoo.COOKIE:
                    site.asked.append(url)
                    self.cookie = True
                    return Reply(404, "")
                if url == us_yahoo.CRUMB:
                    site.asked.append(url)
                    if not self.cookie:
                        return Reply(401, INVALID_COOKIE)
                    status, text = crumb_replies[min(site.asked.count(url), len(crumb_replies)) - 1]
                    if crumb_takes:
                        threading.Event().wait(crumb_takes)             # crumb 을 받는 데 시간이 걸린다(나란히 온 요청 시험용)
                    if status == 200:
                        issued[text] = self
                    return Reply(status, text)
                site.asked.append((url, params))
                crumb = (params or {}).get("crumb")
                if issued.get(crumb) is not self or crumb in site.revoked:
                    return _FakeResponse(INVALID_CRUMB, status=401)
                r = respond(url, params)
                if isinstance(r, Exception):
                    raise r
                return r if isinstance(r, _FakeResponse) else _FakeResponse(r)

        monkeypatch.setattr(us_yahoo.requests, "Session", Session)
        monkeypatch.setattr(net, "CACHE_ROOT", tmp_path / "cache")
        monkeypatch.setattr(net.time, "sleep", lambda s: None)

    def data_requests(self):
        return [a for a in self.asked if isinstance(a, tuple)]


def _yahoo_site(monkeypatch, tmp_path, crumb_replies, respond=None, **kw):
    return _YahooSite(monkeypatch, tmp_path, crumb_replies, respond, **kw)


def test_auth_gets_a_cookie_then_a_crumb_once_per_run(tmp_path, monkeypatch):
    from screener import us_yahoo
    site = _yahoo_site(monkeypatch, tmp_path, [(200, "aBcDeFgH1jK")])
    session, crumb = us_yahoo.auth()
    again = us_yahoo.auth()
    assert crumb == "aBcDeFgH1jK" and again == (session, crumb) and session is not None
    assert site.asked == [us_yahoo.COOKIE, us_yahoo.CRUMB]  # 쿠키가 먼저다(crumb 은 그 쿠키에 묶인다). 두 번째 호출은 묻지 않는다


def test_auth_rejects_replies_that_are_not_a_crumb(tmp_path, monkeypatch):
    # 쿠키가 거절되면 401 과 JSON 이, 막힌 날에는 안내 쪽(HTML)이 온다. 그런 본문을 crumb 으로 실어 보내지 않는다.
    from screener import us_yahoo
    for status, body in ((401, INVALID_COOKIE), (200, "<html><body>Too Many Requests</body></html>"), (200, ""),
                         (200, "x" * 41), (200, "two words"), (429, "aBcDeFgH1jK")):
        us_yahoo._reset_auth()
        site = _yahoo_site(monkeypatch, tmp_path, [(status, body)])
        with pytest.raises(net.FetchError, match="crumb"):
            us_yahoo.auth()
        assert site.asked == [us_yahoo.COOKIE, us_yahoo.CRUMB] * 3, (status, body)  # 세 번까지 새 쿠키로 다시 해 본다


def test_auth_that_failed_is_tried_again_by_the_next_caller(tmp_path, monkeypatch):
    # 받지 못한 것을 기억해 두지 않는다. 다음 요청이 다시 받아 본다.
    from screener import us_yahoo
    _yahoo_site(monkeypatch, tmp_path, [(429, "Too Many Requests")] * 3 + [(200, "aBcDeFgH1jK")])
    with pytest.raises(net.FetchError):
        us_yahoo.auth()
    assert us_yahoo.auth()[1] == "aBcDeFgH1jK"


def test_auth_recovers_within_its_retries(tmp_path, monkeypatch):
    from screener import us_yahoo
    site = _yahoo_site(monkeypatch, tmp_path, [(429, "Too Many Requests"), (200, "aBcDeFgH1jK")])
    assert us_yahoo.auth()[1] == "aBcDeFgH1jK"
    assert site.asked == [us_yahoo.COOKIE, us_yahoo.CRUMB] * 2


def test_rejected_crumb_is_renewed_once(tmp_path, monkeypatch):
    # 실행 도중 crumb 이 거절되면(HTTP 401) 한 번 새로 받아 같은 요청을 다시 보낸다. 새 crumb 은 새 쿠키(세션)의 것이므로
    # 다시 보내는 요청도 그 세션으로 나가야 한다(옛 세션에 새 crumb 을 실으면 또 거절된다).
    from screener import us_yahoo
    url = "https://query2.finance.yahoo.com/v10/finance/quoteSummary/T1?modules=financialData"
    site = _yahoo_site(monkeypatch, tmp_path, [(200, "oldCrumb001"), (200, "newCrumb002")], lambda u, params: {"answer": 42})
    assert us_yahoo._get(url, params={"a": "1"}, kind="t") == {"answer": 42}          # 처음 받은 crumb 으로 통한다
    site.revoked.add("oldCrumb001")                                                  # 그 뒤 Yahoo 가 그 crumb 을 더는 받지 않는다
    assert us_yahoo._get(url, params={"a": "2"}, kind="t") == {"answer": 42}
    assert site.asked == [us_yahoo.COOKIE, us_yahoo.CRUMB, (url, {"a": "1", "crumb": "oldCrumb001"}),
                          (url, {"a": "2", "crumb": "oldCrumb001"}),
                          us_yahoo.COOKIE, us_yahoo.CRUMB, (url, {"a": "2", "crumb": "newCrumb002"})]
    assert us_yahoo._get(url, params={"a": "3"}, kind="t") == {"answer": 42}          # 그 뒤로는 새 crumb 으로 바로 통한다
    assert site.asked[-1] == (url, {"a": "3", "crumb": "newCrumb002"}) and site.asked.count(us_yahoo.CRUMB) == 2


def test_crumb_rejected_twice_is_a_failure(tmp_path, monkeypatch):
    # 새로 받은 crumb 도 거절되면 요청 실패다. 끝없이 다시 받지 않는다.
    from screener import us_yahoo
    url = "https://query2.finance.yahoo.com/v10/finance/quoteSummary/T1?modules=financialData"
    site = _yahoo_site(monkeypatch, tmp_path, [(200, "oldCrumb001"), (200, "newCrumb002")], lambda u, params: {"answer": 42})
    site.revoked.update({"oldCrumb001", "newCrumb002"})
    with pytest.raises(net.FetchError, match="HTTP 401"):
        us_yahoo._get(url, kind="t")
    assert site.data_requests() == [(url, {"crumb": "oldCrumb001"}), (url, {"crumb": "newCrumb002"})]
    assert site.asked.count(us_yahoo.CRUMB) == 2


def test_other_failures_do_not_renew_the_crumb(tmp_path, monkeypatch):
    # crumb 을 새로 받는 것은 crumb 이 거절됐을 때(401)뿐이다. 다른 실패마다 새로 받으면 막힌 날에 요청이 곱절이 된다.
    from screener import us_yahoo
    site = _yahoo_site(monkeypatch, tmp_path, [(200, "oldCrumb001"), (200, "newCrumb002")],
                       lambda u, params: _FakeResponse({"error": "Not Found"}, status=404))
    with pytest.raises(net.FetchError, match="HTTP 404"):
        us_yahoo._get("https://query2.finance.yahoo.com/v10/finance/quoteSummary/T1?modules=financialData", kind="t")
    assert site.asked.count(us_yahoo.CRUMB) == 1 and len(site.data_requests()) == 1


def test_crumb_already_renewed_by_another_request_is_not_asked_for_again(tmp_path, monkeypatch):
    # 요청은 둘씩 나란히 나간다. 둘 다 같은 옛 crumb 으로 401 을 받아도 새 crumb 은 한 번만 받는다.
    from screener import us_yahoo
    site = _yahoo_site(monkeypatch, tmp_path, [(200, "oldCrumb001"), (200, "newCrumb002"), (200, "thirdCrumb3")])
    assert us_yahoo.auth()[1] == "oldCrumb001"
    assert us_yahoo.auth(stale="oldCrumb001")[1] == "newCrumb002"
    assert us_yahoo.auth(stale="oldCrumb001")[1] == "newCrumb002"       # 이미 바뀌었다 → 묻지 않는다
    assert site.asked.count(us_yahoo.CRUMB) == 2


def test_two_requests_whose_crumb_was_rejected_at_once_renew_it_once(tmp_path, monkeypatch):
    # 실제로 둘이 동시에 거절당했을 때: 한쪽이 새로 받는 동안 다른 쪽은 기다렸다가 그 crumb 을 쓴다.
    # 둘 다 새로 받으면 나중 것이 앞의 것을 덮어, 앞의 crumb 으로 나간 요청이 또 거절된다.
    import threading
    from screener import us_yahoo
    site = _yahoo_site(monkeypatch, tmp_path, [(200, "oldCrumb001"), (200, "newCrumb002"), (200, "thirdCrumb3")],
                       crumb_takes=0.05)
    assert us_yahoo.auth()[1] == "oldCrumb001"
    got = []
    workers = [threading.Thread(target=lambda: got.append(us_yahoo.auth(stale="oldCrumb001")[1])) for _ in range(2)]
    for w in workers:
        w.start()
    for w in workers:
        w.join()
    assert got == ["newCrumb002"] * 2 and site.asked.count(us_yahoo.CRUMB) == 2


# ── 종목 디렉터리(나스닥 트레이더): 미국 거래소에 상장된 증권 전체 ──────────────
NASDAQ_HEAD = "Symbol|Security Name|Market Category|Test Issue|Financial Status|Round Lot Size|ETF|NextShares"
OTHER_HEAD = "ACT Symbol|Security Name|Exchange|CQS Symbol|ETF|Round Lot Size|Test Issue|NASDAQ Symbol"
NASDAQ_END = "File Creation Time: 1223202621:31|||||||"
OTHER_END = "File Creation Time: 1223202621:31||||||"
NASDAQ_URL = "https://www.nasdaqtrader.com/dynamic/symdir/nasdaqlisted.txt"
OTHER_URL = "https://www.nasdaqtrader.com/dynamic/symdir/otherlisted.txt"


class _FileReply(_FakeResponse):
    """글자 파일 응답(net.get_bytes 는 content 를 읽는다)."""

    def __init__(self, text, status=200):
        super().__init__(None, status)
        self.text, self.content = text, text.encode("utf-8")


def _nasdaq_file(lines=(), filler=3000, head=NASDAQ_HEAD, end=NASDAQ_END):
    """nasdaqlisted.txt 본문: lines 뒤에 채움 종목 filler 개(F0000 …). end 를 None 으로 주면 끝줄이 없다(끊긴 파일)."""
    body = list(lines) + [f"F{i:04d}|Filler {i} Corp. - Common Stock|Q|N|N|100|N|N" for i in range(filler)]
    return "\r\n".join([head] + body + ([end] if end else [])) + "\r\n"


def _other_file(lines=(), filler=3000, head=OTHER_HEAD, end=OTHER_END):
    """otherlisted.txt 본문: lines 뒤에 채움 종목 filler 개(G0000 …)."""
    body = list(lines) + [f"G{i:04d}|Filler {i} Company Common Stock|N|G{i:04d}|N|100|N|G{i:04d}" for i in range(filler)]
    return "\r\n".join([head] + body + ([end] if end else [])) + "\r\n"


def _symdir_site(monkeypatch, tmp_path, nasdaq=None, other=None):
    """종목 디렉터리 두 파일을 돌려주는 전송. 값이 예외면 그 요청은 예외로 끝난다. 반환: 나간 요청 목록."""
    files = {NASDAQ_URL: _nasdaq_file() if nasdaq is None else nasdaq, OTHER_URL: _other_file() if other is None else other}

    def respond(url, params):
        body = files[url]
        return body if isinstance(body, Exception) else _FileReply(body)

    return _fake_transport(monkeypatch, tmp_path, respond)


def test_symbol_directory_reads_both_files_and_drops_test_issues(tmp_path, monkeypatch):
    from screener import us_yahoo
    nasdaq = _nasdaq_file(["AAON|AAON, Inc. - Common Stock|Q|N|N|100|N|N",
                           "AAAP|Pacer Barings CLO Market Flex ETF|G|N|N|100|Y|N",
                           "ZXYZ.A|Nasdaq Symbology Test Common Stock|G|Y|N|100|N|N"])
    other = _other_file(["BF.B|Brown Forman Inc Class B Common Stock|N|BF.B|N|100|N|BF.B",
                         "ABR$D|Arbor Realty Trust 6.375% Series D Cumulative Redeemable Preferred Stock|N|ABRpD|N|100|N|ABR-D",
                         "AA|Alcoa Corporation Common Stock |N|AA|N|100|N|AA",
                         "ZTST|NYSE Arca Test Stock|P|ZTST|N|100|Y|ZTST"])
    sent = _symdir_site(monkeypatch, tmp_path, nasdaq, other)
    rows = us_yahoo.symbol_directory()
    assert rows[0] == {"symbol": "AAON", "security": "AAON, Inc. - Common Stock", "etf": False}
    assert rows[1] == {"symbol": "AAAP", "security": "Pacer Barings CLO Market Flex ETF", "etf": True}
    by = {r["symbol"]: r for r in rows}
    assert "ZXYZ.A" not in by and "ZTST" not in by                              # 시험용 종목은 싣지 않는다
    assert by["BF.B"] == {"symbol": "BF.B", "security": "Brown Forman Inc Class B Common Stock", "etf": False}
    assert by["ABR$D"]["security"].startswith("Arbor Realty Trust 6.375% Series D")
    assert by["AA"]["security"] == "Alcoa Corporation Common Stock"             # 이름 끝의 빈칸은 떼어 낸다
    assert len(rows) == (2 + 3000) + (3 + 3000)
    assert [url for url, _ in sent] == [NASDAQ_URL, OTHER_URL]


def test_symbol_directory_is_cached(tmp_path, monkeypatch):
    from screener import us_yahoo
    sent = _symdir_site(monkeypatch, tmp_path)
    assert len(us_yahoo.symbol_directory()) == len(us_yahoo.symbol_directory()) == 6000
    assert len(sent) == 2                                                       # 파일마다 한 번. 둘째 호출은 캐시


@pytest.mark.parametrize("which", ["nasdaq", "other"])
def test_symbol_directory_without_its_last_line_is_a_failure_and_is_not_cached(tmp_path, monkeypatch, which):
    # 두 파일 모두 'File Creation Time' 줄로 끝난다. 그 줄이 없으면 전송이 중간에 끊긴 파일이다.
    # 끊긴 목록으로 끝까지 돌면 뒤쪽 종목이 통째로 빠진 목록이 정상처럼 공개되고, 캐시에 남으면 다시 돌려도 같다.
    from screener import us_yahoo
    # 행 수는 넉넉하다(3,500행). 걸리는 까닭은 끝줄이 없다는 것 하나다
    cut = ({"nasdaq": _nasdaq_file(filler=3500, end=None), "other": None} if which == "nasdaq"
           else {"nasdaq": None, "other": _other_file(filler=3500, end=None)})
    sent = _symdir_site(monkeypatch, tmp_path, **cut)
    with pytest.raises(net.FetchError, match=f"{which}listed.txt"):
        us_yahoo.symbol_directory()
    first = len(sent)
    with pytest.raises(net.FetchError):
        us_yahoo.symbol_directory()
    bad_url = NASDAQ_URL if which == "nasdaq" else OTHER_URL
    assert [u for u, _ in sent[first:]].count(bad_url) == 1                     # 끊긴 파일은 캐시에서 꺼내지 않고 다시 물었다


def test_symbol_directory_cut_short_is_a_failure(tmp_path, monkeypatch):
    # 정상은 파일마다 5,500 · 7,700행 안팎이다. 3천 행에 못 미치면 온전한 목록이 아니다.
    from screener import us_yahoo
    sent = _symdir_site(monkeypatch, tmp_path, nasdaq=_nasdaq_file(filler=2999))
    for n in (1, 2, 3):
        with pytest.raises(net.FetchError, match="nasdaqlisted.txt"):
            us_yahoo.symbol_directory()
        assert len(sent) == n                                                   # 모자란 파일은 캐시에 남기지 않고 매번 다시 묻는다


def test_symbol_directory_at_the_minimum_size_is_accepted(tmp_path, monkeypatch):
    from screener import us_yahoo
    _symdir_site(monkeypatch, tmp_path, nasdaq=_nasdaq_file(filler=3000), other=_other_file(filler=3000))
    assert len(us_yahoo.symbol_directory()) == 6000


def test_symbol_directory_rows_that_do_not_fit_the_header_do_not_count(tmp_path, monkeypatch):
    # 열 수가 표 머리와 다른 줄은 읽을 수 없는 줄이다. 싣지 않고, 행 수에도 넣지 않는다.
    from screener import us_yahoo
    _symdir_site(monkeypatch, tmp_path, nasdaq=_nasdaq_file(["BROKEN|only two columns"], filler=2999))
    with pytest.raises(net.FetchError, match="nasdaqlisted.txt"):
        us_yahoo.symbol_directory()                                             # 읽을 수 있는 행은 2,999개뿐이다
    _symdir_site(monkeypatch, tmp_path / "second", nasdaq=_nasdaq_file(["BROKEN|only two columns"], filler=3000))
    rows = us_yahoo.symbol_directory()
    assert "BROKEN" not in {r["symbol"] for r in rows} and len(rows) == 6000


@pytest.mark.parametrize("head", [
    NASDAQ_HEAD.replace("Test Issue", "Test"),            # 시험용 종목을 가릴 열이 없다
    NASDAQ_HEAD.replace("|ETF|", "|Fund|"),               # ETF 를 가릴 열이 없다
    NASDAQ_HEAD.replace("Symbol|", "Ticker|", 1),         # 종목 기호 열이 없다
    NASDAQ_HEAD.replace("Security Name", "Name"),         # 증권 이름 열이 없다
], ids=["no-test-issue", "no-etf", "no-symbol", "no-name"])
def test_symbol_directory_with_another_header_is_a_failure(tmp_path, monkeypatch, head):
    # 열 이름이 바뀐 파일을 짐작으로 읽지 않는다(시험용 종목 · ETF · 우선주를 가리지 못한 목록이 그대로 나간다).
    from screener import us_yahoo
    _symdir_site(monkeypatch, tmp_path, nasdaq=_nasdaq_file(head=head))
    with pytest.raises(net.FetchError, match="nasdaqlisted.txt"):
        us_yahoo.symbol_directory()


def test_symbol_directory_error_page_is_a_failure_and_is_not_cached(tmp_path, monkeypatch):
    # 막힌 날에는 HTTP 200 에 안내 쪽(HTML)이 올 수 있다.
    from screener import us_yahoo
    sent = _symdir_site(monkeypatch, tmp_path, nasdaq="<html>\r\n<head><title>Access Denied</title></head>\r\n</html>\r\n")
    for n in (1, 2):
        with pytest.raises(net.FetchError, match="Access Denied"):
            us_yahoo.symbol_directory()
        assert len(sent) == n                                                   # 캐시에 남기지 않고 매번 다시 묻는다


def test_symbol_directory_request_that_times_out_is_a_failure_after_retries(tmp_path, monkeypatch):
    import requests
    from screener import us_yahoo
    sent = _symdir_site(monkeypatch, tmp_path, nasdaq=requests.exceptions.ReadTimeout("Read timed out. (read timeout=60)"))
    with pytest.raises(net.FetchError, match="재시도 소진"):
        us_yahoo.symbol_directory()
    assert len(sent) == 4
    with pytest.raises(net.FetchError):
        us_yahoo.symbol_directory()
    assert len(sent) == 8                                                       # 실패는 캐시에 남지 않는다


# ── 시세 · 시총(Yahoo)과 종목 목록 ─────────────────────────────────────────
def _quote(**over):
    """Yahoo v7 quote 의 한 종목. 필드를 지정해 물어도 기본으로 딸려 오는 키가 있다(러너에서 받은 모양)."""
    q = {"language": "en-US", "region": "US", "quoteType": "EQUITY", "typeDisp": "Equity",
         "quoteSourceName": "Nasdaq Real Time Price", "triggerable": True, "customPriceAlertConfidence": "HIGH",
         "currency": "USD", "exchange": "NMS", "fullExchangeName": "NasdaqGS", "market": "us_market",
         "marketState": "PREPRE", "priceHint": 2, "sourceInterval": 15, "exchangeDataDelayedBy": 15,
         "tradeable": False, "cryptoTradeable": False, "esgPopulated": False,
         "shortName": "Filler Corp.", "longName": "Filler Corporation", "regularMarketPrice": 10.0,
         "regularMarketVolume": 1000, "marketCap": 1_000_000_000}
    q.update(over)
    return {k: v for k, v in q.items() if v is not ...}      # 값을 ... 로 주면 그 키가 없는 시세가 된다


def _us_site(monkeypatch, tmp_path, nasdaq_lines=(), other_lines=(), quote=None, filler=3000):
    """종목 디렉터리 + Yahoo 시세를 돌려주는 전송(인증은 생략한다). quote(ticker) → 그 종목의 시세, None 이면 응답에서 빠진다.
    안 주면 모든 종목이 평범한 보통주(EQUITY · 시총 10억 달러)다. 반환: 나간 요청 목록 [(주소, 매개변수)]."""
    from screener import us_yahoo
    monkeypatch.setattr(us_yahoo, "auth", lambda stale=None: (None, "crumb"))

    def respond(url, params):
        if url == NASDAQ_URL:
            return _FileReply(_nasdaq_file(nasdaq_lines, filler=filler))
        if url == OTHER_URL:
            return _FileReply(_other_file(other_lines, filler=filler))
        assert url == us_yahoo.QUOTE, url
        found = []
        for ticker in params["symbols"].split(","):
            q = quote(ticker) if quote else _quote()
            if q is not None:
                found.append({"symbol": ticker, **q})
        return {"quoteResponse": {"result": found, "error": None}}

    return _fake_transport(monkeypatch, tmp_path, respond)


def _asked_tickers(sent):
    from screener import us_yahoo
    return [t for url, params in sent if url == us_yahoo.QUOTE for t in params["symbols"].split(",")]


def test_quotes_are_asked_in_batches_of_200(tmp_path, monkeypatch):
    from screener import us_yahoo
    monkeypatch.setattr(us_yahoo, "auth", lambda stale=None: (None, "crumb"))
    tickers = [f"T{i:03d}" for i in range(450)]

    def respond(url, params):
        mine = [{"symbol": t, **_quote(marketCap=int(t[1:]) * 1_000_000)} for t in params["symbols"].split(",")]
        return {"quoteResponse": {"result": mine + [{"symbol": "ZZZZ", **_quote()}, "x", {"quoteType": "EQUITY"}], "error": None}}

    sent = _fake_transport(monkeypatch, tmp_path, respond)
    got = us_yahoo.quotes(tickers)
    assert [len(p["symbols"].split(",")) for _, p in sent] == [200, 200, 50]
    assert all(url == "https://query1.finance.yahoo.com/v7/finance/quote" and p["crumb"] == "crumb" for url, p in sent)
    assert {"quoteType", "marketCap", "regularMarketPrice", "longName", "shortName"} <= set(sent[0][1]["fields"].split(","))
    assert sorted(got) == tickers and got["T007"]["marketCap"] == 7_000_000      # 묻지 않은 종목 · 읽을 수 없는 원소는 싣지 않는다
    us_yahoo.quotes(tickers)
    assert len(sent) == 3                                                        # 둘째 호출은 캐시


@pytest.mark.parametrize("body", [
    {"finance": {"result": None, "error": {"code": "Unauthorized", "description": "User is unable to access this feature"}}},
    {"quoteResponse": {"result": None, "error": None}},
    {"quoteResponse": {"result": [], "error": None}},
    {"quoteResponse": {"result": "x", "error": None}},
    {"quoteResponse": {"result": [{"symbol": "T000", "quoteType": "EQUITY"}], "error": {"code": "Bad Request"}}},
    {"quoteResponse": ["x"]}, [], "blocked", None,
], ids=["error-body", "null-result", "empty-result", "text-result", "error-with-result", "list-inside", "list", "text", "null"])
def test_quote_reply_of_another_shape_is_a_failure_and_is_not_cached(tmp_path, monkeypatch, body):
    # 정상 모양이 아닌 응답을 '시세 없음'으로 읽으면 그 묶음의 종목이 조용히 빠진 목록이 나간다.
    from screener import us_yahoo
    monkeypatch.setattr(us_yahoo, "auth", lambda stale=None: (None, "crumb"))
    sent = _fake_transport(monkeypatch, tmp_path, lambda url, params: body)
    for n in (1, 2):
        with pytest.raises(net.FetchError, match="시세"):
            us_yahoo.quotes(["T000", "T001"])
        assert len(sent) == n                                                    # 캐시에 남기지 않고 다시 묻는다


def test_quote_batch_that_came_short_is_not_cached(tmp_path, monkeypatch):
    # 모자라게 온 묶음을 캐시에 두면, 수집 실패 뒤 다시 돌려도 캐시가 살아 있는 6시간 동안 같은 응답을 꺼내 같은 실패가 난다.
    # 물은 종목의 97% 이상이 온 묶음만 캐시한다.
    from screener import us_yahoo
    monkeypatch.setattr(us_yahoo, "auth", lambda stale=None: (None, "crumb"))
    tickers = [f"T{i:03d}" for i in range(600)]
    came = {"T000": 194, "T200": 193, "T400": 200}                  # 묶음의 첫 종목 → 그 묶음에서 돌아오는 종목 수

    def respond(url, params):
        asked = params["symbols"].split(",")
        return {"quoteResponse": {"result": [{"symbol": t, **_quote()} for t in asked[:came[asked[0]]]], "error": None}}

    sent = _fake_transport(monkeypatch, tmp_path, respond)
    assert len(us_yahoo.quotes(tickers)) == 194 + 193 + 200 and len(sent) == 3
    came["T200"] = 200
    assert len(us_yahoo.quotes(tickers)) == 194 + 200 + 200
    assert [p["symbols"].split(",")[0] for _, p in sent[3:]] == ["T200"]      # 193종목(97% 미만)만 왔던 묶음만 다시 물었다


def test_quote_batch_with_market_caps_missing_wholesale_is_not_cached(tmp_path, monkeypatch):
    # 시총이 통째로 빠진 묶음도 같다(온 보통주의 90% 이상에 시총이 실린 묶음만 캐시한다).
    from screener import us_yahoo
    monkeypatch.setattr(us_yahoo, "auth", lambda stale=None: (None, "crumb"))
    tickers = [f"T{i:03d}" for i in range(400)]
    bare = {"T000": 20, "T200": 21}                                 # 묶음의 첫 종목 → 그 묶음에서 시총이 빠진 종목 수

    def respond(url, params):
        asked = params["symbols"].split(",")
        return {"quoteResponse": {"result": [{"symbol": t, **_quote(**({"marketCap": ...} if i < bare[asked[0]] else {}))}
                                             for i, t in enumerate(asked)], "error": None}}

    sent = _fake_transport(monkeypatch, tmp_path, respond)
    us_yahoo.quotes(tickers)
    us_yahoo.quotes(tickers)
    assert [p["symbols"].split(",")[0] for _, p in sent] == ["T000", "T200", "T200"]     # 21종목(10% 초과)에 시총이 없던 묶음만 다시 물었다


def test_list_reports_how_many_quotes_and_market_caps_came(tmp_path, monkeypatch):
    # 기준에 못 미칠 만큼은 아니어도 시세나 시총이 빠진 종목은 그 주의 목록에서 조용히 빠진다(시총 하한).
    # 몇 종목이 빠졌는지 로그에 남아야 그 주의 목록을 설명할 수 있다. 수집 실패로 끝나는 날에도 남는다.
    from screener import us_yahoo
    said, gone = [], {"n": 2}
    _us_site(monkeypatch, tmp_path, quote=lambda t: (None if t.startswith("F") and int(t[1:]) < gone["n"]
                                                     else _quote(marketCap=...) if t == "G0000" else _quote()))
    us_yahoo.fetch_list(log=said.append)
    assert len(said) == 1 and all(n in said[0] for n in ("6,000", "5,998", "5,997")), said    # 물은 수 · 온 수 · 시총이 실린 수
    gone["n"] = 181
    monkeypatch.setattr(net, "CACHE_ROOT", tmp_path / "again")
    with pytest.raises(net.FetchError, match="시세"):
        us_yahoo.fetch_list(log=said.append)
    assert len(said) == 2 and "5,819" in said[1], said


def test_list_rows_have_the_shape_run_us_reads(tmp_path, monkeypatch):
    # run_us 가 예전 목록에서 읽던 키 그대로다(업종 · 국가 · 상장연도는 이 수집원에 없어 빈 값).
    from screener import us_yahoo
    aaon = _quote(shortName="AAON, Inc.", longName="AAON, Inc.", regularMarketPrice=88.39, regularMarketVolume=492049,
                  marketCap=7288863744)
    sent = _us_site(monkeypatch, tmp_path, nasdaq_lines=["AAON|AAON, Inc. - Common Stock|Q|N|N|100|N|N"],
                    quote=lambda t: aaon if t == "AAON" else _quote())
    rows = us_yahoo.fetch_list()
    assert rows[0] == {"market": "us", "ticker": "AAON", "name": "AAON, Inc.", "price": 88.39, "mcap": 7288863744.0,
                       "volume": 492049.0, "sector": "", "industry": "", "country": "", "ipo_year": "",
                       "excluded_reason": None}
    assert len(rows) == 6001 and all(set(r) == set(rows[0]) for r in rows)
    before = len(sent)
    assert us_yahoo.fetch_list() == rows and len(sent) == before                 # 같은 날 다시 돌리면 캐시


def test_class_share_ticker_is_written_the_way_sec_and_yahoo_write_it(tmp_path, monkeypatch):
    # 종목 디렉터리는 종류주를 BF.B 로 적는다. SEC 제출목록과 Yahoo 는 BF-B 다. 목록의 티커와 Yahoo 요청 모두 BF-B 로 맞춘다.
    from screener import us_yahoo
    sent = _us_site(monkeypatch, tmp_path, other_lines=["BF.B|Brown Forman Inc Class B Common Stock|N|BF.B|N|100|N|BF.B"],
                    quote=lambda t: _quote(longName="Brown-Forman Corporation", marketCap=12549937152) if t == "BF-B" else _quote())
    by = {r["ticker"]: r for r in us_yahoo.fetch_list()}
    assert "BF.B" not in by and by["BF-B"]["mcap"] == 12549937152.0 and by["BF-B"]["name"] == "Brown-Forman Corporation"
    asked = _asked_tickers(sent)
    assert "BF-B" in asked and "BF.B" not in asked


def test_non_common_securities_are_marked_and_not_asked(tmp_path, monkeypatch):
    # 우선주 · 워런트 · 유닛 · 권리 · 예탁증서 · 채권은 종목 기호와 증권 이름으로 가린다(예전 목록에 쓰던 규칙 그대로).
    from screener import us_yahoo
    sent = _us_site(monkeypatch, tmp_path, nasdaq_lines=[
        "AACIW|Armada Acquisition Corp. III - Warrant|G|N|N|100|N|N",
        "AACIU|Armada Acquisition Corp. III - Units|G|N|N|100|N|N",
        "AACPR|Apogee Acquisition Corp - Rights|G|N|N|100|N|N",
        "AACG|ATA Creativity Global - American Depositary Shares, each representing two common shares|S|N|D|100|N|N",
        "ADAMG|Adamas Trust, Inc. - 9.125% Senior Notes Due 2030|S|N|N|100|N|N",
    ], other_lines=[
        "ABR$D|Arbor Realty Trust 6.375% Series D Cumulative Redeemable Preferred Stock|N|ABRpD|N|100|N|ABR-D",
        "AAC.U|Ares Acquisition Corporation III Units, each consisting of one Class A ordinary share|N|AAC.U|N|100|N|AAC=",
    ])
    by = {r["ticker"]: r for r in us_yahoo.fetch_list()}
    assert by["ABR$D"]["excluded_reason"] == "기타 증권"
    for ticker in ("AACIW", "AACIU", "AACPR", "AACG", "ADAMG", "AAC-U"):
        assert by[ticker]["excluded_reason"] == "보통주 아님", ticker
    asked = set(_asked_tickers(sent))
    for ticker in ("ABR$D", "AACIW", "AACIU", "AACPR", "AACG", "ADAMG", "AAC-U", "AAC.U"):
        assert ticker not in asked and (by.get(ticker) or {"mcap": None})["mcap"] is None, ticker
    assert by["F0000"]["excluded_reason"] is None and "F0000" in asked


def test_etf_rows_are_left_out_and_exchange_traded_notes_are_marked(tmp_path, monkeypatch):
    # 예전 목록(주식 스크리너)에는 ETF 가 없었다 → ETF 는 행으로 싣지 않는다(깔때기의 '상장' 수가 예전과 같은 뜻이 된다).
    # ETN 은 디렉터리에서 ETF 로 표시되지 않고 이름으로도 가려지지 않는다 → Yahoo 가 주식(EQUITY)이 아니라고 하면 뺀다.
    from screener import us_yahoo
    _us_site(monkeypatch, tmp_path,
             nasdaq_lines=["AAAP|Pacer Barings CLO Market Flex ETF|G|N|N|100|Y|N"],
             other_lines=["VXX|iPath Series B S&P 500 VIX Short-Term Futures ETN|Z|VXX|N|100|N|VXX"],
             quote=lambda t: _quote(quoteType="ETF", typeDisp="ETF") if t == "VXX" else _quote())
    by = {r["ticker"]: r for r in us_yahoo.fetch_list()}
    assert "AAAP" not in by
    assert by["VXX"]["excluded_reason"] == "보통주 아님" and by["VXX"]["mcap"] is None


def test_stock_without_a_quote_or_market_cap_stays_without_one(tmp_path, monkeypatch):
    # 시세가 오지 않은 종목 · 시총이 없는 종목은 값이 빈 채로 남는다(run_us 의 시총 하한에서 걸러진다). 시장 전체를 멈추지 않는다.
    from screener import us_yahoo
    odd = {"OAKH": None, "NOCAP": _quote(marketCap=...), "TEXT": _quote(marketCap="N/A", regularMarketPrice=True)}
    _us_site(monkeypatch, tmp_path, nasdaq_lines=[f"{t}|{t} Corp. - Common Stock|Q|N|N|100|N|N" for t in odd],
             quote=lambda t: odd[t] if t in odd else _quote())
    by = {r["ticker"]: r for r in us_yahoo.fetch_list()}
    assert (by["OAKH"]["price"], by["OAKH"]["mcap"], by["OAKH"]["excluded_reason"]) == (None, None, None)
    assert (by["NOCAP"]["price"], by["NOCAP"]["mcap"], by["NOCAP"]["excluded_reason"]) == (10.0, None, None)
    assert (by["TEXT"]["price"], by["TEXT"]["mcap"]) == (None, None)             # 숫자가 아닌 값은 싣지 않는다


def test_list_is_a_failure_when_quotes_come_back_for_too_few_stocks(tmp_path, monkeypatch):
    # Yahoo 가 오류 없이 일부 종목만 돌려주는 날: 물은 종목의 97% 에 못 미치면 온전한 목록이 아니다.
    from screener import us_yahoo
    gone = {"n": 180}
    _us_site(monkeypatch, tmp_path, quote=lambda t: None if t.startswith("F") and int(t[1:]) < gone["n"] else _quote())
    assert len(us_yahoo.fetch_list()) == 6000                                    # 6,000 가운데 5,820(97%)이 왔다
    gone["n"] = 181
    monkeypatch.setattr(net, "CACHE_ROOT", tmp_path / "again")
    with pytest.raises(net.FetchError, match="시세"):
        us_yahoo.fetch_list()


def test_list_is_a_failure_when_market_caps_are_missing_wholesale(tmp_path, monkeypatch):
    # 시세는 왔는데 시총이 통째로 빠진 날: 그대로 돌면 시총 하한에서 종목이 사라져 '통과 종목 없음'이 된다.
    from screener import us_yahoo
    bare = {"n": 600}
    _us_site(monkeypatch, tmp_path,
             quote=lambda t: _quote(marketCap=...) if t.startswith("G") and int(t[1:]) < bare["n"] else _quote())
    assert len(us_yahoo.fetch_list()) == 6000                                    # 6,000 가운데 5,400(90%)에 시총이 있다
    bare["n"] = 601
    monkeypatch.setattr(net, "CACHE_ROOT", tmp_path / "again")
    with pytest.raises(net.FetchError, match="시총"):
        us_yahoo.fetch_list()


def test_symbol_listed_in_both_files_is_one_row(tmp_path, monkeypatch):
    from screener import us_yahoo
    sent = _us_site(monkeypatch, tmp_path, nasdaq_lines=["DUPL|Duplicate Corp. - Common Stock|Q|N|N|100|N|N"],
                    other_lines=["DUPL|Duplicate Corp. Common Stock|N|DUPL|N|100|N|DUPL"])
    rows = us_yahoo.fetch_list()
    assert [r["ticker"] for r in rows].count("DUPL") == 1 and _asked_tickers(sent).count("DUPL") == 1


def test_name_falls_back_to_the_short_name_then_the_security_name(tmp_path, monkeypatch):
    # Yahoo 의 정식 이름이 없는 종목이 있다(시총 3억 달러 이상 3,260종목 가운데 35개). 짧은 이름, 그것도 없으면 종목 파일의 이름을 쓴다.
    from screener import us_yahoo
    names = {"SHRT": _quote(longName=..., shortName="Short Name Co"), "NONM": _quote(longName=..., shortName=...),
             "LZB": _quote(longName=..., shortName=...)}
    _us_site(monkeypatch, tmp_path, nasdaq_lines=["SHRT|Short Name Company - Common Stock|Q|N|N|100|N|N",
                                                 "NONM|No Name Corp. - Class A Common Stock|Q|N|N|100|N|N"],
             other_lines=["LZB|La-Z-Boy Incorporated Common Stock|N|LZB|N|100|N|LZB"],
             quote=lambda t: names[t] if t in names else _quote())
    by = {r["ticker"]: r for r in us_yahoo.fetch_list()}
    assert by["SHRT"]["name"] == "Short Name Co"
    assert by["NONM"]["name"] == "No Name Corp." and by["LZB"]["name"] == "La-Z-Boy Incorporated"
    assert by["F0000"]["name"] == "Filler Corporation"


# ── 애널리스트 자료(Yahoo quoteSummary): 예상 EPS 와 의견을 낸 애널리스트 수 ──────
def _cell(v):
    """Yahoo 의 숫자 칸. 값이 없으면 빈 표({})가 온다."""
    return {} if v is None else {"raw": v, "fmt": str(v)}


def _trend(period, end, avg=None, n=None, up=None, down=None):
    """earningsTrend 의 한 기간(러너에서 받은 모양: 쓰지 않는 칸도 함께 온다)."""
    return {"maxAge": 1, "period": period, "endDate": end, "growth": {},
            "earningsEstimate": {"avg": _cell(avg), "low": _cell(avg), "high": _cell(avg), "yearAgoEps": {},
                                 "numberOfAnalysts": _cell(n), "growth": {}, "earningsCurrency": "USD"},
            "revenueEstimate": {"avg": {}, "low": {}, "high": {}, "numberOfAnalysts": {}, "yearAgoRevenue": {}, "growth": {}},
            "epsTrend": {"current": _cell(avg), "7daysAgo": {}, "30daysAgo": {}, "60daysAgo": {}, "90daysAgo": {}},
            "epsRevisions": {"upLast7days": {}, "upLast30days": _cell(up), "downLast30days": _cell(down), "downLast90days": {}}}


def _fin(n=None, target=None, price=10.0):
    """financialData(쓰지 않는 칸도 함께 온다). 애널리스트가 없는 종목은 의견 수와 목표가가 빈 표({})다."""
    return {"maxAge": 86400, "currentPrice": _cell(price), "targetHighPrice": _cell(target), "targetLowPrice": _cell(target),
            "targetMeanPrice": _cell(target), "targetMedianPrice": _cell(target), "recommendationMean": {},
            "recommendationKey": "buy" if n else "none", "numberOfAnalystOpinions": _cell(n), "financialCurrency": "USD"}


def _summary_reply(**modules):
    return {"quoteSummary": {"result": [modules], "error": None}}


def _not_found(sym):
    return _FakeResponse({"quoteSummary": {"result": None, "error": {
        "code": "Not Found", "description": f"Quote not found for symbol: {sym}"}}}, status=404)


# 2026-12-24 러너에서 받은 값
AAON_TREND = {"trend": [_trend("0q", "2026-12-31", 0.78833, 6, 5, 0), _trend("+1q", "2027-03-31", 0.635, 4, 2, 2),
                        _trend("0y", "2026-12-31", 2.865, 6, 6, 0), _trend("+1y", "2027-12-31", 3.91833, 6, 5, 0)], "maxAge": 1}
AAON_FIN = _fin(n=4, target=111.25, price=88.39)
# 애널리스트가 없는 종목(BF-A): 칸은 다 있고 값만 비어 온다
BARE_TREND = {"trend": [_trend("0q", "2027-01-31"), _trend("+1q", "2027-04-30"),
                        _trend("0y", "2027-04-30"), _trend("+1y", "2028-04-30")], "maxAge": 1}
BARE_FIN = _fin(price=28.24)
SUMMARY_URL = "https://query2.finance.yahoo.com/v10/finance/quoteSummary/{}?modules={}"


def _summary_site(monkeypatch, tmp_path, respond):
    """Yahoo quoteSummary 를 돌려주는 전송(인증은 생략한다). respond(url, params) 는 _fake_transport 와 같다."""
    from screener import us_yahoo
    monkeypatch.setattr(us_yahoo, "auth", lambda stale=None: (None, "crumb"))
    return _fake_transport(monkeypatch, tmp_path, respond)


def test_forecast_reads_this_year_and_next_year(tmp_path, monkeypatch):
    # 예전(나스닥)의 첫 줄 · 둘째 줄과 같은 뜻이다: 0y = 진행 중인 회계연도, +1y = 그다음 회계연도.
    # 화면 문구 '애널리스트 Dec 2027 EPS +37% 예상'의 연도 표기와 증가율이 여기서 나온다.
    from screener import us_yahoo
    sent = _summary_site(monkeypatch, tmp_path, lambda url, params: _summary_reply(earningsTrend=AAON_TREND))
    assert us_yahoo.analyst_forecast("AAON") == {"fy0": "Dec 2026", "eps0": 2.865, "fy1": "Dec 2027", "eps1": 3.91833,
                                                 "n_est": 6, "up": 6, "down": 0}
    assert sent == [(SUMMARY_URL.format("AAON", "earningsTrend"), {"crumb": "crumb"})]


@pytest.mark.parametrize("end, label", [("2027-09-30", "Sep 2027"), ("2028-01-31", "Jan 2028"), ("2027-03-31", "Mar 2027")])
def test_fiscal_year_label_is_month_and_year(tmp_path, monkeypatch, end, label):
    from screener import us_yahoo
    trend = {"trend": [_trend("0y", "2026-12-31", 1.0, 3), _trend("+1y", end, 1.5, 3)], "maxAge": 1}
    _summary_site(monkeypatch, tmp_path, lambda url, params: _summary_reply(earningsTrend=trend))
    got = us_yahoo.analyst_forecast("T1")
    assert (got["fy1"], got["eps1"]) == (label, 1.5)


def test_forecast_with_one_year_missing_keeps_the_other(tmp_path, monkeypatch):
    # 한 해의 예상치만 있는 종목(예: 올해 것이 비고 내년 것만 있음). 증가율은 못 내지만 있는 값은 싣는다(예전과 같다).
    from screener import us_yahoo
    trend = {"trend": [_trend("0q", "2026-12-31"), _trend("0y", "2027-03-31"), _trend("+1y", "2028-03-31", 4.18404, 2)], "maxAge": 1}
    _summary_site(monkeypatch, tmp_path, lambda url, params: _summary_reply(earningsTrend=trend))
    assert us_yahoo.analyst_forecast("HMC") == {"fy0": "Mar 2027", "eps0": None, "fy1": "Mar 2028", "eps1": 4.18404,
                                                "n_est": 0, "up": 0, "down": 0}


def test_forecast_keeps_a_loss_estimate(tmp_path, monkeypatch):
    # 적자 예상(음수)과 0 은 '예상치 없음'이 아니다.
    from screener import us_yahoo
    trends = iter([{"trend": [_trend("0y", "2026-12-31", 0, 1), _trend("+1y", "2027-12-31", -0.1, 1)], "maxAge": 1},
                   {"trend": [_trend("0y", "2026-12-31", 0, 1), _trend("+1y", "2027-12-31")], "maxAge": 1}])
    _summary_site(monkeypatch, tmp_path, lambda url, params: _summary_reply(earningsTrend=next(trends)))
    got = us_yahoo.analyst_forecast("T1")
    assert (got["eps0"], got["eps1"]) == (0, -0.1)
    only_zero = us_yahoo.analyst_forecast("T2")
    assert only_zero is not None and (only_zero["eps0"], only_zero["eps1"]) == (0, None)


def test_coverage_reads_the_number_of_opinions(tmp_path, monkeypatch):
    from screener import us_yahoo
    sent = _summary_site(monkeypatch, tmp_path, lambda url, params: _summary_reply(financialData=AAON_FIN))
    assert us_yahoo.analyst_coverage("AAON") == {"n": 4, "target": 111.25}
    assert sent == [(SUMMARY_URL.format("AAON", "financialData"), {"crumb": "crumb"})]


def test_class_share_is_asked_by_its_yahoo_ticker(tmp_path, monkeypatch):
    from screener import us_yahoo
    sent = _summary_site(monkeypatch, tmp_path, lambda url, params: _summary_reply(financialData=_fin(n=7, target=30.0)))
    assert us_yahoo.analyst_coverage("BF-B") == {"n": 7, "target": 30.0}
    assert sent[0][0] == SUMMARY_URL.format("BF-B", "financialData")


def test_stock_without_analysts_has_no_forecast_and_zero_opinions_and_is_cached(tmp_path, monkeypatch):
    # 진짜 '자료 없음'은 실패가 아니다. 의견을 낸 애널리스트가 없는 종목이다('증권사 분석 적음' 표시가 붙는다).
    from screener import us_yahoo
    sent = _summary_site(monkeypatch, tmp_path, lambda url, params: _summary_reply(
        **({"earningsTrend": BARE_TREND} if url.endswith("earningsTrend") else {"financialData": BARE_FIN})))
    streak = net.FailStreak(limit=6)
    assert us_yahoo.analyst_coverage("BF-A", streak) == {"n": 0, "target": None}
    assert us_yahoo.analyst_forecast("BF-A", streak) is None
    assert (streak.asked, streak.failed) == (2, 0)
    assert us_yahoo.analyst_coverage("BF-A", streak) == {"n": 0, "target": None} and len(sent) == 2     # 셋째 호출은 캐시


def test_summary_error_body_is_a_failure_and_is_not_cached(tmp_path, monkeypatch):
    # 받지 못한 것을 '의견을 낸 애널리스트 0명'으로 읽으면 모든 종목에 '분석 적음' 표시가 붙고 A 갈래 구성이 달라진 목록이
    # 정상처럼 공개된다. 404(모르는 종목) · 오류가 실린 본문 · 빈 본문은 요청 실패로 세고, 캐시에도 남기지 않는다.
    from screener import us_yahoo
    error = {"code": "Internal Server Error", "description": "x"}
    replies = iter([_not_found("T1"), {"quoteSummary": {"result": None, "error": error}},
                    {"quoteSummary": {"result": [{"financialData": AAON_FIN}], "error": error}}, None, _not_found("T1")])
    sent = _summary_site(monkeypatch, tmp_path, lambda url, params: next(replies))
    streak = net.FailStreak(limit=9)
    for why in ("404", "오류만 실린 본문", "자료가 있어도 오류가 실린 본문", "빈 본문(null)"):
        assert us_yahoo.analyst_coverage("T1", streak) is None, why             # {"n": 0}(애널리스트 없음)이 아니다
    assert (streak.asked, streak.failed, len(sent)) == (4, 4, 4)                # 모두 요청 실패로 세고, 매번 다시 물었다
    assert us_yahoo.analyst_forecast("T1", streak) is None and streak.failed == 5


def test_summary_request_whose_crumb_stays_rejected_is_a_failure(tmp_path, monkeypatch):
    from screener import us_yahoo
    sent = _summary_site(monkeypatch, tmp_path, lambda url, params: _FakeResponse(INVALID_CRUMB, status=401))
    streak = net.FailStreak(limit=6)
    assert us_yahoo.analyst_coverage("T1", streak) is None
    assert (streak.asked, streak.failed, len(sent)) == (1, 1, 2)                # crumb 을 새로 받아 한 번 더 물었고, 그래도 거절됐다


ODD_FOR_BOTH = [[], ["x"], "blocked", 7, {"quoteSummary": "Service Unavailable"}, {"quoteSummary": ["x"]},
                {"quoteSummary": {"result": [], "error": None}}, {"quoteSummary": {"result": "x", "error": None}},
                {"quoteSummary": {"result": ["x"], "error": None}}, {"quoteSummary": {"result": {"financialData": AAON_FIN}, "error": None}},
                {"quoteSummary": {"result": [{"financialData": AAON_FIN, "earningsTrend": AAON_TREND}] * 2, "error": None}},
                {"quoteSummary": {"result": [{"price": {"marketCap": {"raw": 1}}}], "error": None}},
                {"quoteSummary": {"result": [{"financialData": "x", "earningsTrend": "x"}], "error": None}},
                {"quoteSummary": {"result": [{"financialData": None, "earningsTrend": None}], "error": None}},
                {"finance": {"result": None, "error": {"code": "Unauthorized", "description": "Invalid Crumb"}}}]


def test_summary_reply_of_another_shape_is_a_failure(tmp_path, monkeypatch):
    # 막힌 날의 본문은 모양부터 다를 수 있다. 그런 본문을 가리다 오류가 나면 요청 실패로 세어지지 않아 '연달아 실패'에 들지 않고,
    # '자료 없음'으로 읽으면 '분석 적음' 표시가 잘못 붙는다. 예외 없이 요청 실패로 센다.
    from screener import us_yahoo
    for ask in (us_yahoo.analyst_coverage, us_yahoo.analyst_forecast):
        replies = iter(ODD_FOR_BOTH)
        sent = _summary_site(monkeypatch, tmp_path / ask.__name__, lambda url, params: next(replies))
        streak = net.FailStreak(limit=len(ODD_FOR_BOTH))
        for body in ODD_FOR_BOTH:
            assert ask("T1", streak) is None, body
        assert (streak.asked, streak.failed, len(sent)) == (len(ODD_FOR_BOTH),) * 3     # 모두 요청 실패로 세고 캐시에 남기지 않았다
        assert streak.stopped                                                           # '연달아 실패'에도 든다


@pytest.mark.parametrize("fin", [
    {k: v for k, v in AAON_FIN.items() if k != "numberOfAnalystOpinions"},      # 의견 수 칸이 아예 없다
    {**AAON_FIN, "numberOfAnalystOpinions": None}, {**AAON_FIN, "numberOfAnalystOpinions": 4},
    {**AAON_FIN, "numberOfAnalystOpinions": [4]}, {**AAON_FIN, "numberOfAnalystOpinions": "4"},
], ids=["missing", "null", "number", "list", "text"])
def test_coverage_reply_without_the_opinions_cell_is_a_failure(tmp_path, monkeypatch, fin):
    # 애널리스트가 없는 종목도 의견 수 칸은 빈 표({})로 온다. 칸이 없거나 표가 아니면 응답의 모양이 바뀐 것이다.
    # '0명'으로 읽지 않는다(읽으면 모든 종목에 '분석 적음'이 붙는다).
    from screener import us_yahoo
    sent = _summary_site(monkeypatch, tmp_path, lambda url, params: _summary_reply(financialData=fin))
    streak = net.FailStreak(limit=6)
    assert us_yahoo.analyst_coverage("T1", streak) is None and us_yahoo.analyst_coverage("T1", streak) is None
    assert (streak.asked, streak.failed, len(sent)) == (2, 2, 2)


@pytest.mark.parametrize("trend", [{"maxAge": 1}, {"trend": None}, {"trend": {"0y": {}}}, {"trend": "x"}],
                         ids=["missing", "null", "table", "text"])
def test_forecast_reply_without_the_list_of_periods_is_a_failure(tmp_path, monkeypatch, trend):
    from screener import us_yahoo
    sent = _summary_site(monkeypatch, tmp_path, lambda url, params: _summary_reply(earningsTrend=trend))
    streak = net.FailStreak(limit=6)
    assert us_yahoo.analyst_forecast("T1", streak) is None and us_yahoo.analyst_forecast("T1", streak) is None
    assert (streak.asked, streak.failed, len(sent)) == (2, 2, 2)


@pytest.mark.parametrize("end", [None, "", "2027-13-01", "next year"], ids=["null", "empty", "month-13", "text"])
def test_forecast_with_an_estimate_but_no_readable_fiscal_year_is_not_published(tmp_path, monkeypatch, end):
    # 연도 표기는 화면 문구에 그대로 들어간다('애널리스트 Dec 2027 EPS +25% 예상'). 예상치는 있는데 날짜를 읽지 못하면
    # '애널리스트 None EPS …'가 공개된다 → 그 응답은 읽지 못한 응답이다.
    from screener import us_yahoo
    trend = {"trend": [_trend("0y", "2026-12-31", 1.0, 3), _trend("+1y", end, 1.5, 3)], "maxAge": 1}
    _summary_site(monkeypatch, tmp_path, lambda url, params: _summary_reply(earningsTrend=trend))
    with pytest.raises(ValueError, match="회계연도"):
        us_yahoo.analyst_forecast("T1")


def test_fiscal_year_of_a_year_without_an_estimate_may_be_unreadable(tmp_path, monkeypatch):
    # 예상치가 없는 해의 날짜는 쓰이지 않는다. 그 날짜가 비었다고 있는 쪽 예상치까지 버리지 않는다.
    from screener import us_yahoo
    trend = {"trend": [_trend("0y", None), _trend("+1y", "2027-12-31", 1.5, 3)], "maxAge": 1}
    _summary_site(monkeypatch, tmp_path, lambda url, params: _summary_reply(earningsTrend=trend))
    got = us_yahoo.analyst_forecast("T1")
    assert (got["fy0"], got["eps0"], got["fy1"], got["eps1"]) == (None, None, "Dec 2027", 1.5)


@pytest.mark.parametrize("cell", [{"value": 7, "fmt": "7"}, {"fmt": "7"}, {"raw": "7"}, {"raw": True}, {"raw": None, "fmt": None}],
                         ids=["renamed-key", "no-raw", "text", "bool", "null"])
def test_cell_of_another_shape_is_not_read_as_empty(tmp_path, monkeypatch, cell):
    # 값이 없는 칸은 빈 표({})로 온다. 값이 있는데 읽을 수 없는 칸(열쇠 이름이 바뀜 · 숫자가 아님)을 '없음'으로 읽으면
    # 모든 종목이 '의견을 낸 애널리스트 0명' · '예상치 없음'이 되고, 실패로 세어지지도 않아 그 목록이 정상처럼 공개된다.
    from screener import us_yahoo
    year = _trend("+1y", "2027-12-31", 1.5, 3)
    year["earningsEstimate"]["avg"] = cell
    replies = {"financialData": _summary_reply(financialData={**AAON_FIN, "numberOfAnalystOpinions": cell}),
               "earningsTrend": _summary_reply(earningsTrend={"trend": [_trend("0y", "2026-12-31", 1.0, 3), year], "maxAge": 1})}
    _summary_site(monkeypatch, tmp_path, lambda url, params: replies[url.rsplit("=", 1)[-1]])
    with pytest.raises(ValueError, match="숫자 칸"):
        us_yahoo.analyst_coverage("T1")
    with pytest.raises(ValueError, match="숫자 칸"):
        us_yahoo.analyst_forecast("T1")


@pytest.mark.parametrize("trend", [
    [],
    [_trend("0q", "2026-12-31", 0.5, 3), _trend("+1q", "2027-03-31", 0.6, 3)],
    [_trend("0y", "2026-12-31", 2.0, 3)],
    [_trend("FY0", "2026-12-31", 2.0, 3), _trend("FY1", "2027-12-31", 2.5, 3)],
], ids=["empty", "quarters-only", "one-year-only", "renamed"])
def test_forecast_reply_without_both_fiscal_years_is_not_read_as_no_estimates(tmp_path, monkeypatch, trend):
    # 애널리스트가 없는 종목에도 올해(0y) · 내년(+1y) 칸은 온다(값만 빈다). 두 칸이 없으면 응답의 모양이 바뀐 것이다.
    # (기간 이름이 바뀌었는데 '예상치 없음'으로 읽으면 A 갈래가 통째로 최근 실적 증가율로만 판정된다)
    from screener import us_yahoo
    _summary_site(monkeypatch, tmp_path, lambda url, params: _summary_reply(earningsTrend={"trend": trend, "maxAge": 1}))
    with pytest.raises(KeyError):
        us_yahoo.analyst_forecast("T1")


def test_forecast_reply_without_the_estimate_cell_is_not_read_as_no_estimates(tmp_path, monkeypatch):
    from screener import us_yahoo
    year = _trend("+1y", "2027-12-31", 1.5, 3)
    del year["earningsEstimate"]["avg"]
    trend = {"trend": [_trend("0y", "2026-12-31", 1.0, 3), year], "maxAge": 1}
    _summary_site(monkeypatch, tmp_path, lambda url, params: _summary_reply(earningsTrend=trend))
    with pytest.raises(KeyError):
        us_yahoo.analyst_forecast("T1")


def test_reply_that_is_normal_outside_but_unreadable_inside_raises(tmp_path, monkeypatch):
    # 정상 판정을 지난 응답의 안쪽 모양이 달라 읽다 난 오류는 삼키지 않는다. run_us 가 '읽지 못한 응답'으로 세고 까닭을 로그에 남긴다.
    # 요청은 응답을 받았으므로 '연달아 실패'에는 들지 않는다.
    from screener import us_yahoo
    replies = iter([_summary_reply(earningsTrend={"trend": ["모양이 바뀜"]}),
                    _summary_reply(financialData={**AAON_FIN, "targetMeanPrice": ["모양이 바뀜"]})])
    _summary_site(monkeypatch, tmp_path, lambda url, params: next(replies))
    streak = net.FailStreak(limit=6)
    with pytest.raises(AttributeError):
        us_yahoo.analyst_forecast("T1", streak)
    with pytest.raises(AttributeError):
        us_yahoo.analyst_coverage("T1", streak)
    assert (streak.asked, streak.failed) == (2, 0)


def test_analyst_request_waits_no_longer_than_planned_for_a_held_reply(tmp_path, monkeypatch):
    # 붙잡힌 요청 한 건은 읽기 제한 30초 × 4회에 재시도 사이 대기(15~19초)를 더해 2분 20초 안쪽이다. 시간 예산(40분)과
    # '연달아 6번'은 이 길이를 전제로 잡았다. 읽기 제한 · 재시도 횟수 · 대기를 늘리면 그만 묻기까지 걸리는 시간도 그만큼 늘어난다.
    import requests
    from screener import us_yahoo
    timeouts, waits = [], []

    class Session:
        def get(self, url, params=None, headers=None, timeout=None):
            timeouts.append(timeout)
            raise requests.exceptions.ReadTimeout("Read timed out. (read timeout=30)")

    session = Session()
    monkeypatch.setattr(us_yahoo, "auth", lambda stale=None: (None, "crumb"))
    monkeypatch.setattr(net, "_session", lambda: session)
    monkeypatch.setattr(net, "CACHE_ROOT", tmp_path / "cache")
    monkeypatch.setattr(net, "_throttle", lambda host: None)        # 호스트별 요청 간격은 붙잡힌 요청의 길이와 따로다
    monkeypatch.setattr(net.time, "sleep", waits.append)            # 재시도 사이 대기를 기다리지 않고 적어 둔다
    for ask in (us_yahoo.analyst_forecast, us_yahoo.analyst_coverage):
        del timeouts[:], waits[:]
        assert ask("T1") is None
        assert timeouts == [30] * 4, timeouts                       # 네 번 묻고, 번마다 30초까지 기다린다
        assert sum(timeouts) + sum(waits) <= 140, (timeouts, waits)
