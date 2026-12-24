#!/usr/bin/env python3
"""점수 엔진(engine.py) 시험. 네트워크·비밀 없음, 저장소의 scores.json·candles.json·inputs.csv 는 읽지도 쓰지도 않는다.

  python -m unittest discover -s tools/dev/tests -p "test_dev_engine.py" -v

격리 (점수 엔진 수정 계획서 1장 '테스트 격리')
- engine 을 먼저 import 한 뒤 setUpModule 에서 소켓 연결·getaddrinfo 를 막고 time.sleep 을 바꿔치기한다.
  engine.time 은 time 모듈 그 자체라 dart·us_earnings·foreign_flow 의 재시도 대기도 함께 멈춘다. tearDownModule 에서 되돌린다.
  가짜 응답이 빠지면 재시도 대기가 쌓여 CI 10분 한도를 넘길 수 있다. 야후·네이버·DART 응답은 시험이 가짜로 넣는다.
  막는 곳을 더하면 HarnessTest 의 바꿔치기 확인 목록에도 더한다.
- engine 모듈 전역(ENGINE_GLOBALS)은 시험마다 addCleanup 으로 되돌린다(다시 묶기·제자리 변경 둘 다).
  새로 생기는 전역(HISTORY_SHORT·INDEX_DIAG·지수 저장소 등)은 ENGINE_GLOBALS 에 이름만 더한다. 값이 None 이어도 된다
  ('아직 안 읽음' 표지는 빈 dict 와 다르게 None 으로 둔다 — 되돌릴 때도 None 그대로).
  foreign_flow 모듈의 기록(FLOW_GLOBALS — 네이버 일 거래량)도 같은 방식으로 되돌린다.
- scores.json 을 읽는 함수(READS_SCORES)는 setUp 에서 '불리면 예외'로 바꾼다. 해시 검사는 쓰기만 잡고 읽기는 못 잡는다.
  같은 까닭으로 저장소 inputs.csv 를 읽는 load_inputs 호출도 막는다(임시 파일 경로는 그대로 읽는다).
- engine.main() 은 부르지 않는다. main 은 현재 폴더의 scores.json·candles.json·inputs.csv 를 읽고 쓰는데,
  smoke·CI 는 저장소 루트에서 돈다. 꼭 필요하면 그 시험에서 TemporaryDirectory 로 chdir 하고 addCleanup 으로 돌아온다.
  격리 자체 시험(HarnessTest)도 '불리면 예외' 대역만 부르고, 그 전에 진짜 main(_REAL_MAIN)이 아닌지 확인한다.
- DART_API_KEY 는 시험마다 환경에서 뺀다(값을 읽거나 출력하지 않는다).
  os.environ 이나 거기서 읽은 값을 assert 인자로 넘기지 않는다 — 실패 메시지에 환경 전체가 찍힌다.
- setUpModule 에서 저장소 scores.json·candles.json·inputs.csv 의 해시를 재고, tearDownModule 에서 그대로인지 확인한다.
"""
import ast
import contextlib
import copy
import datetime
import importlib.util
import inspect
import io
import itertools
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

import _devpath  # noqa: F401
import devlib

if str(devlib.REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(devlib.REPO_ROOT))
import engine  # noqa: E402  소켓을 막기 전에 먼저 import 한다
import foreign_flow  # noqa: E402  8번: 외국인 수급 수집(가짜 네이버 응답으로 돌린다)
import us_earnings  # noqa: E402  8번: 야후 실적 폴백(가짜 야후 재무 응답으로 돌린다)
import dart  # noqa: E402  4번: DART 영업이익(가짜 DART 응답으로 돌린다 — 진짜 키는 쓰지 않는다)
import fund_rules  # noqa: E402  4번: 실적 기간 종료일·다음 보고서 기한·낡음(공용 규칙)
import gems_timing as gt  # noqa: E402  4번: 발굴 탭 흐름(gt.run·gt._fundamentals)을 그대로 부른다(발굴 파일은 고치지 않는다)
import healthcheck  # noqa: E402  4번: health.warnings 출력(임시 파일로 돌린다)

import lint_copy  # noqa: E402
from screener import copy_guard  # noqa: E402

PROTECTED = ("scores.json", "candles.json", "inputs.csv")
ENGINE_GLOBALS = ("CONFIRMED", "INPUT_ISSUES", "HISTORY_SHORT", "INDEX_DIAG", "INDEX_STORE", "INDEX_CHARTS")   # 시험마다 되돌릴 전역
FLOW_GLOBALS = ("DAY_VOLUMES",)                    # 6번: foreign_flow 의 모듈 기록(네이버 일 거래량)도 시험마다 되돌린다
READS_SCORES = ("_load_json", "main")              # 불리면 예외: scores.json·candles.json 을 읽는 함수
_REAL_MAIN = engine.main                           # import 때의 진짜 main. 부르지 않고, 막기가 빠졌는지 볼 때만 쓴다
_REAL_LOAD_JSON = engine._load_json                # 1번 발굴 경로 시험만 임시 폴더에서 다시 쓴다
_MODULE_PATCHES = []
_REPO_HASHES = {}


def _repo_hashes() -> dict:
    out = {}
    for name in PROTECTED:
        p = devlib.REPO_ROOT / name
        out[name] = devlib.sha256_hex(p.read_bytes()) if p.is_file() else None
    return out


def _no_network(*_args, **_kwargs):
    raise OSError("test_dev_engine: 네트워크 차단 — 야후·네이버·DART 응답은 시험이 가짜로 넣는다")


def _no_sleep(*_args, **_kwargs):
    return None


def setUpModule():
    _REPO_HASHES.clear()
    _REPO_HASHES.update(_repo_hashes())
    targets = ((socket.socket, "connect", _no_network), (socket.socket, "connect_ex", _no_network),
               (socket, "create_connection", _no_network), (socket, "getaddrinfo", _no_network),
               (engine.time, "sleep", _no_sleep))
    try:
        for target, attr, new in targets:
            p = mock.patch.object(target, attr, new)
            p.start()
            _MODULE_PATCHES.append(p)
    except Exception:
        tearDownModule()
        raise


def tearDownModule():
    while _MODULE_PATCHES:
        _MODULE_PATCHES.pop().stop()
    after = _repo_hashes()
    changed = [n for n in PROTECTED if after.get(n) != _REPO_HASHES.get(n)]
    if changed:
        raise AssertionError(f"test_dev_engine: 저장소 데이터 파일이 바뀌었다: {changed}")


def _restore_global(name, obj, snapshot, module=engine):
    """시험 전 값으로 되돌린다. 원래 객체로 다시 묶고(다시 묶기 대비) 내용도 되돌린다(제자리 변경 대비)."""
    if isinstance(obj, dict):
        obj.clear()
        obj.update(snapshot)
    elif isinstance(obj, (list, set)):
        obj.clear()
        (obj.extend if isinstance(obj, list) else obj.update)(snapshot)
    setattr(module, name, obj)


def _forbidden(name):
    def call(*_args, **_kwargs):
        raise AssertionError(f"test_dev_engine: engine.{name}() 호출 금지 — 저장소 파일을 읽는다. 시험이 값을 직접 넣을 것")
    return call


def _guarded_load_inputs(orig):
    repo_csv = (devlib.REPO_ROOT / "inputs.csv").resolve()

    def load_inputs(path="inputs.csv", today=None):
        if Path(path).resolve() == repo_csv:
            raise AssertionError("test_dev_engine: 저장소 inputs.csv 를 읽으려 했다 — 값을 직접 넣거나 임시 파일 경로를 넘길 것")
        return orig(path, today)
    return load_inputs


_UNKNOWN_URLS = []                                 # 가짜 응답이 없던 요청(시험이 끝날 때 EngineCase 가 본다)


def _unknown_url(url):
    """가짜 대역이 모르는 주소를 받았다. engine 의 except 가 이 예외를 삼켜도 시험이 실패하도록 주소를 적어 둔다."""
    _UNKNOWN_URLS.append(url)
    raise AssertionError(f"test_dev_engine: 가짜 응답이 없는 요청: {url}")


class EngineCase(unittest.TestCase):
    """engine 시험의 공통 격리. 하위 클래스가 setUp 을 덮으면 super().setUp() 을 먼저 부른다."""

    def run(self, result=None):
        # 엔진은 '::error::'·'::warning::' 로 시작하는 줄을 찍고, GitHub Actions 는 통과한 단계의 그런 줄도 실행 주석으로
        # 올린다. 그래서 unittest 의 -b 와 같이 시험 중 출력을 받아 두고, 실패한 시험의 출력만 보이게 한다.
        if result is None or getattr(result, "buffer", False):
            return super().run(result)
        result.buffer = True
        try:
            return super().run(result)
        finally:
            result.buffer = False

    def setUp(self):
        super().setUp()
        self.addCleanup(self._no_unknown_urls, len(_UNKNOWN_URLS))
        for name in ENGINE_GLOBALS:
            if hasattr(engine, name):
                obj = getattr(engine, name)
                self.addCleanup(_restore_global, name, obj, copy.deepcopy(obj))
        for name in FLOW_GLOBALS:
            if hasattr(foreign_flow, name):
                obj = getattr(foreign_flow, name)
                self.addCleanup(_restore_global, name, obj, copy.deepcopy(obj), foreign_flow)
        for name in READS_SCORES:
            self.patch(engine, name, _forbidden(name))
        self.patch(engine, "load_inputs", _guarded_load_inputs(engine.load_inputs))
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("DART_API_KEY", None)

    def patch(self, target, attr, new):
        p = mock.patch.object(target, attr, new)
        p.start()
        self.addCleanup(p.stop)
        return new

    def _no_unknown_urls(self, start):
        seen = sorted(set(_UNKNOWN_URLS[start:]))
        del _UNKNOWN_URLS[start:]
        self.assertEqual(seen, [], "가짜 응답이 없는 요청이 있었다")


# ── 가짜 야후 일봉 ───────────────────────────────────────────────────────────
D_LAST = datetime.date(2026, 12, 15)          # 마지막 확정 세션(화요일)


def sessions(n, last=D_LAST):
    """last 까지의 평일 n개(오래된 순)."""
    out, d = [], last
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= datetime.timedelta(days=1)
    return out[::-1]


def close_ts(d):
    """그날 한국 장 마감(15:30 KST = 06:30 UTC) 시각. 미국 시간대로도 같은 날짜다."""
    return int(datetime.datetime(d.year, d.month, d.day, 6, 30, tzinfo=datetime.timezone.utc).timestamp())


def yahoo_chart(closes, last_vol=1_500_000, dip=None, lows=None):
    """야후 chart API 응답 모양. 고가·저가는 종가 ±1%, 거래량은 평소 100만에 마지막 날만 last_vol.
    dip=(위치, 저가)는 그 봉의 저가만 낮춘다(손절폭을 넓히는 데 쓴다).
    lows={위치: 저가}는 그 봉들의 저가를 바꾼다(None 은 저가 없는 봉, 0 은 엔진이 OHLC 를 버리는 봉)."""
    low = [round(c * 0.99, 4) for c in closes]
    if dip is not None:
        low[dip[0]] = dip[1]
    for i, v in (lows or {}).items():
        low[i] = v
    quote = {"open": list(closes), "high": [round(c * 1.01, 4) for c in closes], "low": low,
             "close": list(closes), "volume": [1_000_000] * (len(closes) - 1) + [last_vol]}
    return {"chart": {"result": [{"meta": {"shortName": "TEST"},
                                  "timestamp": [close_ts(d) for d in sessions(len(closes))],
                                  "indicators": {"quote": [quote]}}]}}


class _Resp:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        if isinstance(self._payload, BaseException):     # 예외를 등록한 주소: 야후 오류·시간 초과 대역
            raise self._payload
        return copy.deepcopy(self._payload)


class FakeHTTP:
    """requests.get 대신 넣는 가짜. 등록한 주소만 답하고 모르는 주소는 시험 실패로 알린다."""

    def __init__(self, routes):
        self.routes = dict(routes)
        self.urls = []

    def get(self, url, headers=None, timeout=None, **_kwargs):
        self.urls.append(url)
        if url not in self.routes:
            _unknown_url(url)
        return _Resp(self.routes[url])


# 100 → 60 으로 빠진 반년(52주 고점 대비 약 40% 아래 — 유형 B 후보). 끝 6봉(5봉 전 종가 … 오늘 종가)으로 회복 조합을 정한다.
BASE = [round(100 - i * 40 / 119, 4) for i in range(120)]
TAILS = {
    0: [62, 61, 60, 59.5, 60.5, 60.2],    # 종가 ≤ 5일선, 5일 등락 < 0
    1: [63, 60, 59, 58.5, 58.8, 60.5],    # 종가 > 5일선만
    2: [58, 62, 63, 62.5, 61, 59],        # 5일 등락 > 0만
    3: [58, 58.5, 59, 59.5, 60, 61],      # 둘 다
}
DIP = len(BASE) + 6 - 15                   # 최근 20봉 안(15봉 전)
UPTREND = [round(50 + i * 0.3, 4) for i in range(126)]   # 꾸준한 상승(유형 A)

# 2번 저점 이탈일 입력. 저가는 따로 정하지 않으면 종가 × 0.99 라서 오늘 저가가 늘 새 20봉 최저가 된다.
BREAK_TAIL = [62, 61, 60, 59.5, 59, 57]   # 오늘 종가 57 < 직전 20봉 저가 최저 58.41(59 × 0.99), 오늘 저가 56.43
DECLINE = [round(110 - i * 10 / 119, 4) for i in range(120)] + [100.5, 100.2, 100.0, 99.8, 99.6, 98.0]   # 완만한 하락(검토제외)
BOX = ([round(80 + i * 38 / 59, 4) for i in range(60)] + [round(118 - i * 14 / 39, 4) for i in range(40)]
       + [101.5, 102.5, 101.8, 102.9, 101.2, 102.2, 103.0, 101.6, 102.4, 101.9, 102.7, 101.4, 102.1,
          102.8, 101.3, 102.6, 101.7, 102.3, 101.1, 102.0, 102.5, 101.5, 102.2, 101.8, 102.0, 98.9])   # 박스권 끝 이탈(유형 C)
RANGE_UP = ([round(50 + i * 0.5, 4) for i in range(101)]
            + [100.5, 100.0, 100.8, 100.2, 100.6, 100.1, 100.9, 100.3, 100.7, 100.4, 100.5, 100.2, 100.8,
               100.0, 100.6, 100.3, 100.9, 100.1, 100.7, 100.4, 100.5, 100.2, 100.6, 100.3, 100.4, 98.5])   # 상승 뒤 횡보 끝 이탈(유형 A)

# 이름: (티커, 시장, 종가, build 인자). 한국 B 조합 0~3, 손절폭과대·점수 미달, 미국 B, 한국 A.
CASES = {
    "kr0": ("000001.KS", "kr", BASE + TAILS[0], {}),
    "kr1": ("000002.KS", "kr", BASE + TAILS[1], {}),
    "kr2": ("000003.KS", "kr", BASE + TAILS[2], {}),
    "kr3": ("000004.KS", "kr", BASE + TAILS[3], {}),
    "kr3_risk": ("000005.KS", "kr", BASE + TAILS[3], {"dip": (DIP, 50.0)}),
    "kr3_below": ("000006.KS", "kr", BASE + TAILS[3], {"yoy": -30.0, "flow": "sell", "last_vol": 800_000}),
    "us2": ("TSTB", "us", BASE + TAILS[2], {"flow": "neutral"}),
    "us3_risk": ("TSTC", "us", BASE + TAILS[3], {"flow": "neutral", "dip": (DIP, 45.0)}),
    "krA": ("000007.KS", "kr", UPTREND, {}),
    # 2번 저점 이탈일: 한국·미국 B, 검토제외, C(오늘 저가가 종가보다 2% 넘게 아래), A, 실적 없는 B(데이터대기)
    "krB_break": ("000011.KS", "kr", BASE + BREAK_TAIL, {}),
    "usB_break": ("TSTD", "us", BASE + BREAK_TAIL, {"flow": "neutral"}),
    "krX_break": ("000012.KS", "kr", DECLINE, {}),
    "krC_break": ("000013.KS", "kr", BOX, {"lows": {len(BOX) - 1: 96.5}, "last_vol": 1_000_000}),
    "krA_break": ("000014.KS", "kr", RANGE_UP, {}),
    "krB_break_pending": ("000015.KS", "kr", BASE + BREAK_TAIL, {"yoy": None}),
}

# 5번 수정 전 엔진(origin/main 387b0da)이 위 입력에 낸 점수·게이트. 5번은 이 값을 바꾸지 않는다.
# (유형, 총점, gate_v3_0, gate, gate_v2_9, 표시명, 회복점수, 옛 회복 개수, 옛 회복 신호 이름)
UNCHANGED = {
    "kr0": ("B", 66, "below", "below", "below", "대기", 0, 0, []),
    "kr1": ("B", 59, "watch", "below", "watch", "회복초기", 8, 1, ["종가>5일선"]),
    "kr2": ("B", 84, "ok", "ok", "ok", "기준충족", 18, 2, ["5일선 상향전환", "5일수익률>0"]),
    "kr3": ("B", 89, "ok", "ok", "ok", "기준충족", 25, 3, ["종가>5일선", "5일선 상향전환", "5일수익률>0"]),
    "kr3_risk": ("B", 80, "risk", "below", "risk", "손절폭과대", 25, 3, ["종가>5일선", "5일선 상향전환", "5일수익률>0"]),
    "kr3_below": ("B", 63, "below", "below", "below", "대기", 25, 3, ["종가>5일선", "5일선 상향전환", "5일수익률>0"]),
    "us2": ("B", 82, "ok", "ok", "ok", "기준충족", 18, 2, ["5일선 상향전환", "5일수익률>0"]),
    "us3_risk": ("B", 78, "risk", "below", "risk", "손절폭과대", 25, 3, ["종가>5일선", "5일선 상향전환", "5일수익률>0"]),
    "krA": ("A", 86, "ok", "ok", "ok", "기준충족", None, 3, ["종가>5일선", "5일선 상향전환", "5일수익률>0"]),
}

# 5번(결정 D 기본안) 새 필드: 충족한 실제 조건 이름과 개수
CONDITIONS = {
    "kr0": [], "kr1": ["종가>5일선"], "kr2": ["5일 등락률>0"], "kr3": ["종가>5일선", "5일 등락률>0"],
    "kr3_risk": ["종가>5일선", "5일 등락률>0"], "kr3_below": ["종가>5일선", "5일 등락률>0"],
    "us2": ["5일 등락률>0"], "us3_risk": ["종가>5일선", "5일 등락률>0"], "krA": ["종가>5일선", "5일 등락률>0"],
}

# B 사유(gate_reason): 개수·분수 없이(계획서 5번 표). 손절폭과대·점수 미달 문구는 그대로다.
REASONS = {
    "kr0": "회복 조건 미충족 — 아직 하락 중",
    "kr1": "회복 조건 중 종가>5일선만 충족 — 회복초기, 기준충족 보류",
    "kr2": "B유형 회복확인(5일 등락률>0)·점수(84)·손절폭 조건 충족",
    "kr3": "B유형 회복확인(5일 등락률>0)·점수(89)·손절폭 조건 충족",
    "kr3_risk": "회복은 확인됐으나 손절폭 18.03%가 10% 초과",
    "kr3_below": "B유형 기준점수(70) 미달 (현재 63)",
    "us2": "B유형 회복확인(5일 등락률>0)·점수(82)·손절폭 조건 충족",
    "us3_risk": "회복은 확인됐으나 손절폭 26.23%가 15% 초과",
}
PUSH_REASON_MAX = 60                       # tools/push_alerts.py 가 사유를 60자로 자른다
BROKE_LOW_SUFFIX = " · 최근 20일 저점 이탈"   # 2번(저점 이탈)이 회복 0개·대기 사유 끝에 붙일 접미사

# 화면(index.html) 문구 — 계획서 5번의 문구 그대로
HELP_LINE = "회복확인: 종가>5일선만 8점, 5일 등락률>0만 18점, 둘 다 25점 · 기준충족은 5일 등락률>0 필요"
RULE_B = "유형 B: 5일 등락률>0에 한국 70점·손절폭 10% 이내, 미국 65점·손절폭 15% 이내(v3.1부터 시장별 기준)."
RULE_WAIT = "회복 조건 미충족은 대기, 종가>5일선만이면 회복초기(상한 59점)."
DETAIL_EXAMPLE = "회복 조건: 종가>5일선 ✓ · 5일 등락률>0 ✗"
OLD_SCREEN_TEXTS = ("회복신호 2개 이상", "회복신호 0개는 대기", "(v3.1 — 시장별 기준)", "/3 · 손절")
SCREENS = ("index.html", "capacitor-app/www/index.html")

# ── 2번 20일 저점 이탈 (결정 A 기본안) ──────────────────────────────────────────
# 수정 전 엔진(5번 커밋까지)이 위 이탈일 입력에 낸 값. 손절폭(stop_loss_pct·recent_low_20d·stop_loss_gate·
# stop_loss_reason)과 C 박스 지표는 정의를 바꾸지 않으므로 2번 뒤에도 같아야 한다. 손절점수가 없는 유형은 None.
_BREAK_KEYS = ("type_v3_0", "total", "gate_v3_0", "gate", "gate_v2_9", "display_label", "gate_reason", "stop_loss_score",
               "raw_total_before_exclude", "exclude_reason_code", "exclude_reason", "c_gate_reason",
               "stop_loss_pct", "recent_low_20d", "stop_loss_gate", "stop_loss_reason",
               "range20_pct", "box_position_pct", "near_box_top")
BREAK_BEFORE = {n: dict(zip(_BREAK_KEYS, v)) for n, v in {
    "krB_break": ("B", 66, "below", "below", "below", "대기", "회복 조건 미충족 — 아직 하락 중", 10, None, None, None, None,
                  1.0, 56.43, "good", "손절폭 1.0% (양호)", 15.05, 6.6, False),
    "usB_break": ("B", 64, "below", "below", "below", "대기", "회복 조건 미충족 — 아직 하락 중", 10, None, None, None, None,
                  1.0, 56.43, "good", "손절폭 1.0% (양호)", 15.05, 6.6, False),
    "krX_break": ("EXCLUDE", 0, "exclude", "below", "none", "검토제외", "A/B/C 조건 모두 불충족", None, 59,
                  "NO_STRATEGY_MATCH", "A/B/C 조건 모두 불충족", None, 1.0, 97.02, "good", "손절폭 1.0% (양호)", 5.18, 19.3, True),
    "krC_break": ("C", 80, "breakout_watch", "below", "none", "돌파대기", "C유형 박스권 상단 접근 — 돌파 확인 대기", None, None,
                  None, None, "C유형 박스권 상단 접근 — 돌파 확인 대기", 2.43, 96.5, "good", "손절폭 2.43% (양호)", 7.61, 31.9, True),
    "krA_break": ("A", 76, "ok", "ok", "ok", "기준충족", "A유형 추세·점수(76) 기준 충족", None, None, None, None, None,
                  0.99, 97.52, "good", "손절폭 0.99% (양호)", 4.46, 22.3, True),
    "krB_break_pending": ("B", None, "pending", "pending", "pending", "데이터대기", "영업이익 YoY 데이터 없음", 10, None, None,
                          None, None, 1.0, 56.43, "good", "손절폭 1.0% (양호)", 15.05, 6.6, False),
}.items()}
# 2번 뒤 바뀌는 값만(계획서 2번 '바꿀 곳'·'결과 변화', 8장 결정 A). 나머지는 BREAK_BEFORE 그대로여야 한다.
WAIT_REASON = REASONS["kr0"]                             # 이탈일 B 는 늘 회복 0개·대기 — 사유가 하나로 정해져 있다
BREAK_CHANGES = {
    "krB_break": {"total": 56, "stop_loss_score": 0, "gate_reason": WAIT_REASON + BROKE_LOW_SUFFIX},   # 손절거리 10 → 0점
    "usB_break": {"total": 54, "stop_loss_score": 0, "gate_reason": WAIT_REASON + BROKE_LOW_SUFFIX},
    "krX_break": {"raw_total_before_exclude": 49, "exclude_reason_code": "BROKEN_LOW",                 # B 공식 원점수도 손절 0점
                  "exclude_reason": "최근 20일 저점 이탈", "gate_reason": "최근 20일 저점 이탈"},
    "krC_break": {"gate_v3_0": "risk", "gate_v2_9": "risk", "display_label": "위험주의",                # 돌파대기 → 위험주의
                  "gate_reason": "C유형 후보였으나 최근 20일 저점 이탈", "c_gate_reason": "C유형 후보였으나 최근 20일 저점 이탈"},
    "krA_break": {},                                     # A 게이트는 저점을 보지 않는다 — 그대로
    "krB_break_pending": {"stop_loss_score": 0},         # 총점이 없는 데이터대기: 사유 '영업이익 YoY 데이터 없음' 그대로(0점을 보일 점수가 없다)
}
# 화면(index.html) 문구 — 계획서 2번의 문구 그대로
BREAK_SUMMARY = "유형B · 20일 저점 이탈 · 회복 0/2"                                  # 이탈일 B 행 요약 줄(손절 값 없음)
BREAK_SUMMARY_JS = "`유형B · 20일 저점 이탈 · 회복 ${recCount(x)}/2`"
BREAK_DETAIL = "저점 이탈"                                                            # 상세 손절 칸(0/10) 옆
BREAK_HELP = "20일 저점 이탈일(직전 20거래일 가장 낮은 저가보다 낮게 마감한 날)은 손절거리 0점"
B_SCORE_LINE = "손절거리 10 = 100점"                                                  # 도움말 유형 B 배점 줄의 끝


def spec_prior_low(payload):
    """계획서 2번 정의 그대로 센 값: 오늘을 뺀 직전 20봉 저가의 최저(반올림 전).
    저가가 없는 봉(0 이하 값이 있어 엔진이 시·고·저를 버리는 봉 포함)은 종가를 쓴다."""
    q = payload["chart"]["result"][0]["indicators"]["quote"][0]
    vals = []
    for o, h, lo, c in list(zip(q["open"], q["high"], q["low"], q["close"]))[-21:-1]:
        dropped = lo is None or any(x is not None and x <= 0 for x in (o, h, lo))
        vals.append(c if dropped else lo)
    return min(vals)


def case_payload(name):
    _sym, _market, closes, kw = CASES[name]
    kw = {k: v for k, v in kw.items() if k not in ("yoy", "flow")}
    return yahoo_chart(closes, **kw)


class EngineRowCase(EngineCase):
    """가짜 야후 응답으로 build_row 를 돌린다."""

    def build(self, name):
        sym, market, closes, kw = CASES[name]
        kw = dict(kw)
        yoy, flow = kw.pop("yoy", 45.0), kw.pop("flow", "buy")
        http = FakeHTTP({engine.YF.format(sym=sym): yahoo_chart(closes, **kw)})
        self.patch(engine.requests, "get", http.get)
        engine.CONFIRMED = {"kr": D_LAST, "us": D_LAST}
        fund = ({"fund_source": "dart", "fund_as_of": "2026-12-14", "fund_period": "2026 3분기보고서"} if market == "kr"
                else {"fund_source": "yahoo", "fund_as_of": "2026-12-14", "fund_period": "2026-09-30 분기 영업이익"})
        inp = {sym: {"op_profit_yoy": yoy, "foreign_flow": flow, **fund}}
        row = engine.build_row({"rank": 1, "name": "시험", "ticker": sym}, market, 1450.0, inp, None, None)
        self.assertIsNotNone(row, name)
        self.assertEqual(http.urls, [engine.YF.format(sym=sym)])
        return row


class HarnessTest(EngineCase):
    """격리 장치 자체의 시험."""

    def test_engine_prints_stay_out_of_the_ci_log(self):
        # 엔진은 '::error::'·'::warning::' 로 시작하는 줄을 찍는다. GitHub Actions 는 통과한 단계에서도 그 줄을
        # 실행 주석으로 올리므로, 시험 중 표준 출력은 진짜 로그로 바로 나가면 안 된다.
        self.assertIsNot(sys.stdout, sys.__stdout__, "EngineCase 가 시험 중 표준 출력을 받아 두지 않는다")

    def test_network_and_sleep_are_replaced(self):
        # 바꿔치기 자체를 먼저 본다(빠졌으면 실제 연결·조회 전에 여기서 실패한다).
        # 닫힌 로컬 포트의 ConnectionRefusedError, 오프라인의 gaierror 도 OSError 라서
        # assertRaises(OSError) 만으로는 바꿔치기가 빠져도 통과한다.
        entry = {"socket.socket.connect": socket.socket.connect,
                 "socket.socket.connect_ex": socket.socket.connect_ex,
                 "socket.create_connection": socket.create_connection,
                 "socket.getaddrinfo": socket.getaddrinfo}
        self.assertEqual([n for n, f in entry.items() if f is not _no_network], [])
        self.assertIs(engine.time.sleep, _no_sleep)
        # 부르는 쪽에는 시험 장치 자신의 오류가 보인다
        with self.assertRaisesRegex(OSError, "네트워크 차단"):
            socket.getaddrinfo("query1.finance.yahoo.com", 443)
        with self.assertRaisesRegex(OSError, "네트워크 차단"):
            socket.create_connection(("127.0.0.1", 9))
        s = socket.socket()
        try:
            with self.assertRaisesRegex(OSError, "네트워크 차단"):
                s.connect(("127.0.0.1", 9))
            with self.assertRaisesRegex(OSError, "네트워크 차단"):
                s.connect_ex(("127.0.0.1", 9))
        finally:
            s.close()

    def test_repo_file_readers_raise(self):
        with self.assertRaises(AssertionError):
            engine._load_json("scores.json")
        # 진짜 main 은 저장소 scores.json·candles.json 을 덮어쓴다. 막기가 빠졌으면 부르기 전에 실패한다.
        stub = engine.main
        self.assertIsNot(stub, _REAL_MAIN, "engine.main 막기가 빠졌다 — 진짜 main 은 부르지 않는다")
        with self.assertRaises(AssertionError):
            stub()
        with self.assertRaises(AssertionError):
            engine.load_inputs(str(devlib.REPO_ROOT / "inputs.csv"))
        # assertNotIn(…, os.environ) 은 실패하면 환경 전체(다른 비밀 값 포함)를 찍는다. 있는지만 본다.
        self.assertFalse("DART_API_KEY" in os.environ, "DART_API_KEY 가 시험 환경에 남아 있다(값은 찍지 않음)")

    def test_swallowed_unknown_url_still_fails_the_test(self):
        # engine 은 요청 오류를 except 로 삼키는 곳이 많다. 가짜 응답이 빠진 시험이 '수집 실패' 갈래를 타고 통과하면 안 된다.
        class Swallows(EngineCase):
            def runTest(self):
                for fake in (FakeHTTP({}), FakeFlowHTTP({}), FakeFundHTTP()):
                    with contextlib.suppress(Exception):
                        fake.get(f"https://example.invalid/{type(fake).__name__}")

        result = unittest.TestResult()
        Swallows().run(result)
        self.assertEqual((result.testsRun, len(result.failures), result.errors), (1, 1, []))
        for name in ("FakeHTTP", "FakeFlowHTTP", "FakeFundHTTP"):
            self.assertIn(f"https://example.invalid/{name}", result.failures[0][1])

    def test_engine_globals_are_restored(self):
        before = {n: copy.deepcopy(getattr(engine, n)) for n in ENGINE_GLOBALS}
        ids = {n: id(getattr(engine, n)) for n in ENGINE_GLOBALS}
        engine.CONFIRMED["kr"] = D_LAST                  # 제자리 변경
        engine.INPUT_ISSUES.append("시험")
        engine.HISTORY_SHORT["000001.KS"] = {"bars": 3}
        engine.INDEX_DIAG["kr"] = {"reason": "시험"}
        engine.INDEX_STORE = {"^KS11": {}}               # None(아직 안 읽음) → 다시 None 으로
        engine.INDEX_CHARTS = {}
        engine.CONFIRMED = {"us": D_LAST}                # 다시 묶기
        engine.INPUT_ISSUES = ["다시 묶은 값"]
        engine.HISTORY_SHORT = {"다시 묶은 값": {}}
        self.doCleanups()
        for n in ENGINE_GLOBALS:
            self.assertEqual(getattr(engine, n), before[n], n)
            self.assertEqual(id(getattr(engine, n)), ids[n], n)

    def test_flow_records_are_restored(self):
        missing = [n for n in FLOW_GLOBALS if not hasattr(foreign_flow, n)]
        self.assertEqual(missing, [], "foreign_flow 에 네이버 거래량 기록이 없다(계획서 6번)")
        before = {n: copy.deepcopy(getattr(foreign_flow, n)) for n in FLOW_GLOBALS}
        ids = {n: id(getattr(foreign_flow, n)) for n in FLOW_GLOBALS}
        foreign_flow.DAY_VOLUMES["999999"] = {"2026-12-15": 1}       # 제자리 변경
        foreign_flow.DAY_VOLUMES = {"다시 묶은 값": {}}              # 다시 묶기
        self.doCleanups()
        for n in FLOW_GLOBALS:
            self.assertEqual((getattr(foreign_flow, n), id(getattr(foreign_flow, n))), (before[n], ids[n]), n)


class RecoveryConditionsTest(EngineRowCase):
    """5번 회복 신호 중복 — 결정 D 기본안: 점수·게이트 그대로, 화면에 실제 조건 2개."""

    def test_new_fields_for_four_combinations(self):
        for name, want in CONDITIONS.items():
            with self.subTest(name=name):
                row = self.build(name)
                self.assertEqual([k for k in ("recovery_conditions", "recovery_condition_count") if k not in row], [])
                self.assertEqual(row["recovery_conditions"], want)
                self.assertEqual(row["recovery_condition_count"], len(want))
                self.assertIsInstance(row["recovery_condition_count"], int)

    def test_scores_and_gates_unchanged(self):
        keys = ("type_v3_0", "total", "gate_v3_0", "gate", "gate_v2_9", "display_label", "recovery_score",
                "recovery_signal_count", "recovery_signal_items")
        for name, want in UNCHANGED.items():
            with self.subTest(name=name):
                row = self.build(name)
                self.assertEqual(tuple(row.get(k) for k in keys), want)
                self.assertEqual(row["recovery"], row["recovery_signal_count"])
        self.assertEqual([engine.recovery_score_B(n) for n in range(4)], [0, 8, 18, 25])

    def test_b_gate_reason_texts(self):
        for name, want in REASONS.items():
            with self.subTest(name=name):
                self.assertEqual(self.build(name)["gate_reason"], want)

    def test_new_fields_follow_5day_change_only(self):
        # '5일선 > 직전 5일선'과 '5일 등락률>0'은 수식상 같지만, 새 필드는 5일 등락률 하나로만 판정한다.
        # 두 값이 갈린 h 를 일부러 만들어 넣는다. 점수·게이트는 옛 개수(recovery_signal_count)를 그대로 쓴다.
        sym = "000004.KS"
        self.patch(engine.requests, "get", FakeHTTP({engine.YF.format(sym=sym): yahoo_chart(BASE + TAILS[3])}).get)
        engine.CONFIRMED = {"kr": D_LAST}
        base_h = engine.fetch_history(sym, "kr")            # 가짜 응답으로 만든 진짜 h(조합 3)
        crafted = {
            "ma5 상승·등락 0": ({"ma5": base_h["close"] + 1, "ma5_prev": base_h["close"] + 0.999, "ret5": 0.0},
                             1, ["5일선 상향전환"], []),
            "ma5 하락·등락 +": ({"ma5": base_h["close"] + 1, "ma5_prev": base_h["close"] + 1.001, "ret5": 0.01},
                             1, ["5일수익률>0"], ["5일 등락률>0"]),
        }
        inp = {sym: {"op_profit_yoy": 45.0, "foreign_flow": "buy", "fund_source": "dart",
                     "fund_as_of": "2026-12-14", "fund_period": "2026 3분기보고서"}}
        for label, (over, old_n, old_items, conds) in crafted.items():
            with self.subTest(case=label):
                h = {**base_h, **over}
                self.patch(engine, "fetch_history", lambda s, m, candle_days=120, h=h: h)
                row = engine.build_row({"rank": 1, "name": "시험", "ticker": sym}, "kr", 1450.0, inp, None, None)
                self.assertEqual((row["recovery_signal_count"], row["recovery_signal_items"]), (old_n, old_items))
                self.assertEqual((row["gate_v3_0"], row["recovery_score"]), ("watch", 8))     # 옛 개수로 판정
                self.assertEqual(row.get("recovery_conditions"), conds)
                self.assertEqual(row.get("recovery_condition_count"), len(conds))


class RecoveryReasonRulesTest(EngineCase):
    """B 사유 문구 규칙: 분수·개수 없음, 푸시 60자 이내, 게이트는 그대로(시장별 기준 포함)."""

    B_PARAMS = {"kr": (70, 10), "us": (65, 15)}         # (기준점수, 손절폭 상한) — v3.1 GATE_PARAMS 그대로
    LABELS = {"below": "대기", "watch": "회복초기", "risk": "손절폭과대", "ok": "기준충족"}

    def old_gate(self, market, rec, slp, total):
        cut, slp_max = self.B_PARAMS[market]
        if rec == 0:
            return "below"
        if rec == 1:
            return "watch"
        if slp is not None and slp > slp_max:
            return "risk"
        if total >= cut and slp is not None:
            return "ok"
        return "below"

    def grid(self):
        h = {"close": 61.0, "ma20": 60.0, "ret5": 1.0}
        for market in ("kr", "us"):
            for rec in (0, 1, 2, 3):
                for slp in (None, 0.5, 9.99, 10.0, 14.99, 15.0, 99.99):
                    for total in (0, 59, 64, 65, 69, 70, 99, 100):
                        out = engine.final_gate_v3("B", total, h, {}, rec, slp, False, True, 1.0, market)
                        yield (market, rec, slp, total), out

    def test_reason_rules_over_all_b_branches(self):
        bad_gate, bad_text = [], set()
        for key, (code, label, reason) in self.grid():
            market, rec, slp, total = key
            want = self.old_gate(market, rec, slp, total)
            if (code, label) != (want, self.LABELS[want]):
                bad_gate.append((key, code, label))
            if "/" in reason:
                bad_text.add((reason, "분수"))
            if re.search(r"[0-9]+\s*개", reason) or "신호" in reason:
                bad_text.add((reason, "개수"))
            if len(reason) > PUSH_REASON_MAX:
                bad_text.add((reason, f"{len(reason)}자"))
            if rec == 0:
                expect = REASONS["kr0"]
                if len(reason + BROKE_LOW_SUFFIX) > PUSH_REASON_MAX:
                    bad_text.add((reason, "이탈 접미사를 붙이면 60자 초과"))
            elif rec == 1:
                expect = REASONS["kr1"]
            elif code == "ok":
                expect = f"B유형 회복확인(5일 등락률>0)·점수({total})·손절폭 조건 충족"
            elif code == "risk":                            # 손절폭과대·손절폭 데이터 부족·점수 미달 문구는 그대로
                expect = f"회복은 확인됐으나 손절폭 {slp}%가 {self.B_PARAMS[market][1]}% 초과"
            elif slp is None:
                expect = "손절폭 데이터 부족 — 기준충족 보류"
            else:
                expect = f"B유형 기준점수({self.B_PARAMS[market][0]}) 미달 (현재 {total})"
            if reason != expect:
                bad_text.add((reason, "문구 다름: " + expect))
        self.assertEqual(bad_gate, [])
        self.assertEqual(sorted(bad_text), [])

    def test_new_texts_pass_copy_checks(self):
        reasons = {reason for _, (_, _, reason) in self.grid()}
        texts = sorted(reasons) + [HELP_LINE, RULE_B, RULE_WAIT, DETAIL_EXAMPLE, "종가>5일선", "5일 등락률>0"]
        for t in texts:
            with self.subTest(text=t):
                self.assertEqual(lint_copy.check_text(t), [])
                self.assertEqual(copy_guard.find_words(t), [])
        self.assertNotIn("상승", HELP_LINE)                 # 대칭 경고(상승/하락)를 늘리지 않는다

    def test_screen_texts(self):
        # 웹(index.html)과 앱 사본(npm run html 로 다시 만든 것) 둘 다. 실패 메시지에 HTML 전체를 찍지 않는다.
        help_tail = HELP_LINE.split("회복확인", 1)[1]
        need = ('React.createElement("b", null, "회복확인"), "' + help_tail + '"',   # 도움말 새 줄
                RULE_B, RULE_WAIT,                                                 # 기준충족 설명(2조건 규칙)
                "/2 · 손절",                                                       # 요약 줄 '회복 n/2'
                "회복 조건: 종가>5일선 ", " · 5일 등락률>0 ")                        # 상세 줄
        for rel in SCREENS:
            html = devlib.lf((devlib.REPO_ROOT / rel).read_bytes()).decode("utf-8")
            with self.subTest(screen=rel):
                self.assertEqual([n for n in need if n not in html], [])
                self.assertEqual([o for o in OLD_SCREEN_TEXTS if o in html], [])


def gems_style_history(closes):
    """tests/test_gems_timing.py 의 _hist 와 같은 모양: prior_low_20d 키가 없고 ohlc 는 반올림하지 않은 값."""
    ma = lambda n: sum(closes[-n:]) / n  # noqa: E731
    return {"close": closes[-1], "prev": closes[-2], "chg_pct": (closes[-1] - closes[-2]) / closes[-2] * 100,
            "ma20": ma(20), "ma60": ma(60), "ma5": ma(5), "ma5_prev": sum(closes[-6:-1]) / 5,
            "ret5": (closes[-1] - closes[-6]) / closes[-6] * 100,
            "hi52": max(closes) * 1.01, "lo52": min(closes) * 0.99,
            "vol": 1_300_000, "avg_vol5": 1_000_000, "avg_vol20": 1_000_000,
            "ohlc": [[c, c * 1.01, c * 0.99, c] for c in closes][-120:], "yahoo_name": "", "last_ts": close_ts(D_LAST)}


FLAT = [62.0, 62.5, 61.8, 62.2, 62.6, 61.9, 62.3, 62.1, 62.4, 61.7, 62.0, 62.5, 61.8,
        62.2, 62.6, 61.9, 62.3, 62.1, 62.4, 61.7, 62.0, 62.5, 61.8, 62.2, 62.6]   # 25봉 횡보, 저가(종가 × 0.99) 61.08 이상


class BrokeLowDetectionTest(EngineCase):
    """2번 20일 저점 이탈 검출: 오늘 종가 < 오늘을 뺀 직전 20봉 저가의 최저(반올림 전 값끼리, 같으면 이탈 아님)."""

    SYM = "000021.KS"

    def history(self, closes, lows=None):
        payload = yahoo_chart(closes, lows=lows)
        self.patch(engine.requests, "get", FakeHTTP({engine.YF.format(sym=self.SYM): payload}).get)
        engine.CONFIRMED = {"kr": D_LAST}
        return engine.fetch_history(self.SYM, "kr"), payload

    def test_todays_new_low_with_close_below_prior_20_lows_is_a_break(self):
        # 계획서 2번 시험 1: 오늘 저가가 새 최저가 되면서 종가가 직전 20봉 최저 아래 → 이탈.
        # 수정 전 코드는 오늘 저가를 넣은 20봉 최저(recent_low_20d)와 비교해 거의 늘 놓친다(오늘 저가 ≤ 오늘 종가).
        h, payload = self.history(BASE + BREAK_TAIL)
        prior = spec_prior_low(payload)
        self.assertEqual(prior, 58.41)
        self.assertLess(h["ohlc"][-1][2], h["close"])                  # 오늘 저가 56.43 < 종가 57: 새 20봉 최저
        self.assertLess(h["close"], prior)                              # 종가 57 < 직전 20봉 최저 58.41
        m = engine.box_vol_metrics(h)
        self.assertIs(m["broke_low"], True)
        self.assertEqual(m["recent_low_20d"], 56.43)                    # 오늘을 넣은 20봉 최저(손절폭·C 박스 기준)는 그대로
        self.assertEqual(h.get("prior_low_20d"), prior)                 # 반올림 전 값 그대로

    def test_rounding_boundary_uses_unrounded_values(self):
        # 계획서 2번 시험 2: 종가 = 당일 저가. 수정 전 코드는 2자리로 반올림한 저가와 반올림 전 종가를 비교해서
        # 반올림한 저가가 종가보다 크면 우연히 이탈로 잡았다(NVDA 07-29·JPM 09-30). 반올림 전 값끼리 비교해야 한다.
        cases = {   # 이름: (오늘 종가 = 오늘 저가, 3봉 전 저가 = 직전 20봉 최저, 이탈?)
            "반올림한 저가 > 종가, 직전 최저 = 종가": (59.996, 59.996, False),     # 같으면 이탈 아님(요청서 '<')
            "반올림한 저가 > 종가, 직전 최저 < 종가": (59.996, 59.9958, False),
            "반올림한 저가 < 종가, 직전 최저 > 종가": (60.004, 60.0049, True),     # 반올림하면 같아져 놓치던 이탈
            "반올림과 무관하게 같은 값": (59.5, 59.5, False),
        }
        self.assertGreater(round(59.996, 2), 59.996)                    # 시나리오 확인: 반올림이 종가를 넘는다
        self.assertGreater(round(59.9958, 2), 59.996)
        self.assertLessEqual(round(60.0049, 2), 60.004)                 # 반올림이 종가 아래로 내려온다
        for label, (x, p, want) in cases.items():
            with self.subTest(case=label):
                closes = BASE[:100] + FLAT + [x]
                n = len(closes)
                h, payload = self.history(closes, lows={n - 4: p, n - 1: x})
                self.assertEqual((h["close"], h["ohlc"][-1][2]), (x, round(x, 2)))   # 종가 = 당일 저가(ohlc 는 반올림한 값)
                self.assertEqual(spec_prior_low(payload), p)
                self.assertIs(engine.box_vol_metrics(h)["broke_low"], want)
                self.assertEqual(h.get("prior_low_20d"), p)

    def test_bar_without_low_uses_its_close(self):
        # 저가가 없는 봉(야후 null)과 0 이하 값이 있어 엔진이 시·고·저를 버리는 봉(_bars)은 종가를 저가로 친다.
        # 그런 봉은 ohlc 에서도 빠지므로 직전 20봉은 ohlc 가 아니라 확정 봉 전체에서 센다.
        for today, want in ((60.6, False), (60.4, True)):
            with self.subTest(today=today):
                closes = BASE[:100] + FLAT + [today]
                n = len(closes)
                closes[n - 6] = 60.5                                    # 5봉 전: 저가 없음 → 종가 60.5
                closes[n - 9] = 60.7                                    # 8봉 전: 저가 0 → 시·고·저를 버림 → 종가 60.7
                h, payload = self.history(closes, lows={n - 6: None, n - 9: 0})
                self.assertEqual([c for c in (60.5, 60.7) if c in [b[3] for b in h["ohlc"]]], [])   # 두 봉은 ohlc 에 없다
                self.assertEqual(spec_prior_low(payload), 60.5)
                self.assertIs(engine.box_vol_metrics(h)["broke_low"], want)
                self.assertEqual(h.get("prior_low_20d"), 60.5)

    def test_history_without_prior_low_key_uses_ohlc(self):
        # 발굴 탭 시험의 가짜 히스토리에는 새 키가 없다 → ohlc[-21:-1] 의 저가로 계산한다(계획서 2번, 1장 '발굴 탭과의 호환').
        for tail, want in ((BREAK_TAIL, True), (TAILS[0], False)):
            with self.subTest(tail=tail):
                h = gems_style_history(BASE + tail)
                self.assertNotIn("prior_low_20d", h)
                m = engine.box_vol_metrics(h)
                self.assertEqual(m.get("prior_low_20d"), min(c[2] for c in h["ohlc"][-21:-1]))
                self.assertIs(m["broke_low"], want)

    def test_build_row_with_gems_style_history(self):
        # 발굴 탭처럼 fetch_history 를 바꿔치기한 경로에서도 이탈일 B 는 손절 0점·사유 접미사, 아니면 그대로.
        sym = "000022.KQ"
        inp = {sym: {"op_profit_yoy": 25.0, "foreign_flow": "buy"}}
        for tail, want in ((BREAK_TAIL, True), (TAILS[0], False)):
            with self.subTest(tail=tail):
                h = gems_style_history(BASE + tail)
                self.patch(engine, "fetch_history", lambda s, m, candle_days=120, h=h: h)
                row = engine.build_row({"rank": 1, "name": "시험", "ticker": sym}, "kr", 1450.0, inp, None, None)
                self.assertEqual((row["type_v3_0"], row["gate_v3_0"], row.get("broke_low_20d")), ("B", "below", want))
                if want:
                    self.assertEqual((row["stop_loss_score"], row["gate_reason"]), (0, WAIT_REASON + BROKE_LOW_SUFFIX))
                else:
                    self.assertEqual((row["stop_loss_score"], row["gate_reason"]),
                                     (engine.stop_loss_score_B(row["stop_loss_pct"]), WAIT_REASON))


class BrokeLowRowTest(EngineRowCase):
    """2번 결정 A 기본안: 이탈일 B 는 손절점수 0(EXCLUDE 의 B 공식 원점수도), 사유 끝 접미사, 새 필드.
    손절폭 필드(stop_loss_gate·stop_loss_reason 등)와 C 박스 지표는 그대로다."""

    def check_break(self, name):
        row = self.build(name)
        want = {**BREAK_BEFORE[name], **BREAK_CHANGES[name]}
        self.assertEqual({k: row.get(k) for k in want}, want)
        self.assertIs(row.get("broke_low_20d"), True)
        self.assertEqual(row.get("prior_low_20d"), round(spec_prior_low(case_payload(name)), 2))
        return row

    def test_b_break_day_scores_zero_for_stop_loss(self):
        # 계획서 2번 시험 3: 손절점수 0, broke_low_20d true, 사유 끝 '최근 20일 저점 이탈', 게이트는 대기 그대로,
        # stop_loss_gate·stop_loss_reason 은 손절폭 값 그대로. 총점만 10점 내려간다(손절폭 1.0% → 원래 10점).
        for name in ("krB_break", "usB_break"):
            with self.subTest(name=name):
                row = self.check_break(name)
                self.assertEqual((row["recovery_signal_count"], row["recovery_condition_count"]), (0, 0))
                self.assertEqual(row["total"], BREAK_BEFORE[name]["total"] - engine.stop_loss_score_B(row["stop_loss_pct"]))
                self.assertTrue(row["gate_reason"].endswith("최근 20일 저점 이탈"))

    def test_b_break_reason_fits_push_and_copy_checks(self):
        reason = self.build("krB_break")["gate_reason"]
        self.assertTrue(reason.endswith(BROKE_LOW_SUFFIX))
        self.assertLessEqual(len(reason), PUSH_REASON_MAX)
        self.assertEqual(lint_copy.check_text(reason), [])
        self.assertEqual(copy_guard.find_words(reason), [])

    def test_exclude_break_day_reason_code(self):
        # 계획서 2번 시험 4: EXCLUDE 사유 코드는 BROKEN_LOW. 표시 라벨 '검토제외'와 0점은 그대로,
        # 감사용 raw_total_before_exclude(B 공식)도 손절 0점으로 센다(결정 A).
        self.check_break("krX_break")

    def test_c_break_day_is_risk(self):
        # 계획서 2번 시험 4: C 는 위험주의(게이트 risk). C 총점·박스 지표는 그대로다.
        self.check_break("krC_break")

    def test_a_break_day_unchanged(self):
        # 계획서 2번 '결과 변화': A 게이트는 저점을 보지 않으므로 변화가 없다(새 필드만 붙는다).
        self.check_break("krA_break")

    def test_pending_b_break_day_keeps_pending_reason(self):
        # 실적이 없어 총점이 없는 B(데이터대기)는 0점의 이유를 보일 점수가 없다 — 사유는 '영업이익 YoY 데이터 없음' 그대로.
        row = self.check_break("krB_break_pending")
        self.assertIsNone(row["total"])

    def test_break_day_b_with_recovery_quirk_still_zero(self):
        # 이탈일 B 는 수식상 늘 회복 0개다(종가 < 직전 20봉 최저 ≤ 그 봉들의 종가 → 종가 < 5일선, 5일 등락 < 0).
        # 저가 > 종가 같은 비정상 봉으로 회복 조건이 잡혀도 손절 0점·접미사는 이탈 여부만으로 정한다.
        sym = "000016.KS"
        self.patch(engine.requests, "get", FakeHTTP({engine.YF.format(sym=sym): yahoo_chart(BASE + TAILS[3])}).get)
        engine.CONFIRMED = {"kr": D_LAST}
        h = {**engine.fetch_history(sym, "kr")}
        h["prior_low_20d"] = h["close"] + 0.01                          # 오늘 종가가 직전 20봉 최저 아래인 것처럼
        self.patch(engine, "fetch_history", lambda s, m, candle_days=120: h)
        inp = {sym: {"op_profit_yoy": 45.0, "foreign_flow": "buy"}}
        row = engine.build_row({"rank": 1, "name": "시험", "ticker": sym}, "kr", 1450.0, inp, None, None)
        self.assertEqual((row["recovery_signal_count"], row.get("broke_low_20d"), row["stop_loss_score"]), (3, True, 0))
        self.assertEqual(row["total"], UNCHANGED["kr3"][1] - engine.stop_loss_score_B(row["stop_loss_pct"]))
        self.assertEqual(row["gate_reason"], f"B유형 회복확인(5일 등락률>0)·점수({row['total']})·손절폭 조건 충족" + BROKE_LOW_SUFFIX)

    def test_every_row_has_break_fields(self):
        # 새 필드는 모든 행에: broke_low_20d(bool), prior_low_20d(표시용 2자리 반올림). 5번 입력은 이탈일이 아니다.
        for name in CASES:
            with self.subTest(name=name):
                row = self.build(name)
                self.assertEqual([k for k in ("broke_low_20d", "prior_low_20d") if k not in row], [])
                self.assertIs(row["broke_low_20d"], name in BREAK_BEFORE)
                self.assertEqual(row["prior_low_20d"], round(spec_prior_low(case_payload(name)), 2))


class BrokeLowTextTest(EngineCase):
    """2번 문구: 사유 접미사·화면 요약 줄·상세·도움말. 푸시 60자, 금칙어 검사(lint_copy·copy_guard)."""

    def test_suffix_fits_every_b_reason(self):
        # 접미사는 B 게이트를 거친 이탈일 행 모두에 붙는다. 어느 B 사유에 붙어도 60자 안이고 금칙어 검사를 통과해야 한다.
        h = {"close": 61.0, "ma20": 60.0, "ret5": 1.0}
        bad = set()
        for market in ("kr", "us"):
            for rec in (0, 1, 2, 3):
                for slp in (None, 0.5, 9.99, 10.0, 14.99, 15.0, 99.99):
                    for total in (0, 59, 64, 65, 69, 70, 99, 100):
                        _, _, reason = engine.final_gate_v3("B", total, h, {}, rec, slp, False, True, 1.0, market)
                        s = reason + BROKE_LOW_SUFFIX
                        if len(s) > PUSH_REASON_MAX or lint_copy.check_text(s) or copy_guard.find_words(s):
                            bad.add(s)
        self.assertEqual(sorted(bad), [])
        self.assertEqual(BROKE_LOW_SUFFIX, " · " + engine.EXCLUDE_TEXT["BROKEN_LOW"])

    def test_new_screen_texts_pass_copy_checks(self):
        self.assertEqual(BREAK_SUMMARY_JS.strip("`").replace("${recCount(x)}", "0"), BREAK_SUMMARY)
        for t in (BREAK_SUMMARY, BREAK_DETAIL, BREAK_HELP, WAIT_REASON + BROKE_LOW_SUFFIX):
            with self.subTest(text=t):
                self.assertEqual(lint_copy.check_text(t), [])
                self.assertEqual(copy_guard.find_words(t), [])
        self.assertNotIn("상승", BREAK_HELP)                            # 대칭 경고(상승/하락)를 늘리지 않는다

    def test_screen_texts(self):
        # 웹(index.html)과 앱 사본(npm run html 로 다시 만든 것) 둘 다. 실패 메시지에 HTML 전체를 찍지 않는다.
        need = ("x.broke_low_20d ? " + BREAK_SUMMARY_JS + " : `유형B · 회복 ${recCount(x)}/2 · 손절 ",   # 요약 줄: 손절 값 대신
                '["손절", x.stop_loss_score ?? "—", 10, tv3 === "B" && x.broke_low_20d ? "' + BREAK_DETAIL + '" : null]',
                "metrics.map(([k, v, mx, note]) =>",                                                    # 상세 손절 칸 옆에 그린다
                B_SCORE_LINE + " · " + BREAK_HELP + '"')                                                # 도움말: B 배점 줄 끝
        for rel in SCREENS:
            html = devlib.lf((devlib.REPO_ROOT / rel).read_bytes()).decode("utf-8")
            with self.subTest(screen=rel):
                self.assertEqual([n for n in need if n not in html], [])


# ── 3번 신규 상장 (결정 B 기본안: 상장 1년 미만은 검토제외 SHORT_HISTORY · 순위에서 빠진 종목은 skipped) ──────────────────
NY = ZoneInfo("America/New_York")
US_LAST = datetime.date(2026, 12, 16)                    # 미국 마지막 확정 세션(12/17 19:25 실행과 같다)
NYSE_HOLIDAYS = frozenset({datetime.date(2026, 6, 19), datetime.date(2026, 7, 3), datetime.date(2026, 9, 7),
                           datetime.date(2026, 11, 26)})
# 가짜 한국 달력: 52주 창(2025-12-17~2026-12-15)의 평일 260개에서 20개를 빼 창 안 240봉 — 한국 정상 종목의 실제 최소값
# (9/28~10/01)과 같은 수다. 뺀 날은 대부분 실제 휴장일이고 몇 개는 수를 맞추려고 뺐다(날짜 자체는 시험과 상관없다).
KR_SKIP = frozenset(datetime.date(*t) for t in (
    (2025, 12, 25), (2025, 12, 31), (2026, 1, 1), (2026, 2, 16), (2026, 2, 17), (2026, 2, 18), (2026, 3, 2),
    (2026, 5, 1), (2026, 5, 5), (2026, 5, 25), (2026, 6, 3), (2026, 7, 17), (2026, 8, 17), (2026, 9, 24),
    (2026, 9, 25), (2026, 9, 28), (2026, 10, 5), (2026, 10, 9), (2026, 12, 7), (2026, 12, 8)))
KR_MISSING_BAR = datetime.date(2026, 9, 18)              # 이 봉을 하나 더 빼면 창 안 239봉(계획서 3번 시험 3 '한 봉 더 빠진 239봉')
FTD_1962 = -252322200        # 야후 meta.firstTradeDate 1962-01-02 14:30 UTC — 저장 응답의 CAT·CVX·GE·IBM·JNJ·KO·MRK·PG·XOM
FTD_RTX = -244546200         # 1962-04-02 14:30 UTC — RTX
FTD_KR_OLD = 946857600       # 2000-01-03 00:00 UTC — 오래된 한국 종목
YEAR_SEC = 365 * 86400       # 결정 B: 마지막 확정 봉 시각 − 상장 시각 ≥ 365일이면 '상장 1년 이상'(초끼리 비교)


def weekdays(first, last, skip=()):
    out, d = [], first
    while d <= last:
        if d.weekday() < 5 and d not in skip:
            out.append(d)
        d += datetime.timedelta(days=1)
    return out


def bar_ts(d, market):
    """야후 일봉 시각: 한국은 그날 09:00 KST(00:00 UTC), 미국은 그날 09:30 뉴욕 시각(장 시작)."""
    tz, hm = (datetime.timezone.utc, (0, 0)) if market == "kr" else (NY, (9, 30))
    return int(datetime.datetime(d.year, d.month, d.day, *hm, tzinfo=tz).timestamp())


def yahoo_chart_on(dates, closes, market, first_trade=None, lows=None):
    """날짜를 정해 만드는 야후 chart 응답. first_trade 는 meta.firstTradeDate(에포크 초 — 1970년 전 상장은 음수),
    None 이면 그 키가 없는 응답이다."""
    assert len(dates) == len(closes), (len(dates), len(closes))
    payload = yahoo_chart(closes, lows=lows)
    res = payload["chart"]["result"][0]
    res["timestamp"] = [bar_ts(d, market) for d in dates]
    if first_trade is not None:
        res["meta"]["firstTradeDate"] = first_trade
    return payload


# ANT형: 11-19 상장, 미국 확정 세션 12-16 까지 19봉(계획서 3번 '상장 19거래일').
ANT_DATES = weekdays(datetime.date(2026, 11, 19), US_LAST, NYSE_HOLIDAYS)
ANT_CLOSES = [round(150 + i * 0.5, 4) for i in range(len(ANT_DATES))]
# 21~59봉(60일선 없음): 고점 근처라 지금 코드는 검토제외 '핵심 데이터 부족'(계획서 3번 판정 순서).
NEW25_DATES = weekdays(datetime.date(2026, 11, 11), US_LAST, NYSE_HOLIDAYS)
NEW25_CLOSES = [float(100 + i) for i in range(22)] + [121.0, 120.5, 120.0]
# SPCX형: 06-12 상장 → 52주 창 130봉. 상장 직후 고점(223.4) 뒤 106 까지 빠졌다가 146 근처로 회복(유형 B 꼴).
SPCX_DATES = weekdays(datetime.date(2026, 6, 12), US_LAST, NYSE_HOLIDAYS)
SPCX_BODY = ([180.0, 205.0, 223.4] + [round(223.4 - i * 117.4 / 78, 4) for i in range(1, 79)]
             + [round(106 + i * 40 / 43, 4) for i in range(1, 44)])
SPCX_CLOSES = SPCX_BODY + [140.0, 141.0, 142.0, 143.0, 144.0, 145.0]   # 회복 조건 둘 다
SPCX_BREAK = SPCX_BODY + [140.0, 135.0, 130.0, 126.0, 122.0, 115.0]    # 오늘 종가 115 < 직전 20봉 저가 최저 120.78: 저점 이탈일
SPCX_FTD = bar_ts(datetime.date(2026, 6, 12), "us")
# 한국 정상 종목: 창 앞 2봉 + 창 안 240봉(또는 한 봉 더 빠진 239봉), 오래된 상장일. 끝 126봉은 5번 kr3 과 같다(유형 B).
KR240_DATES = weekdays(datetime.date(2025, 12, 15), D_LAST, KR_SKIP)
KR239_DATES = [d for d in KR240_DATES if d != KR_MISSING_BAR]


def kr_long(n):
    return [100.0] * (n - len(BASE) - 6) + BASE + TAILS[3]


# 이름: (티커, 시장, 응답, build 인자). build 인자 yoy=None 은 실적 없음(데이터대기였던 꼴).
SHORT_CASES = {
    "spcx": ("TSTS", "us", yahoo_chart_on(SPCX_DATES, SPCX_CLOSES, "us", SPCX_FTD), {}),
    "spcx_break": ("TSTT", "us", yahoo_chart_on(SPCX_DATES, SPCX_BREAK, "us", SPCX_FTD), {}),
    "spcx_noyoy": ("TSTU", "us", yahoo_chart_on(SPCX_DATES, SPCX_CLOSES, "us", SPCX_FTD), {"yoy": None}),
    "new25": ("TSTN", "us", yahoo_chart_on(NEW25_DATES, NEW25_CLOSES, "us", bar_ts(NEW25_DATES[0], "us")), {}),
    "new25_noyoy": ("TSTP", "us", yahoo_chart_on(NEW25_DATES, NEW25_CLOSES, "us", bar_ts(NEW25_DATES[0], "us")),
                    {"yoy": None}),
    "kr240": ("000031.KS", "kr", yahoo_chart_on(KR240_DATES, kr_long(len(KR240_DATES)), "kr", FTD_KR_OLD), {}),
    "kr239": ("000032.KS", "kr", yahoo_chart_on(KR239_DATES, kr_long(len(KR239_DATES)), "kr", FTD_KR_OLD), {}),
    # 상장일이 1970년 전(음수)·상장일 없음: SPCX형과 같은 130봉이지만 '상장 1년 미만'이 아니다(봉 수로 대신 세지 않는다).
    "old_1962": ("TSTO", "us", yahoo_chart_on(SPCX_DATES, SPCX_CLOSES, "us", FTD_1962), {}),
    "old_rtx": ("TSTR", "us", yahoo_chart_on(SPCX_DATES, SPCX_CLOSES, "us", FTD_RTX), {}),
    "no_ftd": ("TSTM", "us", yahoo_chart_on(SPCX_DATES, SPCX_CLOSES, "us"), {}),
}
BARS_52W = {"spcx": 130, "spcx_break": 130, "spcx_noyoy": 130, "new25": 25, "new25_noyoy": 25, "kr240": 240,
            "kr239": 239, "old_1962": 130, "old_rtx": 130, "no_ftd": 130}
LISTED_DATE = {"spcx": "2026-06-12", "new25": "2026-11-11", "kr240": "2000-01-03", "old_1962": "1962-01-02",
               "old_rtx": "1962-04-02", "no_ftd": None}

# 수정 전 엔진(2번 커밋까지)이 위 입력에 낸 값. 상장일을 보지 않으므로 SPCX형·상장일 1962·상장일 없음이 같다.
_SHORT_KEYS = ("type_v3_0", "total", "gate_v3_0", "gate", "gate_v2_9", "display_label", "gate_reason",
               "exclude_reason_code", "exclude_reason", "raw_total_before_exclude", "broke_low_20d")
_B_OK_82 = ("B", 82, "ok", "ok", "ok", "기준충족", "B유형 회복확인(5일 등락률>0)·점수(82)·손절폭 조건 충족", None, None, None, False)
_B_OK_89 = ("B", 89, "ok", "ok", "ok", "기준충족", "B유형 회복확인(5일 등락률>0)·점수(89)·손절폭 조건 충족", None, None, None, False)
SHORT_BEFORE = {n: dict(zip(_SHORT_KEYS, v)) for n, v in {
    "spcx": _B_OK_82,
    "spcx_break": ("B", 54, "below", "below", "below", "대기", WAIT_REASON + BROKE_LOW_SUFFIX, None, None, None, True),
    "spcx_noyoy": ("B", None, "pending", "pending", "pending", "데이터대기", "영업이익 YoY 데이터 없음", None, None, None, False),
    "new25": ("EXCLUDE", 0, "exclude", "below", "none", "검토제외", "핵심 데이터 부족", "DATA_INSUFFICIENT", "핵심 데이터 부족",
              51, False),
    "new25_noyoy": ("EXCLUDE", None, "pending", "pending", "pending", "데이터대기", "영업이익 YoY 데이터 없음",
                    "DATA_INSUFFICIENT", "핵심 데이터 부족", None, False),
    "kr240": _B_OK_89, "kr239": _B_OK_89,
    "old_1962": _B_OK_82, "old_rtx": _B_OK_82, "no_ftd": _B_OK_82,
}.items()}
# 3번 뒤 바뀌는 값만(계획서 3번 '결정 B에 따른 분류', 8장 결정 B 기본안). 나머지는 SHORT_BEFORE 그대로여야 한다.
SHORT_TEXT = "상장 1년 미만"
SHORT_EXCLUDE = {"type_v3_0": "EXCLUDE", "total": 0, "gate_v3_0": "exclude", "gate": "below", "gate_v2_9": "none",
                 "display_label": "검토제외", "gate_reason": SHORT_TEXT, "exclude_reason_code": "SHORT_HISTORY",
                 "exclude_reason": SHORT_TEXT}
SHORT_CHANGES = {
    "spcx": {**SHORT_EXCLUDE, "raw_total_before_exclude": 82},          # 기준충족 B → 검토제외 0점. 감사용 원점수(B 공식)는 남긴다
    "spcx_break": {**SHORT_EXCLUDE, "raw_total_before_exclude": 54},    # 사유는 BROKEN_LOW 가 아니라 SHORT_HISTORY(이탈 필드는 그대로)
    "spcx_noyoy": SHORT_EXCLUDE,                                         # 데이터대기가 아니라 검토제외 0점(원점수는 실적이 없어 None)
    "new25": SHORT_EXCLUDE,                                              # '핵심 데이터 부족'보다 먼저 본다
    "new25_noyoy": SHORT_EXCLUDE,
    "kr240": {}, "kr239": {}, "old_1962": {}, "old_rtx": {}, "no_ftd": {},   # 상장 1년 이상(또는 모름) — 그대로
}
SHORT_REASON_19 = "상장 19거래일 — 점수 계산에 21거래일 필요"   # 계획서 3번 skipped 예시 그대로
FETCH_FAIL = "시세 수집 실패"
ANT_SKIP = {"ticker": "ANT", "name": "ANT", "rank": 7, "bars": 19, "reason": SHORT_REASON_19}
# 화면(index.html) 문구 — 계획서 3번의 문구 그대로
SKIP_LINE_ANT = "순위에서 빠진 종목: ANT(시총 07) — 상장 19거래일"
HELP_OLD = "A·B·C 어디에도 해당하지 않으면 검토제외"
HELP_NEW = "A·B·C 어디에도 해당하지 않거나 상장 1년이 안 됐으면(52주 고저 기준 부족) 검토제외"
RANK_WORD = re.compile(r"[0-9]\s*위")                     # '1위'·'11위' 같은 순위 낱말(금칙어 '1위'가 실행 중에 생기는 꼴)


class _WindowsLikeDatetime(datetime.datetime):
    """윈도우 Python 처럼 음수 에포크 초(1970년 전)에 fromtimestamp 가 OSError 를 낸다 — 리눅스 CI 에서도 같은 실패가 보이게."""

    @classmethod
    def fromtimestamp(cls, t, tz=None):
        if t < 0:
            raise OSError(22, "Invalid argument (윈도우 Python 처럼 음수 시각 거부)")
        return datetime.datetime.fromtimestamp(t, tz)


def windows_like_datetime():
    """engine.datetime 자리에 넣는 datetime 모듈 대역(fromtimestamp 만 윈도우처럼)."""
    ns = types.SimpleNamespace(**{k: getattr(datetime, k) for k in dir(datetime) if not k.startswith("__")})
    ns.datetime = _WindowsLikeDatetime
    return ns


class ShortHistoryCase(EngineCase):
    """가짜 야후 응답(날짜·상장일 지정)으로 fetch_history·build_row·build_market 을 돌린다."""

    def setUp(self):
        super().setUp()
        engine.INDEX_STORE = {}                    # 1번: 지수 저장소는 시험이 넣는다(빈 것)
        engine.CONFIRMED = {"kr": D_LAST, "us": US_LAST}
        self.patch(engine, "datetime", windows_like_datetime())          # 1970년 전 상장일도 윈도우처럼 다룬다

    def serve(self, routes):
        self.patch(engine.requests, "get", FakeHTTP(routes).get)

    @staticmethod
    def inp_for(sym, market, yoy=45.0):
        fund = ({"fund_source": "dart", "fund_as_of": "2026-12-14", "fund_period": "2026 3분기보고서"} if market == "kr"
                else {"fund_source": "yahoo", "fund_as_of": "2026-12-14", "fund_period": "2026-09-30 분기 영업이익"})
        return {"op_profit_yoy": yoy, "foreign_flow": "buy" if market == "kr" else "neutral", **fund}

    def build_payload(self, sym, market, payload, yoy=45.0):
        self.serve({engine.YF.format(sym=sym): payload})
        row = engine.build_row({"rank": 1, "name": "시험", "ticker": sym}, market, 1450.0,
                               {sym: self.inp_for(sym, market, yoy)}, None, None)
        self.assertIsNotNone(row, sym)
        return row

    def build_short(self, name):
        sym, market, payload, kw = SHORT_CASES[name]
        return self.build_payload(sym, market, payload, kw.get("yoy", 45.0))

    def check_short(self, name):
        row = self.build_short(name)
        want = {**SHORT_BEFORE[name], **SHORT_CHANGES[name]}
        self.assertEqual({k: row.get(k) for k in want}, want)
        self.assertEqual(row.get("bars_52w"), BARS_52W[name])
        return row

    def history(self, name):
        sym, market, payload, _ = SHORT_CASES[name]
        self.serve({engine.YF.format(sym=sym): payload})
        return engine.fetch_history(sym, market)

    def market(self, market, stocks, routes, with_report=True):
        """build_market(report=) 을 부른다. report 인자가 없으면(수정 전) 행이 없는 종목을 모을 곳이 없다고 실패로 알린다."""
        self.serve(routes)
        if with_report and "report" not in inspect.signature(engine.build_market).parameters:
            self.fail("build_market 에 report 인자가 없다 — 행이 만들어지지 않은 종목을 모을 곳이 없다(계획서 3번)")
        inp = {s["ticker"]: self.inp_for(s["ticker"], market) for s in stocks}
        rep = {} if with_report else None
        kw = {"report": rep} if with_report else {}
        rows = engine.build_market(market, len(stocks), 1450.0, inp, stocks=stocks, candles={}, mkt=None, **kw)
        return rows, rep


class ShortHistoryFetchTest(ShortHistoryCase):
    """fetch_history: 21개 미만은 None(반환 모양 유지) + HISTORY_SHORT 기록, 새 키 bars_52w·listed_date."""

    def test_19_closes_return_none_and_record_reason(self):
        # 계획서 3번 시험 1(앞부분): 종가 19개 → 행이 없다. 사유(봉 수, 첫 봉 날짜)는 모듈 기록 HISTORY_SHORT 에.
        self.serve({engine.YF.format(sym="ANT"): yahoo_chart_on(ANT_DATES, ANT_CLOSES, "us", bar_ts(ANT_DATES[0], "us"))})
        self.assertIsNone(engine.fetch_history("ANT", "us"))
        rec = getattr(engine, "HISTORY_SHORT", {}).get("ANT") or {}
        self.assertEqual({k: rec.get(k) for k in ("bars", "first_date")}, {"bars": 19, "first_date": "2026-11-19"})

    def test_new_keys_bars_52w_and_listed_date(self):
        # 상장일 문자열은 EPOCH + timedelta 로 만든다(1970년 전 상장도 윈도우에서 오류 없이). 상장일이 없으면 None.
        for name, listed in LISTED_DATE.items():
            with self.subTest(name=name):
                h = self.history(name)
                self.assertEqual((h.get("bars_52w"), h.get("listed_date")), (BARS_52W[name], listed))
                self.assertIsInstance(h.get("bars_52w"), int)

    def test_history_without_new_keys_is_not_short(self):
        # 발굴 탭 시험의 가짜 히스토리에는 새 키가 없다 → '짧지 않음'(계획서 1장 '발굴 탭과의 호환'). 지금과 같은 분류.
        sym = "000041.KQ"
        h = gems_style_history(BASE + TAILS[3])
        self.patch(engine, "fetch_history", lambda s, m, candle_days=120: h)
        row = engine.build_row({"rank": 1, "name": "시험", "ticker": sym}, "kr", 1450.0,
                               {sym: {"op_profit_yoy": 25.0, "foreign_flow": "buy"}}, None, None)
        self.assertEqual((row["type_v3_0"], row["gate_v3_0"], row["exclude_reason_code"]), ("B", "ok", None))


class ShortHistoryRowTest(ShortHistoryCase):
    """결정 B 기본안: 상장 1년 미만(야후 firstTradeDate 가 마지막 확정 봉보다 365일 안쪽)은 검토제외 SHORT_HISTORY."""

    def test_spcx_like_130_bars_is_short_history_exclude(self):
        # 계획서 3번 시험 2: 52주 창 130봉(SPCX형, 상장일 06-12) → 검토제외·SHORT_HISTORY(기준충족 B 82 → 0점)
        self.check_short("spcx")

    def test_spcx_like_break_day_reason_is_short_history(self):
        # 같은 종목의 저점 이탈일 → 사유는 BROKEN_LOW 가 아니라 SHORT_HISTORY(짧은 이력을 먼저 본다)
        row = self.check_short("spcx_break")
        self.assertIs(row["broke_low_20d"], True)

    def test_spcx_like_without_yoy_is_exclude_not_pending(self):
        # 실적 YoY 가 없어도 total 0·검토제외(데이터대기가 아니다)
        row = self.check_short("spcx_noyoy")
        self.assertIsNone(row["op_profit_yoy"])

    def test_21_to_59_bars_judged_before_data_insufficient(self):
        # 60일선이 없는 21~59봉(ANT가 21봉이 된 뒤)은 '핵심 데이터 부족'이 아니라 '상장 1년 미만'. 실적이 없어도 0점 검토제외.
        for name in ("new25", "new25_noyoy"):
            with self.subTest(name=name):
                self.check_short(name)

    def test_korean_normal_stock_240_and_239_bars_unchanged(self):
        # 계획서 3번 시험 3: 오래된 상장일 + 52주 창 240봉(9/28~10/01 실제 최소값)·239봉 → 그대로. 봉 수로 세지 않는다.
        for name in ("kr240", "kr239"):
            with self.subTest(name=name):
                self.check_short(name)

    def test_negative_first_trade_date_is_listed_over_a_year(self):
        # 계획서 3번 시험 4: firstTradeDate 가 음수(1962-01-02, RTX 1962-04-02) → 오류 없이 '1년 이상'. 130봉이어도 그대로다.
        for name in ("old_1962", "old_rtx"):
            with self.subTest(name=name):
                self.check_short(name)

    def test_missing_first_trade_date_is_not_short(self):
        # firstTradeDate 가 없으면 '짧지 않음' — 52주 창 봉 수(240봉)로 대신 세지 않는다(130봉이어도 그대로)
        self.check_short("no_ftd")

    def test_365_days_in_seconds_is_the_boundary(self):
        # '마지막 봉 시각 − firstTradeDate ≥ 365일'을 초끼리 비교한다: 정확히 365일이면 1년 이상, 1초 모자라면 1년 미만.
        last = bar_ts(US_LAST, "us")
        for label, ftd, short in (("정확히 365일", last - YEAR_SEC, False), ("1초 모자람", last - YEAR_SEC + 1, True)):
            with self.subTest(case=label):
                row = self.build_payload("TSTB", "us", yahoo_chart_on(SPCX_DATES, SPCX_CLOSES, "us", ftd))
                self.assertEqual(row["exclude_reason_code"], "SHORT_HISTORY" if short else None)
                self.assertEqual(row["type_v3_0"], "EXCLUDE" if short else "B")

    def test_every_row_has_int_bars_52w(self):
        # 새 행 필드 bars_52w(정수): 마지막 확정 봉 기준 52주(364일, 경계일 제외) 창의 봉 수
        for name in CASES:
            with self.subTest(name=name):
                sym, market, closes, kw = CASES[name]
                payload = case_payload(name)
                ts = payload["chart"]["result"][0]["timestamp"]
                row = self.build_payload(sym, market, payload, kw.get("yoy", 45.0))
                self.assertEqual(row.get("bars_52w"), sum(1 for t in ts if t > ts[-1] - 364 * 86400))
                self.assertIsInstance(row.get("bars_52w"), int)


class SkippedMarketTest(ShortHistoryCase):
    """build_market(report=): 행이 만들어지지 않은 종목을 report['skipped'] 에 (티커·이름·순위·봉 수·사유)."""

    STOCKS = [{"rank": 6, "name": "SPCX형", "ticker": "TSTS"}, {"rank": 7, "name": "ANT", "ticker": "ANT"},
              {"rank": 8, "name": "응답 오류", "ticker": "TSTF"}, {"rank": 9, "name": "빈 종가", "ticker": "TSTZ"},
              {"rank": 10, "name": "오래된 상장 5봉", "ticker": "TSTQ"}]

    def routes(self):
        empty = yahoo_chart_on(ANT_DATES, ANT_CLOSES, "us", bar_ts(ANT_DATES[0], "us"))
        empty["chart"]["result"][0]["indicators"]["quote"][0]["close"] = [None] * len(ANT_DATES)
        return {engine.YF.format(sym="TSTS"): SHORT_CASES["spcx"][2],
                engine.YF.format(sym="ANT"): yahoo_chart_on(ANT_DATES, ANT_CLOSES, "us", bar_ts(ANT_DATES[0], "us")),
                engine.YF.format(sym="TSTF"): OSError("시험: 야후 응답 없음"),
                engine.YF.format(sym="TSTZ"): empty,
                engine.YF.format(sym="TSTQ"): yahoo_chart_on(ANT_DATES[-5:], ANT_CLOSES[-5:], "us", FTD_1962),
                **index_routes("us")}

    def test_skipped_entries(self):
        # 계획서 3번 시험 1: 종가 19개 → 행이 없고 skipped 에 티커·이름·순위·봉 수·사유. 시세 수집 실패도 사유 '시세 수집 실패'.
        # 계획서 예시 밖(거짓 '상장 N거래일'을 막는다): 쓸 종가가 0개이거나 상장 1년이 넘은 종목의 짧은 응답도 '시세 수집 실패'.
        rows, rep = self.market("us", self.STOCKS, self.routes())
        self.assertEqual([r["ticker"] for r in rows], ["TSTS"])
        self.assertEqual(rep.get("skipped"), [
            ANT_SKIP,
            {"ticker": "TSTF", "name": "응답 오류", "rank": 8, "bars": 0, "reason": FETCH_FAIL},
            {"ticker": "TSTZ", "name": "빈 종가", "rank": 9, "bars": 0, "reason": FETCH_FAIL},
            {"ticker": "TSTQ", "name": "오래된 상장 5봉", "rank": 10, "bars": 5, "reason": FETCH_FAIL}])

    def test_report_is_optional_and_empty_when_nothing_skipped(self):
        # report 없이 부르면(발굴 탭) 지금과 같다. 빠진 종목이 없으면 빈 목록.
        rows, rep = self.market("us", self.STOCKS, self.routes(), with_report=False)
        self.assertEqual(([r["ticker"] for r in rows], rep), (["TSTS"], None))
        rows, rep = self.market("us", self.STOCKS[:1], self.routes())
        self.assertEqual(([r["ticker"] for r in rows], rep.get("skipped")), (["TSTS"], []))

    def test_stale_record_does_not_leak(self):
        # 앞 실행의 HISTORY_SHORT 기록이 남아 있어도, 이번에 응답 오류로 빠진 종목의 사유는 '시세 수집 실패'다.
        self.assertTrue(hasattr(engine, "HISTORY_SHORT"), "engine.HISTORY_SHORT(짧은 이력 기록)가 없다(계획서 3번)")
        engine.HISTORY_SHORT["TSTF"] = {"bars": 19, "first_date": "2026-11-19", "reason": SHORT_REASON_19}
        _, rep = self.market("us", self.STOCKS[2:3], self.routes())
        self.assertEqual(rep.get("skipped"), [{"ticker": "TSTF", "name": "응답 오류", "rank": 8, "bars": 0, "reason": FETCH_FAIL}])

    def test_main_wires_report_into_scores_json(self):
        # main 은 부르지 않는다(저장소 파일을 덮어쓴다). 대신 소스에서 두 시장 build_market 에 report= 를 넘기고
        # scores.json 최상위 skipped 를 쓰는지 본다.
        tree = ast.parse(inspect.getsource(_REAL_MAIN))
        calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and getattr(n.func, "id", None) == "build_market"]
        self.assertEqual(len(calls), 2)
        self.assertEqual([c for c in calls if "report" not in {k.arg for k in c.keywords}], [])
        keys = {k.value for n in ast.walk(tree) if isinstance(n, ast.Dict) for k in n.keys if isinstance(k, ast.Constant)}
        self.assertIn("skipped", keys)


def _rows(market, d, n):
    return [{"rank": i + 1, "ticker": f"{i:06d}.KS" if market == "kr" else f"T{i:03d}", "last_ts": bar_ts(d, market),
             "total": 50, "stop_loss_pct": 5.0, "fund_source": "dart" if market == "kr" else "yahoo"} for i in range(n)]


class SkippedRestoreTest(EngineCase):
    """시장 복원(역행 가드·검증 실패) 때 skipped[mk] 도 직전 파일 값으로. 직전 파일에 skipped 가 없으면 빈 목록."""

    KR_NEW = [{"ticker": "000099.KS", "name": "이번 실행", "rank": 11, "bars": 0, "reason": FETCH_FAIL}]
    MT = {"score": 10, "weak": False, "above": True, "rising": False, "close": 1.0, "ma20": 1.0}

    def setUp(self):
        super().setUp()
        engine.CONFIRMED = {"kr": D_LAST, "us": US_LAST}

    def files(self, old_skipped, us_rows, us_failed):
        fails = [{"ticker": f"T{i:03d}", "name": f"T{i:03d}", "rank": i + 1, "bars": 0, "reason": FETCH_FAIL}
                 for i in range(us_failed)]
        idx = {"kr": {"indices": [{"name": "코스피"}, {"name": "코스닥"}]},
               "us": {"indices": [{"name": "S&P 500"}, {"name": "나스닥"}]}}
        data = {"kr": _rows("kr", D_LAST, 50), "us": us_rows, "market": copy.deepcopy(idx),
                "market_trend": {"kr": dict(self.MT), "us": dict(self.MT)},
                "skipped": {"kr": copy.deepcopy(self.KR_NEW), "us": fails}}
        old = {"kr": _rows("kr", D_LAST, 50), "us": _rows("us", US_LAST, 49), "market": copy.deepcopy(idx),
               "market_trend": {"kr": dict(self.MT), "us": dict(self.MT)}}
        if old_skipped is not None:
            old["skipped"] = old_skipped
        return data, {"stocks": {}, "indices": {}}, old, {"stocks": {}, "indices": {}}

    def check(self, data, old, want_us):
        self.assertEqual(len(data["us"]), 49)                           # 미국 행은 직전 파일 값으로 복원됐다
        self.assertEqual(data["skipped"]["us"], want_us)
        self.assertEqual(data["skipped"]["kr"], self.KR_NEW)            # 복원하지 않은 시장은 이번 실행 그대로

    def test_regression_guard_restore(self):
        # 12/08~12/11 미국 사고형: 50종목 전부 수집 실패 → 직전 49행으로 복원. 그 위에 '50종목 시세 수집 실패'가 남으면 안 된다.
        for label, old_skipped, want in (("직전 파일에 skipped 있음", {"kr": [], "us": [ANT_SKIP]}, [ANT_SKIP]),
                                         ("직전 파일에 skipped 없음(병합 뒤 첫 복원)", None, [])):
            with self.subTest(case=label):
                data, cd, old, oc = self.files(old_skipped, [], 50)
                data, cd = engine.apply_regression_guard(data, cd, old, oc)
                self.assertIn("us", data.get("stale_guard") or {})
                self.check(data, old, want)

    def test_validation_failure_restore(self):
        # 출력 행 수 10/50 → 검증 실패로 미국 복원(DEGRADED). skipped 도 직전 파일 값(없으면 빈 목록).
        for label, old_skipped, want in (("직전 파일에 skipped 있음", {"kr": [], "us": [ANT_SKIP]}, [ANT_SKIP]),
                                         ("직전 파일에 skipped 없음(병합 뒤 첫 복원)", None, []),
                                         ("직전 파일 skipped 에 그 시장 없음", {"kr": []}, [])):
            with self.subTest(case=label):
                data, cd, old, oc = self.files(old_skipped, _rows("us", US_LAST, 10), 40)
                fresh = engine.fresh_summary(data, 50)
                extra = {"ranking_source": {"kr": "live", "us": "live"}, "fx_source": "live", "foreign_flow_status": "ok",
                         "dart_expected": False, "dart_filled": 0}
                data, cd = engine.validate_output(data, cd, old, oc, 50, extra, fresh)
                self.assertEqual(data["data_quality"]["us"]["status"], "DEGRADED")
                self.assertEqual(data["data_quality"]["kr"]["status"], "OK")
                self.check(data, old, want)


def _skipped_line_js(html):
    m = re.search(r"^const skippedLine = \(d, m\) => \{\n.*?^\};\n", html, re.S | re.M)
    return m.group(0) if m else None


class SkippedScreenTest(EngineCase):
    """화면: 브리핑 '시총 순위' 아래·점수 탭 상단 안내 줄에 '순위에서 빠진 종목: ANT(시총 07) — 상장 19거래일'.
    순위는 '시총 07' 형식(1위·11위 같은 낱말을 만들지 않는다). 필드가 없거나 비면 숨긴다. 도움말 기준충족 설명 끝 문장."""

    DATA = {"skipped": {
        "kr": [{"ticker": "005930.KS", "name": "삼성전자", "rank": 1, "bars": 19, "reason": SHORT_REASON_19},
               {"ticker": "055550.KS", "name": "신한지주", "rank": 11, "bars": 0, "reason": FETCH_FAIL}],
        "us": [ANT_SKIP]}}
    WANT_KR = "순위에서 빠진 종목: 삼성전자(시총 01) — 상장 19거래일 · 신한지주(시총 11) — 시세 수집 실패"

    def screens(self):
        for rel in SCREENS:
            yield rel, devlib.lf((devlib.REPO_ROOT / rel).read_bytes()).decode("utf-8")

    def run_line(self, js, cases):
        """index.html 의 skippedLine 을 node 로 돌린다(스크립트는 표준 입력으로 — 경로를 넘기지 않는다)."""
        if shutil.which("node") is None:
            self.skipTest("node 없음")
        cwd = tempfile.gettempdir()
        if not cwd.isascii():
            self.skipTest("임시 폴더 경로가 ASCII 가 아니다(node 가 죽는 경로)")
        prog = js + "\nconst CASES = " + json.dumps(cases, ensure_ascii=False) + ";\n" \
            + "process.stdout.write(JSON.stringify(CASES.map(([d, m]) => skippedLine(d, m))));\n"
        p = subprocess.run(["node", "-"], input=prog.encode("utf-8"), capture_output=True, cwd=cwd, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr.decode("utf-8", "replace")[-800:])
        return json.loads(p.stdout.decode("utf-8"))

    def test_help_sentence(self):
        # 기본안이면 SPCX 는 B 조건에 맞는데도 검토제외가 되어 지금 문장이 틀린 말이 된다(계획서 3번 화면).
        for rel, html in self.screens():
            with self.subTest(screen=rel):
                self.assertEqual((HELP_NEW + ". " in html, HELP_OLD in html), (True, False))

    def test_skipped_line_has_no_rank_words(self):
        # 계획서 3번 시험(화면): 시총 01과 11이 빠져도 '1위'라는 글자가 만들어지지 않아야 한다.
        for rel, html in self.screens():
            with self.subTest(screen=rel):
                js = _skipped_line_js(html)
                self.assertIsNotNone(js, "skippedLine 함수가 없다")
                kr, us = self.run_line(js, [[self.DATA, "kr"], [self.DATA, "us"]])
                self.assertEqual((kr, us), (self.WANT_KR, SKIP_LINE_ANT))
                for line in (kr, us):
                    self.assertIsNone(RANK_WORD.search(line), line)
                    self.assertEqual(lint_copy.check_text(line), [])
                    self.assertEqual(copy_guard.find_words(line), [])

    def test_long_list_shows_first_five(self):
        # 계획서 밖(긴 줄 방지): 6종목 이상이면 앞 5종목만 적고 '외 N종목'. 10종목 넘게 빠지면 검증 실패로 시장이 복원된다.
        many = [{"ticker": f"T{i:03d}", "name": f"종목{i}", "rank": i, "bars": 0, "reason": FETCH_FAIL} for i in range(1, 8)]
        want = ("순위에서 빠진 종목: " + " · ".join(f"종목{i}(시총 {i:02d}) — {FETCH_FAIL}" for i in range(1, 6)) + " 외 2종목")
        for rel, html in self.screens():
            with self.subTest(screen=rel):
                js = _skipped_line_js(html)
                self.assertIsNotNone(js, "skippedLine 함수가 없다")
                line, = self.run_line(js, [[{"skipped": {"kr": many}}, "kr"]])
                self.assertEqual(line, want)
                self.assertEqual((lint_copy.check_text(line), copy_guard.find_words(line)), ([], []))

    def test_skipped_line_hidden_for_old_or_empty_data(self):
        # 필드가 없는 옛 데이터, 빈 목록, 그 시장 키가 없는 경우 → 줄을 그리지 않는다(null)
        cases = [[{}, "kr"], [{"skipped": None}, "us"], [{"skipped": {}}, "us"], [{"skipped": {"kr": []}}, "kr"],
                 [{"skipped": {"kr": [ANT_SKIP]}}, "us"], [None, "kr"]]
        for rel, html in self.screens():
            with self.subTest(screen=rel):
                js = _skipped_line_js(html)
                self.assertIsNotNone(js, "skippedLine 함수가 없다")
                self.assertEqual(self.run_line(js, cases), [None] * len(cases))

    def test_skipped_line_is_wired_under_rank_list_and_score_notice(self):
        # 브리핑: '시총 순위' 제목과 순위 목록 사이. 점수 탭: 상단 안내 줄(ctx) 안. 순위는 두 자리 '시총 07'.
        for rel, html in self.screens():
            with self.subTest(screen=rel):
                for need in ('"(시총 " + String(s.rank).padStart(2, "0") + ")"', "const skipLine = skippedLine(data, market);"):
                    self.assertTrue(need in html, f"화면에 없다: {need}")       # 화면 전체를 실패 메시지에 쏟지 않는다
                a = html.find('}, "시총 순위")')
                b = html.find("byRank.map(", a)
                self.assertTrue(0 <= a < b and "skipLine && " in html[a:b], "브리핑 '시총 순위' 아래에 없다")
                c = html.find('className: "ctx"')
                e = html.find('className: "chips"', c)
                self.assertTrue(0 <= c < e and "skipLine && " in html[c:e], "점수 탭 상단 안내 줄(ctx)에 없다")

    def test_new_texts_pass_copy_checks(self):
        texts = (SKIP_LINE_ANT, self.WANT_KR, HELP_NEW, SHORT_TEXT, SHORT_REASON_19, FETCH_FAIL,
                 "검토제외 · " + SHORT_TEXT)                                         # 점수 탭 요약 줄 '검토제외 · {사유}'
        for t in texts:
            with self.subTest(text=t):
                self.assertEqual(lint_copy.check_text(t), [])
                self.assertEqual(copy_guard.find_words(t), [])
                self.assertIsNone(RANK_WORD.search(t))
        self.assertNotIn("상승", HELP_NEW)                                   # 대칭 경고(상승/하락)를 늘리지 않는다
        self.assertEqual(engine.EXCLUDE_TEXT.get("SHORT_HISTORY"), SHORT_TEXT)


# ── 9번 화면 불일치 (상한·환율 설명 줄 · total_before_cap·cap_applied · 이격도 ★ 삭제 · 정렬 메뉴 5종) ──────────────────────
WEAK_MKT = {"score": 3, "weak": True, "above": False, "rising": False, "close": 1.0, "ma20": 1.0}   # index_trend 의 약세 판정(점수 3)
CAP_B, CAP_A = "B_RECOVERY_1_59", "A_MARKET_WEAK_69"
# 상세 항목 칸(index.html metrics)과 같은 필드. 설명 줄의 '항목 합'은 이 칸들의 합(= total_before_cap − fx_penalty)이다.
CELLS = {"A": ("fundamental", "market_trend", "disparity_score", "alignment", "volume", "momentum", "market_risk"),
         "B": ("fundamental", "price_attraction", "recovery_score", "volume_flow", "market_stability", "stop_loss_score"),
         "C": ("fundamental", "c_price_stability_score", "c_box_score", "c_contraction_score", "c_volume_setup_score",
               "c_market_stability_score", "c_stop_risk_score")}
# 이름: (티커, 시장, 종가, 실적 YoY, 수급, 환율, 시장지수). 미국만 환율 1,490원 이상 −6점, 1,520원 이상 −12점(fx_penalty).
CAP_CASES = {
    "b_cut_66": ("000051.KS", "kr", BASE + TAILS[1], 5.0, "neutral", 1450.0, None),        # B 회복 조건 중 종가>5일선만
    "us_amgen_78": ("TSTAM", "us", UPTREND, 45.0, "neutral", 1450.0, WEAK_MKT),            # Amgen 꼴: 미국 A 시장약세, 환율 0
    "kr_a_cut_78": ("000052.KS", "kr", UPTREND, 30.0, "buy", 1450.0, WEAK_MKT),            # 한국 A 시장약세
    "b_cut_60": ("000053.KS", "kr", BASE + TAILS[1], -30.0, "buy", 1450.0, None),          # 상한보다 1점 큼
    "b_nocut_58": ("000054.KS", "kr", BASE + TAILS[1], -30.0, "neutral", 1450.0, None),    # 상한 조건이지만 합이 상한 아래
    "b_nocut_59": ("000055.KS", "kr", BASE + TAILS[1], -10.0, "sell", 1450.0, None),       # 합 = 상한(깎지 않음)
    "a_nocut_66": ("000056.KS", "kr", UPTREND, -10.0, "buy", 1450.0, WEAK_MKT),            # A 시장약세지만 합이 상한 아래
    "us_fx6": ("TSTF", "us", BASE + TAILS[2], 45.0, "neutral", 1500.0, None),              # 환율만
    "us_fx12": ("TSTG", "us", BASE + TAILS[2], 45.0, "neutral", 1520.0, None),
    "us_fx_cap_a": ("TSTH", "us", UPTREND, 45.0, "neutral", 1500.0, WEAK_MKT),             # 환율 + 상한
    "us_fx_cap_b": ("TSTI", "us", BASE + TAILS[1], 5.0, "neutral", 1500.0, None),
    "us_fx_nocut_b": ("TSTJ", "us", BASE + TAILS[1], 30.0, "sell", 1520.0, None),          # 환율을 빼면 상한과 같아 깎지 않음
    "us_exclude_fx": ("TSTK", "us", DECLINE, 45.0, "neutral", 1500.0, None),               # 미국 검토제외(fx_penalty 는 실리지만 더하지 않음)
    "us_pending_fx": ("TSTL", "us", BASE + TAILS[1], None, "neutral", 1500.0, None),       # 데이터대기(실적 없음)
    "kr_exclude_pending": ("000057.KS", "kr", DECLINE, None, "buy", 1450.0, None),          # 검토제외 꼴인데 실적 없음 → 데이터대기
}
# 기대값: (유형, gate_v3_0, 항목 합, fx_penalty, total_before_cap, total, cap_applied, 설명 줄). total·게이트는 수정 전 엔진
# (3번 커밋까지)이 같은 입력에 낸 값 그대로다 — 9번은 점수를 바꾸지 않는다. 설명 줄 None 은 줄을 그리지 않음.
CAP_WANT = {
    "b_cut_66": ("B", "watch", 66, 0, 66, 59, CAP_B, "항목 합 66점 → 회복초기 상한 59점 적용"),
    "us_amgen_78": ("A", "watch", 78, 0, 78, 69, CAP_A, "항목 합 78점 → 시장약세 상한 69점 적용"),
    "kr_a_cut_78": ("A", "watch", 78, 0, 78, 69, CAP_A, "항목 합 78점 → 시장약세 상한 69점 적용"),
    "b_cut_60": ("B", "watch", 60, 0, 60, 59, CAP_B, "항목 합 60점 → 회복초기 상한 59점 적용"),
    "b_nocut_58": ("B", "watch", 58, 0, 58, 58, None, None),
    "b_nocut_59": ("B", "watch", 59, 0, 59, 59, None, None),
    "a_nocut_66": ("A", "watch", 66, 0, 66, 66, None, None),
    "us_fx6": ("B", "ok", 82, -6, 76, 76, None, "항목 합 82점 − 환율 6점 = 76점"),
    "us_fx12": ("B", "ok", 82, -12, 70, 70, None, "항목 합 82점 − 환율 12점 = 70점"),
    "us_fx_cap_a": ("A", "watch", 78, -6, 72, 69, CAP_A, "항목 합 78점 − 환율 6점 = 72점 → 시장약세 상한 69점 적용"),
    "us_fx_cap_b": ("B", "watch", 66, -6, 60, 59, CAP_B, "항목 합 66점 − 환율 6점 = 60점 → 회복초기 상한 59점 적용"),
    "us_fx_nocut_b": ("B", "watch", 71, -12, 59, 59, None, "항목 합 71점 − 환율 12점 = 59점"),
    "us_exclude_fx": ("EXCLUDE", "exclude", None, -6, 0, 0, None, None),
    "us_pending_fx": ("B", "pending", None, -6, None, None, None, None),
    "kr_exclude_pending": ("EXCLUDE", "pending", None, 0, None, None, None, None),
}
# 계획서 9번의 설명 줄 예시 그대로(행 모양: 유형, total, total_before_cap, cap_applied, fx_penalty)
CAP_PLAN_EXAMPLES = (
    (("A", 69, 78, CAP_A, 0), "항목 합 78점 → 시장약세 상한 69점 적용"),
    (("B", 59, 66, CAP_B, 0), "항목 합 66점 → 회복초기 상한 59점 적용"),
    (("A", 72, 72, None, -6), "항목 합 78점 − 환율 6점 = 72점"),
    (("A", 69, 72, CAP_A, -6), "항목 합 78점 − 환율 6점 = 72점 → 시장약세 상한 69점 적용"),
)
SCORE_TAB_BLOCK = re.compile(r"^// ── 9번 점수 탭 순수 함수.*?^// ── 9번 점수 탭 순수 함수 끝 ──$", re.S | re.M)
SCORE_TAB_DEPS = ("gv", "GATE_ORDER", "recCount")       # 그 구간이 쓰는 앞쪽 정의(한 줄짜리 const)
SORT_MENU_WANT = [["total", "종합"], ["op_profit_yoy", "펀더"], ["chg_pct", "등락률"], ["stop_loss_pct", "손절폭"], ["rank", "시총순"]]
OLD_SORT_CHIPS = ('["fundamental", "펀더"]', '["disparity_score", "이격도"]', '["alignment", "정배열"]', '["volume", "거래량"]',
                  '["momentum", "모멘텀"]', '["market_risk", "시장위험"]', '["pos_52w", "52주위치"]', '["drawdown", "낙폭"]')
# 9번 전 화면(origin/main 387b0da index.html 696·850-852행 — 5·2·3번도 바꾸지 않았다)의 종합 정렬. 이 순서를 그대로 지켜야 한다.
BASE_SHA = "387b0da4f6d47db2f560b13787d21ebb62ec6224"
BASE_GATE_ORDER = "const GATE_ORDER = { ok: 0, breakout_watch: 1, setup: 1, watch: 1, hot: 2, below: 3, risk: 4, pending: 5, exclude: 6, none: 6 };"
BASE_GV = "const gv = x => x.gate_v3_0 || x.gate;"
BASE_TOTAL_CMP = "((GATE_ORDER[gv(a)] ?? 9) - (GATE_ORDER[gv(b)] ?? 9)) || ((b.total ?? -1) - (a.total ?? -1))"
OLD_TOTAL_SORT_JS = (BASE_GATE_ORDER.replace("GATE_ORDER", "OLD_GATE_ORDER") + "\n" + BASE_GV.replace("const gv", "const oldGv") + "\n"
                     + "const oldTotalCmp = (a, b) => " + BASE_TOTAL_CMP.replace("GATE_ORDER", "OLD_GATE_ORDER").replace("gv(", "oldGv(")
                     + ";\n")
# 9번 전 요약 줄(3번 커밋의 index.html 1095행 drv 식 그대로). 종합·등락률 정렬과 검토제외·데이터대기 행은 이 문구 그대로여야 한다.
OLD_DRV_JS = ("const oldDrv = x => { const tv3 = x.type_v3_0 || x.type; return x.total == null ? `데이터대기` : tv3 === \"A\" ? "
              "`유형A · 이격도 ${x.disparity_score}점 (${x.disparity}%)` : tv3 === \"B\" ? (x.broke_low_20d ? "
              "`유형B · 20일 저점 이탈 · 회복 ${recCount(x)}/2` : `유형B · 회복 ${recCount(x)}/2 · 손절 ${x.stop_loss_pct != null ? "
              "x.stop_loss_pct + \"%\" : \"—\"}`) : tv3 === \"C\" ? `유형C 박스권 · 폭 ${x.range20_pct ?? \"—\"}% · 위치 "
              "${x.box_position_pct ?? \"—\"}%` : `검토제외 · ${x.exclude_reason || \"조건 미달\"}`; };\n")
WATCH_STAR_CODE = ('["watch", "★ 관심" + (watchList.length ? " " + watchList.length : "")]',       # 관심 필터 칩(★ 관심)
                   'if (filter === "watch") scored = scored.filter(x => E() && E().watch.has(x.ticker));',
                   'className: "wbtn" + (E() && E().watch.has(x.ticker) ? " on" : "")',          # 행의 관심종목 단추
                   ".wbtn.on{ color:var(--gold); }")
STAR_CODE = ("const star = x.disparity < -8", "x.disparity < -8", 'className: "star"', ".star{")


def _srow(rank, tv3="B", **kw):
    """화면 시험용 행(화면 함수가 읽는 키만). 기본은 대기 B, 총점 60."""
    gate = kw.pop("gate", "below")
    r = {"rank": rank, "ticker": f"S{rank:03d}", "name": f"시험{rank}", "type_v3_0": tv3, "type": "A" if tv3 == "A" else "B",
         "total": 60, "gate_v3_0": gate, "gate": {"ok": "ok", "hot": "hot", "pending": "pending"}.get(gate, "below"),
         "chg_pct": 0.5, "op_profit_yoy": 10.0, "stop_loss_pct": 5.0, "broke_low_20d": False, "disparity": 1.2,
         "disparity_score": 15, "recovery_signal_count": 1, "recovery_condition_count": 1, "range20_pct": 7.61,
         "box_position_pct": 31.9, "exclude_reason": None, "fx_penalty": 0,
         "fund_source": "dart"}              # 펀더 접두어의 소수 자릿수는 출처를 본다(9-2): DART 값은 한 자리
    r.update(kw)
    return r


def _score_tab_js(html):
    """index.html 의 9번 순수 함수 구간(정렬·요약 줄·설명 줄)과 그 구간이 쓰는 앞쪽 정의. 없으면 None."""
    m = SCORE_TAB_BLOCK.search(html)
    if not m:
        return None
    deps = [re.search(rf"^const {n} = .*;$", html, re.M) for n in SCORE_TAB_DEPS]
    if not all(deps):
        return None
    return "\n".join(d.group(0) for d in deps) + "\n" + m.group(0) + "\n"


def _node_json(tc, prog):
    """node 로 prog 를 돌려 표준 출력의 JSON 을 돌려준다(스크립트는 표준 입력으로 — 경로를 넘기지 않는다)."""
    if shutil.which("node") is None:
        tc.skipTest("node 없음")
    cwd = tempfile.gettempdir()
    if not cwd.isascii():
        tc.skipTest("임시 폴더 경로가 ASCII 가 아니다(node 가 죽는 경로)")
    p = subprocess.run(["node", "-"], input=prog.encode("utf-8"), capture_output=True, cwd=cwd, timeout=120)
    tc.assertEqual(p.returncode, 0, p.stderr.decode("utf-8", "replace")[-800:])
    return json.loads(p.stdout.decode("utf-8"))


def _screens():
    for rel in SCREENS:
        yield rel, devlib.lf((devlib.REPO_ROOT / rel).read_bytes()).decode("utf-8")


def _run_score_tab(tc, html, data, body):
    """화면 순수 함수 구간을 node 로 돌린다. body 는 DATA 를 읽어 결과 JSON 을 쓰는 JS."""
    js = _score_tab_js(html)
    tc.assertIsNotNone(js, "index.html 에 9번 점수 탭 순수 함수 구간(정렬·요약 줄·상한 설명 줄)이 없다")
    return _node_json(tc, js + "const DATA = " + json.dumps(data, ensure_ascii=False) + ";\n" + body)


class CapCase(EngineRowCase):
    """가짜 야후 응답 + 실적·수급·환율·시장지수를 정해 build_row 를 돌린다."""

    def build_cap(self, name):
        sym, market, closes, yoy, flow, fx, mkt = CAP_CASES[name]
        http = FakeHTTP({engine.YF.format(sym=sym): yahoo_chart(closes)})
        self.patch(engine.requests, "get", http.get)
        engine.CONFIRMED = {"kr": D_LAST, "us": D_LAST}
        fund = ({"fund_source": "dart", "fund_as_of": "2026-12-14", "fund_period": "2026 3분기보고서"} if market == "kr"
                else {"fund_source": "yahoo", "fund_as_of": "2026-12-14", "fund_period": "2026-09-30 분기 영업이익"})
        inp = {sym: {"op_profit_yoy": yoy, "foreign_flow": flow, **fund}}
        row = engine.build_row({"rank": 1, "name": "시험", "ticker": sym}, market, fx, inp, None, copy.deepcopy(mkt))
        self.assertIsNotNone(row, name)
        self.assertEqual(http.urls, [engine.YF.format(sym=sym)])
        return row

    def check_cap(self, name):
        typ, gate, cells, fxp, tbc, total, cap, _line = CAP_WANT[name]
        row = self.build_cap(name)
        self.assertEqual((row["type_v3_0"], row["gate_v3_0"], row["fx_penalty"], row["total"]), (typ, gate, fxp, total))
        self.assertEqual([k for k in ("total_before_cap", "cap_applied") if k not in row], [])
        self.assertEqual((row.get("total_before_cap"), row.get("cap_applied")), (tbc, cap))
        if cells is not None:
            self.assertEqual(sum(row[k] for k in CELLS[typ]), cells)                    # 항목 합 = 상세 항목 칸의 합
            self.assertEqual(row["total_before_cap"] - row["fx_penalty"], cells)
            self.assertIsInstance(row["total_before_cap"], int)                          # total 과 같은 정수(반올림)
        return row


class CapFieldsTest(CapCase):
    """9번 새 행 필드: total_before_cap(상한 전 합계, 환율 페널티 포함, total 과 같은 반올림. total 이 null 이면 null,
    검토제외는 0) · cap_applied(B_RECOVERY_1_59 | A_MARKET_WEAK_69 | null — 상한이 실제로 깎았을 때만)."""

    def test_cap_cut_b_recovery_1_and_a_market_weak(self):
        # 계획서 9번 시험: 상한이 깎은 경우 2종(B 회복 1개 66 → 59, A 시장약세 78 → 69). 상한보다 1점 큰 합도 깎았다고 본다.
        for name in ("b_cut_66", "us_amgen_78", "kr_a_cut_78", "b_cut_60"):
            with self.subTest(name=name):
                self.check_cap(name)

    def test_cap_condition_without_cut_is_null(self):
        # 상한 조건이지만 안 깎은 경우: B 회복 1개 합 58 → cap_applied null(설명 줄 없음). 합이 상한과 같아도 null.
        # 조건만 보고 넣으면 지금 스냅샷에서 '항목 합 53점 → 회복초기 상한 59점 적용' 같은 틀린 줄 19개가 뜬다.
        for name in ("b_nocut_58", "b_nocut_59", "a_nocut_66"):
            with self.subTest(name=name):
                self.check_cap(name)

    def test_fx_penalty_only(self):
        # 환율만: total_before_cap 은 환율 페널티를 넣은 합계라 total 과 같고 cap_applied 는 null
        for name in ("us_fx6", "us_fx12", "us_fx_nocut_b"):
            with self.subTest(name=name):
                self.check_cap(name)

    def test_fx_penalty_and_cap(self):
        # 환율 + 상한: 환율을 뺀 뒤의 합계가 상한보다 클 때만 깎은 것이다
        for name in ("us_fx_cap_a", "us_fx_cap_b"):
            with self.subTest(name=name):
                self.check_cap(name)

    def test_us_exclude_with_fx_penalty(self):
        # 미국 검토제외(환율 1,490원 이상): fx_penalty 는 실리지만 점수에 더하지 않는다 → total 과 같은 0, cap_applied null
        row = self.check_cap("us_exclude_fx")
        self.assertEqual(row["raw_total_before_exclude"], 41)                       # 감사용 원점수(B 공식 + 환율)는 그대로

    def test_pending_rows_are_null(self):
        # 데이터대기(total null) → total_before_cap null(숫자 필드에 null 을 새로 넣지 않는다 — 새 필드다)
        for name in ("us_pending_fx", "kr_exclude_pending"):
            with self.subTest(name=name):
                self.check_cap(name)

    def test_every_row_has_consistent_cap_fields(self):
        # 모든 시험 행에서: total 이 null 이면 둘 다 null, 검토제외는 0·null, A·B·C 는 상세 항목 칸 합 + 환율이고
        # cap_applied 는 저장하는 정수끼리 total_before_cap > 상한일 때만(그때 total = 상한, 아니면 total = total_before_cap).
        rows = {n: self.build(n) for n in CASES}
        rows.update({n: self.build_cap(n) for n in CAP_CASES})
        for name, row in rows.items():
            with self.subTest(name=name):
                typ, total = row["type_v3_0"], row["total"]
                tbc, cap = row.get("total_before_cap", "없음"), row.get("cap_applied", "없음")
                if total is None:
                    self.assertEqual((tbc, cap), (None, None))
                elif typ == "EXCLUDE":
                    self.assertEqual((total, tbc, cap), (0, 0, None))
                else:
                    self.assertEqual(tbc, sum(row[k] for k in CELLS[typ]) + row["fx_penalty"])
                    want_cap = (CAP_B if typ == "B" and row["recovery_signal_count"] == 1 and tbc > 59 else
                                CAP_A if typ == "A" and row["market_trend_gate"] == "weak" and tbc > 69 else None)
                    self.assertEqual(cap, want_cap)
                    self.assertEqual(total, {CAP_B: 59, CAP_A: 69}.get(cap, tbc))


class CapShortHistoryTest(ShortHistoryCase):
    """상장 1년 미만 검토제외(3번)는 실적이 없어도 total 0 — total_before_cap 도 같은 0(데이터대기의 null 이 아니다)."""

    def test_short_history_exclude_without_yoy_is_zero(self):
        for name in ("spcx", "spcx_noyoy"):
            with self.subTest(name=name):
                row = self.build_short(name)
                self.assertEqual((row["total"], row.get("total_before_cap", "없음"), row.get("cap_applied", "없음")), (0, 0, None))


class CapLineScreenTest(CapCase):
    """9번 화면: 상세 항목 칸과 사유 줄 사이의 상한·환율 설명 줄(index.html capLine 을 node 로 돌린다)."""

    def test_lines_for_engine_rows(self):
        # 엔진이 낸 행 그대로 화면 함수에 넣는다: 깎은 상한·환율만·환율 + 상한은 줄, 안 깎은 상한·검토제외·데이터대기는 없음
        names = list(CAP_CASES)
        rows = [self.build_cap(n) for n in names]
        want = [CAP_WANT[n][7] for n in names]
        for rel, html in _screens():
            with self.subTest(screen=rel):
                got = _run_score_tab(self, html, rows, "process.stdout.write(JSON.stringify(DATA.map(capLine)));\n")
                self.assertEqual(dict(zip(names, got)), dict(zip(names, want)))

    def test_plan_example_lines(self):
        # 계획서 9번 예시 문구 그대로(항목 합 = total_before_cap − fx_penalty)
        rows = [_srow(i + 1, typ, gate="watch", total=total, total_before_cap=tbc, cap_applied=cap, fx_penalty=fxp)
                for i, ((typ, total, tbc, cap, fxp), _) in enumerate(CAP_PLAN_EXAMPLES)]
        for rel, html in _screens():
            with self.subTest(screen=rel):
                got = _run_score_tab(self, html, rows, "process.stdout.write(JSON.stringify(DATA.map(capLine)));\n")
                self.assertEqual(got, [line for _, line in CAP_PLAN_EXAMPLES])

    def test_hidden_cases(self):
        # 줄을 그리지 않는 경우: 검토제외(미국 검토제외에도 fx_penalty 가 실림), 데이터대기, 새 필드가 없는 옛 데이터(환율 칸이
        # 있어도), 상한 조건이지만 안 깎음, 상한·환율 모두 없음, 9번 전 v2.x 행
        rows = {
            "미국 검토제외 + 환율": _srow(1, "EXCLUDE", gate="exclude", total=0, total_before_cap=0, cap_applied=None, fx_penalty=-6),
            "데이터대기 + 환율": _srow(2, gate="pending", total=None, total_before_cap=None, cap_applied=None, fx_penalty=-6),
            "옛 데이터(새 필드 없음) + 환율": _srow(3, "A", gate="watch", total=69, fx_penalty=-6),
            "옛 데이터(새 필드 없음) 상한 꼴": _srow(4, gate="watch", total=59),
            "상한 조건, 합 58": _srow(5, gate="watch", total=58, total_before_cap=58, cap_applied=None),
            "상한·환율 없음 C": _srow(6, "C", gate="setup", total=68, total_before_cap=68, cap_applied=None),
            "v2.x 행": {k: v for k, v in _srow(7, "A", gate="ok", total=72, fx_penalty=-6).items() if k not in ("type_v3_0", "gate_v3_0")},
        }
        for rel, html in _screens():
            with self.subTest(screen=rel):
                got = _run_score_tab(self, html, list(rows.values()), "process.stdout.write(JSON.stringify(DATA.map(capLine)));\n")
                self.assertEqual(dict(zip(rows, got)), {k: None for k in rows})

    def test_line_is_wired_between_cells_and_reason(self):
        # 상세: 항목 칸(dgrid) → 설명 줄 → (B) 회복 조건 줄 → 사유(dnote)
        for rel, html in _screens():
            with self.subTest(screen=rel):
                self.assertTrue("const capNote = capLine(x);" in html, "행마다 설명 줄을 구하지 않는다")
                a = html.find('className: "dgrid"')
                b = html.find("capNote && ", a)
                c = html.find("recLine(x)", a)
                d = html.find('className: "dnote"', a)
                self.assertTrue(0 <= a < b < c < d, "설명 줄이 상세 항목 칸과 사유 줄 사이에 없다")

    def test_texts_pass_copy_checks(self):
        lines = [w[7] for w in CAP_WANT.values() if w[7]] + [line for _, line in CAP_PLAN_EXAMPLES]
        for t in lines:
            with self.subTest(text=t):
                self.assertEqual(lint_copy.check_text(t), [])
                self.assertEqual(copy_guard.find_words(t), [])
                self.assertNotIn("상승", t)


class DisparityStarTest(EngineCase):
    """9번: 이격도 ★ 삭제(변수·렌더·CSS .star). 관심종목 ★(관심 필터 칩)와 관심 단추는 그대로."""

    def test_disparity_star_removed_watchlist_star_kept(self):
        for rel, html in _screens():
            with self.subTest(screen=rel):
                self.assertEqual([s for s in STAR_CODE if s in html], [])
                self.assertEqual([s for s in WATCH_STAR_CODE if s not in html], [])
                self.assertEqual(html.count("★"), 1, "★ 는 관심 필터 칩에만 남아야 한다")


class SortMenuTest(EngineCase):
    """9번 정렬 메뉴: 종합(지금 순서) · 펀더(실적 증감률 높은 순) · 등락률(높은 순) · 손절폭(좁은 순) · 시총순.
    종합이 아닌 키는 {값, 방향}: 값 없음은 맨 아래, 동률이면 시총순. 손절폭은 저점 이탈·검토제외·데이터대기를 맨 뒤로.
    펀더도 검토제외·데이터대기를 맨 뒤로 — 두 행은 어느 정렬에서도 지금 문구 그대로라 요약 줄에 값이 보이지 않는다."""

    SORT_JS = ("const out = {}; for (const k of Object.keys(DATA)) out[k] = DATA[k].slice().sort(rowCmp(k)).map(x => x.rank);\n"
               "process.stdout.write(JSON.stringify(out));\n")

    def test_menu_has_five_sorts_and_plain_state(self):
        for rel, html in _screens():
            with self.subTest(screen=rel):
                self.assertEqual(_run_score_tab(self, html, None, "process.stdout.write(JSON.stringify(SORT_MENU));\n"),
                                 SORT_MENU_WANT)
                self.assertEqual([s for s in OLD_SORT_CHIPS if s in html], [])           # 이격도·정배열·…·시장위험·52주위치·낙폭
                for need in ("SORT_MENU.map(([k, l]) =>", "scored.sort(rowCmp(sortKey));",
                             'const [sortKey, setSortKey] = useState("total");'):          # 저장값 없음 → 옮길 값도 없다
                    self.assertTrue(need in html, f"화면에 없다: {need}")
                self.assertIsNone(re.search(r"localStorage[^\n]*sortKey|sortKey[^\n]*localStorage", html))
        engage = (devlib.REPO_ROOT / "engage.js").read_text(encoding="utf-8")
        self.assertFalse("sortKey" in engage, "engage.js 가 정렬 키를 다룬다(저장값이 있으면 옮겨야 한다)")

    def test_directions_missing_last_and_rank_ties(self):
        data = {
            # 펀더: 실적 증감률 높은 순. 값 없음(null)은 −70.9 보다도 아래(지금 비교 함수는 −1 로 쳐서 위로 올린다).
            # 검토제외(4번 행, 30.0)는 값이 있어도 맨 아래 묶음 — 요약 줄이 '검토제외 · 사유' 그대로라 값이 화면에 없다.
            "op_profit_yoy": [_srow(5, op_profit_yoy=10.0), _srow(3, op_profit_yoy=50.0),
                              _srow(9, gate="pending", total=None, op_profit_yoy=None), _srow(1, op_profit_yoy=50.0),
                              _srow(7, op_profit_yoy=-70.9), _srow(2, op_profit_yoy=-1.0),
                              _srow(4, "EXCLUDE", gate="exclude", total=0, op_profit_yoy=30.0)],
            "chg_pct": [_srow(4, chg_pct=1.5), _srow(2, chg_pct=-2.0), _srow(1, chg_pct=1.5), _srow(5, chg_pct=0),
                        _srow(3, chg_pct=3.2), _srow(6, chg_pct=None)],
            "rank": [_srow(r) for r in (11, 2, 7, 1, 30)],
        }
        want = {"op_profit_yoy": [1, 3, 5, 2, 7, 4, 9], "chg_pct": [3, 1, 4, 5, 2, 6], "rank": [1, 2, 7, 11, 30]}
        for rel, html in _screens():
            with self.subTest(screen=rel):
                self.assertEqual(_run_score_tab(self, html, data, self.SORT_JS), want)

    def test_stop_loss_sort_puts_break_exclude_pending_last(self):
        # 손절폭 좁은 순. 20일 저점 이탈 행(유형 무관)·검토제외·데이터대기·손절폭 없음은 맨 뒤(그 안에서는 시총순).
        # 이탈일 손절폭에는 오늘의 새 저가가 들어가 아주 작게 나온다(PM 0.29%·WMT 0.36% 꼴) — 맨 위에 오면 안 된다.
        rows = [_srow(1, stop_loss_pct=3.2), _srow(2, stop_loss_pct=1.0, broke_low_20d=True, recovery_condition_count=0),
                _srow(3, "A", gate="ok", stop_loss_pct=0.29, broke_low_20d=True),
                _srow(4, "EXCLUDE", gate="exclude", total=0, stop_loss_pct=0.5),
                _srow(5, gate="pending", total=None, op_profit_yoy=None, stop_loss_pct=0.8),
                _srow(6, "A", gate="ok", stop_loss_pct=3.2), _srow(7, stop_loss_pct=None),
                _srow(8, "C", gate="setup", stop_loss_pct=12.5), _srow(9, stop_loss_pct=7.0),
                _srow(10, "C", gate="risk", stop_loss_pct=0.9, broke_low_20d=True)]
        for rel, html in _screens():
            with self.subTest(screen=rel):
                got = _run_score_tab(self, html, {"stop_loss_pct": rows}, self.SORT_JS)
                self.assertEqual(got, {"stop_loss_pct": [1, 6, 9, 8, 2, 3, 4, 5, 7, 10]})

    def test_prefix_sorts_follow_shown_values_on_fixtures(self):
        # 9번이 고치는 것은 '화면에 보이지 않는 값으로 정렬'이다(계획서: 값을 보여 주지 않으면 같은 문제가 되풀이된다).
        # 값이 요약 줄 맨 앞에만 보이는 두 정렬(펀더·손절폭)에서는 값이 보이는 행이 먼저, 보이는 값 순서대로(펀더 높은 순 ·
        # 손절폭 좁은 순) 오고, 값이 보이지 않는 행은 모두 그 뒤에 시총순으로 온다. 검토제외·데이터대기는 어느 정렬에서도
        # 지금 문구 그대로라 값이 없고, 값 없음('—')과 손절폭 정렬의 20일 저점 이탈도 값을 보이지 않는다.
        # 등락률은 모든 행 오른쪽에 값이 보이고, 시총순은 시총 순서 그 자체라 여기서 보지 않는다(위 방향 시험).
        data = {}
        for name in devlib.case_names("fixture"):
            snap = json.loads((devlib.FIXTURES_DIR / name / "scores.json").read_bytes().decode("utf-8"))
            for m in ("kr", "us"):
                data[f"{name}/{m}"] = snap.get(m) or []
        self.assertEqual(len(data), 20)
        # 값이 있는 검토제외 행이 있어야 '값이 있어도 맨 아래'를 확인한다(legacy 를 뺀 미국 스냅샷마다 5~9행)
        self.assertGreater(sum(1 for rows in data.values() for r in rows if r.get("type_v3_0") == "EXCLUDE"
                               and isinstance(r.get("op_profit_yoy"), (int, float))), 0)
        data["시험 행"] = [_srow(1, op_profit_yoy=12.0, stop_loss_pct=3.2),
                         _srow(2, "EXCLUDE", gate="exclude", total=0, op_profit_yoy=999, stop_loss_pct=0.5),
                         _srow(3, gate="pending", total=None, op_profit_yoy=None, stop_loss_pct=0.8),
                         _srow(4, "A", gate="ok", total=72, op_profit_yoy=None, stop_loss_pct=None),
                         _srow(5, broke_low_20d=True, recovery_condition_count=0, op_profit_yoy=45.0, stop_loss_pct=1.0),
                         _srow(6, "C", gate="setup", total=68, op_profit_yoy=0.0, stop_loss_pct=2.43),
                         _srow(7, "EXCLUDE", gate="exclude", total=0, broke_low_20d=True, exclude_reason="최근 20일 저점 이탈",
                               op_profit_yoy=176.0, stop_loss_pct=0.29),
                         _srow(8, "A", gate="watch", total=69, op_profit_yoy=-24.9, stop_loss_pct=6.9)]
        body = ("const HEAD = { op_profit_yoy: [/^펀더 ([+-]?\\d+(?:\\.\\d+)?)% · /, -1],\n"
                "               stop_loss_pct: [/^손절폭 ([+-]?\\d+(?:\\.\\d+)?)% · /, 1] };\n"
                "const bad = []; let hidden = 0;\n"
                "for (const [name, rows] of Object.entries(DATA)) for (const [k, [re, dir]] of Object.entries(HEAD)) {\n"
                "  const lines = rows.slice().sort(rowCmp(k)).map(x => [x.rank, rowSummary(x, k)]);\n"
                "  const shown = lines.map(([, s]) => { const m = s.match(re); return m ? Number(m[1]) : null; });\n"
                "  let cut = shown.findIndex(v => v == null); if (cut < 0) cut = shown.length;\n"
                "  hidden += shown.length - cut;\n"
                "  if (shown.slice(cut).some(v => v != null)) bad.push([name, k, '값이 보이는 행이 값이 안 보이는 행 뒤에 있다']);\n"
                "  for (let i = 1; i < cut; i++) if ((shown[i] - shown[i - 1]) * dir < 0)\n"
                "    bad.push([name, k, '보이는 값 순서가 아니다', lines[i - 1][1], lines[i][1]]);\n"
                "  const tail = lines.slice(cut).map(([r]) => r);\n"
                "  if (tail.some((r, i) => i > 0 && r < tail[i - 1])) bad.push([name, k, '값이 안 보이는 묶음이 시총순이 아니다', tail]);\n"
                "}\n"
                "process.stdout.write(JSON.stringify({ bad, hidden }));\n")
        for rel, html in _screens():
            with self.subTest(screen=rel):
                got = _run_score_tab(self, html, data, body)
                self.assertEqual(got["bad"], [])
                self.assertGreater(got["hidden"], 0)

    def test_total_order_matches_old_comparator_on_fixtures(self):
        # 종합은 지금 순서 그대로(게이트 순서 → 총점 높은 순 → 시총순). 지금 비교 함수는 동률을 시총순으로 정렬된 입력의
        # 안정 정렬에 맡긴다. 스냅샷 fixture(10개 × 두 시장)에서 9번 전 비교 함수와 순서가 같아야 하고, 입력 순서를
        # 뒤집어도 같아야 한다(동률을 시총순으로 명시). 봇이 하루 몇 번 바꾸는 저장소 scores.json 은 쓰지 않는다.
        data, ties = {}, 0
        for name in devlib.case_names("fixture"):
            snap = json.loads((devlib.FIXTURES_DIR / name / "scores.json").read_bytes().decode("utf-8"))
            for m in ("kr", "us"):
                rows = snap.get(m) or []
                data[f"{name}/{m}"] = rows
                keys = [(r.get("gate_v3_0") or r.get("gate"), r.get("total")) for r in rows]
                ties += len(keys) - len(set(keys))
        self.assertEqual(len(data), 20)
        self.assertGreater(ties, 0)                                                     # 동률이 있어야 시총순 확인이 된다
        body = (OLD_TOTAL_SORT_JS + "const out = {};\n"
                "for (const k of Object.keys(DATA)) { const t = x => x.ticker; const rows = DATA[k];\n"
                "  out[k] = [rows.slice().sort(oldTotalCmp).map(t), rows.slice().sort(rowCmp(\"total\")).map(t),\n"
                "            rows.slice().reverse().sort(rowCmp(\"total\")).map(t)]; }\n"
                "process.stdout.write(JSON.stringify(out));\n")
        for rel, html in _screens():
            with self.subTest(screen=rel):
                got = _run_score_tab(self, html, data, body)
                self.assertEqual(sorted(got), sorted(data))
                self.assertEqual([k for k, (old, new, rev) in got.items() if not (old == new == rev)], [])

    def test_old_comparator_copy_matches_base_commit(self):
        # 위 시험에 옮겨 적은 9번 전 종합 정렬이 origin/main(387b0da) 화면의 것과 같은지(git 이력이 없으면 건너뜀)
        out = devlib.git(devlib.REPO_ROOT, "show", f"{BASE_SHA}:index.html", check=False)
        if out is None:
            self.skipTest(f"git 이력 없음 — {BASE_SHA} 화면과 대조 건너뜀")
        html = devlib.lf(out).decode("utf-8")
        self.assertEqual([s for s in (BASE_GATE_ORDER, BASE_GV, "? " + BASE_TOTAL_CMP) if s not in html], [])


class SummaryPrefixTest(EngineCase):
    """9번: 종합이 아닌 정렬이면 그 값을 행 요약 줄 맨 앞에('펀더 +18.4%' · '손절폭 3.2%' · '시총 07'). 등락률은 오른쪽에
    이미 보여 붙이지 않는다. 손절폭 정렬의 20일 저점 이탈 행은 값 대신 '20일 저점 이탈'(한 줄에 두 번 쓰지 않는다).
    검토제외·데이터대기 행은 어느 정렬에서도 지금 문구 그대로. 실적 기간은 요약 줄에 넣지 않는다(4번 — 상세 '펀더' 칸)."""

    KEYS = ("total", "op_profit_yoy", "chg_pct", "stop_loss_pct", "rank")
    B7 = _srow(7, op_profit_yoy=18.4, stop_loss_pct=4.1, recovery_condition_count=1)
    B_SLP = _srow(12, stop_loss_pct=3.2, recovery_condition_count=2, recovery_signal_count=3, op_profit_yoy=5.0)
    A7 = _srow(7, "A", gate="ok", total=72, stop_loss_pct=2.1, op_profit_yoy=-24.9)
    C3 = _srow(3, "C", gate="setup", total=68, stop_loss_pct=2.43, op_profit_yoy=0.0)
    B_BRK = _srow(21, broke_low_20d=True, stop_loss_pct=1.0, recovery_condition_count=0, recovery_signal_count=0,
                  op_profit_yoy=45.0)
    A_BRK = _srow(31, "A", gate="ok", total=76, broke_low_20d=True, stop_loss_pct=0.99)
    X_BRK = _srow(41, "EXCLUDE", gate="exclude", total=0, broke_low_20d=True, exclude_reason="최근 20일 저점 이탈",
                  stop_loss_pct=1.0, op_profit_yoy=30.0)
    P1 = _srow(1, gate="pending", total=None, op_profit_yoy=None)
    WANT = {   # 이름: {정렬 키: 요약 줄}. 빠진 키는 종합과 같은 줄(지금 문구).
        "B7": {"total": "유형B · 회복 1/2 · 손절 4.1%", "op_profit_yoy": "펀더 +18.4% · 유형B · 회복 1/2 · 손절 4.1%",
               "stop_loss_pct": "손절폭 4.1% · 유형B · 회복 1/2", "rank": "시총 07 · 유형B · 회복 1/2 · 손절 4.1%"},
        "B_SLP": {"total": "유형B · 회복 2/2 · 손절 3.2%", "op_profit_yoy": "펀더 +5.0% · 유형B · 회복 2/2 · 손절 3.2%",
                  "stop_loss_pct": "손절폭 3.2% · 유형B · 회복 2/2", "rank": "시총 12 · 유형B · 회복 2/2 · 손절 3.2%"},
        "A7": {"total": "유형A · 이격도 15점 (1.2%)", "op_profit_yoy": "펀더 -24.9% · 유형A · 이격도 15점 (1.2%)",
               "stop_loss_pct": "손절폭 2.1% · 유형A · 이격도 15점 (1.2%)", "rank": "시총 07 · 유형A · 이격도 15점 (1.2%)"},
        "C3": {"total": "유형C 박스권 · 폭 7.61% · 위치 31.9%", "op_profit_yoy": "펀더 0.0% · 유형C 박스권 · 폭 7.61% · 위치 31.9%",
               "stop_loss_pct": "손절폭 2.43% · 유형C 박스권 · 폭 7.61% · 위치 31.9%",
               "rank": "시총 03 · 유형C 박스권 · 폭 7.61% · 위치 31.9%"},
        "B_BRK": {"total": "유형B · 20일 저점 이탈 · 회복 0/2", "op_profit_yoy": "펀더 +45.0% · 유형B · 20일 저점 이탈 · 회복 0/2",
                  "stop_loss_pct": "20일 저점 이탈 · 유형B · 회복 0/2", "rank": "시총 21 · 유형B · 20일 저점 이탈 · 회복 0/2"},
        "A_BRK": {"total": "유형A · 이격도 15점 (1.2%)", "op_profit_yoy": "펀더 +10.0% · 유형A · 이격도 15점 (1.2%)",
                  "stop_loss_pct": "20일 저점 이탈 · 유형A · 이격도 15점 (1.2%)", "rank": "시총 31 · 유형A · 이격도 15점 (1.2%)"},
        "X_BRK": {"total": "검토제외 · 최근 20일 저점 이탈"},
        "P1": {"total": "데이터대기"},
    }
    SUMMARY_JS = ("const KEYS = " + json.dumps(KEYS) + ";\nconst out = {};\n"
                  "for (const [n, x] of Object.entries(DATA)) { out[n] = {}; for (const k of KEYS) out[n][k] = rowSummary(x, k); }\n"
                  "process.stdout.write(JSON.stringify(out));\n")

    def rows(self):
        return {n: getattr(self, n) for n in self.WANT}

    def test_prefix_formats(self):
        for rel, html in _screens():
            with self.subTest(screen=rel):
                got = _run_score_tab(self, html, self.rows(), self.SUMMARY_JS)
                for n, want in self.WANT.items():
                    full = {k: want.get(k, want["total"]) for k in self.KEYS}
                    full["chg_pct"] = want["total"]                                     # 등락률: 앞 값 없음(지금 문구)
                    self.assertEqual(got[n], full, n)

    def test_plan_examples_and_break_text_once(self):
        # 계획서 예시: 펀더 '펀더 +18.4% · 유형B · 회복 1/2'(앞부분), 손절폭 '손절폭 3.2% · 유형B · 회복 2/2',
        # 시총순 '시총 07 · 유형A · 이격도 …'. 이탈일 B 행은 손절폭 정렬에서도 '20일 저점 이탈'이 한 번만.
        for rel, html in _screens():
            with self.subTest(screen=rel):
                got = _run_score_tab(self, html, self.rows(), self.SUMMARY_JS)
                self.assertTrue(got["B7"]["op_profit_yoy"].startswith("펀더 +18.4% · 유형B · 회복 1/2"))
                self.assertEqual(got["B_SLP"]["stop_loss_pct"], "손절폭 3.2% · 유형B · 회복 2/2")
                self.assertTrue(got["A7"]["rank"].startswith("시총 07 · 유형A · 이격도 "))
                for n in ("B_BRK", "A_BRK"):
                    self.assertTrue(got[n]["stop_loss_pct"].startswith("20일 저점 이탈 · "), n)
                    self.assertEqual([k for k in self.KEYS if got[n][k].count("20일 저점 이탈") > 1], [], n)
                for n, line in ((n, got[n][k]) for n in got for k in self.KEYS):
                    self.assertNotIn("분기", line, n)                                   # 실적 기간은 요약 줄에 없다

    def test_total_and_change_sort_lines_match_old_summary_on_fixtures(self):
        # 종합·등락률 정렬의 요약 줄은 9번 전 문구(drv) 그대로 — fixture 의 모든 행과 위 시험 행에서
        data = []
        for name in devlib.case_names("fixture"):
            snap = json.loads((devlib.FIXTURES_DIR / name / "scores.json").read_bytes().decode("utf-8"))
            data += [r for m in ("kr", "us") for r in (snap.get(m) or [])]
        data += list(self.rows().values())
        body = (OLD_DRV_JS + "process.stdout.write(JSON.stringify(DATA.map(x => [oldDrv(x), rowSummary(x, \"total\"), "
                "rowSummary(x, \"chg_pct\")]).filter(([a, b, c]) => !(a === b && b === c))));\n")
        for rel, html in _screens():
            with self.subTest(screen=rel):
                self.assertEqual(_run_score_tab(self, html, data, body), [])

    def test_summary_is_wired(self):
        for rel, html in _screens():
            with self.subTest(screen=rel):
                self.assertTrue("const drv = rowSummary(x, sortKey);" in html, "행 요약 줄이 정렬 키를 받지 않는다")

    def test_texts_pass_copy_checks(self):
        # 만들어지는 줄 모두(시총 01·11·21·31·41 포함 — 순위 낱말 '1위'를 만들지 않는다)
        rows = dict(self.rows())
        rows.update({f"rank{r}": _srow(r) for r in (1, 11, 21, 31, 41)})
        for rel, html in _screens():
            with self.subTest(screen=rel):
                got = _run_score_tab(self, html, rows, self.SUMMARY_JS)
                for line in sorted({v for d in got.values() for v in d.values()}):
                    self.assertEqual(lint_copy.check_text(line), [], line)
                    self.assertEqual(copy_guard.find_words(line), [], line)
                    self.assertIsNone(RANK_WORD.search(line), line)
                self.assertEqual(got["rank1"]["rank"], "시총 01 · 유형B · 회복 1/2 · 손절 5%")


# ── 7번 A유형 100점 불가 — 실제 최대 점수 문서화 (결정 E 기본안: 규칙은 그대로) ──────────────────────────────
# 화면 문구는 계획서 7번 예시 그대로 도움말 '유형 A' 배점 줄 끝(' = 100점' 뒤)에 붙인다. 음수 범위는 같은 도움말의 '-7~-10%'와
# 화면의 음수 표기('펀더 -24.9%')처럼 ASCII '-'로 쓴다. index.html 의 U+2212 '−'는 9번 설명 줄의 빼기 기호에만 있다.
A_HELP_HEAD = " (추세추종): 펀더 20 · 시장추세 15 · 정배열 15 · 이격도 15 · 거래량 15 · 모멘텀 10 · 수급위험 10 = 100점"
A_MAX_HELP = "거래량 만점(오른 날)과 모멘텀 만점(-4~-1% 눌림일)은 같은 날 받을 수 없어 최대 98점(한국 방어주)·96점(한국 일반)·93점(미국)"
A_HELP_RE = re.compile(r'React\.createElement\("b", null, "유형 A"\), "([^"]*)"\)')   # 도움말 유형 A 배점 줄의 글자 부분
A_MAX_RE = re.compile(r"([0-9]+)점\((한국 방어주|한국 일반|미국)\)")
# build_row 의 A 거래량·모멘텀을 돌릴 격자. 등락률은 -10~+10% 0.05 간격에 경계(모멘텀 -8·-4·-1·1·4·8, 오른 날 0)와 그 바로 옆,
# 거래량비는 0~5 0.01 간격에 경계(0.7·1.0·1.5)와 그 바로 옆. 20일 평균이 없거나 0이면 거래량 점수는 7이다.
_CHG_EDGES = (-8.0, -4.0, -1.0, 0.0, 1.0, 4.0, 8.0)
CHG_GRID = sorted({round(-10 + i * 0.05, 2) for i in range(401)} | {-30.0, 30.0} | set(_CHG_EDGES)
                  | {e + d for e in _CHG_EDGES for d in (-1e-9, 1e-9)})
_RATIO_EDGES = (0.7, 1.0, 1.5)
AVG20 = 1_000_000
VOL_GRID = ([(r * AVG20, AVG20) for r in sorted({round(i * 0.01, 2) for i in range(501)}
                                               | {e + d for e in _RATIO_EDGES for d in (-1e-9, 1e-9)})]
            + [(v, AVG20) for v in (700_000, 1_000_000, 1_500_000)] + [(1_500_000, None), (1_500_000, 0)])
# 이론상 최대(상한 쪽)를 셀 항목별 격자: 실적 YoY(+가산점), 20일선 이격도(%), 정배열(종가·20일선·60일선), 환율(원)
YOY_GRID = sorted({round(-100 + i * 0.5, 1) for i in range(2201)} | {-15.0, 0.0, 12.0, 25.0, 40.0})
DISP_GRID = sorted({round(-30 + i * 0.05, 2) for i in range(1201)}
                   | {e + d for e in (-18.0, -8.0, -3.0, 4.0, 10.0, 18.0) for d in (-1e-9, 0.0, 1e-9)})
ALIGN_GRID = [(p, m20, m60) for p in (90.0, 99.9, 100.0, 100.1, 110.0) for m20 in (95.0, 100.0, 105.0)
              for m60 in (None, 90.0, 100.0, 110.0)]
FX_GRID = range(1000, 2001)
# index_trend 의 네 갈래 (20일선 위?, 20일선 오름?) → 지수 종가 30봉(가짜 응답)
INDEX_SERIES = {(True, True): [100.0 + i for i in range(30)], (True, False): [130.0 - i for i in range(29)] + [125.0],
                (False, True): [100.0 + i for i in range(29)] + [105.0], (False, False): [130.0 - i for i in range(30)]}
# 이론상 최대 행(실제 build_row): 꾸준한 상승(UPTREND, 오늘 등락 +0.34%)에 오늘 거래량비 1.55, 실적 YoY 45%, 지수 20일선 위·오름,
# 환율 1,450원. 수급위험은 한국 방어주(외국인 매수 +3, 방어주 +2) 10 · 한국 일반(외국인 매수) 8 · 미국(수급 자료 없음 — 중립) 5.
A_MAX_ROWS = {"한국 방어주": ("000071.KS", "kr", {"foreign_flow": "buy", "defensive": "1"}, 10),
              "한국 일반": ("000072.KS", "kr", {"foreign_flow": "buy"}, 8),
              "미국": ("TSTAX", "us", {}, 5)}
A_MAX_CELLS = {"fundamental": 20, "market_trend": 15, "disparity_score": 15, "alignment": 15, "volume": 15, "momentum": 8}


def _a_help_line(html):
    """도움말 유형 A 배점 줄(' (추세추종): … = 100점 …')의 글자. 없으면 None."""
    m = A_HELP_RE.search(html)
    return m.group(1) if m else None


def _vol_mom_grid():
    """build_row 의 A 계산 그대로: up = 등락률 ≥ 0, 거래량 volume_score(거래량, 20일 평균, up), 모멘텀 momentum_A(등락률).
    → [(등락률, 거래량, 20일 평균, 거래량 점수, 모멘텀 점수)]"""
    out = []
    for chg in CHG_GRID:
        up = chg >= 0
        mom = engine.momentum_A(chg)
        out.extend((chg, vol, avg, engine.volume_score(vol, avg, up), mom) for vol, avg in VOL_GRID)
    return out


class AMaxScoreTest(EngineRowCase):
    """7번 A유형 100점 불가 — 결정 E 기본안: 점수 규칙은 그대로 두고 실제 최대 점수를 도움말에 적는다.
    거래량 15점은 오른 날(등락 ≥ 0)·거래량비 1.5 이상, 모멘텀 10점은 -4% ≤ 등락 < -1% 눌림일에만 받아 같은 날 둘 다 받을 수 없다.
    그래서 둘의 합은 최대 23(25 아님)이고, A 이론상 최대는 98(한국 방어주)·96(한국 일반)·93(미국: 환율 1,490원 미만, 수급 중립 5점)이다."""

    def index_trend_on(self, closes):
        """가짜 지수 일봉으로 index_trend 를 돌린다(한국 지수 기호, 확정 세션 D_LAST)."""
        engine.INDEX_STORE = {}                    # 1번: 지수 저장소는 시험이 넣는다(빈 것)
        sym = "^KS11"
        http = FakeHTTP({engine.YF.format(sym=sym): yahoo_chart(closes)})
        self.patch(engine.requests, "get", http.get)
        engine.CONFIRMED = {"kr": D_LAST, "us": D_LAST}
        out = engine.index_trend(sym, "kr")
        self.assertIsNotNone(out, "index_trend 가 가짜 지수 일봉으로 추세를 만들지 못했다")
        return out

    def build_a_max(self, case):
        sym, market, extra, _risk = A_MAX_ROWS[case]
        strong = self.index_trend_on(INDEX_SERIES[(True, True)])
        http = FakeHTTP({engine.YF.format(sym=sym): yahoo_chart(UPTREND, last_vol=1_600_000)})
        self.patch(engine.requests, "get", http.get)
        fund = ({"fund_source": "dart", "fund_as_of": "2026-12-14", "fund_period": "2026 3분기보고서"} if market == "kr"
                else {"fund_source": "yahoo", "fund_as_of": "2026-12-14", "fund_period": "2026-09-30 분기 영업이익"})
        inp = {sym: {"op_profit_yoy": 45.0, **extra, **fund}}
        row = engine.build_row({"rank": 1, "name": "시험", "ticker": sym}, market, 1450.0, inp, None, strong)
        self.assertIsNotNone(row, case)
        self.assertEqual(http.urls, [engine.YF.format(sym=sym)])
        return row

    def test_volume_and_momentum_full_marks_never_on_the_same_day(self):
        # (a) 등락률 × 거래량비 격자 전체: 거래량 15·모멘텀 10 동시는 0번, 합의 최대는 23(거래량 15 + 모멘텀 8 — 오른 날 0~1%)
        grid = _vol_mom_grid()
        self.assertEqual([(chg, vol, avg) for chg, vol, avg, v, m in grid if (v, m) == (15, 10)], [])
        self.assertEqual(max(v + m for *_, v, m in grid), 23)
        self.assertEqual({(v, m) for *_, v, m in grid if v + m == 23}, {(15, 8)})
        self.assertEqual(max(m for chg, _vol, _avg, v, m in grid if v == 15), 8)       # 거래량 만점인 날 모멘텀은 8점까지
        self.assertEqual(max(v for chg, _vol, _avg, v, m in grid if m == 10), 8)       # 모멘텀 만점인 날 거래량은 8점까지
        self.assertEqual(sorted({chg >= 0 for chg, _vol, _avg, v, _m in grid if v == 15}), [True])
        self.assertEqual((min(c for c, *_, m in grid if m == 10), max(c for c, *_, m in grid if m == 10) < -1.0), (-4.0, True))

    def test_individual_full_marks_are_reachable(self):
        # (b) 따로는 둘 다 만점에 닿는다: 거래량 15(오른 날·거래량비 1.5 이상), 모멘텀 10(-4% 이상 -1% 미만)
        grid = _vol_mom_grid()
        self.assertEqual((max(v for *_, v, _m in grid), max(m for *_, m in grid)), (15, 10))
        self.assertEqual([engine.volume_score(1_500_000, AVG20, up) for up in (True, False)], [15, 8])   # 내린 날은 거래량이 많아도 8
        self.assertEqual([engine.volume_score(1_499_999, AVG20, True), engine.volume_score(1_500_000, None, True)], [12, 7])
        self.assertEqual([engine.momentum_A(c) for c in (-4.0001, -4.0, -2.5, -1.0001, -1.0, 0.0, 0.99)], [6, 10, 10, 10, 8, 8, 8])

    def test_build_row_uses_the_grid_rule(self):
        # 위 격자가 실제 A 행과 같은 식인지: build_row 가 낸 volume·momentum 칸 = volume_score(거래량, 20일 평균, 등락 ≥ 0)·momentum_A(등락)
        sym = "000073.KS"
        self.patch(engine.requests, "get", FakeHTTP({engine.YF.format(sym=sym): yahoo_chart(UPTREND)}).get)
        engine.CONFIRMED = {"kr": D_LAST}
        base_h = engine.fetch_history(sym, "kr")                      # 가짜 응답으로 만든 진짜 h(유형 A)
        cur = {}
        self.patch(engine, "fetch_history", lambda s, m, candle_days=120: cur["h"])
        inp = {sym: {"op_profit_yoy": 45.0, "foreign_flow": "buy", "fund_source": "dart", "fund_as_of": "2026-12-14",
                     "fund_period": "2026 3분기보고서"}}
        seen = set()
        for chg in (-4.0001, -4.0, -2.5, -1.0, -0.05, 0.0, 0.5, 0.99, 1.0):
            for vol, avg in ((690_000, AVG20), (700_000, AVG20), (1_000_000, AVG20), (1_499_999, AVG20), (1_500_000, AVG20),
                             (3_000_000, AVG20), (1_500_000, None)):
                with self.subTest(chg=chg, vol=vol, avg=avg):
                    cur["h"] = {**base_h, "chg_pct": chg, "vol": vol, "avg_vol20": avg}
                    row = engine.build_row({"rank": 1, "name": "시험", "ticker": sym}, "kr", 1450.0, inp, None, None)
                    self.assertEqual(row["type_v3_0"], "A")
                    got = (row["volume"], row["momentum"])
                    self.assertEqual(got, (engine.volume_score(vol, avg, chg >= 0), engine.momentum_A(chg)))
                    seen.add(got)
        self.assertTrue({(15, 8), (8, 10)} <= seen, sorted(seen))
        self.assertNotIn((15, 10), seen)

    def test_theoretical_a_maxima_match_help_text(self):
        # (c) 도움말의 98·96·93 = 항목별 최대의 합(거래량+모멘텀은 같은 날 최대 23) = 실제 build_row 가 낸 최대 행의 총점
        want = {k: int(n) for n, k in A_MAX_RE.findall(A_MAX_HELP)}
        self.assertEqual(want, {"한국 방어주": 98, "한국 일반": 96, "미국": 93})
        trend = {}
        for (above, rising), closes in INDEX_SERIES.items():
            out = self.index_trend_on(closes)
            self.assertEqual((out["above"], out["rising"]), (above, rising))
            trend[(above, rising)] = out["score"]
        self.assertEqual(trend, {(True, True): 15, (True, False): 10, (False, True): 7, (False, False): 3})
        tops = {"fundamental": max(engine.fundamental(y, b) for y in YOY_GRID for b in range(11)),
                "market_trend": max([*trend.values(), 8]),                   # 지수 추세를 못 만들면 build_row 는 8점
                "disparity_score": max(engine.disparity_score(d) for d in DISP_GRID),
                "alignment": max(engine.alignment_score(p, m20, m60) for p, m20, m60 in ALIGN_GRID),
                "volume+momentum": max(v + m for *_, v, m in _vol_mom_grid())}
        self.assertEqual(tops, {"fundamental": 20, "market_trend": 15, "disparity_score": 15, "alignment": 15, "volume+momentum": 23})
        flows, flags = ("buy", "neutral", "sell"), (False, True)
        risk = {"한국 방어주": max(engine.market_risk(f, hv, True, ih, fx, True)
                                for f in flows for hv in flags for ih in flags for fx in FX_GRID),
                "한국 일반": max(engine.market_risk(f, hv, False, ih, fx, True)
                              for f in flows for hv in flags for ih in flags for fx in FX_GRID),
                # 미국은 외국인 수급 자료가 없어 늘 중립(8번)이고 방어주 표시가 없다 — 표시를 붙이면 +2라 이 문구도 고쳐야 한다
                "미국": max(engine.market_risk("neutral", hv, False, ih, fx, True) for hv in flags for ih in flags for fx in FX_GRID)}
        self.assertEqual(risk, {"한국 방어주": 10, "한국 일반": 8, "미국": 5})
        fx_us = max(engine.fx_penalty(fx) for fx in FX_GRID if fx < 1490)    # 미국 환율 페널티는 1,490원 미만이면 0(따로 붙는다)
        self.assertEqual(fx_us, 0)
        upper = {k: sum(tops.values()) + risk[k] + (fx_us if k == "미국" else 0) for k in want}
        self.assertEqual(upper, want)
        for case, (_sym, _market, _extra, r) in A_MAX_ROWS.items():
            with self.subTest(case=case):
                row = self.build_a_max(case)
                self.assertEqual((row["type_v3_0"], row["fx_penalty"], row["cap_applied"]), ("A", 0, None))
                self.assertEqual({k: row[k] for k in A_MAX_CELLS}, A_MAX_CELLS)
                self.assertEqual(row["market_risk"], r)
                self.assertEqual((row["total"], row["total_before_cap"]), (want[case], want[case]))

    def test_help_sentence_on_screens(self):
        # 웹(index.html)과 앱 사본(npm run html 로 다시 만든 것) 둘 다 — 배점 줄 끝에 한 번. 실패 메시지에 HTML 전체를 찍지 않는다.
        for rel, html in _screens():
            with self.subTest(screen=rel):
                self.assertEqual(_a_help_line(html), A_HELP_HEAD + " · " + A_MAX_HELP)
                self.assertEqual(html.count(A_MAX_HELP), 1)

    def test_help_sentence_passes_copy_checks(self):
        # (d) 화면에 들어간 유형 A 배점 줄 전체와 새 문장: 금칙어(lint_copy·copy_guard) 없음, '최고'·'상승' 없음, 'N위' 없음,
        # 대칭 낱말(상승/하락·진입/이탈·▲/▼·강세/약세) 없음 — index.html 의 대칭 경고 수를 늘리지 않는다
        prof = lint_copy.get_profile("repo")
        sym_words = [w for pair in prof.symmetry for w in pair]
        for rel, html in _screens():
            line = _a_help_line(html)
            with self.subTest(screen=rel):
                self.assertTrue(line is not None and line.endswith(" = 100점 · " + A_MAX_HELP),
                                "도움말 유형 A 배점 줄이 실제 최대 점수 문장으로 끝나지 않는다")
                for t in (line, A_MAX_HELP):
                    self.assertEqual(lint_copy.check_text(t), [])
                    self.assertEqual(copy_guard.find_words(t), [])
                    self.assertIsNone(RANK_WORD.search(t))
                    self.assertEqual([w for w in sym_words if w in t], [])
                    self.assertEqual([w for w in ("최고", "상승") if w in t], [])
        self.assertIn("최대", A_MAX_HELP)                                      # '최고'는 금칙어라 '최대'


# ── 8번 미국 수급위험 5점 고정 (결정 F 기본안: 점수는 그대로, 행마다 수급 근거·가감 필드 + 화면 '자료 없음(중립 5점)') ──────────
# market_risk_basis: 그 행에 이번 실행의 외국인 수급 신호가 있었으면 "foreign_flow", 없었으면 "no_flow_data". 미국은 늘 "no_flow_data".
#   한국도 그 종목 수집이 실패했거나 절반 미만 성공으로 전 종목 중립 처리된 실행이면 "no_flow_data". 판정은 inp 의 수집 날짜
#   (flow_as_of — foreign_flow.enrich 가 성공한 종목에만 쓰고 전 종목 중립 처리 때 지운다)로 한다. 6번의 flow_as_of 행 필드는
#   이 항목보다 뒤 커밋이다(계획서 8번 마지막 줄).
# market_risk_adj: 수급위험에 실제로 가감한 항목(고정 순서). 외국인 수급(매수 +3 · 매도 -3)은 수급 자체라 이 목록에 넣지 않는다.
#   import_heavy 는 A 공식(scale20)에서 환율 1,520원 이상일 때만 — B·C·검토제외의 레거시 수급위험 값에는 나오지 않는다.
BASIS_FLOW, BASIS_NONE = "foreign_flow", "no_flow_data"
RISK_ADJ = (("high_vol", -3), ("defensive", 2), ("import_heavy", -2))     # engine.market_risk 의 가감과 그 순서
RISK_FLOW = {"buy": 3, "sell": -3}
# 화면 문구 — 계획서 8번 그대로. 계획서의 '변동성 −3'(U+2212)은 7번 도움말·화면 음수 표기('펀더 -24.9%')처럼 ASCII '-'로 쓴다.
RISK_NOTE = "자료 없음(중립 5점)"
RISK_LABEL = {"high_vol": "변동성 -3", "defensive": "방어주 +2", "import_heavy": "수입 비중 -2"}
RISK_NOTE_BARE = "자료 없음"                    # 화면이 모르는 가감 코드가 오면 '중립 5점 + 가감' 식을 단정하지 않는다
RISK_NOTE_JS = '["수급위험", x.market_risk ?? "—", 10, riskNote(x)]'    # 상세 A 수급위험 칸 옆(2번 손절 칸 '저점 이탈'과 같은 자리)
RISK_HELP = ("미국 종목과 그날 외국인 수급을 받지 못한 한국 종목은 수급 자료가 없어 중립 5점에 변동성 -3 · 방어주 +2 · "
             "수입 비중 -2(환율 1,520원 이상)만 반영 · 유형 A 상세의 수급위험 칸에 '" + RISK_NOTE + "'으로 표시")  # B·C 상세엔 그 칸이 없다
RISK_HELP_JS = 'React.createElement("b", null, "수급위험"), ": ' + RISK_HELP + '")'
NAVER_TREND = "https://m.stock.naver.com/api/stock/{code}/trend"        # foreign_flow.API
FLOW_DAY = D_LAST.isoformat()                 # 이번 실행의 수집 날짜(마지막 확정 세션)
STALE_DAY = "2026-11-20"                      # 예전 실행·손으로 넣은 수집 날짜 — 이번 행의 근거로 새면 안 된다
BUY5 = [120_000, 80_000, 3_500, 64_000, 614_278]    # 외국인 순매수 5일(오래된 순): 매수
SELL5 = [-v for v in BUY5]                          # 매도
MIXED5 = [5_000, -3_000, 2_000, -4_000, 0]          # 혼조: 중립(이것도 이번에 받은 실제 신호다)
NAVER_DOWN = OSError("시험: 네이버 응답 없음")         # 그 종목 수집 실패(foreign_flow.enrich 가 건너뛴다)
FLOW_STOCKS = [{"rank": i + 1, "name": f"수급{i + 1}", "ticker": f"00008{i + 1}.KS"} for i in range(6)]
KR_FLOW = {"flow_net5": 1, "flow_as_of": FLOW_DAY}  # foreign_flow.enrich 가 성공한 종목에 쓰는 값(판정과 함께)
INPUTS_STALE_FLOW = ("ticker,op_profit_yoy,yoy_as_of,lock,foreign_flow,flow_net5,flow_as_of,high_vol\n"
                     f"000081.KS,,,0,sell,-999,{STALE_DAY},1\n000082.KS,,,0,buy,999,{STALE_DAY},0\n"
                     f"000083.KS,,,0,buy,5,{STALE_DAY},0\n000084.KS,,,0,buy,5,{STALE_DAY},0\nTSTV,,,0,buy,7,{STALE_DAY},0\n")
# 야후 재무 타임시리즈(us_earnings.TS) — 영업이익 100 → 150 으로 YoY 50%
YAHOO_TS = {"timeseries": {"result": [{"meta": {"type": ["quarterlyOperatingIncome"]}, "quarterlyOperatingIncome": [
    {"asOfDate": "2025-09-30", "reportedValue": {"raw": 100.0}}, {"asOfDate": "2026-09-30", "reportedValue": {"raw": 150.0}}]}]}}


def risk_note(adj):
    """계획서 8번 문구: '자료 없음(중립 5점)'에 가감이 있으면 괄호 안에 덧붙인다."""
    return "자료 없음(" + ", ".join(["중립 5점"] + [RISK_LABEL[a] for a in adj]) + ")"


def risk_want(flow, adj):
    """수급위험 = 0~10 으로 자른 (중립 5 + 외국인 수급 + 가감)."""
    return max(0, min(10, 5 + RISK_FLOW.get(flow, 0) + sum(d for k, d in RISK_ADJ if k in adj)))


def naver_trend(vals, last=D_LAST):
    """네이버 외국인 순매수 일별 응답(foreign_flow.API 모양, 최신 순). vals 는 오래된 순 순매수량."""
    rows = [{"bizdate": d.strftime("%Y%m%d"), "foreignerPureBuyQuant": f"{v:+,}"}
            for d, v in zip(sessions(len(vals), last), vals)]
    return rows[::-1]


class _FlowResp(_Resp):
    def raise_for_status(self):                    # foreign_flow._signal 이 부른다(가짜 응답은 늘 200)
        return None


class FakeFlowHTTP(FakeHTTP):
    """야후(엔진·us_earnings)와 네이버(foreign_flow)를 같이 답하는 requests.get 대역 — 세 모듈은 같은 requests 를 쓴다."""

    def get(self, url, headers=None, timeout=None, **_kwargs):
        self.urls.append(url)
        if url not in self.routes:
            _unknown_url(url)
        return _FlowResp(self.routes[url])


class MarketRiskCase(EngineCase):
    """가짜 야후 일봉·네이버 외국인 수급·야후 재무 응답으로 inp 를 만들어 build_row 를 돌린다."""

    def setUp(self):
        super().setUp()
        engine.CONFIRMED = {"kr": D_LAST, "us": D_LAST}

    def serve(self, routes):
        http = FakeFlowHTTP(routes)
        self.patch(engine.requests, "get", http.get)
        return http

    @staticmethod
    def yahoo(*syms, closes=UPTREND):
        return {engine.YF.format(sym=s): yahoo_chart(closes) for s in syms}

    @staticmethod
    def naver(code, payload):
        return {NAVER_TREND.format(code=code): payload}

    @staticmethod
    def fund(market, yoy=45.0):
        f = ({"fund_source": "dart", "fund_as_of": "2026-12-14", "fund_period": "2026 3분기보고서"} if market == "kr"
             else {"fund_source": "yahoo", "fund_as_of": "2026-12-14", "fund_period": "2026-09-30 분기 영업이익"})
        return {"op_profit_yoy": yoy, **f}

    def rows(self, stocks, market, inp, fx=1450.0):
        out = {}
        for s in stocks:
            r = engine.build_row(s, market, fx, inp, None, None)
            self.assertIsNotNone(r, s["ticker"])
            out[s["ticker"]] = r
        return out

    def fallback(self, stocks, inp, filled):
        fn = getattr(engine, "foreign_flow_fallback", None)
        self.assertTrue(callable(fn), "engine.foreign_flow_fallback(절반 미만 성공 → 전 종목 중립 + 수집 날짜 삭제)가 없다 — "
                                      "main 의 처리를 함수로 꺼내야 main 을 부르지 않고 시험한다")
        return fn(stocks, inp, filled)

    @staticmethod
    def facts(rows):
        """행마다 (foreign_flow, market_risk_basis, market_risk_adj, market_risk)."""
        return {t: (r.get("foreign_flow"), r.get("market_risk_basis"), r.get("market_risk_adj"), r.get("market_risk"))
                for t, r in rows.items()}


class MarketRiskBasisTest(MarketRiskCase):
    """8번 market_risk_basis(계획서 8번 시험): 미국 행 · 한국 수급 성공 행 · 한국 그 종목 수집 실패 행 · 한국 전 종목 중립 처리 실행."""

    def test_us_rows_are_always_no_flow_data(self):
        # 미국은 외국인 수급 자료가 없다: us_earnings 가 넣는 'neutral'만 있고 수집 날짜가 없다 → 중립 5점에 가감만.
        # 날짜가 섞여 들어와도(있을 수 없는 입력) 미국은 늘 no_flow_data. 기존 필드(미국 foreign_flow null, market_risk)는 그대로.
        stocks = [{"rank": 1, "name": "미국 A", "ticker": "TSTUA"}, {"rank": 2, "name": "미국 A 날짜", "ticker": "TSTUB"},
                  {"rank": 3, "name": "미국 A 고변동", "ticker": "TSTUC"}]
        self.serve(self.yahoo(*(s["ticker"] for s in stocks)))
        inp = {"TSTUA": {**self.fund("us"), "foreign_flow": "neutral"},
               "TSTUB": {**self.fund("us"), "foreign_flow": "neutral", **KR_FLOW},
               "TSTUC": {**self.fund("us"), "foreign_flow": "neutral", "high_vol": "1"}}
        rows = self.rows(stocks, "us", inp)
        self.assertEqual({t: r["type_v3_0"] for t, r in rows.items()}, dict.fromkeys(inp, "A"))
        self.assertEqual(self.facts(rows), {"TSTUA": (None, BASIS_NONE, [], 5), "TSTUB": (None, BASIS_NONE, [], 5),
                                            "TSTUC": (None, BASIS_NONE, ["high_vol"], 2)})

    def test_kr_flow_success_and_own_failure_in_one_run(self):
        # 같은 실행에서 수급을 받은 종목(매수·매도·혼조 — 혼조의 '중립'도 받은 신호다)은 foreign_flow, 그 종목 수집만 실패한 행은
        # no_flow_data(foreign_flow 는 기본 'neutral'). 시장 단위로 정하면 실패한 행이 '외국인 수급 반영'으로 잘못 보인다.
        # 실패 꼴 셋: 응답 없음 · 빈 응답 · 유효한 날 2개(판정 불가). 성공 3/6 은 절반이라 전 종목 중립 처리는 없다.
        tickers = [s["ticker"] for s in FLOW_STOCKS]
        self.serve({**self.yahoo(*tickers), **self.naver("000081", naver_trend(BUY5)), **self.naver("000082", naver_trend(SELL5)),
                    **self.naver("000083", naver_trend(MIXED5)), **self.naver("000084", NAVER_DOWN),
                    **self.naver("000085", []), **self.naver("000086", naver_trend([5, 6]))})
        inp = {t: self.fund("kr") for t in tickers}
        filled = foreign_flow.enrich(FLOW_STOCKS, inp, D_LAST)
        self.assertEqual(filled, 3)
        self.assertEqual({t: inp[t].get("flow_as_of") for t in tickers},
                         {**dict.fromkeys(tickers[:3], FLOW_DAY), **dict.fromkeys(tickers[3:], None)})
        rows = self.rows(FLOW_STOCKS, "kr", inp)
        self.assertEqual(self.facts(rows), {
            "000081.KS": ("buy", BASIS_FLOW, [], 8), "000082.KS": ("sell", BASIS_FLOW, [], 2),
            "000083.KS": ("neutral", BASIS_FLOW, [], 5), "000084.KS": ("neutral", BASIS_NONE, [], 5),
            "000085.KS": ("neutral", BASIS_NONE, [], 5), "000086.KS": ("neutral", BASIS_NONE, [], 5)})

    def test_kr_all_neutral_run(self):
        # 절반 미만 성공(1/4) → 전 종목 중립 + 수집 날짜·합계 삭제(main 이 부르는 foreign_flow_fallback) → 받은 종목까지 모두
        # no_flow_data · foreign_flow 'neutral' · 수급위험은 중립 5점에 가감만(방어주 +2 는 남는다)
        stocks = FLOW_STOCKS[:4]
        tickers = [s["ticker"] for s in stocks]
        self.serve({**self.yahoo(*tickers), **self.naver("000081", naver_trend(BUY5)), **self.naver("000082", NAVER_DOWN),
                    **self.naver("000083", []), **self.naver("000084", naver_trend([5, 6]))})
        inp = {t: self.fund("kr") for t in tickers}
        inp["000081.KS"]["defensive"] = "1"
        filled = foreign_flow.enrich(stocks, inp, D_LAST)
        self.assertEqual((filled, inp["000081.KS"].get("foreign_flow")), (1, "buy"))    # 처리 전에는 받은 신호가 있다
        self.assertEqual(self.fallback(stocks, inp, filled), "failed")
        self.assertEqual({t: {k: inp[t].get(k) for k in ("foreign_flow", "flow_net5", "flow_as_of")} for t in tickers},
                         dict.fromkeys(tickers, {"foreign_flow": "neutral", "flow_net5": None, "flow_as_of": None}))
        rows = self.rows(stocks, "kr", inp)
        self.assertEqual(self.facts(rows), {"000081.KS": ("neutral", BASIS_NONE, ["defensive"], 7),
                                            **{t: ("neutral", BASIS_NONE, [], 5) for t in tickers[1:]}})

    def test_fallback_threshold_is_half(self):
        # main 과 같은 기준: 절반 이상 성공이면 'ok'(아무것도 바꾸지 않는다), 절반 미만이면 'failed'. 종목이 없으면 'ok'.
        for label, n, filled, want in (("4종목 중 2", 4, 2, "ok"), ("4종목 중 1", 4, 1, "failed"), ("3종목 중 1", 3, 1, "failed"),
                                       ("3종목 중 2", 3, 2, "ok"), ("종목 없음", 0, 0, "ok")):
            with self.subTest(case=label):
                stocks = FLOW_STOCKS[:n]
                inp = {s["ticker"]: {"foreign_flow": "buy", **KR_FLOW} for s in stocks}
                before = copy.deepcopy(inp)
                self.assertEqual(self.fallback(stocks, inp, filled), want)
                self.assertEqual(inp, before if want == "ok" else {t: {"foreign_flow": "neutral"} for t in before})

    def test_main_calls_the_fallback(self):
        # main 은 부르지 않는다(저장소 파일을 덮어쓴다). 소스에서: 외국인 수급 수집 뒤·한국 build_market 앞에서
        # flow_status = foreign_flow_fallback(kr_stocks, inp, kr_flow) 이고, main 안에 같은 처리(수급 필드 지우기)를 따로 두지 않는다.
        tree = ast.parse(inspect.getsource(_REAL_MAIN))
        calls = [n for n in ast.walk(tree) if isinstance(n, ast.Assign) and isinstance(n.value, ast.Call)
                 and getattr(n.value.func, "id", None) == "foreign_flow_fallback"]
        self.assertEqual(len(calls), 1, "main 이 foreign_flow_fallback 으로 전 종목 중립 처리를 하지 않는다")
        self.assertEqual([t.id for t in calls[0].targets if isinstance(t, ast.Name)], ["flow_status"])
        self.assertEqual([getattr(a, "id", None) for a in calls[0].value.args], ["kr_stocks", "inp", "kr_flow"])
        enrich = [n.lineno for n in ast.walk(tree) if isinstance(n, ast.Call) and getattr(n.func, "attr", None) == "enrich"
                  and getattr(n.func.value, "id", None) == "foreign_flow"]
        build = [n.lineno for n in ast.walk(tree) if isinstance(n, ast.Call) and getattr(n.func, "id", None) == "build_market"]
        self.assertTrue(enrich and build and max(enrich) < calls[0].lineno < min(build))
        pops = [n.args[0].value for n in ast.walk(tree) if isinstance(n, ast.Call) and getattr(n.func, "attr", None) == "pop"
                and n.args and isinstance(n.args[0], ast.Constant) and n.args[0].value in ("flow_as_of", "flow_net5")]
        self.assertEqual(pops, [])


class MarketRiskStaleTest(MarketRiskCase):
    """수집 날짜(flow_as_of)는 이번 실행의 foreign_flow.enrich 만 쓴다 — inputs.csv·직전 scores.json 이월·야후 실적 폴백에서 새지 않는다."""

    def test_load_inputs_drops_flow_columns(self):
        # inputs.csv 에 수급 열이 있어도(예전 열·손으로 넣은 값) 읽지 않는다. 고변동·방어주 같은 플래그는 그대로 읽는다.
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "inputs.csv"
            p.write_text(INPUTS_STALE_FLOW, encoding="utf-8")
            inp = engine.load_inputs(str(p))
        self.assertEqual(sorted(inp), ["000081.KS", "000082.KS", "000083.KS", "000084.KS", "TSTV"])
        self.assertEqual({t: [k for k in ("foreign_flow", "flow_net5", "flow_as_of") if k in r] for t, r in inp.items()},
                         dict.fromkeys(inp, []))
        self.assertEqual(inp["000081.KS"].get("high_vol"), "1")

    def test_pipeline_in_main_order(self):
        # main 순서 그대로: inputs.csv(예전 수급 열) → 직전 DART 값 이월(직전 행에 수급 필드) → 야후 실적 폴백(성공하면 foreign_flow
        # 'neutral' setdefault) → 이월 → 외국인 수급(000081 매수·000084 매도 성공, 000082·000083 실패) → 전 종목 중립 처리(2/4 는
        # 절반이라 하지 않음) → build_row. 예전 날짜가 남으면 수집이 실패한 000083(야후 폴백의 'neutral' + 예전 날짜)이
        # '외국인 수급 반영'으로 잘못 보인다.
        kr = FLOW_STOCKS[:4]
        us = [{"rank": 1, "name": "TSTV", "ticker": "TSTV"}]
        kr_t = [s["ticker"] for s in kr]
        old_kr = [{"ticker": "000082.KS", "op_profit_yoy": 12.0, "fund_source": "dart", "fund_as_of": "2026-12-01",
                   "fund_period": "2026 3분기보고서", "foreign_flow": "buy", "flow_net5": 77, "flow_as_of": STALE_DAY}]
        self.serve({**self.yahoo(*kr_t, "TSTV"), **self.naver("000081", naver_trend(BUY5)), **self.naver("000082", NAVER_DOWN),
                    **self.naver("000083", NAVER_DOWN), **self.naver("000084", naver_trend(SELL5)),
                    **{us_earnings.TS.format(sym=t): YAHOO_TS for t in kr_t + ["TSTV"]}})
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "inputs.csv"
            p.write_text(INPUTS_STALE_FLOW, encoding="utf-8")
            inp = engine.load_inputs(str(p))
        self.assertEqual(engine.carry_fundamentals(kr, inp, old_kr, D_LAST, origins=("dart",)), 1)
        self.assertEqual(us_earnings.enrich(kr, inp), 3)                     # 000082 는 이월값이 있어 건너뜀
        engine.carry_fundamentals(kr, inp, old_kr, D_LAST)
        filled = foreign_flow.enrich(kr, inp, D_LAST)
        self.assertEqual(filled, 2)
        self.assertEqual(self.fallback(kr, inp, filled), "ok")
        self.assertEqual(us_earnings.enrich(us, inp), 1)
        engine.carry_fundamentals(us, inp, None, D_LAST)
        self.assertEqual({t: (inp[t].get("flow_as_of"), inp[t].get("flow_net5")) for t in kr_t + ["TSTV"]},
                         {"000081.KS": (FLOW_DAY, sum(BUY5)), "000082.KS": (None, None), "000083.KS": (None, None),
                          "000084.KS": (FLOW_DAY, sum(SELL5)), "TSTV": (None, None)})
        rows = {**self.rows(kr, "kr", inp), **self.rows(us, "us", inp)}
        self.assertEqual(self.facts(rows), {
            "000081.KS": ("buy", BASIS_FLOW, ["high_vol"], 5),               # inputs.csv 고변동 플래그는 그대로(+3 -3)
            "000082.KS": ("neutral", BASIS_NONE, [], 5), "000083.KS": ("neutral", BASIS_NONE, [], 5),
            "000084.KS": ("sell", BASIS_FLOW, [], 2), "TSTV": (None, BASIS_NONE, [], 5)})


class MarketRiskPartsTest(EngineCase):
    """수급위험 점수와 가감 목록은 한 함수(engine.market_risk_parts)에서 — market_risk 는 그 점수를 그대로 돌려준다."""

    def test_parts_match_one_formula_on_full_grid(self):
        parts = getattr(engine, "market_risk_parts", None)
        self.assertTrue(callable(parts), "engine.market_risk_parts(수급위험 점수 + 실제 가감 목록을 한 곳에서)가 없다")
        bad, n = [], 0
        for flow, hv, df, ih, fx, scale20 in itertools.product(
                ("buy", "sell", "neutral", None, ""), (False, True), (False, True), (False, True),
                (None, 0, 1400.0, 1519.99, 1520, 1520.0, 1600.0), (True, False)):
            n += 1
            on = {"high_vol": hv, "defensive": df, "import_heavy": bool(scale20 and ih and fx and fx >= 1520)}
            adj = [k for k, _ in RISK_ADJ if on[k]]
            got = parts(flow, hv, df, ih, fx, scale20)
            score = engine.market_risk(flow, hv, df, ih, fx, scale20)
            if got != (risk_want(flow, adj), adj) or score != got[0] or type(score) is not int:
                bad.append((flow, hv, df, ih, fx, scale20, got, score))
        self.assertEqual(bad[:5], [], f"{len(bad)}/{n} 조합이 식과 다르다")
        first = parts("neutral", True, False, False, 1450.0, True)[1]
        first.append("시험")                                  # 돌려준 목록을 고쳐도 다음 행에 번지지 않는다(행마다 새 목록)
        self.assertEqual(parts("neutral", True, False, False, 1450.0, True)[1], ["high_vol"])


class MarketRiskAdjTest(MarketRiskCase):
    """8번 market_risk_adj: 고변동·방어주 행(계획서 8번 시험)과 수입 비중(A 공식, 환율 1,520원 이상) — 실제 build_row."""

    # 이름: ((티커, 시장, 종가, inp 에 더할 값, 환율), (유형, 근거, 가감, 수급위험))
    ROWS = {
        "kr_a_hv": (("000101.KS", "kr", UPTREND, {"foreign_flow": "buy", **KR_FLOW, "high_vol": "1"}, 1450.0),
                    ("A", BASIS_FLOW, ["high_vol"], 5)),
        "kr_a_def": (("000102.KS", "kr", UPTREND, {"foreign_flow": "buy", **KR_FLOW, "defensive": "1"}, 1450.0),
                     ("A", BASIS_FLOW, ["defensive"], 10)),
        "kr_a_hv_def": (("000103.KS", "kr", UPTREND, {"foreign_flow": "sell", **KR_FLOW, "high_vol": "1", "defensive": "1"},
                         1450.0), ("A", BASIS_FLOW, ["high_vol", "defensive"], 1)),
        "kr_a_imp_1519": (("000104.KS", "kr", UPTREND, {"foreign_flow": "neutral", **KR_FLOW, "import_heavy": "1"}, 1519.99),
                          ("A", BASIS_FLOW, [], 5)),
        "kr_a_imp_1520": (("000105.KS", "kr", UPTREND, {"foreign_flow": "neutral", **KR_FLOW, "import_heavy": "1"}, 1520.0),
                          ("A", BASIS_FLOW, ["import_heavy"], 3)),
        # B 레거시 계산에는 수입 비중이 없다. 매도 -3 · 고변동 -3 → -1 → 0 으로 자른다
        "kr_b_hv_imp": (("000106.KS", "kr", BASE + TAILS[3],
                         {"foreign_flow": "sell", **KR_FLOW, "high_vol": "1", "import_heavy": "1"}, 1600.0),
                        ("B", BASIS_FLOW, ["high_vol"], 0)),
        "kr_nodata_def": (("000107.KS", "kr", UPTREND, {"foreign_flow": "neutral", "defensive": "1"}, 1450.0),
                          ("A", BASIS_NONE, ["defensive"], 7)),
        "us_a_hv": (("TSTNV", "us", UPTREND, {"foreign_flow": "neutral", "high_vol": "1"}, 1450.0),       # NVDA·TSLA 꼴(계획서 8번)
                    ("A", BASIS_NONE, ["high_vol"], 2)),
        "us_a_all": (("TSTAL", "us", UPTREND, {"foreign_flow": "neutral", "high_vol": "1", "defensive": "1", "import_heavy": "1"},
                      1520.0), ("A", BASIS_NONE, ["high_vol", "defensive", "import_heavy"], 2)),
        "us_b_def": (("TSTBD", "us", BASE + TAILS[3], {"foreign_flow": "neutral", "defensive": "1"}, 1450.0),
                     ("B", BASIS_NONE, ["defensive"], 7)),
    }
    # 유형별 진짜 h(가짜 야후 응답으로 만든 것) — 조합 격자는 이 h 를 돌려 가며 build_row 만 돌린다
    TYPE_SRC = {"A": ("000091.KS", UPTREND, {}), "B": ("000092.KS", BASE + TAILS[3], {}),
                "C": ("000093.KS", BOX, {"lows": {len(BOX) - 1: 96.5}, "last_vol": 1_000_000}),
                "EXCLUDE": ("000094.KS", DECLINE, {})}

    def test_high_vol_defensive_and_import_heavy_rows(self):
        self.serve({engine.YF.format(sym=spec[0]): yahoo_chart(spec[2]) for spec, _ in self.ROWS.values()})
        got = {}
        for name, ((sym, market, _closes, extra, fx), _want) in self.ROWS.items():
            r = engine.build_row({"rank": 1, "name": "시험", "ticker": sym}, market, fx, {sym: {**self.fund(market), **extra}},
                                 None, None)
            got[name] = (r["type_v3_0"], r.get("market_risk_basis"), r.get("market_risk_adj"), r["market_risk"])
        self.assertEqual(got, {n: w for n, (_, w) in self.ROWS.items()})

    def test_every_combination_follows_one_formula(self):
        # 시장 × 유형(A·B·C·검토제외) × 실적(있음·없음=데이터대기) × 수급(매수·매도·중립·없음) × 수집 날짜(있음·없음) × 플래그 3개
        # × 환율(1,400 · 1,519.99 · 1,520): market_risk = 0~10 으로 자른 (5 + 수급 + market_risk_adj 의 가감), 기존 foreign_flow 필드
        # 그대로. no_flow_data 이고 수급이 중립·없음이면 화면 메모 그대로 '중립 5점 + 가감'이다.
        self.serve({engine.YF.format(sym=s): yahoo_chart(c, **kw) for s, c, kw in self.TYPE_SRC.values()})
        hs = {typ: engine.fetch_history(s, "kr") for typ, (s, _c, _kw) in self.TYPE_SRC.items()}
        cur = {}
        self.patch(engine, "fetch_history", lambda s, m, candle_days=120: cur["h"])
        bad, n, plain = [], 0, 0
        for market, typ, yoy, flow, dated, hv, df, ih, fx in itertools.product(
                ("kr", "us"), hs, (45.0, None), ("buy", "sell", "neutral", None), (True, False),
                (False, True), (False, True), (False, True), (1400.0, 1519.99, 1520.0)):
            cur["h"] = hs[typ]
            sym = "000095.KS" if market == "kr" else "TSTGR"
            c = self.fund(market, yoy)
            if flow is not None:
                c["foreign_flow"] = flow
            if dated:
                c.update(KR_FLOW)
            c.update({k: "1" for k, on in (("high_vol", hv), ("defensive", df), ("import_heavy", ih)) if on})
            row = engine.build_row({"rank": 1, "name": "시험", "ticker": sym}, market, fx, {sym: c}, None, None)
            n += 1
            on = {"high_vol": hv, "defensive": df, "import_heavy": ih and typ == "A" and fx >= 1520}
            adj = [k for k, _ in RISK_ADJ if on[k]]
            basis = BASIS_FLOW if market == "kr" and dated and flow is not None else BASIS_NONE
            want = (typ, (flow or "neutral") if market == "kr" else None, basis, adj, risk_want(flow, adj))
            got = (row["type_v3_0"], row["foreign_flow"], row.get("market_risk_basis"), row.get("market_risk_adj"),
                   row["market_risk"])
            if got != want:
                bad.append((market, typ, yoy, flow, dated, hv, df, ih, fx, got, want))
            if got[2] == BASIS_NONE and flow in ("neutral", None):
                plain += 1
                if row["market_risk"] != max(0, min(10, 5 + sum(d for k, d in RISK_ADJ if k in adj))):
                    bad.append(("메모 식", market, typ, flow, adj, row["market_risk"]))
        self.assertEqual(n, 2 * 4 * 2 * 4 * 2 * 8 * 3)
        self.assertEqual(bad[:5], [], f"{len(bad)}/{n} 조합이 식과 다르다")
        self.assertGreater(plain, 0)


class MarketRiskCaseRowsTest(CapCase):
    """앞 항목 시험 행 전부(유형 A·B·C·검토제외·데이터대기, 한국·미국)에 두 필드가 있고 수급위험이 그 식과 같다.
    이 입력에는 수집 날짜가 없어(앞 항목들이 판정 값만 넣었다) 모두 no_flow_data 다."""

    def test_fields_on_every_case_row(self):
        flows = {**{n: CASES[n][3].get("flow", "buy") for n in CASES}, **{n: CAP_CASES[n][4] for n in CAP_CASES}}
        rows = {n: self.build(n) for n in CASES}
        rows.update({n: self.build_cap(n) for n in CAP_CASES})
        self.assertEqual({r["type_v3_0"] for r in rows.values()} | {"pending" for r in rows.values() if r["total"] is None},
                         {"A", "B", "C", "EXCLUDE", "pending"})
        for name, row in rows.items():
            with self.subTest(name=name):
                adj = row.get("market_risk_adj")
                self.assertEqual(row.get("market_risk_basis"), BASIS_NONE)
                self.assertIsInstance(adj, list)
                self.assertEqual(adj, [k for k, _ in RISK_ADJ if k in adj])
                self.assertEqual(row["market_risk"], risk_want(flows[name], adj))


class RiskNoteScreenTest(MarketRiskCase):
    """8번 화면: 수급 자료가 없는 A 행 상세 수급위험 칸 옆 '자료 없음(중립 5점[, 가감])'(index.html riskNote 를 node 로) ·
    도움말 한 줄 · 금칙어 검사. 정렬 메뉴의 '시장위험'은 9번에서 뺐다(확인만)."""

    NOTE_JS = "process.stdout.write(JSON.stringify(DATA.map(riskNote)));\n"

    def test_note_texts(self):
        cases = {   # 이름: (행, 메모). null 은 메모 없음
            "가감 없음": ({"market_risk_basis": BASIS_NONE, "market_risk_adj": []}, RISK_NOTE),
            "고변동": ({"market_risk_basis": BASIS_NONE, "market_risk_adj": ["high_vol"]}, "자료 없음(중립 5점, 변동성 -3)"),
            "방어주": ({"market_risk_basis": BASIS_NONE, "market_risk_adj": ["defensive"]}, "자료 없음(중립 5점, 방어주 +2)"),
            "수입 비중": ({"market_risk_basis": BASIS_NONE, "market_risk_adj": ["import_heavy"]}, "자료 없음(중립 5점, 수입 비중 -2)"),
            "셋 다": ({"market_risk_basis": BASIS_NONE, "market_risk_adj": ["high_vol", "defensive", "import_heavy"]},
                     "자료 없음(중립 5점, 변동성 -3, 방어주 +2, 수입 비중 -2)"),
            "수급 반영": ({"market_risk_basis": BASIS_FLOW, "market_risk_adj": ["high_vol"]}, None),
            "옛 데이터(새 필드 없음)": ({"market_risk": 5, "foreign_flow": "neutral"}, None),
            "모르는 가감 코드": ({"market_risk_basis": BASIS_NONE, "market_risk_adj": ["high_vol", "toString"]}, RISK_NOTE_BARE),
            "가감 목록 없음": ({"market_risk_basis": BASIS_NONE}, RISK_NOTE_BARE),
            "행 없음": (None, None),
        }
        self.assertEqual(cases["셋 다"][1], risk_note([k for k, _ in RISK_ADJ]))
        for rel, html in _screens():
            with self.subTest(screen=rel):
                got = _run_score_tab(self, html, [r for r, _ in cases.values()], self.NOTE_JS)
                self.assertEqual(dict(zip(cases, got)), {k: w for k, (_, w) in cases.items()})

    def test_notes_for_engine_rows(self):
        # 엔진이 낸 A 행 그대로: 미국 고변동 A(NVDA·TSLA 꼴, 2점) · 미국 A(5점) · 한국 수집 실패 A + 방어주(7점) · 미국 A 가감 셋
        # (환율 1,520원, 2점) · 한국 수급 반영 A(메모 없음). 메모의 '중립 5 + 가감'이 칸의 점수와 같다.
        specs = {"us_hv": ("TSTNV", "us", {"foreign_flow": "neutral", "high_vol": "1"}, 1450.0),
                 "us": ("TSTKO", "us", {"foreign_flow": "neutral"}, 1450.0),
                 "kr_nodata_def": ("000111.KS", "kr", {"defensive": "1"}, 1450.0),
                 "us_all": ("TSTAL", "us", {"foreign_flow": "neutral", "high_vol": "1", "defensive": "1", "import_heavy": "1"}, 1520.0),
                 "kr_flow": ("000112.KS", "kr", {"foreign_flow": "buy", **KR_FLOW}, 1450.0)}
        want = {"us_hv": "자료 없음(중립 5점, 변동성 -3)", "us": RISK_NOTE, "kr_nodata_def": "자료 없음(중립 5점, 방어주 +2)",
                "us_all": "자료 없음(중립 5점, 변동성 -3, 방어주 +2, 수입 비중 -2)", "kr_flow": None}
        self.serve(self.yahoo(*(sym for sym, *_ in specs.values())))
        rows = {n: engine.build_row({"rank": 1, "name": "시험", "ticker": sym}, market, fx, {sym: {**self.fund(market), **extra}},
                                    None, None)
                for n, (sym, market, extra, fx) in specs.items()}
        self.assertEqual({n: (r["type_v3_0"], r["market_risk"]) for n, r in rows.items()},
                         {"us_hv": ("A", 2), "us": ("A", 5), "kr_nodata_def": ("A", 7), "us_all": ("A", 2), "kr_flow": ("A", 8)})
        for n, r in rows.items():
            if want[n]:
                self.assertEqual(5 + sum(d for k, d in RISK_ADJ if k in (r.get("market_risk_adj") or [])), r["market_risk"], n)
        for rel, html in _screens():
            with self.subTest(screen=rel):
                got = _run_score_tab(self, html, list(rows.values()), self.NOTE_JS)
                self.assertEqual(dict(zip(rows, got)), want)

    def test_note_is_wired_to_the_a_risk_cell(self):
        # 상세 A 항목 칸의 네 번째 값(메모) — 2번 손절 칸 '저점 이탈'과 같은 그리기. B·C 에는 수급위험 칸이 없다.
        for rel, html in _screens():
            with self.subTest(screen=rel):
                self.assertTrue(RISK_NOTE_JS in html, "상세 A 수급위험 칸에 riskNote(x) 메모가 없다")
                self.assertTrue("metrics.map(([k, v, mx, note]) =>" in html)
                self.assertEqual(html.count("riskNote(x)"), 1)

    def test_risk_cell_moves_a_long_note_below_the_label(self):
        # 360px 미리보기: 가감이 붙은 긴 메모가 칸 폭을 넘치면 '수급위험' 이름까지 줄어 '수급위/험'으로 끊겼다.
        # 칸(.kv)이 줄바꿈을 허용하면 긴 메모만 다음 줄로 내려가고 이름·점수는 한 줄 그대로다(짧은 칸은 그대로 한 줄).
        for rel, html in _screens():
            with self.subTest(screen=rel):
                rule = re.search(r"^\s*\.kv\{([^}]*)\}", html, re.M)
                self.assertIsNotNone(rule, "상세 칸 .kv 규칙이 없다")
                self.assertIn("flex-wrap:wrap", rule.group(1).replace(" ", ""),
                              "상세 칸 .kv 가 줄바꿈을 허용하지 않는다 — 긴 메모가 '수급위험' 이름을 끊는다")

    def test_help_line(self):
        # 도움말: 유형 A 배점 줄 다음(유형 B 줄 앞)에 수급위험 줄 한 번. 7번 유형 A 문장은 그대로. 정렬 메뉴 '시장위험'은 없다(9번).
        for rel, html in _screens():
            with self.subTest(screen=rel):
                self.assertEqual(html.count(RISK_HELP_JS), 1, "도움말 수급위험 줄이 없다(또는 두 번 있다)")
                a = html.find('React.createElement("b", null, "유형 A")')
                r = html.find(RISK_HELP_JS)
                b = html.find('React.createElement("b", null, "유형 B")')
                self.assertTrue(0 <= a < r < b, "수급위험 줄이 유형 A 줄과 유형 B 줄 사이에 없다")
                self.assertEqual(_a_help_line(html), A_HELP_HEAD + " · " + A_MAX_HELP)
                self.assertFalse("시장위험" in html, "정렬 메뉴 '시장위험'이 남아 있다(9번에서 뺐다)")

    def test_texts_pass_copy_checks(self):
        # 새 화면 문구 모두: 금칙어(lint_copy·copy_guard) 없음, 'N위' 없음, 대칭 낱말(상승/하락·진입/이탈·▲/▼·강세/약세) 없음,
        # '최고'·'상승' 없음. 빼기는 ASCII '-'(7번과 같다)
        prof = lint_copy.get_profile("repo")
        sym_words = [w for pair in prof.symmetry for w in pair]
        texts = [RISK_NOTE, RISK_NOTE_BARE, risk_note([k for k, _ in RISK_ADJ]), *RISK_LABEL.values(), "수급위험: " + RISK_HELP]
        for t in texts:
            with self.subTest(text=t):
                self.assertEqual(lint_copy.check_text(t), [])
                self.assertEqual(copy_guard.find_words(t), [])
                self.assertIsNone(RANK_WORD.search(t))
                self.assertEqual([w for w in sym_words if w in t], [])
                self.assertEqual([w for w in ("최고", "상승", "−") if w in t], [])


# ── 4번 낡은 실적 (결정 C 기본안 · C-2 권장 · C-4 권장) ───────────────────────────────────────────────────
# 낡음 = 기준일 > 기한 + 여유 7일. 기한 = 다음 분기 끝 N(기간 종료일 E + 3개월의 말일) + (N 이 결산월이면 연간, 아니면 분기) 일수.
# 기준일은 시계가 아니라 그 시장의 확정 세션(engine.CONFIRMED). 유니버스(main 만 universe=True, 상장 1년 이상)는 한국 45/90 ·
# 미국 40/60일, 그 밖(발굴·신규 상장·universe 없음)은 한국 60/90 · 미국 45/90일. 결산월을 모르면 연간(긴 쪽), 한국은 12월.
# 점수·게이트·라벨은 낡음과 상관없다(결정 C 기본안: 점수 유지 + fund_stale 표시 + 화면 메모 + health.warnings).
DART_URL = f"{dart.BASE}/fnlttSinglAcnt.json"     # 단일회사 주요계정 — 보고서마다 주소가 같고 params(연도·보고서 코드)만 다르다
DART_NONE = {"status": "013", "message": "조회된 데이타가 없습니다."}     # 그 보고서 없음(실제 응답 그대로, 'list' 없음)
DART_SLOTS = [(y, rc) for y in (2026, 2025) for rc in ("11011", "11014", "11012", "11013")]   # dart 가 보는 순서(올해 → 작년)
DART_TODAY = datetime.date(2026, 12, 17)          # dart 의 '올해'(dart.date.today)를 고정한다
FUND_TODAY = datetime.date(2026, 12, 17)          # 이월 120일을 재는 날(carry_fundamentals 의 today)
US_STALE_DAY = datetime.date(2026, 12, 18)        # 미국 12/18 세션 확정(12/19 오전 KST 실행) — NVDA형 07-31 값이 낡는 첫 기준일
FAKE_KEY = "TEST-NOT-A-KEY"                       # 가짜 DART 키(진짜 키는 쓰지 않는다)
CORP = {"138040": "00138040", "000810": "00000810", "055550": "00055550", "005930": "00005930", "000121": "00000121",
        "000091": "00000091", "000092": "00000092", "000093": "00000093"}
FUND_KEYS = ("fund_period_end", "fund_fy_month", "fund_stale", "fund_due")
STALE_NOTE = "실적 기간 오래됨"                    # 계획서 4번 화면 문구 그대로
FUND_SKIP = "확정 세션을 몰라 실적 기간 판정 생략"   # 계획서 4번 data_quality 사유 그대로
US_STALE_WARN = "미국 실적 기간 오래됨 3종목: NVDA·WMT·CRWD"   # health.warnings 예(결정 D7)
FUND_NOTE_JS = "process.stdout.write(JSON.stringify(DATA.map(fundNote)));\n"
FUND_CELLS = ('["펀더", x.fundamental ?? "—", 20, fundNote(x)]', '["펀더", x.fundamental ?? "—", 15, fundNote(x)]')
# inp 의 실적 값(엔진이 만드는 모양). 기간 종료일·결산월이 함께 실린다.
DART3Q = {"fund_source": "dart", "fund_as_of": "2026-12-14", "fund_period": "2026 3분기보고서", "fund_period_end": "2026-09-30",
          "fund_fy_month": 12}
DART3Q_PRETAX = dict(DART3Q, fund_period="2026 3분기보고서 세전이익")
DART_H1 = {"fund_source": "dart", "fund_as_of": "2026-12-14", "fund_period": "2026 반기보고서", "fund_period_end": "2026-06-30",
           "fund_fy_month": 12}
NVDA_FRESH = {"ticker": "NVDA", "op_profit_yoy": 50, "fund_source": "yahoo", "fund_as_of": "2026-12-17",
              "fund_period": "2026-07-31 분기 영업이익", "fund_period_end": "2026-07-31", "fund_fy_month": 1, "foreign_flow": "neutral"}


def stk(*tickers):
    return [{"rank": i + 1, "name": t, "ticker": t} for i, t in enumerate(tickers)]


def ts_url(sym):
    return us_earnings.TS.format(sym=sym)


def fixed_date_class(d):
    """today() 가 d 인 date 대역(dart 의 '올해'를 고정한다)."""
    class _FixedDate(datetime.date):
        @classmethod
        def today(cls):
            return datetime.date(d.year, d.month, d.day)
    return _FixedDate


def dart_is(fs, name, cur, prev, end, add=None, dt=True):
    """DART 손익계산서(IS) 한 행(실제 응답의 키). 분기 보고서의 thstrm_dt 는 누적 범위('2026.01.01 ~ 2026.09.30')지만 금액은 그
    3개월 값이다. add=(당기 누적, 전기 누적)은 thstrm_add_amount·frmtrm_add_amount — 쓰면 메리츠 -2.4 처럼 틀린 값이 나온다."""
    y = end[:4]
    r = {"rcept_no": "20261116000001", "bsns_year": y, "corp_code": "00000000", "fs_div": fs,
         "fs_nm": "연결재무제표" if fs == "CFS" else "재무제표", "sj_div": "IS", "sj_nm": "손익계산서", "account_nm": name,
         "thstrm_nm": "제 10 기", "thstrm_amount": cur, "frmtrm_nm": "제 9 기", "frmtrm_amount": prev, "ord": "1", "currency": "KRW"}
    if dt:
        r["thstrm_dt"] = f"{y}.01.01 ~ {end}"
    if add:
        r["thstrm_add_amount"], r["frmtrm_add_amount"] = add
    return r


def dart_bs(fs, end):
    """재무상태표(BS) 행: thstrm_dt 가 '2026.09.30 현재'('~' 없음)."""
    return {"fs_div": fs, "sj_div": "BS", "sj_nm": "재무상태표", "account_nm": "자산총계", "thstrm_dt": f"{end} 현재",
            "thstrm_amount": "1,000,000", "frmtrm_amount": "900,000", "currency": "KRW"}


def dart_ok(*rows):
    return {"status": "000", "message": "정상", "list": list(rows)}


def dart_reports(code6, by_slot):
    """{(연도, 보고서 코드): 응답} → FakeFundHTTP 의 DART 표 {(corp_code, 연도, 보고서 코드): 응답}."""
    return {(CORP[code6], y, rc): v for (y, rc), v in by_slot.items()}


# 메리츠금융지주 2026 3분기(실제 금액): 정확한 '영업이익'이 없고 '영업이익(손실)'·'법인세차감전 순이익'만 있다.
# C-2 권장 = 연결 세전이익 3개월 YoY -24.9('영업이익(손실)'이면 -39.7, 누적 금액이면 -2.4 — 둘 다 쓰지 않는다).
MERITZ_Q3 = dart_ok(
    dart_is("CFS", "영업이익(손실)", "519,945,603,420", "862,313,205,452", "2026.09.30",
            add=("1,522,000,000,000", "1,700,000,000,000")),
    dart_is("CFS", "법인세차감전 순이익", "669,797,929,942", "892,334,955,572", "2026.09.30",
            add=("2,000,000,000,000", "2,049,180,327,869")),
    dart_is("CFS", "당기순이익(손실)", "497,000,000,000", "662,000,000,000", "2026.09.30"),
    dart_bs("CFS", "2026.09.30"),
    dart_is("OFS", "영업이익(손실)", "24,856,000,000", "-46,715,000,000", "2026.09.30"),
    dart_is("OFS", "법인세차감전 순이익", "24,682,000,000", "-47,075,000,000", "2026.09.30"))
MERITZ_H1 = dart_ok(   # 반기도 '영업이익(손실)'(옛 코드는 여기서도 못 찾고 1분기로 내려갔다)
    dart_is("CFS", "영업이익(손실)", "1,000,000,000,000", "900,000,000,000", "2026.06.30"),
    dart_is("CFS", "법인세차감전 순이익", "1,100,000,000,000", "1,000,000,000,000", "2026.06.30"))
MERITZ_Q1 = dart_ok(   # 1분기 정정본: 연결 '영업이익'(YoY 18.4) · 별도 '영업이익(손실)'(섞인 이름)
    dart_is("CFS", "영업이익", "854,828,696,134", "721,743,012,746", "2026.03.31"),
    dart_is("CFS", "법인세차감전 순이익", "900,000,000,000", "800,000,000,000", "2026.03.31"),
    dart_is("OFS", "영업이익(손실)", "10,000,000,000", "9,000,000,000", "2026.03.31"))
FIRE_Q3 = dart_ok(     # 삼성화재 2026 3분기: 연결 세전이익 YoY -7.8('영업이익(손실)'이면 -13.0)
    dart_is("CFS", "영업이익(손실)", "600,000,000,000", "690,000,000,000", "2026.09.30"),
    dart_is("CFS", "법인세차감전 순이익", "652,197,948,388", "707,573,978,835", "2026.09.30"))
OP_Q3 = dart_ok(       # 비금융(삼성전자형): 연결·별도 모두 정확한 '영업이익' — 지금처럼 연결 '영업이익'(YoY 32.5)
    dart_is("CFS", "영업이익", "12,166,000,000,000", "9,183,000,000,000", "2026.09.30"),
    dart_is("CFS", "법인세차감전 순이익", "13,000,000,000,000", "9,000,000,000,000", "2026.09.30"),
    dart_is("OFS", "영업이익", "9,000,000,000,000", "8,000,000,000,000", "2026.09.30"))
OP_H1 = dart_ok(dart_is("CFS", "영업이익", "1,200", "1,000", "2026.06.30"))
OP_Q1 = dart_ok(dart_is("CFS", "영업이익", "1,100", "1,000", "2026.03.31"))
NO_ACCOUNT_Q3 = dart_ok(dart_is("CFS", "영업이익(손실)", "1,000", "900", "2026.09.30"),   # 두 계정 모두 없다
                        dart_is("CFS", "당기순이익(손실)", "800", "700", "2026.09.30"))
BLANK_OP_Q3 = dart_ok(dart_is("CFS", "영업이익", "-", "-", "2026.09.30"),               # '영업이익'은 있는데 금액이 비었다
                      dart_is("CFS", "법인세차감전 순이익", "1,100", "1,000", "2026.09.30"))


def yahoo_ts(sym, series, ccy="USD"):
    """야후 재무 타임시리즈 응답(us_earnings.TS 모양). series = {형식: [(asOfDate, 값), …]}, 빈 목록은 값이 없는 형식(meta 만).
    결과 순서는 요청과 상관없이 오므로(meta.type 으로 읽어야 한다) 여기서는 거꾸로 넣는다."""
    out = []
    for ty, pts in series.items():
        r = {"meta": {"symbol": [sym], "type": [ty]}}
        if pts:
            r["timestamp"] = [int(datetime.datetime.strptime(d, "%Y-%m-%d").replace(tzinfo=datetime.timezone.utc).timestamp())
                              for d, _ in pts]
            r[ty] = [{"dataId": 20100, "asOfDate": d, "periodType": "12M" if ty.startswith("annual") else "3M",
                      "currencyCode": ccy, "reportedValue": {"raw": float(v), "fmt": f"{v}"}} for d, v in pts]
        out.append(r)
    return {"timeseries": {"result": out[::-1], "error": None}}


Q_0731 = ["2025-07-31", "2025-10-31", "2026-01-31", "2026-04-30", "2026-07-31"]
Q_0930 = ["2025-09-30", "2025-12-31", "2026-03-31", "2026-06-30", "2026-09-30"]
Q_0630 = ["2025-06-30", "2025-09-30", "2025-12-31", "2026-03-31", "2026-06-30"]
ANNUAL_DEC = [("2024-12-31", 1.0), ("2025-12-31", 2.0)]


def ts_series(dates, first, last):
    """마지막 점만 last, 나머지(전년 동분기 포함)는 first."""
    return [(d, first) for d in dates[:-1]] + [(dates[-1], last)]


def kr_pretax_ts(sym, dates, first, last):
    """금융사 꼴 야후 응답: 영업이익 형식은 값 없음(meta 만), 세전이익만, 12월 결산(annual)."""
    return yahoo_ts(sym, {"quarterlyOperatingIncome": [], "quarterlyPretaxIncome": ts_series(dates, first, last),
                          "annualNetIncome": ANNUAL_DEC}, "KRW")


NVDA_TS = yahoo_ts("NVDA", {"quarterlyOperatingIncome": ts_series(Q_0731, 100, 150), "quarterlyPretaxIncome": ts_series(Q_0731, 100, 140),
                            "quarterlyNetIncome": ts_series(Q_0731, 100, 130),
                            "annualNetIncome": [("2025-01-31", 1000.0), ("2026-01-31", 2000.0)]})   # 1월 결산
AVGO_TS = yahoo_ts("AVGO", {"quarterlyOperatingIncome": ts_series(Q_0731, 100, 120),
                            "annualNetIncome": [("2024-10-31", 10.0), ("2025-10-31", 20.0)]})       # 10월 결산
SHINHAN_TS_Q3 = kr_pretax_ts("055550.KS", Q_0930, 1950.623, 2111.207)                              # 세전이익 3분기 8.2 → 8
FIRE_TS_H1 = kr_pretax_ts("000810.KS", Q_0630, 100.0, 117.9)                                       # 세전이익 반기에서 멈춤 17.9 → 18
MERITZ_TS_Q3 = kr_pretax_ts("138040.KS", Q_0930, 892.334955572, 669.797929942)                     # 세전이익 3분기 -24.9 → -25
OP_TS_Q3 = yahoo_ts("000121.KS", {"quarterlyOperatingIncome": ts_series(Q_0930, 100, 110), "annualNetIncome": ANNUAL_DEC}, "KRW")


def gems_row(ticker, **kw):
    """gems_timing.json 한 행 모양(FIELDS 의 저장 이름만 — fund_period_end·fund_fy_month 없음) + ticker(gt.run 이 붙인다)."""
    r = dict.fromkeys(name for name, _ in gt.FIELDS)
    r.update(kw)
    r["ticker"] = ticker
    return r


class FakeFundHTTP:
    """requests.get 대역(dart·us_earnings·engine 은 같은 requests 를 쓴다). DART 주요계정은 params 의 (corp_code, 연도, 보고서 코드)로
    찾고(등록하지 않은 보고서는 dart_default — 기본 '013'), 야후 재무·일봉은 주소로 찾는다(모르는 주소는 시험 실패).
    예외를 등록하면 그 요청이 실패한다(네트워크 오류 대역)."""

    def __init__(self, dart_reports=None, routes=None, dart_default=None):
        self.dart = dict(dart_reports or {})
        self.routes = dict(routes or {})
        self.dart_default = DART_NONE if dart_default is None else dart_default
        self.calls = []                      # ("dart", corp, 연도, 코드) 또는 (주소, params)

    def get(self, url, headers=None, timeout=None, params=None, **_kwargs):
        p = dict(params or {})
        if url == DART_URL:
            key = (p.get("corp_code"), int(p.get("bsns_year")), p.get("reprt_code"))
            self.calls.append(("dart",) + key)
            return _FlowResp(self.dart.get(key, self.dart_default))
        self.calls.append((url, p))
        if url not in self.routes:
            _unknown_url(url)
        return _FlowResp(self.routes[url])

    def dart_slots(self, corp):
        return [(c[2], c[3]) for c in self.calls if c[0] == "dart" and c[1] == corp]

    def count(self, url):
        return sum(1 for c in self.calls if c[0] == url)

    def params(self, url):
        return [c[1] for c in self.calls if c[0] == url]


class FundCase(EngineCase):
    """4번 시험 공통: 가짜 DART·야후 응답, dart 의 '올해' 고정, us_earnings 모듈 기록(결산월·갈래) 되돌리기, 확정 세션."""

    def setUp(self):
        super().setUp()
        engine.INDEX_STORE = {}                    # 1번: 지수 저장소는 시험이 넣는다(빈 것)
        engine.CONFIRMED = {"kr": D_LAST, "us": US_LAST}
        self.patch(dart, "date", fixed_date_class(DART_TODAY))
        self.patch(dart, "load_corp_map", lambda key: dict(CORP))
        for name in ("FY_MONTH", "YOY_BASIS"):               # 모듈 기록(티커 → 결산월·갈래) — 시험 뒤 되돌린다
            rec = getattr(us_earnings, name, None)
            if isinstance(rec, dict):
                self.addCleanup(lambda rec=rec, snap=dict(rec): (rec.clear(), rec.update(snap)))

    def serve(self, dart_reports=None, routes=None, dart_default=None):
        http = FakeFundHTTP(dart_reports, routes, dart_default)
        self.patch(engine.requests, "get", http.get)
        return http

    def need_kw(self, fn, name):
        if name not in inspect.signature(fn).parameters:
            self.fail(f"engine.{fn.__name__} 에 {name} 키워드가 없다(계획서 4번 — main 만 universe=True, 기본 False)")

    def carry(self, stocks, inp, old, origins=("dart", "yahoo"), universe=None, today=FUND_TODAY):
        kw = {"origins": origins}
        if universe is not None:
            self.need_kw(engine.carry_fundamentals, "universe")
            kw["universe"] = universe
        return engine.carry_fundamentals(stocks, inp, old, today, **kw)

    def row(self, sym, market, inp, universe=None, mkt=None):
        kw = {}
        if universe is not None:
            self.need_kw(engine.build_row, "universe")
            kw["universe"] = universe
        r = engine.build_row({"rank": 1, "name": "시험", "ticker": sym}, market, 1450.0, inp, None, mkt, **kw)
        self.assertIsNotNone(r, sym)
        return r


class FundRulesTest(EngineCase):
    """fund_rules(공용 모듈): 기간 종료일 파싱(두 형식) · 다음 보고서 기한 · 낡음(여유 7일)."""

    def fn(self, name):
        f = getattr(fund_rules, name, None)
        self.assertTrue(callable(f), f"fund_rules.{name} 이 없다(4번 공용 함수)")
        return f

    def test_period_end_parses_both_formats(self):
        # DART '2026 3분기보고서'(+ ' 세전이익') → 보고서 기간 끝, 야후 '2026-09-30 분기 영업이익'(세전이익·순이익) → 그 날짜.
        # 수동 입력·수동 고정·모르는 문자열은 None(예외 없음).
        pe = self.fn("period_end")
        cases = {"2026 3분기보고서": "2026-09-30", "2026 3분기보고서 세전이익": "2026-09-30", "2026 반기보고서": "2026-06-30",
                 "2026 1분기보고서": "2026-03-31", "2025 사업보고서": "2025-12-31", "2025 사업보고서 세전이익": "2025-12-31",
                 "2026-07-31 분기 영업이익": "2026-07-31", "2026-09-30 분기 세전이익": "2026-09-30",
                 "2026-06-30 분기 순이익": "2026-06-30", "수동 입력": None, "수동 고정": None, "": None, None: None,
                 "분기": None, "2026 4분기보고서": None, "2026-13-45 분기 영업이익": None, 20260930: None}
        self.assertEqual({k: pe(k) for k in cases}, cases)

    def test_due_dates(self):
        due = self.fn("due_date")
        cases = [   # (기간 종료일, 결산월, 시장, 늦은 쪽?, 기한)
            ("2026-06-30", 12, "kr", False, "2026-11-14"),    # 한국 반기 → 다음 분기 끝 09-30 + 45일 = 11-14(토) — 영업일로 미루지 않는다
            ("2026-06-30", 12, "kr", True, "2026-11-29"),     # 발굴·신규 상장: 60일
            ("2026-09-30", 12, "kr", False, "2027-03-31"),    # 다음 분기 끝 12-31 이 결산월 → 사업보고서 90일
            ("2026-07-31", 1, "us", False, "2026-12-10"),     # NVDA형(1월 결산): 10-31 은 분기 끝 → 10-Q 40일
            ("2026-07-31", 10, "us", False, "2026-12-30"),    # AVGO형(10월 결산): 10-31 이 회계연도 말 → 10-K 60일
            ("2026-07-31", None, "us", False, "2026-12-30"),  # 결산월 모름 → 연간(긴 쪽) — 틀려도 늦게 잡는다
            ("2026-07-31", 1, "us", True, "2026-12-15"),      # 발굴: 10-Q 45일
            ("2026-07-31", None, "us", True, "2027-01-29"),   # 발굴: 10-K 90일
            ("2026-08-31", 5, "us", False, "2027-01-09"),     # ORCL형(5월 결산)
            ("2026-11-30", None, "us", False, "2027-04-29"),  # 다음 분기 끝 = 2월 말일(2027-02-28)
            # 연간 일수는 다음 분기 끝 N 의 달이 결산월일 때만 — 기간 종료일 E 의 달은 상관없다. E 가 회계연도 말인 값의 다음 보고서는 분기 보고서다.
            ("2026-06-30", 6, "us", False, "2026-11-09"),     # MSFT형(6월 결산): N 09-30 → 10-Q 40일(연간 60일이면 11-29)
            ("2025-12-31", 12, "kr", False, "2026-05-15"),    # DART 2025 사업보고서 값: N 03-31 → 1분기보고서 45일
        ]
        self.assertEqual([due(e, fy, mk, late) for e, fy, mk, late, _ in cases], [w for *_, w in cases])
        self.assertIsNone(due(None, 12, "kr", False))
        self.assertIsNone(due("수동 입력", 12, "kr", False))

    def test_stale_after_seven_days_of_grace(self):
        stale = self.fn("is_stale")
        self.assertEqual(datetime.date(2026, 11, 14).weekday(), 5)                         # 한국 반기 값 기한 11-14 는 토요일
        self.assertEqual([stale("2026-11-14", datetime.date(2026, 11, d)) for d in (14, 21, 22)], [False, False, True])
        self.assertEqual([stale("2026-12-10", d) for d in (datetime.date(2026, 12, 17), US_STALE_DAY)], [False, True])
        self.assertFalse(stale(None, D_LAST))                                              # 기한 모름
        self.assertFalse(stale("2026-11-14", None))                                        # 기준일(확정 세션) 모름 → 판정 생략


class DartPickTest(FundCase):
    """dart: C-2 권장(정확한 '영업이익'이 없으면 같은 보고서의 '법인세차감전 순이익' + ' 세전이익') · C-4 권장(최신 보고서에서
    값을 못 찾으면 옛 보고서로 내려가지 않고 None — 옛 보고서에 값이 있을 때만 실행마다 경고 1줄) · 기간 종료일 · 결산월 12."""

    def info(self, code6, by_slot):
        fn = getattr(dart, "latest_op_profit_info", None)
        self.assertTrue(callable(fn), "dart.latest_op_profit_info(값·기간명·기간 종료일·결산월)가 없다")
        http = self.serve(dart_reports(code6, by_slot))
        got = fn(FAKE_KEY, CORP[code6]) or {}
        return {k: got.get(k) for k in ("yoy", "period", "period_end", "fy_month")}, http

    def enrich(self, stocks, inp):
        buf = io.StringIO()
        # 표준 오류도 함께 잡는다 — traceback.print_exc·logging 으로 예외 문구(인증키가 든 요청 주소)가 새는 것도 시험이 보아야 한다
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            filled = dart.enrich(stocks, FAKE_KEY, inp)
        return filled, buf.getvalue()

    def test_financial_report_uses_pretax_income(self):
        # 메리츠 3분기: '영업이익(손실)'·법인세차감전 순이익 → 연결 세전이익 3개월 YoY -24.9, 기간명 '… 세전이익'. 최신 보고서에서 끝난다.
        got, http = self.info("138040", {(2026, "11014"): MERITZ_Q3, (2026, "11012"): MERITZ_H1, (2026, "11013"): MERITZ_Q1})
        self.assertEqual(got, {"yoy": -24.9, "period": "2026 3분기보고서 세전이익", "period_end": "2026-09-30", "fy_month": 12})
        self.assertEqual(http.dart_slots(CORP["138040"]), DART_SLOTS[:2])
        # 반환 모양을 지킨 옛 함수(발굴 탭도 dart 를 쓴다): (값, 기간명) 2-튜플
        self.assertEqual(dart.latest_op_profit(FAKE_KEY, CORP["138040"]), (-24.9, "2026 3분기보고서 세전이익"))
        got, _ = self.info("000810", {(2026, "11014"): FIRE_Q3})
        self.assertEqual(got, {"yoy": -7.8, "period": "2026 3분기보고서 세전이익", "period_end": "2026-09-30", "fy_month": 12})

    def test_exact_operating_income_is_used_as_before(self):
        # 비금융(정확한 '영업이익'): 지금과 같은 값(연결 우선)·기간명. 섞인 이름(연결 '영업이익' · 별도 '영업이익(손실)')도 연결 '영업이익'.
        got, _ = self.info("005930", {(2026, "11014"): OP_Q3})
        self.assertEqual(got, {"yoy": 32.5, "period": "2026 3분기보고서", "period_end": "2026-09-30", "fy_month": 12})
        got, _ = self.info("138040", {(2026, "11013"): MERITZ_Q1})
        self.assertEqual(got, {"yoy": 18.4, "period": "2026 1분기보고서", "period_end": "2026-03-31", "fy_month": 12})
        # 이름은 공백을 모두 지우고 정확히 같을 때만: '법인세차감전순이익'(붙여 씀)도 세전이익, '영업이익(손실)'은 영업이익이 아니다
        joined = dart_ok(dart_is("CFS", "영업이익(손실)", "500", "400", "2026.09.30"),
                         dart_is("CFS", "법인세차감전순이익", "1,100", "1,000", "2026.09.30"))
        got, _ = self.info("000091", {(2026, "11014"): joined})
        self.assertEqual(got, {"yoy": 10.0, "period": "2026 3분기보고서 세전이익", "period_end": "2026-09-30", "fy_month": 12})
        # 기간 종료일은 고른 행의 thstrm_dt '~' 뒤 날짜, 없으면 보고서 코드의 기간 끝(반기 06-30). 작년 사업보고서는 12-31.
        got, _ = self.info("000092", {(2026, "11012"): dart_ok(dart_is("CFS", "영업이익", "1,200", "1,000", "2026.06.30", dt=False))})
        self.assertEqual(got, {"yoy": 20.0, "period": "2026 반기보고서", "period_end": "2026-06-30", "fy_month": 12})
        got, _ = self.info("000093", {(2025, "11011"): dart_ok(dart_is("CFS", "영업이익", "1,100", "1,000", "2025.12.31"))})
        self.assertEqual(got, {"yoy": 10.0, "period": "2025 사업보고서", "period_end": "2025-12-31", "fy_month": 12})

    def test_period_end_prefers_the_row_dates(self):
        # 기간 종료일은 고른 행의 thstrm_dt '~' 뒤 날짜가 먼저고, 없거나 못 읽을 때만 보고서 코드의 기간 끝이다. 12월 결산 종목은 둘이 늘
        # 같아 실데이터로는 가를 수 없으므로 다른 날짜(05-31)를 넣은 가짜 행으로 본다. 못 읽는 날짜(13월)는 반기 기간 끝 06-30.
        for end, want in (("2026.05.31", "2026-05-31"), ("2026.13.45", "2026-06-30")):
            with self.subTest(thstrm_end=end):
                got, _ = self.info("000092", {(2026, "11012"): dart_ok(dart_is("CFS", "영업이익", "1,200", "1,000", end))})
                self.assertEqual(got, {"yoy": 20.0, "period": "2026 반기보고서", "period_end": want, "fy_month": 12})

    def test_latest_report_without_a_value_does_not_fall_back(self):
        # C-4 권장: 최신 보고서(2026 3분기)에 두 계정이 다 없거나(000091) 정확한 '영업이익'의 금액이 비었고(000092), 옛 보고서에는
        # '영업이익'이 있다 → 값 없음(옛 값을 dart 로 쓰지 않는다) + 실행마다 경고 1줄(티커만 — 금액·주소·예외 문구 없음).
        http = self.serve({**dart_reports("000091", {(2026, "11014"): NO_ACCOUNT_Q3, (2026, "11012"): OP_H1}),
                           **dart_reports("000092", {(2026, "11014"): BLANK_OP_Q3, (2026, "11013"): OP_Q1})})
        inp = {}
        filled, out = self.enrich(stk("000091.KS", "000092.KS"), inp)
        self.assertEqual(filled, 0)
        self.assertEqual({t: (inp.get(t) or {}).get("op_profit_yoy") for t in ("000091.KS", "000092.KS")},
                         {"000091.KS": None, "000092.KS": None})
        warns = [ln for ln in out.splitlines() if ln.startswith("::warning::")]
        self.assertEqual(len(warns), 1, out)
        self.assertIn("000091.KS", warns[0])
        self.assertIn("000092.KS", warns[0])
        self.assertIsNone(re.search(r"[0-9]", warns[0].replace("000091.KS", "").replace("000092.KS", "")), warns[0])
        self.assertFalse(FAKE_KEY in out or "http" in out)
        # 옛 보고서는 값이 있는지만 본다 — 값을 찾으면 거기서 멈춘다
        self.assertEqual(http.dart_slots(CORP["000091"]), DART_SLOTS[:3])
        self.assertEqual(http.dart_slots(CORP["000092"]), DART_SLOTS[:4])

    def test_no_account_in_any_report_is_a_plain_log_line(self):
        # 삼성화재형(두 계정 모두 어느 보고서에도 없음): 경고가 아니라 평범한 로그 한 줄(금융사 7~8종목이 실행마다 경고하지 않게)
        http = self.serve(dart_reports("000093", {s: NO_ACCOUNT_Q3 for s in DART_SLOTS[1:]}))
        inp = {}
        filled, out = self.enrich(stk("000093.KS"), inp)
        self.assertEqual((filled, inp.get("000093.KS")), (0, None))
        self.assertEqual([ln for ln in out.splitlines() if ln.startswith("::warning::")], [])
        self.assertEqual(len([ln for ln in out.splitlines() if "000093.KS" in ln]), 1, out)
        self.assertEqual(http.dart_slots(CORP["000093"]), DART_SLOTS)

    @staticmethod
    def errors():
        """요청 오류 대역: 네트워크 오류(예외 문구에 요청 주소·키가 들어간다) · 한도 초과(020) · 점검(800)."""
        return (("네트워크 오류", OSError(f"{DART_URL}?crtfc_key={FAKE_KEY}")),
                ("한도 초과", {"status": "020", "message": "요청 제한을 초과하였습니다."}),
                ("점검", {"status": "800", "message": "시스템 점검으로 인한 서비스가 중지 중입니다."}))

    def test_request_errors_return_none_at_once(self):
        # 네트워크 오류·한도 초과(020)·점검(800)은 지금처럼 바로 None(옛 보고서로 내려가지 않고 이월에 맡긴다). 예외 문구·주소를 찍지 않는다.
        for label, payload in self.errors():
            with self.subTest(case=label):
                got, http = self.info("000091", {(2026, "11011"): payload, (2026, "11014"): OP_Q3})
                self.assertIsNone(got["yoy"])
                self.assertEqual(http.dart_slots(CORP["000091"]), DART_SLOTS[:1])
                http = self.serve(dart_reports("000091", {(2026, "11011"): payload, (2026, "11014"): OP_Q3}))
                inp = {}
                filled, out = self.enrich(stk("000091.KS"), inp)
                self.assertEqual(filled, 0)
                self.assertFalse(FAKE_KEY in out or "http" in out or "crtfc" in out)

    def test_request_errors_while_probing_older_reports_stop_quietly(self):
        # 최신 보고서(3분기)에 값이 없어 옛 보고서에 값이 있는지 보던 중 오류가 나면 거기서 멈춘다: 값 없음(옛 값은 어차피 쓰지 않는다 —
        # C-4 권장), 옛 보고서에 값이 있는지 모르므로 경고도 로그도 없다(지금처럼 오류는 조용히 이월에 맡긴다). 예외 문구·주소를 찍지 않는다.
        for label, payload in self.errors():
            with self.subTest(case=label):
                http = self.serve(dart_reports("000091", {(2026, "11014"): NO_ACCOUNT_Q3, (2026, "11012"): payload,
                                                          (2026, "11013"): OP_Q1}))
                inp = {}
                filled, out = self.enrich(stk("000091.KS"), inp)
                self.assertEqual((filled, inp.get("000091.KS")), (0, None))
                self.assertEqual([ln for ln in out.splitlines() if "000091" in ln or ln.startswith("::warning::")], [], out)
                self.assertFalse(FAKE_KEY in out or "http" in out or "crtfc" in out)
                self.assertEqual(http.dart_slots(CORP["000091"]), DART_SLOTS[:3])          # 오류 난 반기에서 멈춘다(1분기는 안 본다)

    def test_separate_statements_when_consolidated_lacks_the_account(self):
        # 연결(CFS)에 그 계정이 없으면 별도(OFS) 행(지금의 연결 → 별도 순서). 정확한 '영업이익'은 연결·별도 어디에 있든 세전이익보다 먼저다
        # (결정 D2: 보고서에 정확한 '영업이익'이 있으면 그것, 없을 때만 같은 보고서의 '법인세차감전 순이익' — 연결 우선, 없으면 별도).
        ofs_op = dart_ok(dart_is("CFS", "영업이익(손실)", "500", "400", "2026.09.30"),
                         dart_is("CFS", "법인세차감전 순이익", "1,300", "1,000", "2026.09.30"),
                         dart_is("OFS", "영업이익", "1,200", "1,000", "2026.09.30"))
        got, _ = self.info("000091", {(2026, "11014"): ofs_op})
        self.assertEqual(got, {"yoy": 20.0, "period": "2026 3분기보고서", "period_end": "2026-09-30", "fy_month": 12})
        ofs_pretax = dart_ok(dart_is("CFS", "영업이익(손실)", "500", "400", "2026.09.30"),
                             dart_is("CFS", "당기순이익(손실)", "450", "400", "2026.09.30"),
                             dart_is("OFS", "영업이익(손실)", "300", "200", "2026.09.30"),
                             dart_is("OFS", "법인세차감전 순이익", "1,150", "1,000", "2026.09.30"))
        got, _ = self.info("000092", {(2026, "11014"): ofs_pretax})
        self.assertEqual(got, {"yoy": 15.0, "period": "2026 3분기보고서 세전이익", "period_end": "2026-09-30", "fy_month": 12})

    def test_enrich_writes_period_end_and_fiscal_month(self):
        self.serve(dart_reports("138040", {(2026, "11014"): MERITZ_Q3}))
        inp = {}
        filled, _ = self.enrich(stk("138040.KS"), inp)
        self.assertEqual(filled, 1)
        got = inp["138040.KS"]
        self.assertEqual({k: got.get(k) for k in ("op_profit_yoy", "fund_source", "fund_period", "fund_period_end", "fund_fy_month")},
                         {"op_profit_yoy": -24.9, "fund_source": "dart", "fund_period": "2026 3분기보고서 세전이익",
                          "fund_period_end": "2026-09-30", "fund_fy_month": 12})

    def test_pretax_is_used_without_any_operating_income_row(self):
        # 결정 D2: 세전이익은 정확한 '영업이익' 행이 '없을 때' 쓴다 — '영업이익(손실)' 행이 있는지는 상관없다. 그 이름도 없는 보고서
        # (세전이익·당기순이익만)는 같은 보고서의 법인세차감전 순이익 YoY 25.0, 기간명 '… 세전이익'. 최신 보고서에서 끝난다.
        no_op = dart_ok(dart_is("CFS", "법인세차감전 순이익", "1,250", "1,000", "2026.09.30"),
                        dart_is("CFS", "당기순이익(손실)", "900", "800", "2026.09.30"))
        got, http = self.info("000091", {(2026, "11014"): no_op, (2026, "11012"): OP_H1})
        self.assertEqual(got, {"yoy": 25.0, "period": "2026 3분기보고서 세전이익", "period_end": "2026-09-30", "fy_month": 12})
        self.assertEqual(http.dart_slots(CORP["000091"]), DART_SLOTS[:2])

    def test_financial_annual_report_uses_pretax_income(self):
        # 금융사 사업보고서에도 정확한 '영업이익'이 없으면 세전이익 — 기간명 '… 사업보고서 세전이익'(결정 D2 는 보고서 종류와 상관없다)
        annual = dart_ok(dart_is("CFS", "영업이익(손실)", "1,000", "900", "2025.12.31"),
                         dart_is("CFS", "법인세차감전 순이익", "1,100", "1,000", "2025.12.31"))
        got, _ = self.info("000091", {(2025, "11011"): annual})
        self.assertEqual(got, {"yoy": 10.0, "period": "2025 사업보고서 세전이익", "period_end": "2025-12-31", "fy_month": 12})

    def test_unexpected_error_prints_only_the_type_name(self):
        # 결정 D9: DART 경로의 로그는 예외 종류 이름만 찍는다. 예외 문구에는 인증키가 든 요청 주소가 들어갈 수 있다(가짜 주소·키).
        url = "https://opendart.fss.or.kr/api/fnlttSinglAcnt.json?crtfc_key=FAKEKEY"

        def boom(key, corp_code):
            raise ConnectionError(f"Max retries exceeded with url: {url}")
        self.patch(dart, "latest_op_profit_info", boom)
        inp = {}
        filled, out = self.enrich(stk("000091.KS"), inp)
        self.assertEqual((filled, inp.get("000091.KS")), (0, None))
        lines = [ln for ln in out.splitlines() if "000091.KS" in ln]
        self.assertEqual(len(lines), 1, out)
        self.assertIn("ConnectionError", lines[0])
        self.assertEqual([s for s in ("FAKEKEY", "http", "crtfc", "Max retries") if s in out], [], out)


class UsEarningsFundTest(FundCase):
    """us_earnings: 요청 목록(REQUEST_TYPES)과 YoY 목록(YOY_TYPES)을 나누고 annual 1개로 결산월을 모듈 기록(FY_MONTH)에 남긴다
    (_fetch_yoy 의 2-튜플은 그대로 — 발굴 시험이 바꿔치기한다). fund_refetch 표시가 있으면 자동 수집값도 다시 받고 더 새 기간만 바꾼다."""

    def test_request_adds_one_annual_type_and_records_fiscal_month(self):
        self.assertEqual(getattr(us_earnings, "YOY_TYPES", None),
                         ["quarterlyOperatingIncome", "quarterlyPretaxIncome", "quarterlyNetIncome"])
        self.assertEqual(getattr(us_earnings, "REQUEST_TYPES", None),
                         ["quarterlyOperatingIncome", "quarterlyPretaxIncome", "quarterlyNetIncome", "annualNetIncome"])
        http = self.serve(routes={ts_url("NVDA"): NVDA_TS, ts_url("AVGO"): AVGO_TS})
        self.assertEqual(us_earnings._fetch_yoy("NVDA"), (50.0, "2026-07-31 분기 영업이익"))      # 2-튜플·YoY 그대로
        self.assertEqual(us_earnings._fetch_yoy("AVGO"), (20.0, "2026-07-31 분기 영업이익"))
        self.assertEqual({t: getattr(us_earnings, "FY_MONTH", {}).get(t) for t in ("NVDA", "AVGO")}, {"NVDA": 1, "AVGO": 10})
        self.assertEqual(http.params(ts_url("NVDA"))[0]["type"].split(","), us_earnings.REQUEST_TYPES)

    def test_annual_only_response_is_none_without_keyerror(self):
        # 분기 형식이 모두 비고 annual 만 있으면 KeyError 없이 None(연간 YoY 로 대신하지 않는다). 결산월은 남는다.
        ts = yahoo_ts("TSTAN", {"quarterlyOperatingIncome": [], "quarterlyPretaxIncome": [], "quarterlyNetIncome": [],
                                "annualNetIncome": ANNUAL_DEC})
        self.serve(routes={ts_url("TSTAN"): ts})
        self.assertEqual(us_earnings._fetch_yoy("TSTAN"), (None, None))
        self.assertEqual(getattr(us_earnings, "FY_MONTH", {}).get("TSTAN"), 12)

    def test_enrich_moves_fiscal_month_and_period_end_into_inp(self):
        self.serve(routes={ts_url("NVDA"): NVDA_TS})
        inp = {}
        self.assertEqual(us_earnings.enrich(stk("NVDA"), inp), 1)
        keys = ("op_profit_yoy", "fund_source", "fund_period", "fund_period_end", "fund_fy_month")
        self.assertEqual({k: inp["NVDA"].get(k) for k in keys},
                         {"op_profit_yoy": 50, "fund_source": "yahoo", "fund_period": "2026-07-31 분기 영업이익",
                          "fund_period_end": "2026-07-31", "fund_fy_month": 1})
        self.assertNotIn("NVDA", getattr(us_earnings, "FY_MONTH", {}))            # 옮겼다(다음 종목·다음 실행에 남지 않는다)
        # 발굴 시험처럼 _fetch_yoy 를 바꿔치기하면 결산월 기록이 없다 → None(연간 기한). 기간 종료일은 기간명에서.
        self.patch(us_earnings, "_fetch_yoy", lambda t: (25.0, "2026-09-30 분기 영업이익"))
        inp = {}
        us_earnings.enrich(stk("NVDA"), inp)
        self.assertEqual({k: inp["NVDA"].get(k) for k in keys},
                         {"op_profit_yoy": 25, "fund_source": "yahoo", "fund_period": "2026-09-30 분기 영업이익",
                          "fund_period_end": "2026-09-30", "fund_fy_month": None})

    def test_refetch_mark_replaces_only_a_newer_period(self):
        # 표시가 있으면 dart·carry 값도 야후로 다시 받고, 야후 기간 종료일이 더 늦을 때만 바꾼다(값으로 판단하지 않는다).
        # 바꾸면 출처에 딸린 값을 모두 야후 것으로 덮고 fund_origin·fund_refetch 를 지운다. 안 바꿔도(같은 기간·옛 기간·실패) 표시는 지운다.
        h1_pretax = {"op_profit_yoy": 21.4, "fund_source": "carry", "fund_origin": "dart", "fund_as_of": "2026-12-10",
                     "fund_period": "2026 반기보고서 세전이익", "fund_period_end": "2026-06-30", "fund_fy_month": 12, "fund_refetch": True}
        q3_pretax = dict(DART3Q_PRETAX, op_profit_yoy=8.2, fund_as_of="2026-12-17", fund_refetch=True)
        inp = {"000101.KS": dict(h1_pretax, ticker="000101.KS", foreign_flow="buy"),   # 야후 3분기 → 바꾼다
               "000102.KS": dict(q3_pretax),                                          # 야후도 3분기 → DART 그대로
               "000103.KS": dict(q3_pretax),                                          # 야후는 반기(더 옛 기간) → 그대로
               "000104.KS": dict(h1_pretax),                                          # 야후 실패 → 그대로
               "000105.KS": dict(DART3Q, op_profit_yoy=32.5),                         # 표시 없는 DART → 지금처럼 건너뛴다
               "000106.KS": dict(DART_H1, op_profit_yoy=21.4, fund_period="2026 반기보고서 세전이익",
                                 fund_as_of="2026-12-17", fund_refetch=True)}               # 오늘 받은 DART 반기 세전이익 + 야후 3분기 → 바꾼다
        before = copy.deepcopy(inp)
        http = self.serve(routes={ts_url("000101.KS"): kr_pretax_ts("000101.KS", Q_0930, 1950.623, 2111.207),
                                  ts_url("000102.KS"): kr_pretax_ts("000102.KS", Q_0930, 1950.623, 2111.207),
                                  ts_url("000103.KS"): kr_pretax_ts("000103.KS", Q_0630, 100.0, 117.9),
                                  ts_url("000104.KS"): OSError("시험: 야후 응답 없음"),
                                  ts_url("000106.KS"): kr_pretax_ts("000106.KS", Q_0930, 1950.623, 2111.207),
                                  engine.YF.format(sym="000101.KS"): yahoo_chart(UPTREND)})
        with contextlib.redirect_stdout(io.StringIO()):
            filled = us_earnings.enrich(stk(*inp), inp)
        self.assertEqual(filled, 2)
        self.assertEqual({t: http.count(ts_url(t)) for t in inp},
                         {"000101.KS": 1, "000102.KS": 1, "000103.KS": 1, "000104.KS": 1, "000105.KS": 0, "000106.KS": 1})
        for t, flow in (("000101.KS", "buy"), ("000106.KS", "neutral")):
            got = inp[t]
            self.assertEqual({k: got.get(k) for k in ("op_profit_yoy", "fund_source", "fund_period", "fund_period_end", "fund_fy_month",
                                                      "foreign_flow")},
                             {"op_profit_yoy": 8, "fund_source": "yahoo", "fund_period": "2026-09-30 분기 세전이익",
                              "fund_period_end": "2026-09-30", "fund_fy_month": 12, "foreign_flow": flow}, t)
            self.assertEqual([k for k in ("fund_origin", "fund_refetch") if k in got], [], t)
        self.assertNotEqual(inp["000101.KS"].get("fund_as_of"), "2026-12-10")          # 수집일도 야후 것(오늘)
        for t in ("000102.KS", "000103.KS", "000104.KS"):
            self.assertEqual(inp[t], {k: v for k, v in before[t].items() if k != "fund_refetch"}, t)
        self.assertEqual(inp["000105.KS"], before["000105.KS"])
        row = self.row("000101.KS", "kr", inp)                                         # 원출처가 'dart' 로 남지 않는다
        self.assertEqual((row["fund_source"], row["fund_origin"]), ("yahoo", "yahoo"))

    def test_collectors_do_not_import_engine(self):
        # 낡음 판정은 engine 안에서만(us_earnings 는 engine 이 남긴 표시만 읽는다) — __main__ 사본 문제가 생길 수 없다.
        for mod in (us_earnings, dart, foreign_flow):
            tree = ast.parse(inspect.getsource(mod))
            names = [a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names]
            names += [n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
            self.assertNotIn("engine", names, mod.__name__)


class CarryFundTest(FundCase):
    """carry_fundamentals: 종목마다 1) 역행 방지(GS형) 2) 지금의 이월(+기간 종료일·결산월) 3) 다시 받기 표시(fund_refetch)."""

    MARK_STOCKS = stk("000111.KS", "000112.KS", "000113.KS", "000114.KS", "000115.KS", "000116.KS", "000117.KS", "NVDA")

    def mark_inputs(self):
        fresh = {"000111.KS": dict(DART3Q, op_profit_yoy=32.5),        # 비금융 DART 3분기(낡지 않음) → 표시 없음(야후 요청이 늘지 않음)
                 "000112.KS": dict(DART3Q_PRETAX, op_profit_yoy=-24.9),  # 금융사 DART 세전이익 → 늘 표시(C-2 권장, 날짜 불필요)
                 "000113.KS": dict(DART_H1, op_profit_yoy=5.0),          # DART 반기(06-30) → 12/15 기준 낡음 → 표시
                 "000116.KS": {"op_profit_yoy": "7", "fund_source": "lock", "fund_as_of": None, "fund_period": "수동 고정"},
                 "000117.KS": {"op_profit_yoy": "9", "fund_source": "csv", "fund_as_of": "2026-12-01", "fund_period": "수동 입력"},
                 "NVDA": dict(NVDA_FRESH)}                                # 07-31·1월 결산: 유니버스 기한 12-10, 늦은 쪽 12-15
        old = [{"ticker": "000114.KS", "op_profit_yoy": 21.4, "fund_source": "dart", "fund_as_of": "2026-12-10",
                "fund_period": "2026 반기보고서 세전이익"},              # 이번에 DART 실패 → 이월 → 금융사 표시
               {"ticker": "000115.KS", "op_profit_yoy": 5.0, "fund_source": "dart", "fund_as_of": "2026-12-10",
                "fund_period": "2026 반기보고서"}]                         # 이번에 DART 실패 → 이월 → 낡음 표시
        return fresh, old

    def test_refetch_marks(self):
        all_t = [s["ticker"] for s in self.MARK_STOCKS]
        on = lambda *ts: {t: t in ts for t in all_t}  # noqa: E731
        for label, universe, conf, want in (
                ("유니버스", True, {"kr": D_LAST, "us": US_STALE_DAY},
                 on("000112.KS", "000113.KS", "000114.KS", "000115.KS", "NVDA")),
                ("발굴(늦은 쪽 기한)", False, {"kr": D_LAST, "us": US_STALE_DAY},
                 on("000112.KS", "000113.KS", "000114.KS", "000115.KS")),
                ("확정 세션 모름", True, {"kr": None, "us": None}, on("000112.KS", "000114.KS"))):
            with self.subTest(case=label):
                engine.CONFIRMED = conf
                fresh, old = self.mark_inputs()
                inp = copy.deepcopy(fresh)
                self.assertEqual(self.carry(self.MARK_STOCKS, inp, old, origins=("dart",), universe=universe), 2)
                self.assertEqual({t: bool((inp.get(t) or {}).get("fund_refetch")) for t in all_t}, want)
                self.assertEqual((inp["000114.KS"]["fund_source"], inp["000115.KS"]["fund_source"]), ("carry", "carry"))

    def test_carry_brings_period_end_and_fiscal_month(self):
        # 이월할 때 직전 행의 fund_period_end·fund_fy_month 도 가져온다. 발굴 탭 직전 행(FIELDS 만)은 기간 종료일을 fund_period 에서
        # 다시 구하고 결산월은 모른다(None).
        old = [{"ticker": "NVDA", "op_profit_yoy": 50.0, "fund_source": "yahoo", "fund_as_of": "2026-12-10",
                "fund_period": "2026-07-31 분기 영업이익", "fund_period_end": "2026-07-31", "fund_fy_month": 1},
               gems_row("AAON", total=50, op_profit_yoy=18.0, fund_source="yahoo", fund_origin="yahoo", fund_as_of="2026-12-10",
                        fund_period="2026-09-30 분기 영업이익")]
        inp = {}
        self.assertEqual(self.carry(stk("NVDA", "AAON"), inp, old), 2)
        keys = ("op_profit_yoy", "fund_source", "fund_origin", "fund_as_of", "fund_period", "fund_period_end", "fund_fy_month")
        self.assertEqual({k: inp["NVDA"].get(k) for k in keys},
                         {"op_profit_yoy": 50.0, "fund_source": "carry", "fund_origin": "yahoo", "fund_as_of": "2026-12-10",
                          "fund_period": "2026-07-31 분기 영업이익", "fund_period_end": "2026-07-31", "fund_fy_month": 1})
        self.assertEqual({k: inp["AAON"].get(k) for k in ("fund_period_end", "fund_fy_month")},
                         {"fund_period_end": "2026-09-30", "fund_fy_month": None})

    def test_regression_guard_same_source(self):
        keys = ("op_profit_yoy", "fund_source", "fund_origin", "fund_as_of", "fund_period", "fund_period_end", "fund_fy_month")
        prev = [{"ticker": "TSTGS", "op_profit_yoy": 30.0, "fund_source": "yahoo", "fund_as_of": "2026-12-10",
                 "fund_period": "2026-06-30 분기 영업이익", "fund_period_end": "2026-06-30", "fund_fy_month": 12}]
        today_v = {"ticker": "TSTGS", "op_profit_yoy": 10, "fund_source": "yahoo", "fund_as_of": "2026-12-17",
                   "fund_period": "2026-03-31 분기 영업이익", "fund_period_end": "2026-03-31", "fund_fy_month": 12, "foreign_flow": "neutral"}
        # (1) 야후끼리 오늘 03-31 < 직전 06-30 → 직전 값을 이월로(fund_source 'carry', 수집일·기간은 직전 값). 다른 입력 필드는 그대로.
        inp = {"TSTGS": dict(today_v)}
        self.assertEqual(self.carry(stk("TSTGS"), inp, prev), 1)
        self.assertEqual({k: inp["TSTGS"].get(k) for k in keys},
                         {"op_profit_yoy": 30.0, "fund_source": "carry", "fund_origin": "yahoo", "fund_as_of": "2026-12-10",
                          "fund_period": "2026-06-30 분기 영업이익", "fund_period_end": "2026-06-30", "fund_fy_month": 12})
        self.assertEqual(inp["TSTGS"].get("foreign_flow"), "neutral")
        # (2) 되돌릴 직전 값이 수집일 기준 120일을 넘었으면(138일) 오늘 값
        inp = {"TSTGS": dict(today_v)}
        self.assertEqual(self.carry(stk("TSTGS"), inp, [dict(prev[0], fund_as_of="2026-08-01")]), 0)
        self.assertEqual((inp["TSTGS"]["fund_source"], inp["TSTGS"]["fund_period"]), ("yahoo", "2026-03-31 분기 영업이익"))
        # (3) DART끼리: 오늘 반기 < 직전 3분기(옛 코드 행 — 기간 종료일 없음) → 직전 DART 이월. 같은 출처라 첫 호출에서도 본다.
        prev_d = [{"ticker": "000161.KS", "op_profit_yoy": 32.5, "fund_source": "dart", "fund_as_of": "2026-12-16",
                   "fund_period": "2026 3분기보고서"}]
        inp = {"000161.KS": dict(DART_H1, op_profit_yoy=20.0, fund_as_of="2026-12-17")}
        self.assertEqual(self.carry(stk("000161.KS"), inp, prev_d, origins=("dart",)), 1)
        self.assertEqual({k: inp["000161.KS"].get(k) for k in keys[:6]},
                         {"op_profit_yoy": 32.5, "fund_source": "carry", "fund_origin": "dart", "fund_as_of": "2026-12-16",
                          "fund_period": "2026 3분기보고서", "fund_period_end": "2026-09-30"})

    def test_regression_guard_compares_same_definitions_only(self):
        # (1) 비금융: 오늘 DART 영업이익 반기 vs 직전 야후 영업이익 3분기 → 정의가 달라 비교하지 않는다(야후 단계 뒤 호출에서도)
        prev = [{"ticker": "000162.KS", "op_profit_yoy": 15, "fund_source": "yahoo", "fund_as_of": "2026-12-16",
                 "fund_period": "2026-09-30 분기 영업이익", "fund_period_end": "2026-09-30", "fund_fy_month": 12}]
        inp = {"000162.KS": dict(DART_H1, op_profit_yoy=20.0, fund_as_of="2026-12-17")}
        self.assertEqual(self.carry(stk("000162.KS"), inp, prev), 0)
        self.assertEqual((inp["000162.KS"]["fund_source"], inp["000162.KS"]["fund_period"]), ("dart", "2026 반기보고서"))
        # (2) 금융사 세전이익끼리(신한형): 오늘 DART 반기 세전이익 vs 직전 야후 3분기 세전이익. 첫 호출(origins=('dart',))에서는 출처가
        #     다른 비교를 하지 않고(야후가 새 값을 낼 기회를 남긴다), 야후 단계 뒤 두 번째 호출에서 직전 야후 3분기를 이월한다.
        prev = [{"ticker": "055550.KS", "op_profit_yoy": 8, "fund_source": "yahoo", "fund_as_of": "2026-12-16",
                 "fund_period": "2026-09-30 분기 세전이익", "fund_period_end": "2026-09-30", "fund_fy_month": 12}]
        inp = {"055550.KS": dict(DART_H1, op_profit_yoy=21.4, fund_as_of="2026-12-17", fund_period="2026 반기보고서 세전이익")}
        self.assertEqual(self.carry(stk("055550.KS"), inp, prev, origins=("dart",)), 0)
        self.assertEqual(inp["055550.KS"]["fund_source"], "dart")
        self.assertEqual(self.carry(stk("055550.KS"), inp, prev), 1)
        self.assertEqual({k: inp["055550.KS"].get(k) for k in ("op_profit_yoy", "fund_source", "fund_origin", "fund_period")},
                         {"op_profit_yoy": 8, "fund_source": "carry", "fund_origin": "yahoo", "fund_period": "2026-09-30 분기 세전이익"})

    def test_first_call_never_compares_pretax_across_sources(self):
        # 첫 호출(origins=('dart',))은 DART 세전이익과 야후 세전이익을 견주지 않는다 — 위 시험 (2)와 반대 방향(지금 값이 야후 반기, 직전
        # 행이 DART 3분기)도 그대로 둔다. 야후 단계 뒤 호출에서만 견주어 직전 DART 3분기를 이월한다. main·발굴의 첫 호출 때는 야후 값이 아직
        # 없으므로 이 시험은 함수의 약속을 잠근다.
        prev = [{"ticker": "055550.KS", "op_profit_yoy": 8.2, "fund_source": "dart", "fund_as_of": "2026-12-16",
                 "fund_period": "2026 3분기보고서 세전이익", "fund_period_end": "2026-09-30", "fund_fy_month": 12}]
        inp = {"055550.KS": {"ticker": "055550.KS", "op_profit_yoy": 18, "fund_source": "yahoo", "fund_as_of": "2026-12-17",
                             "fund_period": "2026-06-30 분기 세전이익", "fund_period_end": "2026-06-30", "fund_fy_month": 12}}
        keys = ("op_profit_yoy", "fund_source", "fund_origin", "fund_period")
        self.assertEqual(self.carry(stk("055550.KS"), inp, prev, origins=("dart",)), 0)
        self.assertEqual({k: inp["055550.KS"].get(k) for k in keys},
                         {"op_profit_yoy": 18, "fund_source": "yahoo", "fund_origin": None, "fund_period": "2026-06-30 분기 세전이익"})
        self.assertEqual(self.carry(stk("055550.KS"), inp, prev), 1)
        self.assertEqual({k: inp["055550.KS"].get(k) for k in keys},
                         {"op_profit_yoy": 8.2, "fund_source": "carry", "fund_origin": "dart", "fund_period": "2026 3분기보고서 세전이익"})

    def test_regression_guard_in_gems_style_call(self):
        # 발굴 탭은 carry_fundamentals 만 부른다(위치 인자, universe 없음). 직전 행은 gems_timing.json 모양(기간 종료일 없음).
        prev = [gems_row("AAON", total=50, op_profit_yoy=18.0, fund_source="yahoo", fund_origin="yahoo", fund_as_of="2026-12-10",
                         fund_period="2026-09-30 분기 영업이익")]
        inp = {"AAON": {"ticker": "AAON", "op_profit_yoy": 5, "fund_source": "yahoo", "fund_as_of": "2026-12-17",
                        "fund_period": "2026-06-30 분기 영업이익", "fund_period_end": "2026-06-30", "fund_fy_month": None}}
        engine.carry_fundamentals(stk("AAON"), inp, prev, FUND_TODAY)
        self.assertEqual({k: inp["AAON"].get(k) for k in ("op_profit_yoy", "fund_source", "fund_origin", "fund_period", "fund_period_end")},
                         {"op_profit_yoy": 18.0, "fund_source": "carry", "fund_origin": "yahoo",
                          "fund_period": "2026-09-30 분기 영업이익", "fund_period_end": "2026-09-30"})

    def test_gs_history_replay_keeps_the_newer_quarter(self):
        # GS형: 야후가 06-30 과 03-31 을 오락가락. 실행마다 us_earnings → carry → build_row, 그 행을 다음 실행의 직전 행으로 쓴다.
        q2 = [("2025-03-31", 100), ("2025-06-30", 100), ("2025-09-30", 100), ("2025-12-31", 100), ("2026-03-31", 110), ("2026-06-30", 130)]
        ts = {"06-30": yahoo_ts("TSTGS", {"quarterlyOperatingIncome": q2, "annualNetIncome": ANNUAL_DEC}),
              "03-31": yahoo_ts("TSTGS", {"quarterlyOperatingIncome": q2[:-1], "annualNetIncome": ANNUAL_DEC})}
        st, prev, got = stk("TSTGS"), None, []
        for run in ("06-30", "03-31", "06-30", "03-31"):
            self.serve(routes={ts_url("TSTGS"): ts[run], engine.YF.format(sym="TSTGS"): yahoo_chart(UPTREND)})
            inp = {}
            us_earnings.enrich(st, inp)
            self.carry(st, inp, prev, universe=True)
            r = self.row("TSTGS", "us", inp, universe=True)
            got.append((r["fund_period"], r["fund_source"], r["op_profit_yoy"], r.get("fund_period_end")))
            prev = [r]
        q2_row = ("2026-06-30 분기 영업이익", "yahoo", 30.0, "2026-06-30")
        self.assertEqual(got, [q2_row, q2_row[:1] + ("carry",) + q2_row[2:], q2_row, q2_row[:1] + ("carry",) + q2_row[2:]])


class FundRowTest(FundCase):
    """build_row 새 필드(모든 행 유형): fund_period_end · fund_fy_month · fund_stale(늘 bool) · fund_due. 예외를 내지 않는다."""

    def test_new_fields_on_every_row_type(self):
        yahoo09 = {"fund_source": "yahoo", "fund_as_of": "2026-12-14", "fund_period": "2026-09-30 분기 영업이익"}
        kr_want, us_want = ("2026-09-30", 12, False, "2027-03-31"), ("2026-09-30", None, False, "2027-03-31")
        specs = {   # 이름: (티커, 시장, 응답, 실적(None 이면 데이터대기), 유형, 기대(기간 종료일, 결산월, 낡음, 기한))
            "A": ("000141.KS", "kr", yahoo_chart(UPTREND), DART3Q, "A", kr_want),
            "B": ("TSTFB", "us", yahoo_chart(BASE + TAILS[3]), yahoo09, "B", us_want),
            "C": ("000143.KS", "kr", yahoo_chart(BOX, lows={len(BOX) - 1: 96.5}, last_vol=1_000_000), DART3Q, "C", kr_want),
            "EXCLUDE": ("000144.KS", "kr", yahoo_chart(DECLINE), DART3Q, "EXCLUDE", kr_want),
            "pending": ("000145.KS", "kr", yahoo_chart(BASE + TAILS[3]), None, "B", (None, None, False, None)),
        }
        self.serve(routes={engine.YF.format(sym=s[0]): s[2] for s in specs.values()})
        for name, (sym, market, _payload, fund, typ, want) in specs.items():
            with self.subTest(row=name):
                c = {"op_profit_yoy": 45.0 if fund else None, "foreign_flow": "buy" if market == "kr" else "neutral", **(fund or {})}
                r = self.row(sym, market, {sym: c})
                self.assertEqual(r["type_v3_0"], typ)
                self.assertEqual([k for k in FUND_KEYS if k not in r], [])
                self.assertEqual(tuple(r.get(k) for k in FUND_KEYS), want)
                self.assertIsInstance(r["fund_stale"], bool)
                self.assertEqual(r["total"] is None, fund is None)

    def test_odd_fund_data_never_drops_the_row(self):
        # 낡음 판정은 예외를 내지 않는다(예외가 난 행은 build_market 이 '시세 수집 실패'로 버린다 — 시장 복원까지 갈 수 있다).
        odd = {"000151.KS": {"op_profit_yoy": "12.5", "fund_source": "csv", "fund_as_of": "2026-12-01", "fund_period": "수동 입력"},
               "000152.KS": {"op_profit_yoy": "7", "fund_source": "lock", "fund_as_of": None, "fund_period": "수동 고정"},
               "000153.KS": {"op_profit_yoy": 10.0, "fund_source": "dart", "fund_as_of": "2026-12-14", "fund_period": "알 수 없는 기간"},
               "000154.KS": {"op_profit_yoy": 10.0, "fund_source": "dart", "fund_as_of": "2026-12-14"},
               "000155.KS": {"op_profit_yoy": 10.0, "fund_source": "yahoo", "fund_as_of": "2026-12-14",
                             "fund_period": "2026-09-30 분기 영업이익", "fund_period_end": "날짜 아님", "fund_fy_month": "1월"},
               "000156.KS": {"op_profit_yoy": None, "fund_source": "dart", "fund_period": "2026 3분기보고서"},
               "000157.KS": {"op_profit_yoy": 10.0, "fund_source": "carry", "fund_origin": "dart", "fund_as_of": "2026-12-10",
                             "fund_period": "2026 반기보고서", "fund_period_end": None, "fund_fy_month": 13}}
        ends = {"000151.KS": None, "000152.KS": None, "000153.KS": None, "000154.KS": None, "000155.KS": "2026-09-30",
                "000156.KS": None, "000157.KS": "2026-06-30"}
        stocks = stk(*odd)
        for label, conf, stale in (("확정 세션 키 없음", {}, []), ("확정 세션 None", {"kr": None, "us": None}, []),
                                   ("정상", {"kr": D_LAST, "us": US_LAST}, ["000157.KS"])):
            with self.subTest(case=label):
                engine.CONFIRMED = conf
                self.serve(routes={**{engine.YF.format(sym=t): yahoo_chart(UPTREND) for t in odd}, **index_routes("kr")})
                rep = {}
                rows = engine.build_market("kr", len(stocks), 1450.0, copy.deepcopy(odd), stocks=stocks, candles={}, mkt=None,
                                           report=rep)
                self.assertEqual(rep.get("skipped"), [])
                self.assertEqual([r["ticker"] for r in rows], list(odd))
                self.assertEqual({r["ticker"]: [k for k in FUND_KEYS if k not in r] for r in rows}, {t: [] for t in odd})
                self.assertEqual({r["ticker"]: r.get("fund_period_end") for r in rows}, ends)
                self.assertEqual([r["ticker"] for r in rows if r.get("fund_stale") is True], stale)
                self.assertEqual([r["ticker"] for r in rows if not isinstance(r.get("fund_stale"), bool)], [])

    def test_yahoo_series_ending_06_30_is_stale_at_12_17(self):
        # 가짜 야후 시계열(마지막 분기 06-30, 12월 결산): 기한 = 09-30 + 45일(universe 아님) = 11-14 → 여유 7일 뒤 11-22 부터 낡음.
        # 점수·게이트·라벨은 낡음과 상관없다(결정 C 기본안).
        sym = "TSTJN"
        ts = yahoo_ts(sym, {"quarterlyOperatingIncome": ts_series(Q_0630, 100, 120), "annualNetIncome": ANNUAL_DEC})
        self.serve(routes={engine.YF.format(sym=sym): yahoo_chart(UPTREND), ts_url(sym): ts})
        inp = {}
        us_earnings.enrich(stk(sym), inp)
        rows = []
        for ref in (datetime.date(2026, 11, 21), datetime.date(2026, 11, 22), datetime.date(2026, 12, 17)):
            engine.CONFIRMED = {"kr": D_LAST, "us": ref}
            rows.append(self.row(sym, "us", inp))
        self.assertEqual([r.get("fund_stale") for r in rows], [False, True, True])
        self.assertEqual([r.get("fund_due") for r in rows], ["2026-11-14"] * 3)
        keys = ("total", "type_v3_0", "gate_v3_0", "display_label", "gate_reason", "op_profit_yoy")
        self.assertEqual({tuple(r[k] for k in keys) for r in rows}, {tuple(rows[0][k] for k in keys)})

    def test_nvda_type_stale_flag_is_the_same_on_collection_and_carry_runs(self):
        # NVDA형(1월 결산, 기간 07-31): 다음 분기 끝 10-31 은 회계연도 말이 아니라 10-Q 40일 → 기한 12-10 → 미국 12/18 세션부터 낡음.
        # 야후가 한 번 실패해 이월해도 결산월이 따라와 같은 기한·같은 표시(따라오지 않으면 연간 기한 12-30 으로 깜빡인다). 점수 그대로.
        st, ts = stk("NVDA"), ts_url("NVDA")
        chart = {engine.YF.format(sym="NVDA"): yahoo_chart(UPTREND)}
        for ref, stale in ((datetime.date(2026, 12, 17), False), (US_STALE_DAY, True)):
            with self.subTest(confirmed=ref.isoformat()):
                engine.CONFIRMED = {"kr": D_LAST, "us": ref}
                self.serve(routes={**chart, ts: NVDA_TS})
                inp = {}
                us_earnings.enrich(st, inp)
                self.carry(st, inp, None, universe=True)
                got = self.row("NVDA", "us", inp, universe=True)
                self.serve(routes={**chart, ts: OSError("시험: 야후 응답 없음")})
                inp = {}
                with contextlib.redirect_stdout(io.StringIO()):
                    us_earnings.enrich(st, inp)
                self.carry(st, inp, [got], universe=True)
                carried = self.row("NVDA", "us", inp, universe=True)
                want = {"fund_period_end": "2026-07-31", "fund_fy_month": 1, "fund_stale": stale, "fund_due": "2026-12-10"}
                self.assertEqual({k: got.get(k) for k in FUND_KEYS}, want)
                self.assertEqual({k: carried.get(k) for k in FUND_KEYS}, want)
                self.assertEqual((got["fund_source"], carried["fund_source"], carried["fund_origin"]), ("yahoo", "carry", "yahoo"))
                self.assertEqual((carried["op_profit_yoy"], carried["total"], carried["gate_v3_0"]),
                                 (got["op_profit_yoy"], got["total"], got["gate_v3_0"]))

    def test_universe_deadlines_need_a_year_of_listing(self):
        # main(universe=True)의 상장 1년 이상 종목만 유니버스 기한(미국 10-Q 40일 → 12-10). 신규 상장(SPCX형)·universe 없음은 45일.
        self.patch(engine, "datetime", windows_like_datetime())          # 1962년 상장일(음수 에포크)도 윈도우처럼 다룬다
        fund = dict(NVDA_FRESH)
        got = {}
        for name in ("spcx", "old_1962"):
            sym, market, payload, _ = SHORT_CASES[name]
            self.serve(routes={engine.YF.format(sym=sym): payload})
            for uni in (True, False):
                got[(name, uni)] = self.row(sym, market, {sym: dict(fund, ticker=sym)}, universe=uni).get("fund_due")
        self.assertEqual(got, {("spcx", True): "2026-12-15", ("spcx", False): "2026-12-15",
                               ("old_1962", True): "2026-12-10", ("old_1962", False): "2026-12-15"})

    def test_build_market_passes_universe_on_to_build_row(self):
        # main 은 build_market(universe=True)만 부른다 — 그 표시가 build_row 까지 가야 유니버스 기한(한국 45 · 미국 40일)이 쓰인다.
        # 빠지면 유니버스 종목이 모두 늦은 쪽 기한(60 · 45일)을 받아 NVDA형(07-31)이 미국 12/18 세션에도 낡음이 아니게 된다.
        self.need_kw(engine.build_market, "universe")
        engine.CONFIRMED = {"kr": D_LAST, "us": US_STALE_DAY}
        inp = {"000131.KS": dict(DART_H1, op_profit_yoy=5.0, foreign_flow="buy"), "NVDA": dict(NVDA_FRESH)}
        self.serve(routes={**{engine.YF.format(sym=t): yahoo_chart(UPTREND) for t in inp}, **index_routes("kr", "us")})
        got = {}
        for uni in (True, False):
            for market, t in (("kr", "000131.KS"), ("us", "NVDA")):
                rep = {}
                rows = engine.build_market(market, 1, 1450.0, inp, stocks=stk(t), candles={}, mkt=None, report=rep, universe=uni)
                self.assertEqual(([r["ticker"] for r in rows], rep["skipped"]), ([t], []))
                got[(t, uni)] = (rows[0]["fund_due"], rows[0]["fund_stale"])
        self.assertEqual(got, {("000131.KS", True): ("2026-11-14", True), ("000131.KS", False): ("2026-11-29", True),
                               ("NVDA", True): ("2026-12-10", True), ("NVDA", False): ("2026-12-15", False)})


class FundOrderTest(FundCase):
    """한국 전체 순서(main·발굴 탭 모두): DART → 첫 이월(origins=('dart',)) → 야후(표시가 있으면 다시 받기) → 둘째 이월."""

    def kr_main_order(self, stocks, inp, old):
        """main 의 한국 순서 그대로(main 은 부르지 않는다). 첫 이월 뒤 표시와 야후 단계 뒤 남은 표시를 돌려준다."""
        tick = [s["ticker"] for s in stocks]
        with contextlib.redirect_stdout(io.StringIO()):
            dart.enrich(stocks, FAKE_KEY, inp)
            self.carry(stocks, inp, old, origins=("dart",), universe=True)
            marks = {t: bool((inp.get(t) or {}).get("fund_refetch")) for t in tick}
            us_earnings.enrich(stocks, inp)
            left = {t: "fund_refetch" in (inp.get(t) or {}) for t in tick}
            self.carry(stocks, inp, old, universe=True)
        return marks, left

    def test_dart_failure_run_refetches_carried_values(self):
        # DART 가 그 실행에서 실패(요청마다 네트워크 오류). 직전 행이 금융사 DART 세전이익이거나 낡은 DART 값이면 첫 이월 뒤 표시가 있고,
        # 야후가 더 새 분기면 야후 값, 같거나 옛 분기면 이월한 DART 값이 남는다. 야후 요청은 종목당 1번.
        st = stk("055550.KS", "138040.KS", "000810.KS", "000121.KS")
        old = [{"ticker": "055550.KS", "op_profit_yoy": 21.4, "fund_source": "dart", "fund_as_of": "2026-12-10",
                "fund_period": "2026 반기보고서 세전이익", "fund_period_end": "2026-06-30", "fund_fy_month": 12},
               {"ticker": "138040.KS", "op_profit_yoy": -24.9, "fund_source": "dart", "fund_as_of": "2026-12-10",
                "fund_period": "2026 3분기보고서 세전이익", "fund_period_end": "2026-09-30", "fund_fy_month": 12},
               {"ticker": "000810.KS", "op_profit_yoy": -7.8, "fund_source": "dart", "fund_as_of": "2026-12-10",
                "fund_period": "2026 3분기보고서 세전이익", "fund_period_end": "2026-09-30", "fund_fy_month": 12},
               {"ticker": "000121.KS", "op_profit_yoy": 5.0, "fund_source": "dart", "fund_as_of": "2026-12-10",
                "fund_period": "2026 반기보고서", "fund_period_end": "2026-06-30", "fund_fy_month": 12}]
        http = self.serve(routes={ts_url("055550.KS"): SHINHAN_TS_Q3, ts_url("138040.KS"): MERITZ_TS_Q3,
                                  ts_url("000810.KS"): FIRE_TS_H1, ts_url("000121.KS"): OP_TS_Q3,
                                  engine.YF.format(sym="055550.KS"): yahoo_chart(UPTREND)},
                          dart_default=OSError(f"시험: DART 응답 없음 {DART_URL}?crtfc_key={FAKE_KEY}"))
        inp = {}
        marks, left = self.kr_main_order(st, inp, old)
        self.assertEqual(marks, dict.fromkeys(("055550.KS", "138040.KS", "000810.KS", "000121.KS"), True))
        self.assertEqual(left, dict.fromkeys(marks, False))
        self.assertEqual({t: http.count(ts_url(t)) for t in marks}, dict.fromkeys(marks, 1))
        self.assertEqual({t: len(http.dart_slots(CORP[t[:6]])) for t in marks}, dict.fromkeys(marks, 1))   # 오류면 바로 멈춘다
        facts = {t: (inp[t]["op_profit_yoy"], inp[t]["fund_source"], inp[t].get("fund_origin"), inp[t]["fund_period"]) for t in marks}
        self.assertEqual(facts, {"055550.KS": (8, "yahoo", None, "2026-09-30 분기 세전이익"),        # 야후가 더 새 분기 → 야후
                                 "138040.KS": (-24.9, "carry", "dart", "2026 3분기보고서 세전이익"),  # 야후도 3분기(같은 분기, -25) → DART 이월
                                 "000810.KS": (-7.8, "carry", "dart", "2026 3분기보고서 세전이익"),   # 야후는 반기(옛 분기) → DART 이월
                                 "000121.KS": (10, "yahoo", None, "2026-09-30 분기 영업이익")})      # 낡은 DART 반기 → 야후 3분기
        row = self.row("055550.KS", "kr", inp, universe=True)
        self.assertEqual((row["fund_source"], row["fund_origin"]), ("yahoo", "yahoo"))

    def test_meritz_type_in_main_and_gems_order(self):
        # 메리츠형: 직전 행은 옛 코드가 저장한 DART '2026 1분기보고서' 영업이익 18.4(fund_period_end 없음). 최신 3분기 보고서에는
        # 정확한 '영업이익'이 없고 '영업이익(손실)'·법인세차감전 순이익만, 야후에도 3분기. C-2 권장 → DART '2026 3분기보고서 세전이익'
        # -24.9. 금융사 표시로 야후를 1번 받지만 같은 분기라 DART 를 둔다.
        st = stk("138040.KS")
        reports = dart_reports("138040", {(2026, "11014"): MERITZ_Q3, (2026, "11012"): MERITZ_H1, (2026, "11013"): MERITZ_Q1})
        routes = {ts_url("138040.KS"): MERITZ_TS_Q3, engine.YF.format(sym="138040.KS"): yahoo_chart(UPTREND)}
        want = {"op_profit_yoy": -24.9, "fund_source": "dart", "fund_period": "2026 3분기보고서 세전이익",
                "fund_period_end": "2026-09-30", "fund_fy_month": 12}
        # main 순서
        http = self.serve(reports, routes)
        inp = {}
        marks, left = self.kr_main_order(st, inp, [{"ticker": "138040.KS", "op_profit_yoy": 18.4, "fund_source": "dart",
                                                    "fund_origin": "dart", "fund_as_of": "2026-12-17", "fund_period": "2026 1분기보고서"}])
        self.assertEqual((marks, left), ({"138040.KS": True}, {"138040.KS": False}))
        self.assertEqual({k: inp["138040.KS"].get(k) for k in want}, want)
        self.assertEqual((http.count(ts_url("138040.KS")), http.dart_slots(CORP["138040"])), (1, DART_SLOTS[:2]))
        row = self.row("138040.KS", "kr", inp, universe=True)
        self.assertEqual((row["op_profit_yoy"], row["fund_source"], row["fund_origin"], row["fund_period"], row["fund_stale"]),
                         (-24.9, "dart", "dart", "2026 3분기보고서 세전이익", False))
        self.assertNotIn("fund_refetch", row)                                           # 표시는 행에 나가지 않는다
        # 발굴 탭 순서(gems_timing._fundamentals 그대로), 직전 행은 gems_timing.json 모양
        os.environ["DART_API_KEY"] = FAKE_KEY                                          # 가짜 키 — EngineCase 가 환경을 되돌린다
        http = self.serve(reports, routes)
        inp = {}
        prev = {"kr": [gems_row("138040.KS", total=72, op_profit_yoy=18.4, fund_source="dart", fund_origin="dart",
                                fund_as_of="2026-12-17", fund_period="2026 1분기보고서")], "us": []}
        with contextlib.redirect_stdout(io.StringIO()):
            gt._fundamentals({"kr": st, "us": []}, inp, prev, FUND_TODAY)
        self.assertEqual({k: inp["138040.KS"].get(k) for k in want}, want)
        self.assertEqual((http.count(ts_url("138040.KS")), http.dart_slots(CORP["138040"])), (1, DART_SLOTS[:2]))

    def test_only_main_passes_universe(self):
        for fn in (engine.carry_fundamentals, engine.build_market, engine.build_row):
            p = inspect.signature(fn).parameters.get("universe")
            self.assertIsNotNone(p, f"engine.{fn.__name__} 에 universe 키워드가 없다")
            self.assertIs(p.default, False)
        tree = ast.parse(inspect.getsource(_REAL_MAIN))
        calls = {}
        for n in ast.walk(tree):
            if isinstance(n, ast.Call) and getattr(n.func, "id", None) in ("carry_fundamentals", "build_market"):
                calls.setdefault(n.func.id, []).append({k.arg: getattr(k.value, "value", None) for k in n.keywords})
        self.assertEqual({k: len(v) for k, v in calls.items()}, {"carry_fundamentals": 3, "build_market": 2})
        self.assertEqual([kw.get("universe") for v in calls.values() for kw in v], [True] * 5)
        self.assertNotIn("universe", inspect.getsource(gt))                            # 발굴 탭은 넘기지 않는다(늦은 쪽 기한)


class FundConfirmedNoneTest(FundCase):
    """CONFIRMED = {"kr": None, "us": None}(세션 판정 실패): 행이 버려지지 않고 fund_stale false, 낡음으로 인한 표시 없음
    (금융사 세전이익 표시는 남는다), data_quality 에 비치명 사유 '확정 세션을 몰라 실적 기간 판정 생략'."""

    def test_unknown_confirmed_session_skips_only_the_judgement(self):
        engine.CONFIRMED = {"kr": None, "us": None}
        kr, us = stk("000131.KS", "000132.KS"), stk("NVDA")
        inp = {"000131.KS": dict(DART_H1, op_profit_yoy=5.0, foreign_flow="buy"),
               "000132.KS": dict(DART3Q_PRETAX, op_profit_yoy=-24.9, foreign_flow="buy"), "NVDA": dict(NVDA_FRESH)}
        self.carry(kr, inp, None, origins=("dart",), universe=True)
        self.carry(us, inp, None, universe=True)
        self.assertEqual({t: bool(inp[t].get("fund_refetch")) for t in inp}, {"000131.KS": False, "000132.KS": True, "NVDA": False})
        self.serve(routes={**{engine.YF.format(sym=t): yahoo_chart(UPTREND) for t in inp}, **index_routes("kr", "us")})
        self.need_kw(engine.build_market, "universe")
        rep_k, rep_u = {}, {}
        kr_rows = engine.build_market("kr", 2, 1450.0, inp, stocks=kr, candles={}, mkt=None, report=rep_k, universe=True)
        us_rows = engine.build_market("us", 1, 1450.0, inp, stocks=us, candles={}, mkt=None, report=rep_u, universe=True)
        self.assertEqual((len(kr_rows), len(us_rows), rep_k["skipped"], rep_u["skipped"]), (2, 1, [], []))
        # 기한은 확정 세션과 상관없이 구하고(universe=True → 유니버스 기한) 낡음 판정만 건너뛴다
        self.assertEqual([(r["fund_period_end"], r["fund_due"], r["fund_stale"]) for r in kr_rows + us_rows],
                         [("2026-06-30", "2026-11-14", False), ("2026-09-30", "2027-03-31", False), ("2026-07-31", "2026-12-10", False)])
        mt = {"score": 10, "weak": False, "above": True, "rising": False, "close": 1.0, "ma20": 1.0}
        data = {"kr": kr_rows, "us": us_rows, "market_trend": {"kr": dict(mt), "us": dict(mt)},
                "market": {"kr": {"indices": [{"name": "코스피"}, {"name": "코스닥"}]},
                           "us": {"indices": [{"name": "S&P 500"}, {"name": "나스닥"}]}}}
        extra = {"ranking_source": {"kr": "live", "us": "live"}, "fx_source": "live", "foreign_flow_status": "ok",
                 "dart_expected": False, "dart_filled": 0}
        data, _ = engine.validate_output(data, {"stocks": {}, "indices": {}}, None, None, 1, extra, engine.fresh_summary(data, 1))
        for mk in ("kr", "us"):
            self.assertIn(FUND_SKIP, data["data_quality"][mk]["reasons"], mk)
        self.assertEqual([c for c in data["health"]["critical"] if "실적 기간" in c], [])
        self.assertEqual(data["health"].get("warnings"), [])


class FundHealthTest(EngineCase):
    """validate_output: 낡은 종목 목록을 비치명 경고로(data_quality 사유 + health.warnings, 시장마다 1줄, 티커만). 실패 메일(FAIL_STREAK)과
    critical 에는 넣지 않는다. 최종 행(복원 반영)으로 센다. healthcheck.py 는 출력만 하고 실패 조건은 그대로."""

    MT = {"score": 10, "weak": False, "above": True, "rising": False, "close": 1.0, "ma20": 1.0}

    def setUp(self):
        super().setUp()
        engine.CONFIRMED = {"kr": D_LAST, "us": US_LAST}

    def validate(self, kr_rows, us_rows):
        idx = {"kr": {"indices": [{"name": "코스피"}, {"name": "코스닥"}]}, "us": {"indices": [{"name": "S&P 500"}, {"name": "나스닥"}]}}
        data = {"kr": kr_rows, "us": us_rows, "market": copy.deepcopy(idx), "market_trend": {"kr": dict(self.MT), "us": dict(self.MT)},
                "skipped": {"kr": [], "us": []}}
        old = {"kr": _rows("kr", D_LAST, 50), "us": _rows("us", US_LAST, 50), "market": copy.deepcopy(idx),
               "market_trend": {"kr": dict(self.MT), "us": dict(self.MT)}}
        extra = {"ranking_source": {"kr": "live", "us": "live"}, "fx_source": "live", "foreign_flow_status": "ok",
                 "dart_expected": False, "dart_filled": 0}
        cd, oc = {"stocks": {}, "indices": {}}, {"stocks": {}, "indices": {}}
        data, _ = engine.validate_output(data, cd, old, oc, 50, extra, engine.fresh_summary(data, 50))
        return data

    @staticmethod
    def stale_rows(market, d, n, stale):
        rows = _rows(market, d, n)
        for r in rows:
            r["fund_stale"] = False
        for r, t in zip(rows, stale):
            r.update(ticker=t, fund_stale=True)
        return rows

    def test_stale_rows_make_one_warning_per_market(self):
        data = self.validate(self.stale_rows("kr", D_LAST, 50, ["000000.KS"]), self.stale_rows("us", US_LAST, 50, ["NVDA", "WMT", "CRWD"]))
        kr_w = "한국 실적 기간 오래됨 1종목: 000000.KS"
        self.assertEqual(data["health"].get("warnings"), [kr_w, US_STALE_WARN])
        self.assertEqual(data["data_quality"], {"kr": {"status": "WARN", "reasons": [kr_w]},
                                                "us": {"status": "WARN", "reasons": [US_STALE_WARN]}})
        self.assertEqual((data["health"]["status"], data["health"]["critical"], data["health"]["streak"]), ("OK", [], 0))

    def test_no_stale_rows_give_an_empty_list(self):
        data = self.validate(self.stale_rows("kr", D_LAST, 50, []), _rows("us", US_LAST, 50))   # 새 필드가 없는 행도 낡음 아님
        self.assertEqual(data["health"].get("warnings"), [])
        self.assertEqual({mk: q["status"] for mk, q in data["data_quality"].items()}, {"kr": "OK", "us": "OK"})

    def test_restored_market_counts_the_restored_rows(self):
        # 새 미국 행 10개(모두 낡음 표시)는 출력 검증 실패로 버려지고 직전 50행(낡음 없음)이 나간다 → 경고 없음
        data = self.validate(_rows("kr", D_LAST, 50), self.stale_rows("us", US_LAST, 10, [f"T{i:03d}" for i in range(10)]))
        self.assertEqual(data["data_quality"]["us"]["status"], "DEGRADED")
        self.assertEqual(data["health"].get("warnings"), [])

    def test_healthcheck_prints_warnings_and_keeps_its_exit_rule(self):
        for streak, critical, code in ((0, [], 0), (1, ["미국: 시험 치명"], 0), (2, ["미국: 시험 치명"], 1)):
            with self.subTest(streak=streak):
                doc = {"as_of": "2026-12-19 08:00", "trade_date": {"kr": "2026-12-18", "us": "2026-12-18"}, "session": {},
                       "data_quality": {"us": {"status": "WARN", "reasons": [US_STALE_WARN]}},
                       "health": {"status": "CRITICAL" if critical else "OK", "critical": critical, "streak": streak,
                                  "warnings": [US_STALE_WARN]}}
                with tempfile.TemporaryDirectory() as td:
                    p = Path(td) / "scores.json"
                    p.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
                    buf = io.StringIO()
                    with contextlib.redirect_stdout(buf):
                        got = healthcheck.main(str(p))
                self.assertEqual(got, code)
                self.assertIn("::warning::" + US_STALE_WARN, buf.getvalue().splitlines())


# 발굴 테스트(tests/test_gems_timing.py)의 가짜 데이터를 옮겨 적는다 — 그 파일은 pytest 를 import 해서 여기서 import 하지 않는다.
G_D15 = datetime.date(2026, 12, 15)
G_DOWN_THEN_UP = [100 - i * 0.27 for i in range(150)] + [59.5 + i * 0.7 for i in range(10)]   # 크게 빠진 뒤 반등(B)
G_UPTREND = [50 + i * 0.3 for i in range(200)]                                                # 꾸준한 오름 추세(A)
G_MKT = {"score": 10, "weak": False, "above": True, "rising": False, "close": 1.0, "ma20": 1.0}
FROZEN_NOW = datetime.datetime(2027, 6, 1, 3, 0, tzinfo=datetime.timezone.utc)                # 시계 2027-06-01 12:00 KST


def g_gems():
    return {"generated_at": "2026-12-15T12:01:01+00:00",
            "kr": {"A": [{"ticker": "265520.KQ", "name": "AP시스템"}, {"ticker": "036930.KQ", "name": "주성엔지니어링"}],
                   "B": [{"ticker": "265520.KQ", "name": "AP시스템"}, {"ticker": "bad ticker", "name": "깨진값"}]},
            "us": {"A": [{"ticker": "AAON", "name": "AAON Inc."}], "B": [{"ticker": "BELFB", "name": "Bel Fuse"}]}}


def g_hist(closes, last_day=G_D15, vol=1_000_000):
    ma = lambda n: sum(closes[-n:]) / n  # noqa: E731
    return {"close": closes[-1], "prev": closes[-2], "chg_pct": (closes[-1] - closes[-2]) / closes[-2] * 100,
            "ma20": ma(20), "ma60": ma(60), "ma5": ma(5), "ma5_prev": sum(closes[-6:-1]) / 5,
            "ret5": (closes[-1] - closes[-6]) / closes[-6] * 100,
            "hi52": max(closes) * 1.01, "lo52": min(closes) * 0.99,
            "vol": vol * 1.3, "avg_vol5": vol, "avg_vol20": vol,
            "ohlc": [[c, c * 1.01, c * 0.99, c] for c in closes][-120:], "yahoo_name": "", "last_ts": close_ts(last_day)}


class _FrozenDatetime(datetime.datetime):
    @classmethod
    def now(cls, tz=None):
        return FROZEN_NOW.astimezone(tz) if tz is not None else FROZEN_NOW.replace(tzinfo=None)

    @classmethod
    def today(cls):
        return FROZEN_NOW.replace(tzinfo=None)

    @classmethod
    def utcnow(cls):
        return FROZEN_NOW.replace(tzinfo=None)


class _FrozenDate(datetime.date):
    @classmethod
    def today(cls):
        return FROZEN_NOW.date()


@contextlib.contextmanager
def frozen_clock():
    """시계를 FROZEN_NOW 로: engine·gems_timing 의 datetime 모듈, us_earnings·dart 의 datetime·date 클래스를 바꿔치기한다
    (fund_rules 는 시계를 읽지 않으므로 그대로 둔다)."""
    ns = types.SimpleNamespace(**{k: getattr(datetime, k) for k in dir(datetime) if not k.startswith("__")})
    ns.datetime, ns.date = _FrozenDatetime, _FrozenDate
    with mock.patch.object(engine, "datetime", ns), mock.patch.object(gt, "datetime", ns), \
            mock.patch.object(us_earnings, "datetime", _FrozenDatetime), mock.patch.object(us_earnings, "date", _FrozenDate), \
            mock.patch.object(dart, "datetime", _FrozenDatetime), mock.patch.object(dart, "date", _FrozenDate):
        yield


class FundClockTest(EngineCase):
    """기준일 = 확정 세션(계획서 4번 '기준일'): 시계를 2027-06-01 로 바꿔도 발굴 테스트 흐름(gt.run, 확정 세션 2026-12-15, today 직접
    넘김)의 결과가 같다. 비교는 total·type·gate·label·reason(fund_as_of·as_of·generated_at 은 수집 시각이라 뺀다) + 엔진 행의 기간·기한·낡음.
    새로 받은 값만 있는 흐름과 직전 값을 이월하는 흐름(발굴 이월 시험의 AAON) 둘 다 돌린다."""

    def offline(self):
        hist = {"265520.KQ": g_hist(G_DOWN_THEN_UP), "036930.KQ": g_hist(G_UPTREND),
                "AAON": g_hist(G_UPTREND), "BELFB": g_hist(G_DOWN_THEN_UP)}
        self.patch(engine, "confirmed_session", lambda mk, now=None: (G_D15, False))
        self.patch(engine, "fetch_fx", lambda old=None: (1450.0, "live"))
        self.patch(engine, "index_trend", lambda sym, mk: dict(G_MKT))
        self.patch(engine, "load_inputs", lambda path="inputs.csv", today=None: {})
        self.patch(engine, "fetch_history", lambda sym, market, candle_days=120: hist[sym])
        self.patch(us_earnings, "_fetch_yoy", lambda t: (25.0, "2026-09-30 분기 영업이익"))
        self.patch(foreign_flow, "_signal", lambda code, max_date=None: ("buy", 1000, "2026-12-15"))
        rows, real = [], engine.build_row

        def spy(*a, **kw):
            r = real(*a, **kw)
            rows.append(r)
            return r
        self.patch(engine, "build_row", spy)
        return rows

    @staticmethod
    def run_gems(rows, old=None):
        """gt.run 한 번(직전 gems_timing.json = old) → ((발굴 저장 필드 비교값, 엔진 행의 기간·기한·낡음), 미국 행의 (YoY, 출처, 원출처))."""
        rows.clear()
        old = dict(copy.deepcopy(old or {}), fx_usdkrw=1450.0)                         # 환율 폴백으로 scores.json 을 읽지 않게
        out = gt.run(g_gems(), old, today=datetime.date(2026, 12, 16))
        gems = {mk: {t: tuple(r.get(k) for k in ("total", "type", "gate", "label", "reason")) for t, r in out[mk].items()}
                for mk in ("kr", "us")}
        eng = {r["ticker"]: tuple(r.get(k) for k in ("fund_period_end", "fund_due", "fund_stale")) for r in rows if r}
        fund = {t: (r.get("op_profit_yoy"), r.get("fund_source"), r.get("fund_origin")) for t, r in out["us"].items()}
        return (gems, eng), fund

    def test_later_clock_gives_the_same_result(self):
        rows = self.offline()
        before, _ = self.run_gems(rows)
        with frozen_clock():
            self.assertEqual(engine._today_kst(), datetime.date(2027, 6, 1))           # 바꿔치기가 실제로 먹었다
            after, _ = self.run_gems(rows)
        self.assertEqual(after, before)
        self.assertEqual({mk: set(v) for mk, v in before[0].items()}, {"kr": {"265520.KQ", "036930.KQ"}, "us": {"AAON", "BELFB"}})
        # 엔진 행에는 기간·기한·낡음이 실린다(발굴 탭 저장 필드에는 없다). 발굴 = 늦은 쪽 기한, 결산월 모름(미국)·12월(한국) → 연간
        # 90일 → 기한 2027-03-31. 시계 2027-06-01 기준이면 이미 지났다 — 기준일이 시계였다면 위 비교가 갈린다.
        self.assertEqual(before[1], dict.fromkeys(("265520.KQ", "036930.KQ", "AAON", "BELFB"), ("2026-09-30", "2027-03-31", False)))

    def test_later_clock_keeps_the_carried_values(self):
        # 계획서: today 를 직접 넘기지 않으면 120일 이월 검사가 바뀐 시계를 써서 AAON 이월값(수집일 2026-12-10)이 빠진다.
        # 발굴 이월 시험처럼 야후 수집이 실패해 AAON 은 직전 값을 이월하고, BELFB 는 오늘 야후가 직전 행(09-30)보다 옛 분기(06-30)를
        # 내서 역행 방지가 직전 값을 이월로 되돌린다. 둘 다 이월 한도(수집일 120일)를 넘겨받은 today(2026-12-16 → 6일)로 잰다 —
        # 시계(2027-06-01 → 173일)로 재면 AAON 은 데이터대기, BELFB 는 오늘의 06-30 값이 되어 아래 비교가 갈린다.
        rows = self.offline()
        self.patch(us_earnings, "_fetch_yoy", lambda t: {"BELFB": (5.0, "2026-06-30 분기 영업이익")}.get(t, (None, None)))
        prev = {"op_profit_yoy": 18.0, "fund_source": "yahoo", "fund_origin": "yahoo", "fund_as_of": "2026-12-10",
                "fund_period": "2026-09-30 분기 영업이익", "last_ts": close_ts(datetime.date(2026, 12, 12))}
        old = {"us": {"AAON": dict(prev, total=50), "BELFB": dict(prev, total=40)}}   # gems_timing.json 모양(기간 종료일·결산월 없음)
        before, fund = self.run_gems(rows, old)
        with frozen_clock():
            self.assertEqual(engine._today_kst(), datetime.date(2027, 6, 1))
            after, fund_after = self.run_gems(rows, old)
        self.assertEqual(after, before)
        for got in (fund, fund_after):
            self.assertEqual(got, {"AAON": (18.0, "carry", "yahoo"), "BELFB": (18.0, "carry", "yahoo")})
        # 이월값의 기간은 fund_period 에서 다시 구하고 결산월은 모른다 → 연간 90일 → 기한 2027-03-31, 확정 세션 12-15 기준 낡지 않음.
        # 한국 두 종목은 값이 없어(DART 키 없음·야후 실패·직전 행 없음) 데이터대기 — 기간·기한 없음.
        self.assertEqual(before[1], {"265520.KQ": (None, None, False), "036930.KQ": (None, None, False),
                                     "AAON": ("2026-09-30", "2027-03-31", False), "BELFB": ("2026-09-30", "2027-03-31", False)})


class FundNoteScreenTest(FundCase):
    """화면: 상세 '펀더' 칸 옆 메모 — 기간 종료일 + '분기'(야후·DART 1분기·반기·3분기)·'연간'(DART 사업보고서), 낡았으면
    ' · 실적 기간 오래됨'. 기간 종료일이 없는 행(옛 데이터·수동 입력·고정·발굴 행)은 메모 없음(index.html fundNote 를 node 로)."""

    def test_note_texts(self):
        cases = {
            "야후 분기": ({"fund_period": "2026-09-30 분기 영업이익", "fund_period_end": "2026-09-30", "fund_stale": False}, "2026-09-30 분기"),
            "DART 3분기 세전이익": ({"fund_period": "2026 3분기보고서 세전이익", "fund_period_end": "2026-09-30", "fund_stale": False},
                              "2026-09-30 분기"),
            "DART 반기": ({"fund_period": "2026 반기보고서", "fund_period_end": "2026-06-30", "fund_stale": False}, "2026-06-30 분기"),
            "DART 사업보고서": ({"fund_period": "2025 사업보고서", "fund_period_end": "2025-12-31", "fund_stale": False}, "2025-12-31 연간"),
            # '분기'·'연간'은 보고서 종류(사업보고서인가)로 정한다 — 기간 끝의 달이 아니다: 12-31 에 끝난 분기 · 3월에 끝난 사업보고서
            # 엔진 행에는 결산월이 함께 실린다 — 기간 끝의 달이 결산월과 같아도(12월 결산의 4분기) 분기 값이면 '분기'
            "야후 12월 말 분기": ({"fund_period": "2025-12-31 분기 영업이익", "fund_period_end": "2025-12-31", "fund_fy_month": 12,
                             "fund_stale": False}, "2025-12-31 분기"),
            "DART 3월 결산 사업보고서": ({"fund_period": "2025 사업보고서", "fund_period_end": "2026-03-31", "fund_stale": False},
                                 "2026-03-31 연간"),
            "DART 금융사 사업보고서": ({"fund_period": "2025 사업보고서 세전이익", "fund_period_end": "2025-12-31",
                                 "fund_fy_month": 12, "fund_stale": False}, "2025-12-31 연간"),
            "낡음": ({"fund_period": "2026-07-31 분기 영업이익", "fund_period_end": "2026-07-31", "fund_stale": True},
                   "2026-07-31 분기 · " + STALE_NOTE),
            "이월값": ({"fund_source": "carry", "fund_period": "2026 3분기보고서", "fund_period_end": "2026-09-30", "fund_stale": False},
                    "2026-09-30 분기"),
            "옛 데이터(새 필드 없음)": ({"fund_period": "2026 3분기보고서"}, None),
            "수동 입력": ({"fund_period": "수동 입력", "fund_period_end": None, "fund_stale": False}, None),
            "발굴 행": ({"op_profit_yoy": 25.0, "fund_period": "2026-09-30 분기 영업이익"}, None),
            "이상한 날짜": ({"fund_period": "2026 3분기보고서", "fund_period_end": "toString", "fund_stale": True}, None),
            "행 없음": (None, None),
        }
        for rel, html in _screens():
            with self.subTest(screen=rel):
                got = _run_score_tab(self, html, [r for r, _ in cases.values()], FUND_NOTE_JS)
                self.assertEqual(dict(zip(cases, got)), {k: w for k, (_, w) in cases.items()})

    def test_notes_for_engine_rows(self):
        # 엔진이 낸 행 그대로: 한국 DART 3분기 세전이익(낡지 않음) · 미국 NVDA형(12/18 세션 기준 낡음)
        engine.CONFIRMED = {"kr": D_LAST, "us": US_STALE_DAY}
        self.serve(routes={engine.YF.format(sym=t): yahoo_chart(UPTREND) for t in ("138040.KS", "NVDA")})
        rows = [self.row("138040.KS", "kr", {"138040.KS": dict(DART3Q_PRETAX, op_profit_yoy=-24.9, foreign_flow="buy")}, universe=True),
                self.row("NVDA", "us", {"NVDA": dict(NVDA_FRESH)}, universe=True)]
        for rel, html in _screens():
            with self.subTest(screen=rel):
                got = _run_score_tab(self, html, rows, FUND_NOTE_JS)
                self.assertEqual(got, ["2026-09-30 분기", "2026-07-31 분기 · " + STALE_NOTE])

    def test_note_is_wired_to_the_three_fund_cells(self):
        # A·B(20점)·C(15점)의 '펀더' 칸 네 번째 값(메모) — 2번 손절 칸 '저점 이탈'·8번 수급위험 메모와 같은 그리기
        for rel, html in _screens():
            with self.subTest(screen=rel):
                self.assertEqual((html.count(FUND_CELLS[0]), html.count(FUND_CELLS[1]), html.count("fundNote(x)")), (2, 1, 3))

    def test_texts_pass_copy_checks(self):
        prof = lint_copy.get_profile("repo")
        sym_words = [w for pair in prof.symmetry for w in pair]
        texts = ["2026-09-30 분기", "2025-12-31 연간", "2026-07-31 분기 · " + STALE_NOTE, US_STALE_WARN,
                 "한국 실적 기간 오래됨 1종목: 000000.KS", FUND_SKIP]
        for t in texts:
            with self.subTest(text=t):
                self.assertEqual(lint_copy.check_text(t), [])
                self.assertEqual(copy_guard.find_words(t), [])
                self.assertIsNone(RANK_WORD.search(t))
                self.assertEqual([w for w in sym_words if w in t], [])
                self.assertEqual([w for w in ("최고", "상승", "수익률", "상승률", "−") if w in t], [])


# ── 9-2 (9번 보완) 펀더 정렬 접두어에서 범주값·상한값 구분 (새 행 필드 op_profit_yoy_basis) ──────────────────────
# "rate"(전기 > 0, 자르지 않은 증감률) · "turnaround"(전기 ≤ 0 < 당기, 값 100) · "loss_widened"(전기·당기 ≤ 0, 당기 < 전기, -50) ·
# "loss_narrowed"(전기·당기 ≤ 0, 당기 ≥ 전기, 0) · "capped_high"(야후 값을 999 로 자름) · "capped_low"(-99 로 자름) ·
# null(모름: 수동 csv·lock, 이 필드가 없던 이월값, 바꿔치기된 _fetch_yoy, 실적 없음).
# 점수·게이트·라벨·정렬 순서는 그대로 — 펀더 정렬 때 요약 줄 맨 앞의 값만 바뀐다.
BASIS_KEY = "op_profit_yoy_basis"
BASIS_PAIRS = (   # (당기, 전기, 갈래)
    (120, 100, "rate"), (-5, 100, "rate"), (0, 100, "rate"), (100, 100, "rate"), (200, 100, "rate"),
    (50, -100, "turnaround"), (10, 0, "turnaround"),
    (-150, -100, "loss_widened"), (-1, 0, "loss_widened"),
    (-40, -100, "loss_narrowed"), (-100, -100, "loss_narrowed"), (0, -100, "loss_narrowed"), (0, 0, "loss_narrowed"),
    (None, 100, None), (100, None, None), (None, None, None))
BASIS_GRID = (-1e12, -150.0, -100.0, -40.0, -1.0, -0.001, 0.0, 0.001, 1.0, 10.0, 50.0, 100.0, 120.0, 200.0, 1e12, None)


def _basis_spec(cur, prev):
    """(갈래, 값)을 계획서 9-2 표 그대로 따로 계산한다(fund_rules 의 두 함수와 독립)."""
    if cur is None or prev is None:
        return None, None
    if prev > 0:
        return "rate", round((cur - prev) / prev * 100, 1)
    if cur > 0:
        return "turnaround", 100.0
    if cur < prev:
        return "loss_widened", -50.0
    return "loss_narrowed", 0.0


class BasisCase(FundCase):
    """9-2 시험 공통: us_earnings 의 갈래 기록(YOY_BASIS)을 읽는다(되돌리기는 FundCase)."""

    def record(self):
        rec = getattr(us_earnings, "YOY_BASIS", None)
        self.assertIsInstance(rec, dict, "us_earnings.YOY_BASIS(티커 → 갈래를 남기는 모듈 기록)가 없다")
        return rec


class YoyBasisRuleTest(EngineCase):
    """fund_rules.yoy_basis(cur, prev): yoy_from_pair 가 어느 갈래로 값을 냈는지. 두 함수는 어긋나면 안 된다."""

    def fn(self):
        f = getattr(fund_rules, "yoy_basis", None)
        self.assertTrue(callable(f), "fund_rules.yoy_basis(cur, prev) 가 없다(계획서 9-2)")
        return f

    def test_table(self):
        yb = self.fn()
        self.assertEqual([yb(c, p) for c, p, _ in BASIS_PAIRS], [b for _, _, b in BASIS_PAIRS])

    def test_basis_and_value_never_disagree(self):
        # 0·음수·None 을 섞은 격자 256쌍: (갈래, 값)이 표와 같고, 값이 None 인 곳과 갈래가 None 인 곳이 같다
        yb = self.fn()
        got = {(c, p): (yb(c, p), fund_rules.yoy_from_pair(c, p)) for c, p in itertools.product(BASIS_GRID, repeat=2)}
        self.assertEqual({k: v for k, v in got.items() if v != _basis_spec(*k)}, {})
        self.assertEqual({b for b, _ in got.values()}, {None, "rate", "turnaround", "loss_widened", "loss_narrowed"})


def _dart_q3(cur, prev):
    """연결 '영업이익' 한 행짜리 3분기보고서 응답."""
    return dart_ok(dart_is("CFS", "영업이익", cur, prev, "2026.09.30"))


DART_BASIS_CASES = {   # 티커: (당기, 전기, 값, 갈래)
    "005930.KS": ("1,320", "1,000", 32.0, "rate"),
    "000091.KS": ("500", "-1,000", 100.0, "turnaround"),
    "000092.KS": ("-1,500", "-1,000", -50.0, "loss_widened"),
    "000093.KS": ("-400", "-1,000", 0.0, "loss_narrowed"),
}


class DartBasisTest(BasisCase):
    """dart: 값을 낸 당기·전기 쌍의 갈래를 함께 싣고 enrich 가 inp 에 넣는다. latest_op_profit 반환 모양은 그대로."""

    def test_enrich_puts_the_basis_of_the_used_pair(self):
        reports = {}
        for t, (cur, prev, _, _) in DART_BASIS_CASES.items():
            reports.update(dart_reports(t[:6], {(2026, "11014"): _dart_q3(cur, prev)}))
        reports.update(dart_reports("138040", {(2026, "11014"): MERITZ_Q3}))        # 세전이익 대체(C-2)도 그 쌍으로
        self.serve(reports)
        # 옛 행(수동 입력)에 남은 갈래는 DART 값의 갈래로 덮인다
        inp = {t: {"op_profit_yoy": "3", "fund_source": "csv", BASIS_KEY: "capped_high"} for t in DART_BASIS_CASES}
        self.assertEqual(dart.enrich(stk(*DART_BASIS_CASES, "138040.KS"), FAKE_KEY, inp), 5)
        want = {t: (v, b) for t, (_, _, v, b) in DART_BASIS_CASES.items()}
        want["138040.KS"] = (-24.9, "rate")
        self.assertEqual({t: (inp[t].get("op_profit_yoy"), inp[t].get(BASIS_KEY)) for t in want}, want)

    def test_info_has_the_basis_and_the_old_shape_is_kept(self):
        self.serve(dart_reports("005930", {(2026, "11014"): _dart_q3("500", "-1,000")}))
        info = dart.latest_op_profit_info(FAKE_KEY, CORP["005930"])
        self.assertEqual((info.get("yoy"), info.get("basis")), (100.0, "turnaround"))
        self.assertEqual(dart.latest_op_profit(FAKE_KEY, CORP["005930"]), (100.0, "2026 3분기보고서"))

    def test_no_value_has_no_basis(self):
        # 최신 보고서에 값이 없으면(C-4 권장: 옛 보고서로 내려가지 않음) 값도 갈래도 없다
        self.serve(dart_reports("005930", {(2026, "11014"): NO_ACCOUNT_Q3, (2026, "11012"): OP_H1}))
        info = dart.latest_op_profit_info(FAKE_KEY, CORP["005930"])
        self.assertEqual((info.get("yoy"), info.get("note"), info.get("basis")), (None, "older", None))


def _us_basis_ts(sym, prev, cur):
    """12월 결산, 2026-09-30 분기 영업이익 cur · 전년 동분기 prev 인 야후 응답."""
    return yahoo_ts(sym, {"quarterlyOperatingIncome": ts_series(Q_0930, prev, cur), "annualNetIncome": ANNUAL_DEC})


US_BASIS_CASES = {   # 티커: (전년 동분기, 당기, inp 에 넣는 값, 갈래)
    "TSTUP": (100, 1600, 999, "capped_high"),          # +1500% → 999 로 자름
    "TSTTA": (-100, 50, 100, "turnaround"),
    "TSTLW": (-100, -150, -50, "loss_widened"),
    "TSTLN": (-100, -40, 0, "loss_narrowed"),
    "TSTTL": (100, -50, -99, "capped_low"),            # 적자 전환 -150% → -99 로 자름
    "TSTTZ": (100, 0, -99, "capped_low"),              # 0 이 됨 -100% → -99 로 자름
    "TSTPL": (100, 118.4, 18, "rate"),
    "TSTHA": (1000, 10990, 999, "rate"),               # 999.0 그대로 — 자르지 않음
    "TSTHB": (1000, 10994, 999, "rate"),               # 999.4 → 반올림 999 — 자르지 않음
    "TSTHC": (1000, 10996, 999, "capped_high"),        # 999.6 → 1000 → 999 로 자름
    "TSTLA": (1000, 10, -99, "rate"),                  # -99.0 그대로
    "TSTLB": (1000, 6, -99, "rate"),                   # -99.4 → -99
    "TSTLC": (1000, 4, -99, "capped_low"),             # -99.6 → -100 → -99 로 자름
}


class UsEarningsBasisTest(BasisCase):
    """us_earnings: _fetch_yoy 가 갈래를 모듈 기록(YOY_BASIS)에 남기고 enrich 가 inp 로 옮긴다. 999·-99 로 자르면 capped_*."""

    def test_enrich_records_category_and_caps(self):
        self.serve(routes={ts_url(t): _us_basis_ts(t, p, c) for t, (p, c, _, _) in US_BASIS_CASES.items()})
        inp = {}
        self.assertEqual(us_earnings.enrich(stk(*US_BASIS_CASES), inp), len(US_BASIS_CASES))
        want = {t: (v, b) for t, (_, _, v, b) in US_BASIS_CASES.items()}
        self.assertEqual({t: (inp[t]["op_profit_yoy"], inp[t].get(BASIS_KEY)) for t in want}, want)
        self.assertEqual([t for t in want if t in self.record()], [])                  # 옮겼다(다음 실행에 남지 않는다)

    def test_fetch_keeps_the_two_tuple_and_clears_the_record_first(self):
        rec = self.record()
        annual_only = yahoo_ts("TSTAN", {"quarterlyOperatingIncome": [], "quarterlyPretaxIncome": [], "quarterlyNetIncome": [],
                                         "annualNetIncome": ANNUAL_DEC})
        self.serve(routes={ts_url("TSTUP"): _us_basis_ts("TSTUP", 100, 1600), ts_url("TSTAN"): annual_only,
                           ts_url("TSTERR"): OSError("시험: 야후 응답 없음")})
        self.assertEqual(us_earnings._fetch_yoy("TSTUP"), (1500.0, "2026-09-30 분기 영업이익"))   # 2-튜플·자르지 않은 값
        self.assertEqual(rec.get("TSTUP"), "rate")                                     # 자르기(capped_*)는 enrich 에서
        rec.update({"TSTAN": "turnaround", "TSTERR": "turnaround"})                    # 앞 호출의 기록
        self.assertEqual(us_earnings._fetch_yoy("TSTAN"), (None, None))
        with self.assertRaises(OSError):
            us_earnings._fetch_yoy("TSTERR")
        self.assertEqual([t for t in ("TSTAN", "TSTERR") if t in rec], [])

    def test_basis_comes_from_the_series_actually_used(self):
        # 영업이익이 비었거나 전년 동분기가 없으면 세전이익 — 갈래도 세전이익 쌍에서
        px = yahoo_ts("TSTPX", {"quarterlyOperatingIncome": [], "quarterlyPretaxIncome": ts_series(Q_0930, -100, 50),
                                "annualNetIncome": ANNUAL_DEC})
        py = yahoo_ts("TSTPY", {"quarterlyOperatingIncome": [("2026-09-30", 10.0)],
                                "quarterlyPretaxIncome": ts_series(Q_0930, -100, -40), "annualNetIncome": ANNUAL_DEC})
        self.serve(routes={ts_url("TSTPX"): px, ts_url("TSTPY"): py})
        inp = {}
        us_earnings.enrich(stk("TSTPX", "TSTPY"), inp)
        got = {t: (inp[t]["op_profit_yoy"], inp[t].get(BASIS_KEY), inp[t]["fund_period"]) for t in ("TSTPX", "TSTPY")}
        self.assertEqual(got, {"TSTPX": (100, "turnaround", "2026-09-30 분기 세전이익"),
                               "TSTPY": (0, "loss_narrowed", "2026-09-30 분기 세전이익")})

    def test_replaced_fetch_leaves_the_basis_unknown(self):
        # 발굴 시험처럼 _fetch_yoy 를 바꿔치기하면 갈래를 모른다(null) — 앞 기록을 물려받지 않는다. 자른 것은 알 수 있다.
        rec = self.record()
        rec["NVDA"] = "turnaround"                                                     # 앞 호출의 기록
        self.patch(us_earnings, "_fetch_yoy", lambda t: (25.0, "2026-09-30 분기 영업이익"))
        inp = {}
        us_earnings.enrich(stk("NVDA"), inp)
        self.assertIn(BASIS_KEY, inp["NVDA"])
        self.assertIsNone(inp["NVDA"][BASIS_KEY])
        self.patch(us_earnings, "_fetch_yoy", lambda t: (1500.0, "2026-09-30 분기 영업이익"))
        inp = {}
        us_earnings.enrich(stk("NVDA"), inp)
        self.assertEqual((inp["NVDA"]["op_profit_yoy"], inp["NVDA"].get(BASIS_KEY)), (999, "capped_high"))

    def test_refetch_replaces_the_basis_only_with_the_value(self):
        h1 = {"op_profit_yoy": 100.0, BASIS_KEY: "turnaround", "fund_source": "carry", "fund_origin": "dart",
              "fund_as_of": "2026-12-10", "fund_period": "2026 반기보고서 세전이익", "fund_period_end": "2026-06-30",
              "fund_fy_month": 12, "fund_refetch": True}
        inp = {t: dict(h1, ticker=t) for t in ("000101.KS", "000102.KS", "000103.KS", "000104.KS")}
        self.serve(routes={ts_url("000101.KS"): kr_pretax_ts("000101.KS", Q_0930, 1950.623, 2111.207),   # 더 새 분기
                           ts_url("000102.KS"): kr_pretax_ts("000102.KS", Q_0630, 100.0, 117.9),        # 같은 분기 → 그대로
                           ts_url("000103.KS"): OSError("시험: 야후 응답 없음"),
                           ts_url("000104.KS"): kr_pretax_ts("000104.KS", Q_0930, 100.0, 1600.0)})      # 더 새 분기, 자름
        with contextlib.redirect_stdout(io.StringIO()):
            us_earnings.enrich(stk(*inp), inp)
        self.assertEqual({t: (inp[t]["op_profit_yoy"], inp[t].get(BASIS_KEY)) for t in inp},
                         {"000101.KS": (8, "rate"), "000102.KS": (100.0, "turnaround"), "000103.KS": (100.0, "turnaround"),
                          "000104.KS": (999, "capped_high")})


class BasisCarryRowTest(BasisCase):
    """engine: 이월(역행 방지 포함)은 갈래를 값과 함께 옮기고, build_row 는 모든 행에 op_profit_yoy_basis 를 싣는다."""

    def test_carry_takes_the_previous_rows_basis(self):
        old = [{"ticker": "NVDA", "op_profit_yoy": 999.0, "fund_source": "yahoo", "fund_as_of": "2026-12-10",
                "fund_period": "2026-07-31 분기 영업이익", "fund_period_end": "2026-07-31", "fund_fy_month": 1,
                BASIS_KEY: "capped_high"},
               {"ticker": "000161.KS", "op_profit_yoy": 100.0, "fund_source": "carry", "fund_origin": "dart",
                "fund_as_of": "2026-12-10", "fund_period": "2026 3분기보고서", BASIS_KEY: "turnaround"},
               gems_row("AAON", total=50, op_profit_yoy=18.0, fund_source="yahoo", fund_origin="yahoo",   # 이 필드가 없던 행
                        fund_as_of="2026-12-10", fund_period="2026-09-30 분기 영업이익")]
        inp = {"AAON": {"ticker": "AAON", "op_profit_yoy": "3", "fund_source": "csv", "fund_as_of": "2026-10-01",
                        "fund_period": "수동 입력", BASIS_KEY: "rate"}}   # 직전 값이 더 최근 → 이월, 갈래는 직전 행 것(모름)
        self.assertEqual(self.carry(stk("NVDA", "000161.KS", "AAON"), inp, old), 3)
        self.assertEqual({t: (c["fund_source"], c.get(BASIS_KEY, "키 없음")) for t, c in inp.items()},
                         {"NVDA": ("carry", "capped_high"), "000161.KS": ("carry", "turnaround"), "AAON": ("carry", None)})

    def test_regression_guard_restores_the_value_with_its_basis(self):
        prev = [{"ticker": "TSTGS", "op_profit_yoy": 999, "fund_source": "yahoo", "fund_as_of": "2026-12-10",
                 "fund_period": "2026-06-30 분기 영업이익", "fund_period_end": "2026-06-30", BASIS_KEY: "capped_high"}]
        inp = {"TSTGS": {"ticker": "TSTGS", "op_profit_yoy": 10, BASIS_KEY: "rate", "fund_source": "yahoo",
                         "fund_as_of": "2026-12-17", "fund_period": "2026-03-31 분기 영업이익", "fund_period_end": "2026-03-31"}}
        self.assertEqual(self.carry(stk("TSTGS"), inp, prev), 1)
        self.assertEqual((inp["TSTGS"]["op_profit_yoy"], inp["TSTGS"].get(BASIS_KEY)), (999, "capped_high"))

    def row_specs(self):
        """유형마다 한 행: (티커, 시장, 응답, 실적 값을 넣나, 유형)"""
        specs = {"A": ("000141.KS", "kr", yahoo_chart(UPTREND), True, "A"),
                 "B": ("TSTFB", "us", yahoo_chart(BASE + TAILS[3]), True, "B"),
                 "C": ("000143.KS", "kr", yahoo_chart(BOX, lows={len(BOX) - 1: 96.5}, last_vol=1_000_000), True, "C"),
                 "EXCLUDE": ("000144.KS", "kr", yahoo_chart(DECLINE), True, "EXCLUDE"),
                 "pending": ("000145.KS", "kr", yahoo_chart(BASE + TAILS[3]), False, "B")}
        self.serve(routes={engine.YF.format(sym=s[0]): s[2] for s in specs.values()})
        return specs

    def test_every_row_type_emits_the_basis(self):
        for name, (sym, market, _payload, has_yoy, typ) in self.row_specs().items():
            with self.subTest(row=name):
                # 실적이 없는 행은 inp 에 갈래 글자가 남아 있어도 null
                c = dict(DART3Q, op_profit_yoy=100.0 if has_yoy else None, **{BASIS_KEY: "turnaround"})
                r = self.row(sym, market, {sym: c})
                self.assertEqual(r["type_v3_0"], typ)
                self.assertIn(BASIS_KEY, r)
                self.assertEqual(r[BASIS_KEY], "turnaround" if has_yoy else None)

    def test_manual_and_old_carried_values_are_null(self):
        cases = {   # 이름: (티커, inp 값, 행의 갈래)
            "csv": ("000171.KS", {"op_profit_yoy": "9", "fund_source": "csv", "fund_period": "수동 입력",
                                  BASIS_KEY: "turnaround"}, None),
            "lock": ("000172.KS", {"op_profit_yoy": "7", "fund_source": "lock", "fund_period": "수동 고정",
                                   BASIS_KEY: "turnaround"}, None),
            "이월(옛 행)": ("000173.KS", {"op_profit_yoy": 9.0, "fund_source": "carry", "fund_origin": "dart"}, None),
            "DART": ("000174.KS", dict(DART3Q, op_profit_yoy=100.0, **{BASIS_KEY: "turnaround"}), "turnaround"),
            "야후 자른 값": ("000175.KS", {"op_profit_yoy": 999, "fund_source": "yahoo", BASIS_KEY: "capped_high",
                                     "fund_period": "2026-09-30 분기 영업이익"}, "capped_high"),
        }
        self.serve(routes={engine.YF.format(sym=s): yahoo_chart(UPTREND) for s, _, _ in cases.values()})
        got = {n: self.row(s, "kr", {s: dict(c)}).get(BASIS_KEY, "키 없음") for n, (s, c, _) in cases.items()}
        self.assertEqual(got, {n: w for n, (_, _, w) in cases.items()})

    def test_basis_changes_no_score_or_label(self):
        # 갈래가 있든 없든 build_row 의 다른 값은 모두 같다(새 키만 다를 수 있다)
        for name, (sym, market, _payload, has_yoy, _typ) in self.row_specs().items():
            with self.subTest(row=name):
                c = dict(DART3Q, op_profit_yoy=100.0 if has_yoy else None)
                r1 = self.row(sym, market, {sym: dict(c)})
                r2 = self.row(sym, market, {sym: dict(c, **{BASIS_KEY: "turnaround"})})
                self.assertEqual({k: v for k, v in r1.items() if k != BASIS_KEY}, {k: v for k, v in r2.items() if k != BASIS_KEY})

    def test_full_korean_order_keeps_value_and_basis_together(self):
        # DART → 첫 이월 → 야후(다시 받기) → 둘째 이월. DART 가 실패한 실행: 이월한 DART 값은 직전 행의 갈래, 야후가 새 분기면 야후 갈래.
        st = stk("055550.KS", "138040.KS")
        old = [{"ticker": "055550.KS", "op_profit_yoy": 100.0, BASIS_KEY: "turnaround", "fund_source": "dart",
                "fund_as_of": "2026-12-10", "fund_period": "2026 반기보고서 세전이익", "fund_period_end": "2026-06-30",
                "fund_fy_month": 12},
               {"ticker": "138040.KS", "op_profit_yoy": -50.0, BASIS_KEY: "loss_widened", "fund_source": "dart",
                "fund_as_of": "2026-12-10", "fund_period": "2026 3분기보고서 세전이익", "fund_period_end": "2026-09-30",
                "fund_fy_month": 12}]
        self.serve(routes={ts_url("055550.KS"): SHINHAN_TS_Q3, ts_url("138040.KS"): MERITZ_TS_Q3},
                   dart_default=OSError("시험: DART 응답 없음"))
        inp = {}
        with contextlib.redirect_stdout(io.StringIO()):
            dart.enrich(st, FAKE_KEY, inp)
            self.carry(st, inp, old, origins=("dart",), universe=True)
            us_earnings.enrich(st, inp)
            self.carry(st, inp, old, universe=True)
        self.assertEqual({t: (inp[t]["op_profit_yoy"], inp[t].get(BASIS_KEY)) for t in inp},
                         {"055550.KS": (8, "rate"), "138040.KS": (-50.0, "loss_widened")})


FUND_SORT_JS = "process.stdout.write(JSON.stringify(DATA.map(x => rowSummary(x, \"op_profit_yoy\"))));\n"
_OLD_ROW = object()   # op_profit_yoy_basis 키가 없는 옛 데이터
FUND_TAIL = " · 유형B · 회복 1/2 · 손절 5%"


def _frow(value, basis=None, source="yahoo", origin=None, tv3="B", **kw):
    """펀더 정렬 시험 행. 엔진처럼 dart·yahoo 는 fund_origin 이 fund_source 와 같고, csv·lock 은 null."""
    if origin is None and source in ("dart", "yahoo"):
        origin = source
    r = _srow(7, tv3, op_profit_yoy=value, fund_source=source, fund_origin=origin, **kw)
    if basis is not _OLD_ROW:
        r[BASIS_KEY] = basis
    return r


FUND_HEADS = {   # 이름: (행, 펀더 정렬 요약 줄의 앞부분) — 계획서 9-2 문구 그대로, 음수는 ASCII '-'
    "흑자전환(DART)": (_frow(100.0, "turnaround", "dart"), "펀더 흑자전환"),
    "흑자전환(야후)": (_frow(100, "turnaround"), "펀더 흑자전환"),
    "흑자전환(이월 DART)": (_frow(100.0, "turnaround", "carry", "dart"), "펀더 흑자전환"),
    "적자확대": (_frow(-50.0, "loss_widened", "dart"), "펀더 적자확대"),
    "적자축소": (_frow(0, "loss_narrowed"), "펀더 적자축소"),
    "999 이상": (_frow(999, "capped_high"), "펀더 +999% 이상"),
    "-99 이하": (_frow(-99, "capped_low"), "펀더 -99% 이하"),
    # 일반 증감률: 야후(이월 포함)·정수 값은 소수점 없이, DART 는 지금처럼 한 자리
    "야후": (_frow(200, "rate"), "펀더 +200%"),
    "야후 실제 +100": (_frow(100, "rate"), "펀더 +100%"),
    "야후 0": (_frow(0, "rate"), "펀더 0%"),
    "야후 음수": (_frow(-24, "rate"), "펀더 -24%"),
    "DART": (_frow(18.4, "rate", "dart"), "펀더 +18.4%"),
    "DART 정수": (_frow(12.0, "rate", "dart"), "펀더 +12.0%"),
    "DART 0": (_frow(0.0, "rate", "dart"), "펀더 0.0%"),
    "DART 큰 값": (_frow(1040.2, "rate", "dart"), "펀더 +1040.2%"),
    "이월 야후": (_frow(5, "rate", "carry", "yahoo"), "펀더 +5%"),
    "이월 DART": (_frow(5.0, "rate", "carry", "dart"), "펀더 +5.0%"),
    # 갈래를 모름(null)·이 필드가 없던 옛 데이터: 숫자
    "null 야후": (_frow(100, None), "펀더 +100%"),
    "null DART": (_frow(100.0, None, "dart"), "펀더 +100.0%"),
    "옛 데이터 야후": (_frow(999, _OLD_ROW), "펀더 +999%"),
    "수동 입력 정수": (_frow(9.0, None, "csv"), "펀더 +9%"),
    "수동 입력 소수": (_frow(12.5, None, "csv"), "펀더 +12.5%"),
    "모르는 갈래": (_frow(45, "zzz"), "펀더 +45%"),
    "내장 이름": (_frow(45, "constructor"), "펀더 +45%"),
    "값 없음": (_frow(None, "turnaround"), "펀더 —"),
}


class FundBasisScreenTest(BasisCase):
    """화면: 펀더 정렬 요약 줄의 앞 값(index.html rowSummary 를 node 로). 정렬 순서·다른 정렬·검토제외·데이터대기는 그대로."""

    def test_prefix_words_and_decimals(self):
        for rel, html in _screens():
            with self.subTest(screen=rel):
                got = _run_score_tab(self, html, [r for r, _ in FUND_HEADS.values()], FUND_SORT_JS)
                self.assertEqual(dict(zip(FUND_HEADS, got)), {n: h + FUND_TAIL for n, (_, h) in FUND_HEADS.items()})

    def test_a_c_and_break_rows(self):
        rows = [_frow(-99, "capped_low", tv3="A", gate="ok", total=72),
                _frow(999, "capped_high", tv3="C", gate="setup", total=68),
                _frow(100.0, "turnaround", "dart", broke_low_20d=True, recovery_condition_count=0)]
        want = ["펀더 -99% 이하 · 유형A · 이격도 15점 (1.2%)", "펀더 +999% 이상 · 유형C 박스권 · 폭 7.61% · 위치 31.9%",
                "펀더 흑자전환 · 유형B · 20일 저점 이탈 · 회복 0/2"]
        for rel, html in _screens():
            with self.subTest(screen=rel):
                self.assertEqual(_run_score_tab(self, html, rows, FUND_SORT_JS), want)

    def test_other_sorts_and_excluded_rows_unchanged(self):
        base = [_srow(3, "A", gate="ok", op_profit_yoy=100), _srow(5, "C", gate="setup", op_profit_yoy=100),
                _srow(7, op_profit_yoy=100), _srow(8, "EXCLUDE", gate="exclude", total=0, exclude_reason="시장 약세",
                                                   op_profit_yoy=100),
                _srow(9, gate="pending", total=None, op_profit_yoy=None)]
        base = [dict(r, fund_source="yahoo", fund_origin="yahoo") for r in base]
        pairs = [[r, dict(r, **{BASIS_KEY: "turnaround"})] for r in base]
        body = ("const out = DATA.map(([a, b]) => [[\"total\", \"chg_pct\", \"stop_loss_pct\", \"rank\"].filter(k => "
                "rowSummary(a, k) !== rowSummary(b, k)), rowSummary(b, \"op_profit_yoy\")]);\n"
                "process.stdout.write(JSON.stringify(out));\n")
        for rel, html in _screens():
            with self.subTest(screen=rel):
                got = _run_score_tab(self, html, pairs, body)
                self.assertEqual([changed for changed, _ in got], [[]] * len(pairs))
                self.assertEqual([line for _, line in got][3:], ["검토제외 · 시장 약세", "데이터대기"])

    def test_sort_order_is_unchanged_by_the_basis(self):
        # 펀더 정렬은 값 그대로 — 갈래를 붙여도 순서가 같다(스냅샷 fixture 10개 × 두 시장)
        data = {}
        for name in devlib.case_names("fixture"):
            snap = json.loads((devlib.FIXTURES_DIR / name / "scores.json").read_bytes().decode("utf-8"))
            for m in ("kr", "us"):
                data[f"{name}/{m}"] = snap.get(m) or []
        self.assertEqual(len(data), 20)
        body = ("const basis = v => v >= 999 ? \"capped_high\" : v <= -99 ? \"capped_low\" : v === 100 ? \"turnaround\" : "
                "v === -50 ? \"loss_widened\" : v === 0 ? \"loss_narrowed\" : \"rate\";\n"
                "const diff = []; let marked = 0;\n"
                "for (const [name, rows] of Object.entries(DATA)) {\n"
                "  const order = list => list.slice().sort(rowCmp(\"op_profit_yoy\")).map(x => x.ticker).join();\n"
                "  const after = rows.map(x => Object.assign({}, x, { op_profit_yoy_basis: basis(x.op_profit_yoy) }));\n"
                "  marked += after.filter(x => x.op_profit_yoy_basis !== \"rate\").length;\n"
                "  if (order(rows) !== order(after)) diff.push(name);\n"
                "}\n"
                "process.stdout.write(JSON.stringify({ diff, marked }));\n")
        for rel, html in _screens():
            with self.subTest(screen=rel):
                got = _run_score_tab(self, html, data, body)
                self.assertEqual(got["diff"], [])
                self.assertGreater(got["marked"], 0)

    def test_engine_rows_show_the_words(self):
        # DART 흑자 전환 행과 999 로 자른 야후 행을 엔진으로 만들어 화면 함수에 넣는다
        self.serve(dart_reports("000091", {(2026, "11014"): _dart_q3("500", "-1,000")}),
                   routes={ts_url("TSTUP"): _us_basis_ts("TSTUP", 100, 1600),
                           engine.YF.format(sym="000091.KS"): yahoo_chart(UPTREND),
                           engine.YF.format(sym="TSTUP"): yahoo_chart(UPTREND)})
        inp = {}
        dart.enrich(stk("000091.KS"), FAKE_KEY, inp)
        us_earnings.enrich(stk("TSTUP"), inp)
        rows = [self.row("000091.KS", "kr", inp, universe=True), self.row("TSTUP", "us", inp, universe=True)]
        self.assertEqual([r.get(BASIS_KEY) for r in rows], ["turnaround", "capped_high"])
        for rel, html in _screens():
            with self.subTest(screen=rel):
                got = _run_score_tab(self, html, rows, FUND_SORT_JS)
                self.assertEqual([s.split(" · ")[0] for s in got], ["펀더 흑자전환", "펀더 +999% 이상"])
                self.assertEqual([s.split(" · ")[1] for s in got], ["유형A", "유형A"])

    def test_fund_and_stop_sort_rows_wrap_so_the_prefix_and_type_show(self):
        # 360px 미리보기: 알약이 '손절폭과대'면 요약 칸이 106px 뿐이라 '펀더 +999% 이상 · 유형B'(135px)가 잘렸다.
        # 손절폭 정렬의 '손절폭 N% · 유형Y'·'20일 저점 이탈 · 유형Y' 도 같은 이유로 잘렸다(실데이터 한국 23/50행).
        # 펀더·손절폭 정렬의 A·B·C 행(긴 접두어가 붙는 행)과 점수가 있는 검토제외 행(어느 정렬이든)만 요약 줄을 두 줄까지 쓴다.
        # 다른 정렬의 A·B·C 행과 데이터대기는 한 줄 그대로.
        rows = [_srow(1, "A", gate="ok"), _srow(2), _srow(3, "C", gate="setup"),
                _srow(4, "EXCLUDE", gate="exclude", total=0, exclude_reason="시장 약세"), _srow(5, gate="pending", total=None)]
        body = ("process.stdout.write(JSON.stringify(typeof drvClass !== \"function\" ? null : "
                "[\"total\", \"op_profit_yoy\", \"chg_pct\", \"stop_loss_pct\", \"rank\"].map(k => DATA.map(x => drvClass(x, k)))));\n")
        one = ["drv", "drv", "drv", "drv wrap", "drv"]
        for rel, html in _screens():
            with self.subTest(screen=rel):
                rule = re.search(r"^\s*\.drv\.wrap\{([^}]*)\}", html, re.M)
                self.assertIsNotNone(rule, "두 줄 요약 규칙 .drv.wrap 이 없다")
                css = rule.group(1).replace(" ", "")
                for decl in ("white-space:normal", "word-break:keep-all", "display:-webkit-box", "-webkit-line-clamp:2",
                             "-webkit-box-orient:vertical"):
                    self.assertIn(decl, css)
                wrap = ["drv wrap"] * 4 + ["drv"]
                self.assertEqual(_run_score_tab(self, html, rows, body), [one, wrap, one, wrap, one])
                self.assertEqual(html.count("className: drvClass(x, sortKey)"), 1, "요약 줄에 drvClass 가 연결되지 않았다")

    def test_rank_sort_break_b_row_wraps_so_the_break_warning_shows(self):
        # 360px 미리보기: 시총순에서는 접두어 '시총 12 · ' 때문에 이탈일 B 행이 '유형B · 20일 …' 에서 잘려 이탈 표시가 안 보였다
        # (계획서 2번: 이탈 행 요약의 '20일 저점 이탈'은 잘리지 않는다). 시총순은 이 행만 두 줄까지 — A·C 의 이탈일 행은 요약 줄에
        # 이탈 문구가 없고, 이탈이 아닌 B 는 지금처럼 한 줄. 종합·등락률은 접두어가 없어 한 줄에 다 보인다.
        rows = [_srow(12, broke_low_20d=True), _srow(3, "A", broke_low_20d=True), _srow(4, "C", broke_low_20d=True), _srow(6)]
        body = ("process.stdout.write(JSON.stringify([\"total\", \"chg_pct\", \"rank\"]"
                ".map(k => DATA.map(x => drvClass(x, k)))));\n")
        one = ["drv"] * 4
        for rel, html in _screens():
            with self.subTest(screen=rel):
                self.assertEqual(_run_score_tab(self, html, rows, body), [one, one, ["drv wrap", "drv", "drv", "drv"]])

    def test_exclude_row_wraps_in_every_sort(self):
        # 360px·393px 미리보기: 검토제외 알약이 넓어 '검토제외 · 최근 20일 저점 이탈'·'검토제외 · 상장 1년 미만' 처럼 사유가 잘렸다
        # (계획서 2번: '20일 저점 이탈'은 잘리지 않는다. 3번: 새 사유 '상장 1년 미만'은 잘리지 않게 짧게 정했으나 잘린다).
        # 점수가 있는 검토제외 행은 어느 정렬에서도 두 줄까지. 데이터대기(점수 없음)는 지금처럼 한 줄.
        rows = [_srow(rank, "EXCLUDE", gate=gate, total=total,
                      exclude_reason_code=code, exclude_reason=engine.EXCLUDE_TEXT[code])
                for rank, gate, total, code in [(i, "exclude", 0, c) for i, c in enumerate(engine.EXCLUDE_TEXT, 1)]
                + [(len(engine.EXCLUDE_TEXT) + 1, "pending", None, "BROKEN_LOW")]]
        body = ("process.stdout.write(JSON.stringify([\"total\", \"op_profit_yoy\", \"chg_pct\", \"stop_loss_pct\", \"rank\"]"
                ".map(k => DATA.map(x => drvClass(x, k)))));\n")
        for rel, html in _screens():
            with self.subTest(screen=rel):
                self.assertEqual(_run_score_tab(self, html, rows, body), [["drv wrap"] * len(engine.EXCLUDE_TEXT) + ["drv"]] * 5)

    def test_texts_pass_copy_checks(self):
        for rel, html in _screens():
            with self.subTest(screen=rel):
                lines = _run_score_tab(self, html, [r for r, _ in FUND_HEADS.values()], FUND_SORT_JS)
                for line in sorted(set(lines)):
                    self.assertEqual(lint_copy.check_text(line), [], line)
                    self.assertEqual(copy_guard.find_words(line), [], line)
                    self.assertIsNone(RANK_WORD.search(line), line)
                    self.assertEqual([w for w in ("최고", "상승", "수익률", "상승률", "−") if w in line], [], line)


# ── 1번 지수·종목 기준일 어긋남 (계획서 1번 · 결정 J1) ──────────────────────────────────
# 지수 종가는 2026-12-17 22:28 KST 에 받은 야후 1년 일봉의 실제 값(둘째 자리 반올림)이다. 빈 날의 가짜 응답은 12/18 관측 모양을
# 따른다: 봉(타임스탬프)은 남고 종가만 null(시가·고가·저가·거래량은 남음), meta 에는 정규장 값이 그대로 있다.
KS11 = {
    "2026-11-02": 5859.08, "2026-11-03": 5648.79, "2026-11-04": 5683.8, "2026-11-05": 5383.8, "2026-11-06": 5059.69,
    "2026-11-09": 5018.85, "2026-11-10": 5239.13, "2026-11-11": 5375.36, "2026-11-12": 5342.73, "2026-11-13": 5290.53,
    "2026-11-16": 5100.5, "2026-11-17": 4968.48, "2026-11-18": 5067.44, "2026-11-19": 5137.89, "2026-11-20": 4869.96,
    "2026-11-23": 4708.54, "2026-11-24": 5006.03, "2026-11-25": 4697.51, "2026-11-26": 4711.21, "2026-11-27": 4915.68,
    "2026-11-30": 5221.17, "2026-12-01": 5284.58, "2026-12-02": 5348.86, "2026-12-03": 5518.27, "2026-12-04": 5241.55,
    "2026-12-07": 5223.94, "2026-12-08": 5328.41, "2026-12-09": 5260.88, "2026-12-10": 5351.09, "2026-12-11": 5064.32,
    "2026-12-14": 5131.24, "2026-12-15": 5010.04, "2026-12-16": 5039.69, "2026-12-17": 5153.66}
KQ11 = {"2026-12-08": 729.53, "2026-12-09": 724.63, "2026-12-10": 733.78, "2026-12-11": 707.88, "2026-12-14": 734.17,
        "2026-12-15": 740.52, "2026-12-16": 732.52}
GSPC = {
    "2026-11-02": 7541.4, "2026-11-03": 7568.92, "2026-11-04": 7688.62, "2026-11-05": 7353.73, "2026-11-06": 7376.86,
    "2026-11-09": 7549.94, "2026-11-10": 7520.93, "2026-11-11": 7619.38, "2026-11-12": 7592.4, "2026-11-13": 7561.67,
    "2026-11-16": 7416.59, "2026-11-17": 7340.53, "2026-11-18": 7323.63, "2026-11-19": 7175.83, "2026-11-20": 6910.39,
    "2026-11-23": 7237.17, "2026-11-24": 7201.09, "2026-11-25": 7182.78, "2026-11-27": 7297.49, "2026-11-30": 7344.73,
    "2026-12-01": 7404.2, "2026-12-02": 7401.26, "2026-12-03": 7405.98, "2026-12-04": 7297.07, "2026-12-07": 7222.54,
    "2026-12-08": 7257.08, "2026-12-09": 7258.07, "2026-12-10": 7046.57, "2026-12-11": 7066.17, "2026-12-14": 6984.58,
    "2026-12-15": 6893.46, "2026-12-16": 6974.08}
INDEX_BLANK_1215 = "지수 2026-12-15 종가 없음(야후 빈 봉, 저장값 없음) — 직전 데이터 유지"
LAG_US = "종목 시세 1세션 지연(확정 12/16, 시세 12/15)"
LAG_KR = "종목 시세 1세션 지연(확정 12/15, 시세 12/14)"
# 달력(exchange_calendars 4.13.2)이 모르는 2026-06-03 한국 휴장을 넣은 4~6월 가짜 거래일
JUNE_HOLIDAYS = frozenset(datetime.date(*t) for t in ((2026, 5, 1), (2026, 5, 5), (2026, 5, 25), (2026, 6, 3)))


def _day(s):
    return datetime.date.fromisoformat(s)


def kst(s):
    return datetime.datetime.fromisoformat(s).replace(tzinfo=engine.KST)


def ny(s):
    return datetime.datetime.fromisoformat(s).replace(tzinfo=NY)


def june_table(last):
    return {d.isoformat(): 5000.0 + i for i, d in enumerate(weekdays(datetime.date(2026, 4, 1), _day(last), JUNE_HOLIDAYS))}


def idx_chart(closes, market, last, null=(), drop=(), meta=None):
    """지수 chart 응답: closes 의 last 까지. null 날은 봉은 있고 종가만 비고, drop 날은 봉이 아예 없다.
    meta = (regularMarketTime 시각, regularMarketPrice) — 없으면 그 값이 없는 응답."""
    days = sorted(d for d in closes if d <= last and d not in drop)
    vals = [closes[d] for d in days]
    quote = {"open": list(vals), "high": [round(v * 1.005, 2) for v in vals], "low": [round(v * 0.995, 2) for v in vals],
             "close": [None if d in null else closes[d] for d in days], "volume": [400_000] * len(days)}
    m = {"shortName": "TEST"}
    if meta:
        m.update(regularMarketTime=int(meta[0].timestamp()), regularMarketPrice=meta[1])
    return {"chart": {"result": [{"meta": m, "timestamp": [bar_ts(_day(d), market) for d in days],
                                  "indicators": {"quote": [quote]}}]}}


def index_routes(*markets):
    """build_market(mkt=None) 이 종목 날짜의 지수 추세를 다시 계산하며 받는 지수 응답 {주소: 응답}(1번)."""
    charts = {"kr": ("^KS11", KS11), "us": ("^GSPC", GSPC)}
    return {engine.YF.format(sym=charts[m][0]): idx_chart(charts[m][1], m, "2026-12-16") for m in markets}


def raw(payload):
    return payload["chart"]["result"][0]


def trading_days(table, last, n):
    """table(실제 거래일)의 last 까지 n개 — 모자라면 그 앞은 평일로 채운다(지수의 '있어야 할 세션'과 날짜가 맞게)."""
    days = sorted(_day(d) for d in table if d <= last)[-n:]
    d = days[0] - datetime.timedelta(days=1)
    while len(days) < n:
        if d.weekday() < 5:
            days.insert(0, d)
        d -= datetime.timedelta(days=1)
    return days


def stock_chart(table, market, last, null_last=False):
    """유형 A(UPTREND) 종목 응답 — last 까지. null_last 면 last 봉은 남고 종가만 null(12/18 관측 모양)."""
    payload = yahoo_chart_on(trading_days(table, last, len(UPTREND)), UPTREND, market)
    if null_last:
        raw(payload)["indicators"]["quote"][0]["close"][-1] = None
    return payload


class IndexCase(EngineCase):
    """1번 시험 공통: 가짜 지수·종목 응답, 확정 세션, 직접 넣는 지수 저장소(기본은 빈 것)."""

    CARDS = {"kr": ("코스피", "코스닥"), "us": ("S&P 500", "나스닥")}

    def setUp(self):
        super().setUp()
        engine.CONFIRMED = {"kr": D_LAST, "us": US_LAST}
        self.store({})

    def store(self, value):
        p = mock.patch.object(engine, "INDEX_STORE", value, create=True)
        p.start()
        self.addCleanup(p.stop)

    def serve(self, routes):
        """routes = {기호: 응답}."""
        http = FakeHTTP({engine.YF.format(sym=s): p for s, p in routes.items()})
        self.patch(engine.requests, "get", http.get)
        return http

    def need(self, name):
        fn = getattr(engine, name, None)
        if fn is None:
            self.fail(f"engine.{name} 이 없다(계획서 1번)")
        return fn

    def need_params(self, fn, *names):
        have = inspect.signature(fn).parameters
        missing = [n for n in names if n not in have]
        if missing:
            self.fail(f"engine.{fn.__name__} 에 {'·'.join(missing)} 인자가 없다(계획서 1번)")

    @staticmethod
    def strict_kw(fn):
        """main 처럼 strict=True. 인자가 없는 수정 전 코드는 그대로 불러 값 비교에서 실패하게 한다."""
        return {"strict": True} if "strict" in inspect.signature(fn).parameters else {}

    def stocks(self, market, groups, table, null_last=False):
        """groups = [(마지막 봉 날짜, 종목 수)] → (stocks, {티커: 응답}, inp)."""
        stocks, routes, inp = [], {}, {}
        for last, n in groups:
            for _ in range(n):
                i = len(stocks)
                t = f"{300 + i:06d}.KS" if market == "kr" else f"TSX{i:02d}"
                stocks.append({"rank": i + 1, "name": t, "ticker": t})
                routes[t] = stock_chart(table, market, last, null_last)
                inp[t] = ShortHistoryCase.inp_for(t, market)
        return stocks, routes, inp

    def market(self, market, stocks, inp, mkt, **kw):
        rep = {}
        rows = engine.build_market(market, len(stocks), 1450.0, inp, stocks=stocks, candles={}, mkt=mkt, report=rep, **kw)
        return rows, rep

    def checked(self, market, rows, rep, old_rows=None, now=None):
        """main 처럼 data → 역행 가드 → 출력 검증. 다른 시장은 정상 50행. → (data, 그 시장 data_quality, health.critical)."""
        other = "us" if market == "kr" else "kr"
        cards = {m: {"indices": [{"name": n} for n in names]} for m, names in self.CARDS.items()}
        mt = dict(SkippedRestoreTest.MT)
        other_rows = _rows(other, engine.CONFIRMED.get(other) or US_LAST, 50)
        if old_rows is None:                                  # 직전 파일은 일주일 앞 — 역행 가드가 돌지 않는다
            last = _day(engine._epoch_date(max(r["last_ts"] for r in rows), market))
            old_rows = _rows(market, last - datetime.timedelta(days=7), 50)
        data = {market: rows, other: other_rows, "market": copy.deepcopy(cards),
                "market_trend": {market: rep.get("mkt"), other: dict(mt)}, "skipped": {"kr": [], "us": []}}
        old = {market: old_rows, other: copy.deepcopy(other_rows), "market": copy.deepcopy(cards),
               "market_trend": {"kr": dict(mt), "us": dict(mt)}}
        import pandas as pd
        extra = {"ranking_source": {"kr": "live", "us": "live"}, "fx_source": "live", "foreign_flow_status": "ok",
                 "dart_expected": False, "dart_filled": 0, "market_report": {market: rep},
                 "now": now if now is not None else pd.Timestamp("2026-12-16 00:00", tz="UTC")}
        fresh = engine.fresh_summary(data, 50)
        data, cd = engine.apply_regression_guard(data, {"stocks": {}, "indices": {}}, old, {"stocks": {}, "indices": {}})
        data, _ = engine.validate_output(data, cd, old, {"stocks": {}, "indices": {}}, 50, extra, fresh)
        return data, data["data_quality"][market], data["health"]["critical"]


class IndexTrendDateTest(IndexCase):
    """index_trend: 계열 = 야후 일봉 + 저장값 + 개장 전 meta 보정, upto(기본 확정 세션)에서 자른다. 새 키 trade_date·filled·
    missing·raw_last, 못 만들면 사유를 INDEX_DIAG 에."""

    KEYS = ("trade_date", "close", "ma20", "score", "weak")

    def blank_1215(self):
        # 12/15 종가만 빈 응답을 12/16 10:00 KST(장중)에 받았다. 12/16 장중 봉은 확정 세션(12/15) 뒤라 버려진다.
        return idx_chart(KS11, "kr", "2026-12-16", null=("2026-12-15",), meta=(kst("2026-12-16T10:00"), 5030.0))

    def test_store_fills_the_blank_previous_close(self):
        engine.CONFIRMED = {"kr": D_LAST}
        self.store({"^KS11": {"2026-12-15": 5010.04}})
        self.serve({"^KS11": self.blank_1215()})
        out = engine.index_trend("^KS11", "kr")
        self.assertEqual({k: out.get(k) for k in self.KEYS},
                         {"trade_date": "2026-12-15", "close": 5010.04, "ma20": 5104.9, "score": 3, "weak": True})
        self.assertEqual((out.get("filled"), out.get("missing"), out.get("raw_last")), (["2026-12-15"], [], "2026-12-15"))

    def test_strict_without_a_value_returns_none_and_records_why(self):
        self.need_params(engine.index_trend, "strict")
        engine.CONFIRMED = {"kr": D_LAST}
        self.serve({"^KS11": self.blank_1215()})
        self.assertIsNone(engine.index_trend("^KS11", "kr", strict=True))
        self.assertEqual(engine.INDEX_DIAG.get("kr"), {"reason": INDEX_BLANK_1215, "raw_last": "2026-12-15"})
        self.store({"^KS11": {"2026-12-15": 5010.04}})            # 성공한 호출은 그 시장 기록을 지운다
        self.assertEqual(engine.index_trend("^KS11", "kr", strict=True)["trade_date"], "2026-12-15")
        self.assertNotIn("kr", engine.INDEX_DIAG)

    def test_other_reasons(self):
        self.need_params(engine.index_trend, "strict")
        engine.CONFIRMED = {"kr": D_LAST}
        short = {d: v for d, v in KS11.items() if "2026-12-01" <= d <= "2026-12-15"}
        cases = {
            "봉 없음": (idx_chart(KS11, "kr", "2026-12-14", meta=(kst("2026-12-14T18:00"), 5131.24)), True,
                      "지수 2026-12-15 종가 없음(야후에 그날 봉 없음, 저장값 없음) — 직전 데이터 유지", "2026-12-14"),
            "수집 실패": (OSError("시험: 야후 응답 없음"), False, "지수 수집 실패 — 직전 데이터 유지", None),
            "일봉 부족": (idx_chart(short, "kr", "2026-12-15"), False, f"지수 일봉 부족({len(short)}개) — 직전 데이터 유지",
                       "2026-12-15")}
        for name, (payload, strict, reason, raw_last) in cases.items():
            with self.subTest(case=name):
                self.serve({"^KS11": payload})
                self.assertIsNone(engine.index_trend("^KS11", "kr", strict=strict))
                self.assertEqual(engine.INDEX_DIAG.get("kr"), {"reason": reason, "raw_last": raw_last})

    def test_two_argument_call_without_a_value_uses_what_exists(self):
        # 발굴 탭 2인자 호출(strict 아님): 복원 단계가 없으므로 None 대신 가진 봉으로 계산하고 실제 기준일을 밝힌다.
        engine.CONFIRMED = {"kr": D_LAST}
        self.serve({"^KS11": self.blank_1215()})
        out = engine.index_trend("^KS11", "kr")
        self.assertEqual({k: out.get(k) for k in self.KEYS},
                         {"trade_date": "2026-12-14", "close": 5131.24, "ma20": 5102.9, "score": 10, "weak": False})
        self.assertEqual((out.get("filled"), out.get("raw_last")), ([], "2026-12-15"))

    def test_meta_before_the_open_fills_and_is_saved(self):
        # 12/16 개장 전: meta 는 12/15 마감 값 → 지금처럼 보정하고, 저장 대상에도 든다(저녁 실행이 실패한 날의 유일한 출처).
        engine.CONFIRMED = {"kr": D_LAST}
        res = idx_chart(KS11, "kr", "2026-12-15", null=("2026-12-15",), meta=(kst("2026-12-15T15:33"), 5010.04))
        self.serve({"^KS11": res})
        out = engine.index_trend("^KS11", "kr")
        self.assertEqual((out.get("trade_date"), out["close"], out["score"], out.get("filled")), ("2026-12-15", 5010.04, 3, []))
        merged = self.need("merge_index_closes")({}, {"^KS11": raw(res)})
        self.assertEqual((merged["^KS11"]["2026-12-15"], max(merged["^KS11"])), (5010.04, "2026-12-15"))

    def middle_gap(self):
        # 12/16 마감 뒤 실행: 12/16 은 있고 12/15 만 빈 '중간 빈 날'(12/16 18:25 실행 모양).
        engine.CONFIRMED = {"kr": datetime.date(2026, 12, 16)}
        return idx_chart(KS11, "kr", "2026-12-16", null=("2026-12-15",), meta=(kst("2026-12-16T18:00"), 5039.69))

    def test_middle_blank_day_is_filled_from_the_store(self):
        self.serve({"^KS11": self.middle_gap()})
        self.store({"^KS11": {"2026-12-15": 5010.04}})
        out = engine.index_trend("^KS11", "kr")
        self.assertEqual((out.get("ma20"), out.get("trade_date"), out.get("filled"), out.get("missing")),
                         (5103.5, "2026-12-16", ["2026-12-15"], []))

    def test_middle_blank_day_without_a_value_is_listed(self):
        # 결정 J1: 있는 종가로 계산하고(strict 여도 기준일은 맞으므로 None 이 아니다) 못 메운 날을 missing 에 적는다.
        self.serve({"^KS11": self.middle_gap()})
        out = engine.index_trend("^KS11", "kr", **self.strict_kw(engine.index_trend))
        self.assertEqual((out.get("ma20"), out.get("trade_date"), out.get("filled"), out.get("missing")),
                         (5106.4, "2026-12-16", [], ["2026-12-15"]))
        # '있어야 할 세션'을 종목 날짜로 주면 그것으로 센다(달력이 아니라)
        self.need_params(engine.index_trend, "sessions")
        days = [d for d in sorted(KS11) if d <= "2026-12-16" and d != "2026-12-15"]
        self.assertEqual(engine.index_trend("^KS11", "kr", sessions=days)["missing"], [])

    def test_unknown_confirmed_session_cuts_checks_and_saves_nothing(self):
        self.need_params(engine.index_trend, "strict")
        engine.CONFIRMED = {"kr": None}
        res = idx_chart(KS11, "kr", "2026-12-16", meta=(kst("2026-12-16T10:00"), 5039.69))
        self.serve({"^KS11": res})
        out = engine.index_trend("^KS11", "kr", strict=True)
        self.assertEqual((out["trade_date"], out["close"]), ("2026-12-16", 5039.69))
        self.assertEqual(self.need("merge_index_closes")({}, {"^KS11": raw(res)}), {})

    def test_history_carries_its_recent_bar_dates(self):
        self.serve({"000031.KS": yahoo_chart(UPTREND)})
        h = engine.fetch_history("000031.KS", "kr")
        self.assertEqual(h.get("dates"), [d.isoformat() for d in sessions(30)])


class IndexStoreTest(IndexCase):
    """index_closes 합치기 규칙과 main 을 거치지 않는 읽기(발굴 탭)."""

    def blank(self):
        return idx_chart(KS11, "kr", "2026-12-16", null=("2026-12-15",), meta=(kst("2026-12-16T10:00"), 5030.0))

    def test_merge_rules(self):
        merge = self.need("merge_index_closes")
        engine.CONFIRMED = {"kr": D_LAST, "us": None}
        older = {d.isoformat(): 1000.0 + i
                 for i, d in enumerate(weekdays(datetime.date(2026, 8, 3), datetime.date(2026, 10, 30)))}
        old = {"^KS11": {**older, "2026-12-08": 999.0, "2026-12-11": 5064.32, "2026-12-15": 5010.04},
               "^GSPC": {"2026-12-14": 6984.58}}
        ks = idx_chart(KS11, "kr", "2026-12-16", null=("2026-12-15",), drop=("2026-12-11",),
                       meta=(kst("2026-12-16T10:00"), 5030.0))
        out = merge(old, {"^KS11": raw(ks), "^GSPC": raw(idx_chart(GSPC, "us", "2026-12-16"))})
        kept = out["^KS11"]
        self.assertEqual(max(kept), "2026-12-15")                 # 확정 세션 뒤(장중 12/16)는 저장하지 않는다
        self.assertEqual(kept["2026-12-08"], 5328.41)             # 실제 봉이 저장값보다 앞선다
        self.assertEqual(kept["2026-12-11"], 5064.32)             # 야후가 빼먹은 날은 남는다
        self.assertEqual(kept["2026-12-15"], 5010.04)             # 이번 응답이 비어도 저장값이 남는다
        self.assertEqual((len(kept), list(kept) == sorted(kept)), (60, True))   # 최근 60세션, 날짜순
        self.assertEqual(out["^GSPC"], old["^GSPC"])              # 확정 세션을 모르는 시장은 쓰지 않는다

    def test_meta_never_replaces_a_saved_value_but_a_real_bar_does(self):
        merge = self.need("merge_index_closes")
        engine.CONFIRMED = {"kr": D_LAST}
        blank = raw(idx_chart(KS11, "kr", "2026-12-15", null=("2026-12-15",), meta=(kst("2026-12-15T15:33"), 5000.0)))
        self.assertEqual(merge({"^KS11": {"2026-12-15": 5010.04}}, {"^KS11": blank})["^KS11"]["2026-12-15"], 5010.04)
        first = merge({}, {"^KS11": blank})                       # meta 만 있으면 meta 값을 저장
        self.assertEqual(first["^KS11"]["2026-12-15"], 5000.0)
        full = raw(idx_chart(KS11, "kr", "2026-12-15"))           # 다음 실행의 실제 봉
        self.assertEqual(merge(first, {"^KS11": full})["^KS11"]["2026-12-15"], 5010.04)

    def test_broken_store_is_ignored(self):
        merge = self.need("merge_index_closes")
        engine.CONFIRMED = {"kr": D_LAST}
        for old in (None, [], "x", {"^KS11": None}, {"^KS11": [1]},
                    {"^KS11": {"2026-12-15": None, "2026-12-14": -1, "bad": 1.0, "2026-12-11": "5"}}):
            with self.subTest(old=old):
                self.assertEqual(merge(old, {}), {})

    def test_unread_store_in_a_test_fails_instead_of_reading_the_repo_file(self):
        # 시험이 저장소를 안 넣으면(아직 안 읽음 = None) scores.json 을 읽으려다 바로 실패한다
        self.serve({"^KS11": self.blank()})
        self.store(None)
        with self.assertRaisesRegex(AssertionError, "_load_json"):
            engine.index_trend("^KS11", "kr")

    def test_two_argument_call_reads_scores_json_of_the_current_folder_once(self):
        # 발굴 탭 경로: main 없이 2인자 호출 → 현재 폴더 scores.json 의 index_closes 를 처음 한 번 읽는다.
        self.patch(engine, "_load_json", _REAL_LOAD_JSON)
        engine.CONFIRMED = {"kr": D_LAST}
        self.serve({"^KS11": self.blank()})
        cases = {"저장값": (json.dumps({"index_closes": {"^KS11": {"2026-12-15": 5010.04}}}), "2026-12-15"),
                 "파일 없음": (None, "2026-12-14"), "깨진 파일": ("{not json", "2026-12-14"),
                 "필드 없음": ("{}", "2026-12-14"), "목록": ("[1]", "2026-12-14")}
        for name, (text, want) in cases.items():
            with self.subTest(case=name), tempfile.TemporaryDirectory() as td:
                if text is not None:
                    Path(td, "scores.json").write_text(text, encoding="utf-8")
                cwd = os.getcwd()
                os.chdir(td)
                try:
                    self.store(None)
                    self.assertEqual(engine.index_trend("^KS11", "kr").get("trade_date"), want)
                    Path("scores.json").write_text("{}", encoding="utf-8")       # 다시 읽지 않는다
                    self.assertEqual(engine.index_trend("^KS11", "kr").get("trade_date"), want)
                finally:
                    os.chdir(cwd)


class IndexMarketDateTest(IndexCase):
    """build_market 두 단계(행마다 자기 날짜의 지수) · report · validate_output · 지수 카드."""

    def first_call(self, sym, market):
        return engine.index_trend(sym, market, **self.strict_kw(engine.index_trend))     # main 1단계

    def build(self, market, stocks, inp, mkt):
        return self.market(market, stocks, inp, mkt, **self.strict_kw(engine.build_market))

    def mixed(self):
        engine.CONFIRMED = {"kr": D_LAST, "us": US_LAST}
        stocks, routes, inp = self.stocks("kr", [("2026-12-15", 33), ("2026-12-14", 17)], KS11)
        self.serve({**routes, "^KS11": idx_chart(KS11, "kr", "2026-12-15", meta=(kst("2026-12-15T18:00"), 5010.04))})
        return stocks, inp

    def test_each_row_uses_the_trend_of_its_own_date(self):
        stocks, inp = self.mixed()
        rows, rep = self.build("kr", stocks, inp, self.first_call("^KS11", "kr"))
        self.assertEqual({r["ticker"]: r["market_trend"] for r in rows},
                         {s["ticker"]: 3 if i < 33 else 10 for i, s in enumerate(stocks)})
        self.assertEqual((rep.get("base_date"), rep.get("dates")), ("2026-12-15", {"2026-12-15": 33, "2026-12-14": 17}))
        self.assertEqual({k: (rep.get("mkt") or {}).get(k) for k in ("trade_date", "score")},
                         {"trade_date": "2026-12-15", "score": 3})
        self.assertEqual({d: t["score"] for d, t in rep["trends"].items()}, {"2026-12-15": 3, "2026-12-14": 10})
        data, dq, _ = self.checked("kr", rows, rep)
        self.assertEqual(dq, {"status": "WARN",
                              "reasons": ["종목 시세 날짜 2개(12/15 33종목, 12/14 17종목) — 날짜별 지수로 계산"]})
        self.assertEqual(data["market_trend"]["kr"]["trade_date"], "2026-12-15")

    def test_minority_date_trend_failure_uses_the_base_date_trend(self):
        stocks, inp = self.mixed()
        real = engine.index_trend
        self.patch(engine, "index_trend",
                   lambda sym, market, *a, **kw: None if kw.get("upto") == "2026-12-14" else real(sym, market, *a, **kw))
        rows, rep = self.build("kr", stocks, inp, None)
        self.assertEqual({r["market_trend"] for r in rows}, {3})
        data, dq, critical = self.checked("kr", rows, rep)
        self.assertEqual(dq["status"], "WARN")
        self.assertIn("지수 2026-12-14 추세 계산 실패 — 2026-12-15 추세로 계산", dq["reasons"])
        self.assertEqual((len(data["kr"]), critical), (50, []))          # 복원하지 않는다

    def test_recomputed_trend_replaces_a_failed_first_call(self):
        stocks, routes, inp = self.stocks("kr", [("2026-12-15", 50)], KS11)
        self.serve({**routes, "^KS11": idx_chart(KS11, "kr", "2026-12-15", meta=(kst("2026-12-15T18:00"), 5010.04))})
        rows, rep = self.build("kr", stocks, inp, None)
        self.assertEqual({r["market_trend"] for r in rows}, {3})
        data, dq, _ = self.checked("kr", rows, rep)
        self.assertEqual(dq, {"status": "OK", "reasons": []})
        self.assertEqual((data["market_trend"]["kr"] or {}).get("trade_date"), "2026-12-15")

    def test_unmatched_base_date_keeps_previous_data_with_the_reason(self):
        stocks, routes, inp = self.stocks("kr", [("2026-12-15", 50)], KS11)
        self.serve({**routes, "^KS11": idx_chart(KS11, "kr", "2026-12-16", null=("2026-12-15",),
                                                 meta=(kst("2026-12-16T10:00"), 5030.0))})
        rows, rep = self.build("kr", stocks, inp, self.first_call("^KS11", "kr"))
        old = _rows("kr", datetime.date(2026, 12, 14), 50)
        data, dq, _ = self.checked("kr", rows, rep, old_rows=old)
        self.assertEqual(data["kr"], old)                                 # 직전 데이터 유지
        self.assertEqual(dq["status"], "DEGRADED")
        self.assertIn(INDEX_BLANK_1215, dq["reasons"])
        self.assertEqual((rep.get("mkt"), rep.get("index_reason"), rep.get("raw_last")),
                         (None, INDEX_BLANK_1215, "2026-12-15"))

    def test_store_fill_and_unfilled_gap_are_reported_but_not_restored(self):
        engine.CONFIRMED = {"kr": datetime.date(2026, 12, 16), "us": US_LAST}
        stocks, routes, inp = self.stocks("kr", [("2026-12-16", 50)], KS11)
        self.serve({**routes, "^KS11": idx_chart(KS11, "kr", "2026-12-16", null=("2026-12-15",),
                                                 meta=(kst("2026-12-16T18:00"), 5039.69))})
        for store, ma20, reason in (({"^KS11": {"2026-12-15": 5010.04}}, 5103.5, "지수 빈 봉 2026-12-15 저장값으로 보충"),
                                    ({}, 5106.4, "지수 중간 빈 날 2026-12-15 — 있는 종가로 계산")):
            with self.subTest(store=bool(store)):
                self.store(store)
                rows, rep = self.build("kr", stocks, inp, self.first_call("^KS11", "kr"))
                data, dq, critical = self.checked("kr", rows, rep)
                self.assertEqual(data["market_trend"]["kr"]["ma20"], ma20)
                self.assertEqual(dq, {"status": "WARN", "reasons": [reason]})
                self.assertEqual((len(data["kr"]), critical), (50, []))

    def test_us_stocks_one_session_behind(self):
        import pandas as pd
        stocks, routes, inp = self.stocks("us", [("2026-12-15", 50)], GSPC)
        self.serve({**routes, "^GSPC": idx_chart(GSPC, "us", "2026-12-16", meta=(ny("2026-12-16T16:36"), 6974.08))})
        rows, rep = self.build("us", stocks, inp, self.first_call("^GSPC", "us"))
        self.assertEqual((rep.get("base_date"), (rep.get("mkt") or {}).get("trade_date"), rep.get("raw_last")),
                         ("2026-12-15", "2026-12-15", "2026-12-16"))
        for at, want in (("2026-12-16T19:00", [f"미국: {LAG_US}"]), ("2026-12-16T18:59", [])):   # 16:00 마감 3시간 뒤부터 치명
            with self.subTest(now=at):
                data, dq, critical = self.checked("us", copy.deepcopy(rows), rep,
                                                  now=pd.Timestamp(at, tz="America/New_York"))
                self.assertEqual(dq, {"status": "WARN", "reasons": [LAG_US]})
                self.assertEqual(critical, want)
                self.assertEqual(data["market_trend"]["us"]["trade_date"], "2026-12-15")

    def test_winter_dawn_guard_restore_is_not_reported_as_lag(self):
        import pandas as pd
        now = pd.Timestamp("2026-12-16 02:00", tz="Asia/Seoul")
        stocks, routes, inp = self.stocks("kr", [("2026-12-15", 50)], KS11, null_last=True)
        for label, meta in (("meta 값 있음", (kst("2026-12-15T15:33"), 5010.04)), ("meta 값 없음", None)):
            with self.subTest(case=label):
                self.serve({**routes, "^KS11": idx_chart(KS11, "kr", "2026-12-15", null=("2026-12-15",), meta=meta)})
                rows, rep = self.build("kr", stocks, inp, self.first_call("^KS11", "kr"))
                self.assertEqual({engine._epoch_date(r["last_ts"], "kr") for r in rows}, {"2026-12-14"})
                self.assertEqual((rep.get("base_date"), rep.get("raw_last")), ("2026-12-14", "2026-12-15"))
                # 역행 가드가 되돌린 실행(직전 파일은 전날 저녁의 12/15 데이터): 지연 사유 없음
                data, dq, critical = self.checked("kr", copy.deepcopy(rows), rep, old_rows=_rows("kr", D_LAST, 50), now=now)
                self.assertIn("kr", data.get("stale_guard") or {})
                self.assertEqual([m for m in dq["reasons"] + critical if "지연" in m], [])
                # 가드가 돌지 않으면(직전 파일도 12/14) 지연 사유가 남는다
                data, dq, critical = self.checked("kr", copy.deepcopy(rows), rep,
                                                  old_rows=_rows("kr", datetime.date(2026, 12, 14), 50), now=now)
                self.assertIn(LAG_KR, dq["reasons"])
                self.assertIn(f"한국: {LAG_KR}", critical)

    def june(self, confirmed, last):
        engine.CONFIRMED = {"kr": _day(confirmed), "us": US_LAST}
        table = june_table(last)
        stocks, routes, inp = self.stocks("kr", [(last, 50)], table)
        self.serve({**routes, "^KS11": idx_chart(table, "kr", last, meta=(kst(f"{last}T18:00"), table[last]))})
        return stocks, inp

    def test_holiday_unknown_to_the_calendar_as_the_confirmed_session(self):
        # 달력은 06-03 을 거래일로 안다 → 확정 06-03, 실제 마지막 거래일 06-02: 지연·빈 날·하드 사유 없이 다시 계산한다.
        import pandas as pd
        stocks, inp = self.june("2026-06-03", "2026-06-02")
        rows, rep = self.build("kr", stocks, inp, None)
        self.assertEqual(((rep.get("mkt") or {}).get("trade_date"), rep.get("index_reason")), ("2026-06-02", None))
        _data, dq, critical = self.checked("kr", rows, rep, old_rows=_rows("kr", datetime.date(2026, 6, 1), 50),
                                           now=pd.Timestamp("2026-06-04 10:00", tz="Asia/Seoul"))
        self.assertEqual((dq, critical), ({"status": "OK", "reasons": []}, []))

    def test_holiday_unknown_to_the_calendar_inside_the_window(self):
        stocks, inp = self.june("2026-06-10", "2026-06-10")
        mkt = self.first_call("^KS11", "kr")
        self.assertEqual(mkt.get("missing"), ["2026-06-03"])              # 1단계는 달력으로 센다
        rows, rep = self.build("kr", stocks, inp, mkt)
        self.assertEqual((rep.get("mkt") or {}).get("missing"), [])        # 2단계에서 종목 날짜로 다시 세면 없다
        _data, dq, _ = self.checked("kr", rows, rep, old_rows=_rows("kr", datetime.date(2026, 6, 9), 50))
        self.assertEqual(dq, {"status": "OK", "reasons": []})

    def test_unknown_confirmed_session_adds_no_new_reason(self):
        engine.CONFIRMED = {"kr": None, "us": US_LAST}
        stocks, routes, inp = self.stocks("kr", [("2026-12-15", 50)], KS11)
        self.serve({**routes, "^KS11": idx_chart(KS11, "kr", "2026-12-16", meta=(kst("2026-12-16T10:00"), 5039.69))})
        rows, rep = self.build("kr", stocks, inp, self.first_call("^KS11", "kr"))
        self.assertEqual((rep.get("base_date"), (rep.get("mkt") or {}).get("trade_date")), ("2026-12-15", "2026-12-15"))
        _data, dq, critical = self.checked("kr", rows, rep)
        self.assertEqual(critical, ["한국: 거래소 세션 판정 실패 — 장중 봉 차단이 꺼진 상태"])
        self.assertEqual([r for r in dq["reasons"] if "지연" in r or "지수" in r], [])

    def test_gems_shaped_call_keeps_the_given_trend(self):
        # 발굴 테스트 모양: index_trend 는 2인자만 받는 가짜, mkt 에는 trade_date 가 없다 → 다시 부르지 않고 그대로 쓴다.
        calls = []
        self.patch(engine, "index_trend", lambda sym, mk: calls.append(sym) or dict(G_MKT))
        stocks = stk("000301.KS", "000302.KS")
        for label, hist, want in (("히스토리 없음", None, []), ("히스토리 있음(dates 없음)", g_hist(G_UPTREND), [10, 10])):
            with self.subTest(case=label):
                self.patch(engine, "fetch_history", lambda sym, market, candle_days=120, h=hist: h)
                rows, rep = self.market("kr", stocks, {}, dict(G_MKT))
                self.assertEqual((rep.get("mkt"), calls), (G_MKT, []))
                self.assertEqual([r.get("market_trend") for r in rows], want)

    def test_market_cards_use_the_same_series_and_date(self):
        engine.CONFIRMED = {"kr": D_LAST}
        self.store({"^KS11": {"2026-12-15": 5010.04}, "^KQ11": {"2026-12-15": 740.52}})
        blank = lambda table, live: idx_chart(table, "kr", "2026-12-16", null=("2026-12-15",),
                                              meta=(kst("2026-12-16T10:00"), live))
        self.serve({"^KS11": blank(KS11, 5030.0), "^KQ11": blank(KQ11, 735.0)})
        candles = {}
        out = engine.market_brief([], "kr", candles)
        self.assertEqual([(i["name"], i["val"], i["chg"], i.get("trade_date")) for i in out["indices"]],
                         [("코스피", 5010.04, -2.36, "2026-12-15"), ("코스닥", 740.52, 0.86, "2026-12-15")])
        self.assertEqual(candles["코스피"][-1], [5131.24, 5131.24, 5010.04, 5010.04])      # 메운 날: 전일 종가 → 종가
        self.assertEqual(candles["코스피"][-2][3], 5131.24)
        self.need_params(engine.market_brief, "upto")
        out = engine.market_brief([], "kr", {}, upto="2026-12-14")                          # 행의 기준일에서 자른다
        self.assertEqual([(i["val"], i["trade_date"]) for i in out["indices"]],
                         [(5131.24, "2026-12-14"), (734.17, "2026-12-14")])


class IndexMainWiringTest(EngineCase):
    """main 은 부르지 않는다(저장소 파일을 덮어쓴다). 소스에서 strict · report 의 추세 · index_closes 저장을 본다."""

    def test_main_wiring(self):
        tree = ast.parse(inspect.getsource(_REAL_MAIN))
        calls = {}
        for n in ast.walk(tree):
            if isinstance(n, ast.Call) and getattr(n.func, "id", None) in ("index_trend", "build_market", "market_brief"):
                kw = {k.arg: k.value for k in n.keywords}
                want = "upto" if n.func.id == "market_brief" else "strict"
                calls.setdefault(n.func.id, []).append(ast.unparse(kw[want]) if want in kw else None)
        self.assertEqual(calls, {"index_trend": ["True", "True"], "build_market": ["True", "True"],
                                 "market_brief": ["kr_rep.get('base_date')", "us_rep.get('base_date')"]})
        data = next(n for n in ast.walk(tree) if isinstance(n, ast.Dict)
                    and any(getattr(k, "value", None) == "market_trend" for k in n.keys))
        pairs = {k.value: ast.unparse(v) for k, v in zip(data.keys, data.values)}
        self.assertEqual(pairs["market_trend"], "{'kr': kr_rep.get('mkt'), 'us': us_rep.get('mkt')}")
        self.assertEqual(pairs.get("index_closes"), "merge_index_closes(old.get('index_closes'), INDEX_CHARTS)")
        source = inspect.getsource(_REAL_MAIN)
        for need in ("INDEX_STORE = _clean_store(old.get(", "INDEX_CHARTS = {}", "market_report"):
            self.assertIn(need, source)


# ── 6번 한국 저녁 거래량·수급 잠정 (결정 H 기본안: 점수·알림·실행 시각은 그대로, 표시만) ──────────────────────
# 새 행 필드(한국 행에만): flow_as_of(외국인 수급의 최신 날짜, 받지 못했으면 null) · flow_includes_td(수급에 마지막 확정 세션이 들었나) ·
#   vol_provisional(행의 거래일이 마지막 확정 세션이고, 다음 날 07:00 KST 전이거나 다음 거래일 09:00 KST 전에 야후와 네이버의 그날
#   거래량이 다름. 확정 세션을 모르면 모든 한국 행). 07:00 = 12/18·12/19 아침에 관측한 야후 확정 06:50 + 폴 간격 10분.
FLOW_KEYS = ("flow_as_of", "flow_includes_td", "vol_provisional")
VOL_LINE = "거래량·수급은 잠정(확정 전 값일 수 있음)"              # 6번 화면 문구(사용자 지정, 계획서 예시에서 바꿈)
V_SAME = 1_500_000                              # 가짜 야후 마지막 봉 거래량(yahoo_chart 의 last_vol)과 같은 값
V_DIFF = 1_400_000                              # 네이버가 다른 값
D_PREV = datetime.date(2026, 12, 14)            # D_LAST 앞 세션
# XKRX: 12-18(금) 다음 12-21(월) · 12-24(목) 다음 12-28(월, 12-25 휴장) · 12-30(수) 다음 2027-01-04(월, 12-31·01-01 휴장)
FRI, HOL_EVE, YEAR_END = datetime.date(2026, 12, 18), datetime.date(2026, 12, 24), datetime.date(2026, 12, 30)


def vol_reason(n):
    return f"당일 거래량·수급 잠정 {n}종목(확정 전 값일 수 있음)"       # 화면 문구와 같은 표현


def naver_rows(last=D_LAST, volumes=None, flows=BUY5):
    """네이버 trend 응답(최신 순). volumes = {날짜: 거래량} — 실제 응답처럼 쉼표 넣은 문자열(accumulatedTradingVolume)."""
    rows = naver_trend(flows, last)
    for r in rows:
        v = (volumes or {}).get(datetime.datetime.strptime(r["bizdate"], "%Y%m%d").date())
        if v is not None:
            r["accumulatedTradingVolume"] = f"{v:,}"
    return rows


def now_kw(fn, now):
    """now 를 받는 함수에만 넘긴다. 인자가 없는 수정 전 코드는 그대로 불러 값 비교에서 실패하게 한다."""
    return {"now": now} if "now" in inspect.signature(fn).parameters else {}


class VolCase(EngineCase):
    """가짜 야후 일봉·네이버 trend 로 main 순서(foreign_flow.enrich → build_row)를 돌린다. 확정 세션은 D_LAST."""

    def setUp(self):
        super().setUp()
        engine.CONFIRMED = {"kr": D_LAST, "us": D_LAST}

    def serve(self, routes):
        self.patch(engine.requests, "get", FakeFlowHTTP(routes).get)

    @staticmethod
    def yahoo(sym, last=D_LAST, closes=UPTREND):
        market = "kr" if sym.endswith((".KS", ".KQ")) else "us"
        return {engine.YF.format(sym=sym): yahoo_chart_on(sessions(len(closes), last), closes, market)}

    @staticmethod
    def stock(sym, i=0):
        return {"rank": i + 1, "name": "시험", "ticker": sym}

    def build(self, sym, now, naver=None, last=D_LAST, closes=UPTREND, routes=None, **inp_extra):
        """naver(응답)를 주면 foreign_flow.enrich 로 inp 를 채운 뒤 now 시각의 행을 만든다. 거래일은 last.
        routes 를 주면 그 야후 응답을 쓴다."""
        market = "kr" if sym.endswith((".KS", ".KQ")) else "us"
        routes = dict(routes or self.yahoo(sym, last, closes))
        if naver is not None:
            routes[NAVER_TREND.format(code=sym.split(".")[0])] = naver
        self.serve(routes)
        inp = {sym: {**MarketRiskCase.fund(market), **inp_extra}}
        if naver is not None:
            foreign_flow.enrich([self.stock(sym)], inp, engine.CONFIRMED.get("kr"))
        row = engine.build_row(self.stock(sym), market, 1450.0, inp, None, None, **now_kw(engine.build_row, now))
        self.assertIsNotNone(row, sym)
        return row

    @staticmethod
    def flags(row):
        return tuple(row.get(k, "없음") for k in FLOW_KEYS)


class VolCollectTest(VolCase):
    """foreign_flow: 3-튜플은 그대로, 네이버 일 거래량은 모듈 기록으로, 당일 포함 여부는 enrich 가 inp 에."""

    def test_signal_keeps_its_shape_and_records_the_day_volume(self):
        self.serve({NAVER_TREND.format(code="000201"): naver_rows(volumes={D_LAST: 19_108_020, D_PREV: 900_000})})
        self.assertEqual(foreign_flow._signal("000201", D_LAST), ("buy", sum(BUY5), D_LAST.isoformat()))
        record = getattr(foreign_flow, "DAY_VOLUMES", {}).get("000201") or {}
        self.assertEqual({k: record.get(k) for k in ("2026-12-15", "2026-12-14", "2026-12-11")},
                         {"2026-12-15": 19_108_020, "2026-12-14": 900_000, "2026-12-11": None})

    def test_flow_includes_the_confirmed_session(self):
        next_day = datetime.date(2026, 12, 16)
        only_next = [r for r in naver_rows(next_day, flows=BUY5 + [1]) if r["bizdate"] != "20261215"]
        cases = {   # 이름: (네이버 응답, (flow_as_of, flow_includes_td))
            "당일 행 있음": (naver_rows(), ("2026-12-15", True)),
            "당일 행 없음(저녁 실행)": (naver_rows(D_PREV), ("2026-12-14", False)),
            "당일 행 + 다음 날 장중 행": (naver_rows(next_day, flows=BUY5 + [1]), ("2026-12-15", True)),
            "다음 날 장중 행만": (only_next, ("2026-12-14", False)),
            "수집 실패": (NAVER_DOWN, (None, False)),
            "판정 불가(2일)": (naver_trend([5, 6]), (None, False)),
        }
        got = {}
        for name, (payload, _) in cases.items():
            row = self.build("000202.KS", kst("2026-12-16T12:00"), naver=payload)
            got[name] = (row.get("flow_as_of", "없음"), row.get("flow_includes_td", "없음"))
        self.assertEqual(got, {n: w for n, (_, w) in cases.items()})

    def test_unknown_confirmed_session_is_not_included(self):
        engine.CONFIRMED = {"kr": None, "us": None}                 # max_date 가 None → 어느 날이 당일인지 모른다
        row = self.build("000203.KS", kst("2026-12-20T12:00"), naver=naver_rows(volumes={D_LAST: V_SAME}))
        self.assertEqual(self.flags(row), ("2026-12-15", False, True))

    def test_all_neutral_run_drops_flow_fields_but_still_compares_volumes(self):
        # 절반 미만 성공(1/4) → 전 종목 중립: 수급 날짜·당일 포함은 지우고, 거래량 비교(수급과 상관없는 값)는 그대로 한다.
        stocks = [self.stock(f"00021{i}.KS", i) for i in range(4)]
        routes = {}
        for s in stocks:
            routes.update(self.yahoo(s["ticker"]))
        routes.update({NAVER_TREND.format(code="000210"): naver_rows(volumes={D_LAST: V_DIFF}),
                       NAVER_TREND.format(code="000211"): NAVER_DOWN, NAVER_TREND.format(code="000212"): [],
                       NAVER_TREND.format(code="000213"): naver_trend([5, 6])})
        self.serve(routes)
        inp = {s["ticker"]: MarketRiskCase.fund("kr") for s in stocks}
        filled = foreign_flow.enrich(stocks, inp, D_LAST)
        self.assertEqual((filled, engine.foreign_flow_fallback(stocks, inp, filled)), (1, "failed"))
        now = kst("2026-12-16T07:30")
        rows = {s["ticker"]: engine.build_row(s, "kr", 1450.0, inp, None, None, **now_kw(engine.build_row, now))
                for s in stocks}
        self.assertEqual({t: self.flags(r) for t, r in rows.items()},
                         {"000210.KS": (None, False, True), "000211.KS": (None, False, False),
                          "000212.KS": (None, False, False), "000213.KS": (None, False, False)})

    def test_volume_is_compared_even_when_the_flow_cannot_be_judged(self):
        # 수급 판정 불가(날 2개)여도 네이버의 그날 거래량은 받았다 → 비교한다.
        payload = naver_rows(volumes={D_LAST: V_DIFF}, flows=[5, 6])
        row = self.build("000204.KS", kst("2026-12-16T07:30"), naver=payload)
        self.assertEqual(self.flags(row), (None, False, True))

    def test_replaced_signal_leaves_no_record(self):
        # 발굴 시험처럼 _signal 을 바꿔치기하면 앞선 호출의 기록을 물려받지 않는다 → 시각 조건만.
        payload = naver_rows(volumes={D_LAST: V_DIFF})
        self.assertEqual(self.flags(self.build("000205.KS", kst("2026-12-16T07:30"), naver=payload)),
                         (D_LAST.isoformat(), True, True))
        foreign_flow._signal("000205", D_LAST)                      # enrich 밖에서 부른 기록이 남아 있어도
        self.patch(foreign_flow, "_signal", lambda code, max_date=None: ("buy", 1000, "2026-12-15"))
        self.assertEqual(self.flags(self.build("000205.KS", kst("2026-12-16T07:30"), naver=payload)),
                         (D_LAST.isoformat(), True, False))

    def test_without_a_flow_date_nothing_is_included(self):
        # 발굴 탭의 실패 처리처럼 수집 날짜(flow_as_of)만 지워진 inp 는 당일 포함도 False(날짜 없이 '포함'이 남지 않게)
        row = self.build("000207.KS", kst("2026-12-16T12:00"), flow_includes_td=True)
        self.assertEqual(self.flags(row), (None, False, False))

    def test_inputs_csv_cannot_set_flow_fields(self):
        # 당일 포함·네이버 거래량도 자동 수집 전용(수급 날짜와 같다) — inputs.csv 의 열은 읽지 않는다.
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "inputs.csv"
            p.write_text("ticker,flow_includes_td,naver_volume,high_vol\n000206.KS,True,1,1\n", encoding="utf-8")
            inp = engine.load_inputs(str(p))
        self.assertEqual(sorted(inp["000206.KS"]), ["high_vol", "ticker"])


class VolTimeTest(VolCase):
    """vol_provisional: 행의 거래일이 마지막 확정 세션일 때, 다음 날 07:00 KST 전 또는 (다음 거래일 09:00 KST 전 · 야후≠네이버)."""

    def check(self, cases, last=D_LAST, sym="000220.KS"):
        """cases = {이름: (now, 네이버 거래량(None 이면 그날 행 없음), 잠정 기대값)}."""
        got = {}
        for name, (now, vol, _) in cases.items():
            payload = naver_rows(last, {last: vol}) if vol is not None else naver_rows(last - datetime.timedelta(days=1))
            got[name] = self.build(sym, kst(now), naver=payload, last=last).get("vol_provisional", "없음")
        self.assertEqual(got, {n: w for n, (_, _, w) in cases.items()})

    def test_before_and_after_the_final_time(self):
        self.check({
            "당일 저녁, 같음": ("2026-12-15T19:13", V_SAME, True),
            "당일 저녁, 다름": ("2026-12-15T19:13", V_DIFF, True),
            "다음 날 06:59, 같음": ("2026-12-16T06:59", V_SAME, True),
            "다음 날 07:00, 같음": ("2026-12-16T07:00", V_SAME, False),
            "다음 날 07:00, 다름": ("2026-12-16T07:00", V_DIFF, True),
            "다음 거래일 08:59, 다름": ("2026-12-16T08:59", V_DIFF, True),
            "다음 거래일 09:00, 다름": ("2026-12-16T09:00", V_DIFF, False),
            "다음 거래일 12:00, 다름": ("2026-12-16T12:00", V_DIFF, False),
            "네이버에 그날 행 없음 06:59": ("2026-12-16T06:59", None, True),
            "네이버에 그날 행 없음 07:00": ("2026-12-16T07:00", None, False),
        })

    def test_now_in_another_timezone(self):
        # 시각은 시간대까지 비교한다: 12/15 21:59 UTC = 12/16 06:59 KST, 22:00 UTC = 07:00 KST
        utc = datetime.timezone.utc
        for at, want in ((datetime.datetime(2026, 12, 15, 21, 59, tzinfo=utc), True),
                         (datetime.datetime(2026, 12, 15, 22, 0, tzinfo=utc), False)):
            with self.subTest(now=at):
                row = self.build("000221.KS", at, naver=naver_rows(volumes={D_LAST: V_SAME}))
                self.assertEqual(row.get("vol_provisional"), want)

    def test_friday_and_holiday_eve_wait_for_the_next_session(self):
        # 금요일분·휴일 전날분은 휴장일 실행과 다음 세션 09:00 전 실행에서 같은 규칙(달라야 잠정)
        for day, times in (
                (FRI, (("2026-12-19T06:59", V_SAME, True), ("2026-12-19T07:00", V_SAME, False),
                       ("2026-12-19T07:00", V_DIFF, True), ("2026-12-20T15:00", V_DIFF, True),
                       ("2026-12-21T08:59", V_DIFF, True), ("2026-12-21T09:00", V_DIFF, False))),
                (HOL_EVE, (("2026-12-25T12:00", V_SAME, False), ("2026-12-25T12:00", V_DIFF, True),
                           ("2026-12-27T23:00", V_DIFF, True), ("2026-12-28T08:59", V_DIFF, True),
                           ("2026-12-28T09:00", V_DIFF, False))),
                (YEAR_END, (("2027-01-01T12:00", V_DIFF, True), ("2027-01-04T08:59", V_DIFF, True),
                            ("2027-01-04T09:00", V_DIFF, False)))):
            with self.subTest(day=day):
                engine.CONFIRMED = {"kr": day, "us": day}
                self.check({f"{now} {'같음' if vol == V_SAME else '다름'}": (now, vol, want) for now, vol, want in times},
                           last=day)

    def test_missing_volume_on_the_last_yahoo_bar_is_not_equal(self):
        # 야후 마지막 봉 거래량이 비면 점수용 'vol' 은 앞 봉 값(100만)이다. 네이버 값이 그것과 같아도 '같다'고 보지 않는다.
        sym = "000225.KS"
        routes = self.yahoo(sym)
        raw(routes[engine.YF.format(sym=sym)])["indicators"]["quote"][0]["volume"][-1] = None
        row = self.build(sym, kst("2026-12-16T07:30"), naver=naver_rows(volumes={D_LAST: 1_000_000}), routes=routes)
        self.assertEqual(row.get("vol_provisional", "없음"), True)

    def test_unavailable_calendar_keeps_differing_rows_provisional(self):
        # 다음 거래일을 모르면 기한 전으로 본다(틀려도 잠정 쪽). 값이 같으면 달력을 보지 않고 확정.
        import exchange_calendars as xc

        def boom(*args, **kwargs):
            raise RuntimeError("시험: 달력 없음")
        self.patch(xc, "get_calendar", boom)
        self.check({"다름, 나흘 뒤": ("2026-12-20T12:00", V_DIFF, True),
                    "같음": ("2026-12-16T07:00", V_SAME, False)})

    def test_row_older_than_the_confirmed_session_is_not_provisional(self):
        row = self.build("000222.KS", kst("2026-12-15T19:13"), naver=naver_rows(volumes={D_PREV: V_DIFF, D_LAST: V_SAME}),
                         last=D_PREV)
        self.assertEqual(row.get("vol_provisional", "없음"), False)

    def test_unknown_confirmed_session_marks_every_korean_row(self):
        for confirmed in ({"kr": None, "us": None}, {}):
            for last, now in ((D_LAST, "2026-12-16T12:00"), (D_PREV, "2026-12-20T12:00")):
                with self.subTest(confirmed=confirmed, last=last):
                    engine.CONFIRMED = dict(confirmed)
                    row = self.build("000223.KS", kst(now), naver=naver_rows(last, {last: V_SAME}), last=last)
                    self.assertEqual(row.get("vol_provisional", "없음"), True)


class VolRowTest(VolCase):
    """새 필드는 한국 행에만 있고, 점수·게이트·다른 필드는 표시와 상관없다."""

    def test_only_korean_rows_carry_the_fields(self):
        rows = {n: EngineRowCase.build(self, n) for n in CASES}
        kr = {n: r for n, r in rows.items() if CASES[n][1] == "kr"}
        us = {n: r for n, r in rows.items() if CASES[n][1] == "us"}
        self.assertEqual({r["type_v3_0"] for r in kr.values()} | {"pending" for r in kr.values() if r["total"] is None},
                         {"A", "B", "C", "EXCLUDE", "pending"})
        for name, row in kr.items():
            with self.subTest(row=name):
                self.assertEqual([k for k in FLOW_KEYS if k not in row], [])
                self.assertIsNone(row["flow_as_of"])                       # 이 입력에는 수집 날짜가 없다
                self.assertEqual((row["flow_includes_td"], type(row["vol_provisional"])), (False, bool))
        self.assertEqual({n: [k for k in FLOW_KEYS if k in r] for n, r in us.items()}, dict.fromkeys(us, []))
        row = self.build("TSTVU", kst("2026-12-15T19:13"), flow_includes_td=True, flow_as_of="2026-12-15")
        self.assertEqual([k for k in FLOW_KEYS if k in row], [], "미국 행에는 세 필드가 없다")

    def test_scores_do_not_depend_on_the_flags(self):
        for name, closes in (("유형 A", UPTREND), ("유형 B", BASE + TAILS[3]), ("저점 이탈", BASE + BREAK_TAIL)):
            with self.subTest(case=name):
                evening = self.build("000224.KS", kst("2026-12-15T19:13"), naver=naver_rows(volumes={D_LAST: V_DIFF}),
                                     closes=closes)
                morning = self.build("000224.KS", kst("2026-12-16T12:00"), naver=naver_rows(volumes={D_LAST: V_SAME}),
                                     closes=closes)
                self.assertEqual((evening.get("vol_provisional"), morning.get("vol_provisional")), (True, False))
                self.assertEqual({k: v for k, v in evening.items() if k != "vol_provisional"},
                                 {k: v for k, v in morning.items() if k != "vol_provisional"})


class VolBuildMarketTest(VolCase):
    """build_market: 판정 시각(now)을 모든 행에 넘기고, 주지 않으면 시세를 받기 전 시각으로 잰다."""

    MKT = {"score": 10, "weak": False}
    SYMS = ("000231.KS", "000232.KS", "000233.KS")

    def market(self, **kw):
        stocks = [self.stock(s, i) for i, s in enumerate(self.SYMS)]
        routes = {}
        for s in self.SYMS:
            routes.update(self.yahoo(s))
        self.serve(routes)
        inp = {s: MarketRiskCase.fund("kr") for s in self.SYMS}
        return engine.build_market("kr", len(stocks), 1450.0, inp, stocks=stocks, mkt=dict(self.MKT), **kw)

    def test_given_now_reaches_every_row(self):
        for at, want in (("2026-12-15T19:13", True), ("2026-12-16T12:00", False)):
            with self.subTest(now=at):
                rows = self.market(**now_kw(engine.build_market, kst(at)))
                self.assertEqual([r.get("vol_provisional") for r in rows], [want] * len(self.SYMS))

    def test_default_now_is_taken_before_the_prices_are_fetched(self):
        # 06:59 에 받기 시작해 07:00 을 넘겨 행을 만들어도, 받은 값은 07:00 전 것일 수 있다 → 잠정(틀려도 잠정 쪽)
        clock = [kst("2026-12-16T06:59:50")]
        real = engine.fetch_history

        def fetch(sym, market, candle_days=120):
            clock[0] = kst("2026-12-16T07:00:30")
            return real(sym, market, candle_days)
        self.patch(engine, "fetch_history", fetch)
        p = mock.patch.object(engine, "_now_kst", lambda: clock[0], create=True)
        p.start()
        self.addCleanup(p.stop)
        self.assertEqual([r.get("vol_provisional") for r in self.market()], [True] * len(self.SYMS))


class VolValidateTest(VolCase):
    """validate_output: data_quality.kr 에 비치명 사유(최종 행으로 센다). DEGRADED·critical 이 아니라 알림은 보류되지 않는다."""

    MT = SkippedRestoreTest.MT
    EXTRA = {"ranking_source": {"kr": "live", "us": "live"}, "fx_source": "live", "foreign_flow_status": "ok",
             "dart_expected": False, "dart_filled": 0}
    CARDS = {"kr": {"indices": [{"name": "코스피"}, {"name": "코스닥"}]}, "us": {"indices": [{"name": "S&P 500"}, {"name": "나스닥"}]}}

    @staticmethod
    def vrows(market, d, n, flagged=0):
        rows = _rows(market, d, n)
        for i, r in enumerate(rows):
            if market == "kr":
                r["vol_provisional"] = i < flagged
        return rows

    def checked(self, kr_new, kr_old, top=50):
        """main 처럼 fresh_summary → 역행 가드 → 출력 검증. 미국은 정상."""
        us = self.vrows("us", D_LAST, top)
        data = {"kr": kr_new, "us": us, "market": copy.deepcopy(self.CARDS),
                "market_trend": {"kr": dict(self.MT), "us": dict(self.MT)}, "skipped": {"kr": [], "us": []}}
        old = {"kr": kr_old, "us": copy.deepcopy(us), "market": copy.deepcopy(self.CARDS),
               "market_trend": {"kr": dict(self.MT), "us": dict(self.MT)}}
        fresh = engine.fresh_summary(data, top)
        data, cd = engine.apply_regression_guard(data, {"stocks": {}, "indices": {}}, old, {"stocks": {}, "indices": {}})
        data, _ = engine.validate_output(data, cd, old, {"stocks": {}, "indices": {}}, top, self.EXTRA, fresh)
        return data

    def test_reason_counts_the_provisional_rows_without_holding_alerts(self):
        for n in (12, 50, 0):
            with self.subTest(n=n):
                data = self.checked(self.vrows("kr", D_LAST, 50, n), self.vrows("kr", D_LAST, 50))
                self.assertEqual(data["data_quality"]["kr"], {"status": "WARN" if n else "OK",
                                                              "reasons": [vol_reason(n)] if n else []})
                self.assertEqual(data["data_quality"]["us"], {"status": "OK", "reasons": []})
                self.assertEqual((data["health"]["critical"], data["health"]["streak"], data["health"]["status"]),
                                 ([], 0, "OK"))

    def test_guard_restore_after_0900_keeps_the_evening_flags(self):
        # 9/01 09:10 꼴: 전날 저녁 행(모두 잠정) → 다음 날 09:10 실행에서 야후가 하루 전까지만 줘 역행 가드가 저녁 행을 되살린다.
        # 새로 만든 행은 마지막 확정 세션이 아니라 확정이지만, 복원한 행은 복사된 표시 그대로다(다시 계산하지 않는다).
        syms = [f"00024{i}.KS" for i in range(5)]
        stocks = [self.stock(s, i) for i, s in enumerate(syms)]
        inp = {s: MarketRiskCase.fund("kr") for s in syms}

        def run(last, at):
            routes = {}
            for s in syms:
                routes.update(self.yahoo(s, last))
            self.serve(routes)
            return engine.build_market("kr", len(stocks), 1450.0, inp, stocks=stocks, mkt=dict(self.MT),
                                       **now_kw(engine.build_market, kst(at)))
        evening = run(D_LAST, "2026-12-15T19:13")
        morning = run(D_PREV, "2026-12-16T09:10")
        self.assertEqual(([r.get("vol_provisional") for r in evening], [r.get("vol_provisional") for r in morning]),
                         ([True] * 5, [False] * 5))
        data = self.checked(morning, copy.deepcopy(evening), top=5)
        self.assertIn("kr", data.get("stale_guard") or {})
        self.assertEqual(data["kr"], evening)
        dq = data["data_quality"]["kr"]
        self.assertEqual(dq["status"], "WARN")
        self.assertIn(vol_reason(5), dq["reasons"])

    def test_failed_market_restore_counts_the_restored_rows(self):
        # 출력 행 수 10/50 → 직전 행 복원(DEGRADED). 사유는 복원된 행(잠정 7)으로 센다 — 새 행(잠정 10)이 아니다.
        data = self.checked(self.vrows("kr", D_LAST, 10, 10), self.vrows("kr", D_LAST, 50, 7))
        self.assertEqual(sum(1 for r in data["kr"] if r.get("vol_provisional")), 7)
        dq = data["data_quality"]["kr"]
        self.assertEqual(dq["status"], "DEGRADED")
        self.assertIn(vol_reason(7), dq["reasons"])
        self.assertEqual([r for r in dq["reasons"] if "잠정" in r], [vol_reason(7)])


class VolScreenTest(VolCase):
    """화면: vol_provisional 이 true 인 행의 상세에 한 줄. 옛 데이터·미국 행은 없다(index.html volNote 를 node 로)."""

    NOTE_JS = "process.stdout.write(JSON.stringify(DATA.map(volNote)));\n"

    def test_line_texts(self):
        cases = {   # 이름: (행, 줄)
            "잠정": (_srow(1, vol_provisional=True), VOL_LINE),
            "확정": (_srow(2, vol_provisional=False), None),
            "옛 데이터(필드 없음)": (_srow(3), None),
            "데이터대기 + 잠정": (_srow(4, gate="pending", total=None, vol_provisional=True), VOL_LINE),
            "문자열 값": (_srow(5, vol_provisional="false"), None),
            "행 없음": (None, None),
        }
        for rel, html in _screens():
            with self.subTest(screen=rel):
                got = _run_score_tab(self, html, [r for r, _ in cases.values()], self.NOTE_JS)
                self.assertEqual(dict(zip(cases, got)), {k: w for k, (_, w) in cases.items()})

    def test_lines_for_engine_rows(self):
        rows = [self.build("000251.KS", kst("2026-12-15T19:13"), naver=naver_rows(volumes={D_LAST: V_SAME})),
                self.build("000251.KS", kst("2026-12-16T12:00"), naver=naver_rows(volumes={D_LAST: V_SAME})),
                self.build("TSTVS", kst("2026-12-15T19:13"))]
        for rel, html in _screens():
            with self.subTest(screen=rel):
                self.assertEqual(_run_score_tab(self, html, rows, self.NOTE_JS), [VOL_LINE, None, None])

    def test_line_is_wired_into_the_detail(self):
        for rel, html in _screens():
            with self.subTest(screen=rel):
                a = html.find('className: "detail"')
                b = html.find("volNote(x) && ", a)
                c = html.find('className: "dnote"', a)
                self.assertTrue(0 <= a < b < c, "상세(사유 줄 위)에 잠정 줄이 없다")
                self.assertEqual(html.count("volNote(x) && "), 1)
                self.assertTrue(VOL_LINE in html, "계획서 문구가 화면에 없다")

    def test_texts_pass_copy_checks(self):
        prof = lint_copy.get_profile("repo")
        sym_words = [w for pair in prof.symmetry for w in pair]
        self.assertEqual(vol_reason(3), "당일 거래량·수급 잠정 3종목(확정 전 값일 수 있음)")
        for t in (VOL_LINE, vol_reason(1), vol_reason(50)):
            with self.subTest(text=t):
                self.assertEqual(lint_copy.check_text(t), [])
                self.assertEqual(copy_guard.find_words(t), [])
                self.assertIsNone(RANK_WORD.search(t))
                self.assertEqual([w for w in sym_words if w in t], [])
                self.assertEqual([w for w in ("최고", "상승", "수익률") if w in t], [])


# ── score_version v3.2 (계획서 3장): 버전 문자열 · 화면 표기 · ledger · 푸시 기준선 ──────────────────
VERSION = "v3.2"
PREV_VERSION = "v3.1"                                    # 지금 배포된 점수 파일·푸시 state 의 버전
HISTORY_PHRASE = "(v3.1부터 시장별 기준)"                # 시장별 B 기준이 v3.1 에 들어온 기록 — 화면의 v3.1 은 이것만 남는다
SCREEN_VERSION_LABELS = (                                # 화면의 버전 표시 4개: 머리 제목 둘 · 요약 꼬리표 · 아래 안내문
    r'"Daily Market Brief · v3\.2"', r'"Buy-Timing Score · v3\.2"', r'className: "vtag"\s*\}, "v3\.2"\)', r"점수는 v3\.2 체계로")
AB_CASES = ("kr0", "kr1", "kr2", "kr3", "kr3_risk", "kr3_below", "us2", "us3_risk", "krA",
            "krB_break", "usB_break", "krA_break", "krB_break_pending")     # 유형 A·B 입력(ledger 가 게이트를 다시 판정)


def _load_module(name, *parts):
    """저장소의 스크립트를 파일 경로로 적재한다(모듈 수준에서 파일·네트워크를 쓰지 않는 ledger·push_alerts)."""
    spec = importlib.util.spec_from_file_location(name, devlib.REPO_ROOT.joinpath(*parts))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class ScoreVersionTest(EngineRowCase):
    """행·최상위 score_version 과 머리말·화면 표기."""

    def test_row_version(self):
        for name in ("kr3", "us2", "krA", "krX_break", "krC_break"):     # A·B·C·검토제외, 한국·미국
            with self.subTest(name=name):
                self.assertEqual(self.build(name)["score_version"], VERSION)

    def test_top_level_version(self):
        # main 은 부르지 않는다(저장소 파일을 덮어쓴다). 소스에서 scores.json 최상위 dict 의 score_version 을 본다.
        tree = ast.parse(inspect.getsource(_REAL_MAIN))
        data = next(n for n in ast.walk(tree) if isinstance(n, ast.Dict)
                    and any(getattr(k, "value", None) == "market_trend" for k in n.keys))
        values = {k.value: v for k, v in zip(data.keys, data.values) if isinstance(k, ast.Constant)}
        self.assertEqual(ast.literal_eval(values["score_version"]), VERSION)

    def test_engine_title_and_footer(self):
        self.assertEqual(engine.__doc__.split()[0], VERSION)
        source = Path(engine.__file__).read_text(encoding="utf-8")
        self.assertEqual(source.rstrip().splitlines()[-1], f"# (engine {VERSION})")
        self.assertIn(f"[{VERSION} ", engine.__doc__)                 # 이번 변경 이력
        self.assertIn(f"[{PREV_VERSION} ", engine.__doc__)            # 옛 이력은 남긴다

    def test_screens_show_only_the_new_version(self):
        for rel in SCREENS:
            with self.subTest(screen=rel):
                html = (devlib.REPO_ROOT / rel).read_text(encoding="utf-8")
                self.assertEqual([p for p in SCREEN_VERSION_LABELS if len(re.findall(p, html)) != 1], [])
                self.assertEqual((html.count(PREV_VERSION), html.count(HISTORY_PHRASE)), (1, 1))


class LedgerVersionTest(EngineRowCase):
    """backtest/ledger.py 는 v3.2 스냅샷을 v3.1 처럼 다룬다(목록에 없으면 'v3.0 이전'으로 조용히 버린다)."""

    def setUp(self):
        super().setUp()
        self.ledger = _load_module("ledger_version_test", "backtest", "ledger.py")

    def test_version_list_and_gate_params(self):
        self.assertIn(VERSION, self.ledger.V3_VERSIONS)
        self.assertIn(VERSION, self.ledger.GATE_PARAMS)
        self.assertEqual(self.ledger.GATE_PARAMS[VERSION], self.ledger.GATE_PARAMS[PREV_VERSION])
        self.assertEqual(self.ledger.GATE_PARAMS[VERSION], engine.GATE_PARAMS)        # 엔진의 게이트 기준과 같다

    def test_snapshot_is_not_dropped_as_pre_v3(self):
        rows = [self.build(n) for n in ("kr2", "kr3", "krA")]
        snap = {"as_of": "2026-12-15 19:20", "score_version": VERSION, "kr": rows, "us": []}
        cal = types.SimpleNamespace(status=lambda t: "closed", last_completed=lambda t: D_LAST.isoformat())
        ct = int(datetime.datetime(2026, 12, 15, 19, 25, tzinfo=ZoneInfo("Asia/Seoul")).timestamp())
        recs, _ = self.ledger.process_snapshots([("a" * 40, ct)], {"a" * 40: snap}, {"kr": cal, "us": cal}, {})
        kr = next(r for r in recs if r["mk"] == "kr")
        # 가격 캐시를 주지 않았으므로 'no_match'(모든 행이 가격 없음)까지 간다 — 버전에서 걸러지면 'pre_v3'
        self.assertEqual((kr["ver"], kr["status"], kr["n_noprice"]), (VERSION, "no_match", 3))

    def test_gates_replay_the_engine_rows(self):
        self.assertIn(VERSION, self.ledger.GATE_PARAMS)
        for name in AB_CASES:
            with self.subTest(name=name):
                row, market = self.build(name), CASES[name][1]
                self.assertIn(row["type_v3_0"], ("A", "B"))
                got = self.ledger.gate_ab(row["type_v3_0"], row["total"], row["disparity"], row["market_trend_gate"],
                                          row["recovery_signal_count"], row["stop_loss_pct"],
                                          self.ledger.GATE_PARAMS[VERSION][market])
                self.assertEqual(got, row["gate_v3_0"])


class PushVersionChangeTest(EngineRowCase):
    """v3.1 → v3.2 첫 실행의 점수 변동 알림: 기준선만 다시 잡고 확인 대기를 비운다(알림 0건 — 계획서 3장)."""

    def test_first_run_after_the_bump_rebaselines_only(self):
        pa = _load_module("push_alerts_version_test", "tools", "push_alerts.py")
        rows = [self.build(n) for n in ("kr1", "kr2", "kr3")]
        tickers = [r["ticker"] for r in rows]
        # 지금 state 는 v3.1 기준선(총점이 30점 낮고 대기)과 확인 대기 1회씩 — 버전이 같으면 이번 실행에서 알림이 나간다
        state = {"score_version": {"kr": PREV_VERSION},
                 "last": {r["ticker"]: {"total": r["total"] - 30, "gate": "below", "date": "2026-12-14"} for r in rows},
                 "pending": {"kr": {t: {"dir": 1, "n": 1, "td": "2026-12-14"} for t in tickers}}}
        scores = {"score_version": rows[0]["score_version"], "trade_date": {"kr": D_LAST.isoformat()}, "kr": rows}
        cands, baseline_only, note = pa.detect_changes(scores, state, "kr", D_LAST.isoformat())
        self.assertEqual((cands, baseline_only, state["pending"]["kr"]), ([], len(rows), {}))
        self.assertEqual({t: state["last"][t]["total"] for t in tickers}, {r["ticker"]: r["total"] for r in rows})
        self.assertEqual(state["score_version"]["kr"], VERSION)
        self.assertIn(VERSION, note)

    def test_restored_old_rows_do_not_consume_the_switch(self):
        """병합 뒤 첫 실행에서 역행 가드가 시장을 직전 파일 값으로 되돌리면 행은 v3.1 그대로인데 파일 머리의
        score_version 은 이번 실행의 v3.2 다. 그 실행이 버전 전환을 써 버리면 다음 실행의 규칙 변화분이 점수 알림으로 나간다."""
        pa = _load_module("push_alerts_restored_test", "tools", "push_alerts.py")
        new_rows = [self.build(n) for n in ("kr1", "kr2", "kr3")]
        old_rows = [dict(r, total=r["total"] - 30, score_version=PREV_VERSION) for r in new_rows]   # 직전 파일(v3.1)
        state = {"score_version": {"kr": PREV_VERSION},
                 "last": {r["ticker"]: {"total": r["total"], "gate": pa.gate_of(r), "date": D_PREV.isoformat()}
                          for r in old_rows}}
        # 새 수집이 하루 전 봉까지만 돌아온 실행 — 되돌려진 파일은 역행 가드를 그대로 태워 만든다
        behind = {"score_version": VERSION, "kr": [dict(r, last_ts=close_ts(D_PREV)) for r in new_rows]}
        with contextlib.redirect_stdout(io.StringIO()):
            guarded, _ = engine.apply_regression_guard(behind, {"stocks": {}}, {"kr": old_rows}, {"stocks": {}})
        self.assertEqual((guarded["score_version"], {r["score_version"] for r in guarded["kr"]}),
                         (VERSION, {PREV_VERSION}))
        seen = []                                                 # 되돌린 실행 → 정상 실행 → 그다음 거래일
        for day, rows in ((D_LAST, guarded["kr"]), (D_LAST, new_rows), (D_LAST + datetime.timedelta(days=1), new_rows)):
            scores = {"score_version": VERSION, "trade_date": {"kr": day.isoformat()}, "kr": rows}
            cands, baseline_only, _ = pa.detect_changes(scores, state, "kr", day.isoformat())
            seen.append((state["score_version"]["kr"], baseline_only, len(cands)))   # (버전, 기준선만, 알림 후보)
        self.assertEqual(seen, [(PREV_VERSION, 0, 0), (VERSION, len(new_rows), 0), (VERSION, 0, 0)])

    def test_version_change_drops_baselines_it_could_not_rewrite(self):
        """버전이 바뀌는 실행에 행이 없거나(상위 종목에서 빠짐) 점수가 없던(데이터대기) 종목은 기준선이 옛 규칙 점수로 남는다.
        그대로 두면 그 종목이 돌아왔을 때 규칙 차이가 점수 알림으로 나갈 수 있다. 다른 시장의 기준선은 건드리지 않는다."""
        pa = _load_module("push_alerts_dropped_test", "tools", "push_alerts.py")
        scored, absent, waiting = (self.build(n) for n in ("kr1", "kr2", "kr3"))
        old = lambda total: {"total": total, "gate": "below", "date": D_PREV.isoformat()}     # v3.1 기준선
        state = {"score_version": {"kr": PREV_VERSION, "us": PREV_VERSION},
                 "last": {**{r["ticker"]: old(r["total"] - 30) for r in (scored, absent, waiting)},
                          "000009.KQ": dict(old(50), date=D_LAST.isoformat()),   # 코스닥(계속 없음) — 같은 날 앞선 실행이 적은 것
                          "TSTB": old(50)}}                                       # 미국
        day = lambda n: D_LAST + datetime.timedelta(days=n)
        seen = []                              # 버전이 바뀌는 실행 → 두 종목이 돌아온 실행 → 그다음 거래일
        for d, rows in ((day(0), [scored, dict(waiting, total=None)]),
                        (day(1), [scored, absent, waiting]), (day(2), [scored, absent, waiting])):
            scores = {"score_version": VERSION, "trade_date": {"kr": d.isoformat()}, "kr": rows}
            cands, baseline_only, _ = pa.detect_changes(scores, state, "kr", d.isoformat())
            seen.append((sorted(state["last"]), baseline_only, len(cands)))    # (기준선이 있는 종목, 기준선만, 알림 후보)
        kept, everyone = sorted([scored["ticker"], "TSTB"]), sorted(r["ticker"] for r in (scored, absent, waiting)) + ["TSTB"]
        self.assertEqual(seen, [(kept, 1, 0), (everyone, 2, 0), (everyone, 0, 0)])
        self.assertEqual(state["last"]["TSTB"], old(50))

    def test_us_version_change_drops_only_us_baselines(self):
        pa = _load_module("push_alerts_us_drop_test", "tools", "push_alerts.py")
        row = self.build("us2")
        old = {"total": 50, "gate": "below", "date": D_PREV.isoformat()}                      # v3.1 기준선
        state = {"score_version": {"kr": PREV_VERSION, "us": PREV_VERSION},
                 "last": {row["ticker"]: dict(old), "TSTZ": dict(old), "000009.KS": dict(old)}}   # 미국(행 있음·없음) · 한국
        scores = {"score_version": VERSION, "trade_date": {"us": D_LAST.isoformat()}, "us": [row]}
        pa.detect_changes(scores, state, "us", D_LAST.isoformat())
        self.assertEqual(sorted(state["last"]), ["000009.KS", row["ticker"]])
        self.assertEqual((state["last"]["000009.KS"], state["score_version"]), (old, {"kr": PREV_VERSION, "us": VERSION}))

    def test_market_of_follows_the_engine_guard(self):
        pa = _load_module("push_alerts_market_test", "tools", "push_alerts.py")
        for t in ("005930.KS", "196170.KQ", "V", "BRK-B", "TSTB"):
            with self.subTest(ticker=t):
                self.assertEqual([pa.market_of(t)], [mk for mk, g in engine._GUARD.items() if g["is_mine"](t)])


if __name__ == "__main__":
    unittest.main()
