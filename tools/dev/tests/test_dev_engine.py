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
- scores.json 을 읽는 함수(READS_SCORES)는 setUp 에서 '불리면 예외'로 바꾼다. 해시 검사는 쓰기만 잡고 읽기는 못 잡는다.
  같은 까닭으로 저장소 inputs.csv 를 읽는 load_inputs 호출도 막는다(임시 파일 경로는 그대로 읽는다).
- engine.main() 은 부르지 않는다. main 은 현재 폴더의 scores.json·candles.json·inputs.csv 를 읽고 쓰는데,
  smoke·CI 는 저장소 루트에서 돈다. 꼭 필요하면 그 시험에서 TemporaryDirectory 로 chdir 하고 addCleanup 으로 돌아온다.
  격리 자체 시험(HarnessTest)도 '불리면 예외' 대역만 부르고, 그 전에 진짜 main(_REAL_MAIN)이 아닌지 확인한다.
- DART_API_KEY 는 시험마다 환경에서 뺀다(값을 읽거나 출력하지 않는다).
  os.environ 이나 거기서 읽은 값을 assert 인자로 넘기지 않는다 — 실패 메시지에 환경 전체가 찍힌다.
- setUpModule 에서 저장소 scores.json·candles.json·inputs.csv 의 해시를 재고, tearDownModule 에서 그대로인지 확인한다.
"""
import copy
import datetime
import os
import re
import socket
import sys
import unittest
from pathlib import Path
from unittest import mock

import _devpath  # noqa: F401
import devlib

if str(devlib.REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(devlib.REPO_ROOT))
import engine  # noqa: E402  소켓을 막기 전에 먼저 import 한다

import lint_copy  # noqa: E402
from screener import copy_guard  # noqa: E402

PROTECTED = ("scores.json", "candles.json", "inputs.csv")
ENGINE_GLOBALS = ("CONFIRMED", "INPUT_ISSUES")     # 시험마다 되돌릴 engine 모듈 전역
READS_SCORES = ("_load_json", "main")              # 불리면 예외: scores.json·candles.json 을 읽는 함수
_REAL_MAIN = engine.main                           # import 때의 진짜 main. 부르지 않고, 막기가 빠졌는지 볼 때만 쓴다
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


def _restore_global(name, obj, snapshot):
    """시험 전 값으로 되돌린다. 원래 객체로 다시 묶고(다시 묶기 대비) 내용도 되돌린다(제자리 변경 대비)."""
    if isinstance(obj, dict):
        obj.clear()
        obj.update(snapshot)
    elif isinstance(obj, (list, set)):
        obj.clear()
        (obj.extend if isinstance(obj, list) else obj.update)(snapshot)
    setattr(engine, name, obj)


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


class EngineCase(unittest.TestCase):
    """engine 시험의 공통 격리. 하위 클래스가 setUp 을 덮으면 super().setUp() 을 먼저 부른다."""

    def setUp(self):
        super().setUp()
        for name in ENGINE_GLOBALS:
            if hasattr(engine, name):
                obj = getattr(engine, name)
                self.addCleanup(_restore_global, name, obj, copy.deepcopy(obj))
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
        return copy.deepcopy(self._payload)


class FakeHTTP:
    """requests.get 대신 넣는 가짜. 등록한 주소만 답하고 모르는 주소는 시험 실패로 알린다."""

    def __init__(self, routes):
        self.routes = dict(routes)
        self.urls = []

    def get(self, url, headers=None, timeout=None, **_kwargs):
        self.urls.append(url)
        if url not in self.routes:
            raise AssertionError(f"test_dev_engine: 가짜 응답이 없는 요청: {url}")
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
# 수정 전 엔진(9c2b81f, 5번까지)이 위 이탈일 입력에 낸 값. 손절폭(stop_loss_pct·recent_low_20d·stop_loss_gate·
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

    def test_engine_globals_are_restored(self):
        before = {n: copy.deepcopy(getattr(engine, n)) for n in ENGINE_GLOBALS}
        ids = {n: id(getattr(engine, n)) for n in ENGINE_GLOBALS}
        engine.CONFIRMED["kr"] = D_LAST                  # 제자리 변경
        engine.INPUT_ISSUES.append("시험")
        engine.CONFIRMED = {"us": D_LAST}                # 다시 묶기
        engine.INPUT_ISSUES = ["다시 묶은 값"]
        self.doCleanups()
        for n in ENGINE_GLOBALS:
            self.assertEqual(getattr(engine, n), before[n], n)
            self.assertEqual(id(getattr(engine, n)), ids[n], n)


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


if __name__ == "__main__":
    unittest.main()
