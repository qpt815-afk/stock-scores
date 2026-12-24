# -*- coding: utf-8 -*-
"""dart.load_corp_map — DART 인증키(crtfc_key)가 오류 문구·traceback·출력에 남지 않는다. 네트워크 없이 돈다.

실행: 저장소 루트에서 python -m pytest tests -q
"""
import datetime
import io
import socket
import traceback
import zipfile

import pytest
import requests

import dart

FAKE_KEY = "FAKE0DART0KEY0FOR0TESTS0ONLY0123456789ab"   # 진짜 키와 같은 40자. 진짜 키는 시험에 쓰지 않는다


@pytest.fixture
def no_network(monkeypatch):
    """DNS 조회를 막는다 → requests 가 실제와 같은 접속 오류(문구에 요청 주소가 든다)를 낸다."""
    def blocked(*args, **kwargs):
        raise socket.gaierror("blocked by test")
    monkeypatch.setattr(socket, "getaddrinfo", blocked)


def _answer(monkeypatch, content, content_type):
    """requests.get 이 이 본문의 200 응답을 돌려주게 한다."""
    r = requests.Response()
    r.status_code, r.encoding, r._content = 200, "utf-8", content
    r.headers["content-type"] = content_type
    monkeypatch.setattr(dart.requests, "get", lambda *args, **kwargs: r)


def test_connection_error_has_no_key_even_in_traceback(no_network):
    with pytest.raises(Exception) as ei:
        dart.load_corp_map(FAKE_KEY)
    shown = "".join(traceback.format_exception(ei.value))    # python dart.py 로 직접 돌릴 때 찍히는 것(원인 사슬 포함)
    assert FAKE_KEY not in shown
    assert "corpCode" in str(ei.value)


def test_gems_timing_skip_warning_has_no_key(no_network, monkeypatch, capsys):
    import gems_timing
    import us_earnings
    monkeypatch.setenv("DART_API_KEY", FAKE_KEY)
    monkeypatch.setattr(us_earnings, "enrich", lambda stocks, inp: 0)    # Yahoo 단계는 이 시험의 대상이 아니다
    gems_timing._fundamentals({"kr": [{"ticker": "005930.KS"}], "us": []}, {}, {"kr": [], "us": []},
                              datetime.date(2026, 12, 22))
    out, err = capsys.readouterr()
    assert "DART 건너뜀" in out                                  # 경고 줄이 실제로 찍힌 경로인지
    assert FAKE_KEY not in out + err


def test_non_zip_answer_keeps_key_hint_without_key(monkeypatch):
    # 본문이 요청 주소를 되돌려 주는 경우. 키는 89번째 글자부터라 앞 120자만 자르면 키 앞 32자가 남는다
    body = "x" * 60 + "/api/corpCode.xml?crtfc_key=" + FAKE_KEY + " not found"
    _answer(monkeypatch, body.encode("utf-8"), "text/html")
    with pytest.raises(RuntimeError) as ei:
        dart.load_corp_map(FAKE_KEY)
    assert "키 확인" in str(ei.value)
    assert FAKE_KEY[:8] not in str(ei.value)                     # 잘린 키 조각도 남지 않는다


def test_zip_answer_maps_stock_code_to_corp_code(monkeypatch):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("CORPCODE.xml", "<result><list><corp_code>00126380</corp_code><stock_code>005930</stock_code></list>"
                                   "<list><corp_code>99999999</corp_code><stock_code> </stock_code></list></result>")
    _answer(monkeypatch, buf.getvalue(), "application/x-msdownload")
    assert dart.load_corp_map(FAKE_KEY) == {"005930": "00126380"}
