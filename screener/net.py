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
    if host.endswith("sec.gov"):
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


_SECRET_PARAM = re.compile(r"((?:crtfc_key|api_key|apikey|token)=)[^&\s'\"]+", re.I)


def redact(s):
    """오류 문구에 섞인 API 키(requests 의 연결 오류는 쿼리 문자열까지 보여 준다)를 가린다."""
    return _SECRET_PARAM.sub(r"\1***", str(s))


class FetchError(Exception):
    def __init__(self, msg):
        super().__init__(redact(msg))


def get_json(url, params=None, kind="misc", ttl_hours=None, tries=4, timeout=40,
             headers=None, allow_404=False, cache_if=None):
    """JSON GET. 캐시가 신선하면 캐시를 돌려준다. 404 는 allow_404 면 None.
    cache_if(data) 가 거짓이면 저장하지 않는다(예: 본문에 '한도 초과' 상태가 담긴 200 응답)."""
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
    last = None
    for i in range(tries):
        _throttle(host)
        try:
            r = _session().get(url, params=params, headers=_headers_for(host, headers), timeout=timeout)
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
