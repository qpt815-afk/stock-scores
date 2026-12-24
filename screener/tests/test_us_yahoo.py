# -*- coding: utf-8 -*-
"""미국 수집원(나스닥 트레이더 종목 디렉터리 + Yahoo) 단위 시험과, 그 수집에 쓰는 net.get_json 인자의 시험.

응답 모양은 2026-12-24 에 깃허브 러너에서 실제로 받은 것을 따른다. 그날 api.nasdaq.com 은 러너의 요청에 응답하지
않았고(HTTP/1.1 은 시간 초과, HTTP/2 는 즉시 끊김), 여기서 쓰는 세 곳은 응답했다.
"""
from screener import config, net
from screener.tests.test_screener import _FakeResponse, _fake_transport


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
