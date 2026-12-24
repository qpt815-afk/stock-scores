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
    net.get_bytes("https://www.nasdaqtrader.com/dynamic/symdir/nasdaqlisted.txt", kind="t")
    net.get_json("https://query1.finance.yahoo.com/v8/finance/chart/T1", kind="t")
    assert seen["https://www.nasdaqtrader.com/dynamic/symdir/nasdaqlisted.txt"]["User-Agent"] == config.SEC_USER_AGENT
    assert seen["https://query1.finance.yahoo.com/v8/finance/chart/T1"]["User-Agent"] == config.BROWSER_USER_AGENT


# ── Yahoo 인증: 쿠키를 받고 crumb 을 받아, 한 실행에서 함께 쓴다 ─────────────
INVALID_CRUMB = {"finance": {"result": None, "error": {"code": "Unauthorized", "description": "Invalid Crumb"}}}
INVALID_COOKIE = '{"finance":{"result":null,"error":{"code":"Unauthorized","description":"Invalid Cookie"}}}'


def _yahoo_site(monkeypatch, tmp_path, crumb_replies, respond=None):
    """Yahoo 를 대신한다: us_yahoo.auth 가 여는 세션을 바꿔 끼운다. 쿠키 주소는 실제처럼 404 를 주고,
    crumb 주소는 crumb_replies 의 (상태 코드, 본문)을 차례로 준다(다 쓰면 마지막 것). 그 밖의 주소(자료 요청)는
    respond(url, params) 가 답한다: 본문(HTTP 200), 상태 코드를 정한 _FakeResponse, 또는 예외.
    반환: 온 요청 목록. 쿠키 · crumb 요청은 주소만, 자료 요청은 (주소, 매개변수)."""
    from screener import us_yahoo
    asked = []

    class Reply:
        def __init__(self, status, text):
            self.status_code, self.text = status, text

    class Session:
        def get(self, url, params=None, headers=None, timeout=None):
            if url == us_yahoo.COOKIE:
                asked.append(url)
                return Reply(404, "")
            if url == us_yahoo.CRUMB:
                asked.append(url)
                return Reply(*crumb_replies[min(asked.count(url), len(crumb_replies)) - 1])
            asked.append((url, params))
            r = respond(url, params)
            if isinstance(r, Exception):
                raise r
            return r if isinstance(r, _FakeResponse) else _FakeResponse(r)

    monkeypatch.setattr(us_yahoo.requests, "Session", Session)
    monkeypatch.setattr(net, "CACHE_ROOT", tmp_path / "cache")
    monkeypatch.setattr(net.time, "sleep", lambda s: None)
    return asked


def test_auth_gets_a_cookie_then_a_crumb_once_per_run(tmp_path, monkeypatch):
    from screener import us_yahoo
    asked = _yahoo_site(monkeypatch, tmp_path, [(200, "aBcDeFgH1jK")])
    session, crumb = us_yahoo.auth()
    again = us_yahoo.auth()
    assert crumb == "aBcDeFgH1jK" and again == (session, crumb) and session is not None
    assert asked == [us_yahoo.COOKIE, us_yahoo.CRUMB]       # 쿠키가 먼저다(crumb 은 그 쿠키에 묶인다). 두 번째 호출은 묻지 않는다


def test_auth_rejects_replies_that_are_not_a_crumb(tmp_path, monkeypatch):
    # 쿠키가 거절되면 401 과 JSON 이, 막힌 날에는 안내 쪽(HTML)이 온다. 그런 본문을 crumb 으로 실어 보내지 않는다.
    from screener import us_yahoo
    for status, body in ((401, INVALID_COOKIE), (200, "<html><body>Too Many Requests</body></html>"), (200, ""),
                         (200, "x" * 41), (200, "two words"), (429, "aBcDeFgH1jK")):
        us_yahoo._reset_auth()
        asked = _yahoo_site(monkeypatch, tmp_path, [(status, body)])
        with pytest.raises(net.FetchError, match="crumb"):
            us_yahoo.auth()
        assert asked == [us_yahoo.COOKIE, us_yahoo.CRUMB] * 3, (status, body)      # 세 번까지 새 쿠키로 다시 해 본다


def test_auth_that_failed_is_tried_again_by_the_next_caller(tmp_path, monkeypatch):
    # 받지 못한 것을 기억해 두지 않는다. 다음 요청이 다시 받아 본다.
    from screener import us_yahoo
    _yahoo_site(monkeypatch, tmp_path, [(429, "Too Many Requests")] * 3 + [(200, "aBcDeFgH1jK")])
    with pytest.raises(net.FetchError):
        us_yahoo.auth()
    assert us_yahoo.auth()[1] == "aBcDeFgH1jK"


def test_auth_recovers_within_its_retries(tmp_path, monkeypatch):
    from screener import us_yahoo
    asked = _yahoo_site(monkeypatch, tmp_path, [(429, "Too Many Requests"), (200, "aBcDeFgH1jK")])
    assert us_yahoo.auth()[1] == "aBcDeFgH1jK"
    assert asked == [us_yahoo.COOKIE, us_yahoo.CRUMB] * 2


def test_rejected_crumb_is_renewed_once(tmp_path, monkeypatch):
    # 실행 도중 crumb 이 거절되면(HTTP 401) 한 번 새로 받아 같은 요청을 다시 보낸다.
    from screener import us_yahoo
    url = "https://query2.finance.yahoo.com/v10/finance/quoteSummary/T1?modules=financialData"
    replies = iter([_FakeResponse(INVALID_CRUMB, status=401), {"answer": 42}])
    asked = _yahoo_site(monkeypatch, tmp_path, [(200, "oldCrumb001"), (200, "newCrumb002")], lambda u, params: next(replies))
    assert us_yahoo._get(url, params={"a": "1"}, kind="t") == {"answer": 42}
    assert asked == [us_yahoo.COOKIE, us_yahoo.CRUMB, (url, {"a": "1", "crumb": "oldCrumb001"}),
                     us_yahoo.COOKIE, us_yahoo.CRUMB, (url, {"a": "1", "crumb": "newCrumb002"})]


def test_crumb_rejected_twice_is_a_failure(tmp_path, monkeypatch):
    # 새로 받은 crumb 도 거절되면 요청 실패다. 끝없이 다시 받지 않는다.
    from screener import us_yahoo
    url = "https://query2.finance.yahoo.com/v10/finance/quoteSummary/T1?modules=financialData"
    asked = _yahoo_site(monkeypatch, tmp_path, [(200, "oldCrumb001"), (200, "newCrumb002")],
                        lambda u, params: _FakeResponse(INVALID_CRUMB, status=401))
    with pytest.raises(net.FetchError, match="HTTP 401"):
        us_yahoo._get(url, kind="t")
    assert [a for a in asked if isinstance(a, tuple)] == [(url, {"crumb": "oldCrumb001"}), (url, {"crumb": "newCrumb002"})]
    assert asked.count(us_yahoo.CRUMB) == 2


def test_other_failures_do_not_renew_the_crumb(tmp_path, monkeypatch):
    # crumb 을 새로 받는 것은 crumb 이 거절됐을 때(401)뿐이다. 다른 실패마다 새로 받으면 막힌 날에 요청이 곱절이 된다.
    from screener import us_yahoo
    asked = _yahoo_site(monkeypatch, tmp_path, [(200, "oldCrumb001"), (200, "newCrumb002")],
                        lambda u, params: _FakeResponse({"error": "Not Found"}, status=404))
    with pytest.raises(net.FetchError, match="HTTP 404"):
        us_yahoo._get("https://query2.finance.yahoo.com/v10/finance/quoteSummary/T1?modules=financialData", kind="t")
    assert asked.count(us_yahoo.CRUMB) == 1 and len([a for a in asked if isinstance(a, tuple)]) == 1


def test_crumb_already_renewed_by_another_request_is_not_asked_for_again(tmp_path, monkeypatch):
    # 요청은 둘씩 나란히 나간다. 둘 다 같은 옛 crumb 으로 401 을 받아도 새 crumb 은 한 번만 받는다.
    from screener import us_yahoo
    asked = _yahoo_site(monkeypatch, tmp_path, [(200, "oldCrumb001"), (200, "newCrumb002"), (200, "thirdCrumb3")])
    assert us_yahoo.auth()[1] == "oldCrumb001"
    assert us_yahoo.auth(stale="oldCrumb001")[1] == "newCrumb002"
    assert us_yahoo.auth(stale="oldCrumb001")[1] == "newCrumb002"       # 이미 바뀌었다 → 묻지 않는다
    assert asked.count(us_yahoo.CRUMB) == 2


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
    cut = {"nasdaq": _nasdaq_file(end=None), "other": None} if which == "nasdaq" else {"nasdaq": None, "other": _other_file(end=None)}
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
    _symdir_site(monkeypatch, tmp_path, nasdaq=_nasdaq_file(filler=2999))
    with pytest.raises(net.FetchError, match="nasdaqlisted.txt"):
        us_yahoo.symbol_directory()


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
