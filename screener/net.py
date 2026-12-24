# -*- coding: utf-8 -*-
"""HTTP 공통: 호스트별 속도 제한 + 재시도 + 디스크 캐시.

같은 날 다시 돌리면 캐시를 쓰므로 공용 서비스에 다시 부담을 주지 않는다.
"""
import gzip
import hashlib
import json
import random
import re
import threading
import time
from pathlib import Path
from urllib.parse import urlencode, urlparse

import requests

from . import config

CACHE_ROOT = Path(__file__).resolve().parent / ".cache"

_host_locks = {}
_host_next = {}
_glock = threading.Lock()
_local = threading.local()


def _session():
    s = getattr(_local, "s", None)
    if s is None:
        s = requests.Session()
        adapter = requests.adapters.HTTPAdapter(pool_connections=8, pool_maxsize=8)
        s.mount("https://", adapter)
        s.mount("http://", adapter)
        _local.s = s
    return s


def _throttle(host):
    gap = config.MIN_INTERVAL_SEC.get(host, 0.1)
    with _glock:
        lk = _host_locks.setdefault(host, threading.Lock())
    with lk:
        now = time.monotonic()
        wait = _host_next.get(host, 0) - now
        if wait > 0:
            time.sleep(wait)
        _host_next[host] = max(now, _host_next.get(host, 0)) + gap


def _headers_for(host, extra=None):
    # 공개 자료를 내려받는 곳(SEC · 나스닥 트레이더 종목 디렉터리)에는 브라우저를 흉내 내지 않고 식별용 UA 를 보낸다
    if host.endswith(("sec.gov", "nasdaqtrader.com")):
        h = {"User-Agent": config.SEC_USER_AGENT, "Accept-Encoding": "gzip, deflate"}
    else:
        h = {"User-Agent": config.BROWSER_USER_AGENT, "Accept": "application/json, text/plain, */*"}
    if extra:
        h.update(extra)
    return h


GZIP_KINDS = {"companyfacts", "prices_bt"}   # 큰 응답은 압축 저장(디스크 절약)


def cache_path(kind, url, params=None, suffix=".json"):
    key = url + ("?" + urlencode(sorted((params or {}).items())) if params else "")
    h = hashlib.sha1(key.encode("utf-8")).hexdigest()
    if kind in GZIP_KINDS and suffix == ".json":
        suffix = ".json.gz"
    return CACHE_ROOT / kind / h[:2] / (h + suffix)


def _load(path):
    if path.suffix == ".gz":
        with gzip.open(path, "rt", encoding="utf-8") as f:
            return json.load(f)
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _fresh(path, ttl_hours):
    if not path.exists():
        return False
    if ttl_hours is None:
        return True
    return (time.time() - path.stat().st_mtime) < ttl_hours * 3600


_SECRET_PARAM = re.compile(r"((?:crtfc_key|api_key|apikey|token|crumb)=)[^&\s'\"]+", re.I)


def redact(s):
    """오류 문구에 섞인 API 키 · Yahoo crumb(requests 의 연결 오류는 쿼리 문자열까지 보여 준다)을 가린다."""
    return _SECRET_PARAM.sub(r"\1***", str(s))


def oneline(s):
    """줄바꿈 · 탭 · 이어진 공백을 한 칸으로 접는다(로그 한 줄에 실을 문구용)."""
    return " ".join(str(s).split())


class FetchError(Exception):
    """받지 못한 요청. 문구에는 주소와 응답 본문의 앞부분이 실리기도 하므로 키는 가리고 한 줄로 접는다.
    본문의 줄바꿈이 남으면 로그 한 줄이 여러 줄로 갈라지고 본문의 줄이 로그의 줄 머리에 온다
    (GitHub Actions 는 '::' 로 시작하는 로그 줄을 명령으로 읽는다)."""

    def __init__(self, msg):
        super().__init__(oneline(redact(msg)))


class FailStreak:
    """연달아 limit 번 실패하거나 만든 때부터 budget 초가 지나면, 그 뒤의 호출은 요청을 보내지 않고 바로 실패시킨다(스레드 안전).

    같은 곳에 수백 건을 묻는데 그곳이 응답을 붙잡아 둘 때, 건마다 재시도가 끝날 때까지 기다리지 않기 위한 것이다.
    실패 사이에 성공이 끼면 '연달아' 기준에는 걸리지 않으므로 시간 예산(budget)을 함께 둘 수 있다.
    실행마다 새로 만든다. asked=맡은 호출 수, failed=답을 받지 못한 호출 수(건너뛴 것 포함), stopped=그만 묻기로 했는가,
    why=그만 묻는 까닭(로그용), first_error · last_error=처음 · 마지막으로 실패한 요청의 까닭(로그용. 건너뛴 호출은
    치지 않는다. 처음 실패가 따로 난 한 건일 수 있어, 그만 묻게 만든 쪽을 알려면 마지막 것도 본다)."""

    def __init__(self, limit, budget=None, clock=time.monotonic):
        self.limit, self.asked, self.failed, self.stopped, self.why = limit, 0, 0, False, None
        self.first_error = self.last_error = None
        self._streak = 0
        self._lock = threading.Lock()
        self._budget, self._clock = budget, clock
        self._deadline = None if budget is None else clock() + budget

    def _stop(self, why):
        if not self.stopped:
            self.stopped, self.why = True, why

    def call(self, fn):
        with self._lock:
            self.asked += 1
            if self._deadline is not None and self._clock() > self._deadline:
                self._stop(f"정해 둔 시간({round(self._budget / 60)}분)을 넘겨 이번 실행에서는 더 묻지 않는다")
            if self.stopped:
                self.failed += 1
                raise FetchError(self.why)
        try:
            out = fn()
        except FetchError as e:
            with self._lock:
                self.failed += 1
                self._streak += 1
                self.last_error = str(e)
                if self.first_error is None:
                    self.first_error = self.last_error
                if self._streak >= self.limit:
                    self._stop(f"연달아 {self.limit}번 실패해 이번 실행에서는 더 묻지 않는다")
            raise
        with self._lock:
            self._streak = 0
        return out


def get_json(url, params=None, kind="misc", ttl_hours=None, tries=4, timeout=40,
             headers=None, allow_404=False, cache_if=None, session=None, volatile=None):
    """JSON GET. 캐시가 신선하면 캐시를 돌려준다. 404 는 allow_404 면 None.
    cache_if(data) 가 거짓이면 저장하지 않는다(예: 본문에 '한도 초과' 상태가 담긴 200 응답).
    session 을 주면 그 세션으로 보낸다(쿠키가 있어야 하는 곳. 안 주면 스레드마다 하나씩 두는 공용 세션).
    volatile 은 요청에는 params 와 함께 실어 보내지만 캐시 열쇠에는 넣지 않는 매개변수다(실행마다 바뀌는 crumb 등)."""
    if ttl_hours is None:
        ttl_hours = config.CACHE_TTL_HOURS.get(kind, 12)
    path = cache_path(kind, url, params)
    if _fresh(path, ttl_hours):
        try:
            data = _load(path)
            return None if data == {"__404__": True} else data
        except (OSError, ValueError, EOFError):
            pass
    elif path.suffix == ".gz" and _fresh(path.with_suffix(""), ttl_hours):
        # 압축 저장 도입 전 캐시(.json) 재사용
        try:
            data = _load(path.with_suffix(""))
            return None if data == {"__404__": True} else data
        except (OSError, ValueError):
            pass
    host = urlparse(url).netloc
    send = {**(params or {}), **volatile} if volatile else params
    last = None
    for i in range(tries):
        _throttle(host)
        try:
            r = (session or _session()).get(url, params=send, headers=_headers_for(host, headers), timeout=timeout)
        except requests.RequestException as e:
            last = e
            time.sleep(1.5 * (i + 1) + random.random())
            continue
        if r.status_code == 404 and allow_404:
            _save(path, {"__404__": True})
            return None
        if r.status_code in (429, 500, 502, 503, 504):
            last = FetchError(f"{r.status_code} {url}")
            time.sleep(3 * (i + 1) + random.random() * 2)
            continue
        if r.status_code != 200:
            raise FetchError(f"HTTP {r.status_code} {url} {r.text[:200]}")
        try:
            data = r.json()
        except ValueError:
            last = FetchError(f"JSON 아님 {url} {r.text[:120]}")
            time.sleep(1.5 * (i + 1))
            continue
        if cache_if is None or cache_if(data):
            _save(path, data)
        return data
    raise FetchError(f"재시도 소진: {url} ({last})")


def _save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".{threading.get_ident()}.tmp")
    if path.suffix == ".gz":
        with gzip.open(tmp, "wt", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
    else:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
    tmp.replace(path)


def get_bytes(url, params=None, kind="misc", ttl_hours=None, tries=4, timeout=60, suffix=".bin", cache_if=None):
    """바이너리 GET(예: DART corpCode zip). 캐시 지원. cache_if(bytes) 가 거짓이면 저장하지 않는다."""
    if ttl_hours is None:
        ttl_hours = config.CACHE_TTL_HOURS.get(kind, 12)
    path = cache_path(kind, url, params, suffix=suffix)
    if _fresh(path, ttl_hours):
        return path.read_bytes()
    host = urlparse(url).netloc
    last = None
    for i in range(tries):
        _throttle(host)
        try:
            r = _session().get(url, params=params, headers=_headers_for(host), timeout=timeout)
        except requests.RequestException as e:
            last = e
            time.sleep(2 * (i + 1))
            continue
        if r.status_code != 200:
            last = FetchError(f"HTTP {r.status_code} {url}")
            time.sleep(2 * (i + 1))
            continue
        if cache_if is None or cache_if(r.content):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(r.content)
        return r.content
    raise FetchError(f"재시도 소진: {url} ({last})")
