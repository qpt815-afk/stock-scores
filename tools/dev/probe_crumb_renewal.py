# -*- coding: utf-8 -*-
"""임시 진단 5차(가지 claude/us-source-probe 전용. main 에 넣지 않는다).

실제 Yahoo 에서, 운영 코드(screener/us_yahoo.py)가 crumb 이 거절됐을 때(HTTP 401) 새 쿠키 · crumb 을 받아 같은 요청을
다시 보내 성공하는지 본다. 이 길은 단위 시험의 흉내로만 돌아 봤다. 받아 둔 crumb 을 일부러 틀린 값으로 바꿔 놓고 묻는다.

  python tools/dev/probe_crumb_renewal.py

아무것도 쓰거나 커밋하지 않는다(캐시는 임시 폴더). crumb 값은 찍지 않는다(길이와 바뀌었는지만).
마지막에 RESULT 로 시작하는 JSON 한 줄. 확인이 하나라도 어긋나면 종료 코드 1.
"""
import json
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from screener import net, us_yahoo  # noqa: E402

SEEN = []                       # (종류, 상태 코드). 종류: cookie · crumb · data


class Counting(requests.Session):
    """요청을 그대로 보내면서, 어디에 무엇을 물었고 어떤 상태 코드가 왔는지만 적어 둔다."""

    def get(self, url, **kw):
        r = super().get(url, **kw)
        kind = "cookie" if url == us_yahoo.COOKIE else "crumb" if url == us_yahoo.CRUMB else "data"
        SEEN.append((kind, r.status_code))
        return r


def log(*a):
    print("[crumb]", *a, flush=True)


def count(kind, status=None):
    return sum(1 for k, s in SEEN if k == kind and (status is None or s == status))


def break_crumb():
    """받아 둔 crumb 을 같은 길이의 틀린 값으로 바꾼다(세션은 그대로). 실행 도중 crumb 이 더는 통하지 않게 된 상황이다."""
    wrong = "x" * len(us_yahoo._auth["crumb"])
    us_yahoo._auth["crumb"] = wrong
    return wrong


def first(checks):
    """1) 처음 받은 crumb 으로 시세가 온다."""
    session1, crumb1 = us_yahoo.auth()
    rows = us_yahoo.quotes(["AAPL", "MSFT"])
    checks["first_crumb_works"] = sorted(rows) == ["AAPL", "MSFT"] and count("crumb") == 1 and count("data", 401) == 0
    log(f"처음: crumb 길이 {len(crumb1)} · 시세 {sorted(rows)} · 쿠키 요청 {count('cookie')} · crumb 요청 {count('crumb')}")


def quote_after_401(checks):
    """2) 시세(v7 quote): 틀린 crumb → 401 → 새로 받아 다시 물어 성공."""
    session1, crumb1 = us_yahoo.auth()
    wrong = break_crumb()
    before = (count("crumb"), count("data", 401))
    rows = us_yahoo.quotes(["NVDA", "AMZN"])
    session2, crumb2 = us_yahoo._auth["session"], us_yahoo._auth["crumb"]
    checks["quote_renews_after_401"] = (sorted(rows) == ["AMZN", "NVDA"] and count("crumb") == before[0] + 1
                                        and count("data", 401) == before[1] + 1 and crumb2 != wrong
                                        and session2 is not session1)
    log(f"시세: 틀린 crumb 으로 물음 → 401 {count('data', 401) - before[1]}번 · crumb 새로 받음 {count('crumb') - before[0]}번 · "
        f"시세 {sorted(rows)} · 새 세션 {session2 is not session1} · 새 crumb 이 처음 것과 같은가 {crumb2 == crumb1}")



def summary_after_401(checks):
    """3) 요약(quoteSummary): 같은 길. 요청 실패로 세어지지 않아야 한다(연달아 실패 수에 들지 않는다)."""
    us_yahoo.auth()
    break_crumb()
    before = (count("crumb"), count("data", 401))
    streak = net.FailStreak(limit=6)
    cov = us_yahoo.analyst_coverage("AAPL", streak)
    fc = us_yahoo.analyst_forecast("AAPL", streak)
    checks["summary_renews_after_401"] = (isinstance(cov, dict) and cov["n"] > 0 and isinstance(fc, dict)
                                          and (streak.asked, streak.failed) == (2, 0)
                                          and count("crumb") == before[0] + 1 and count("data", 401) == before[1] + 1)
    log(f"요약: 틀린 crumb 으로 물음 → 401 {count('data', 401) - before[1]}번 · crumb 새로 받음 {count('crumb') - before[0]}번 · "
        f"의견을 낸 애널리스트 {cov and cov['n']}명 · 예상 EPS {fc and (fc['fy0'], fc['eps0'], fc['fy1'], fc['eps1'])} · "
        f"요청 {streak.asked}건 중 실패 {streak.failed}건")



def parallel_after_401(checks):
    """4) 둘이 나란히 묻다가 함께 거절당해도 crumb 은 한 번만 새로 받고, 모두 답을 받는다."""
    us_yahoo.auth()
    break_crumb()
    before = (count("crumb"), count("data", 401))
    streak = net.FailStreak(limit=6)
    symbols = ["MSFT", "NVDA", "AMZN", "GOOGL", "META", "AVGO", "TSLA", "JPM"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        covs = list(pool.map(lambda s: us_yahoo.analyst_coverage(s, streak), symbols))
    renewed, rejected = count("crumb") - before[0], count("data", 401) - before[1]
    checks["parallel_renews_once"] = (all(isinstance(c, dict) and c["n"] > 0 for c in covs) and renewed == 1
                                      and 1 <= rejected <= 2 and streak.failed == 0)
    log(f"나란히 둘씩 {len(symbols)}종목: 401 {rejected}번 · crumb 새로 받음 {renewed}번 · "
        f"답을 받은 종목 {sum(isinstance(c, dict) for c in covs)} · 실패 {streak.failed}건")



def main():
    net.CACHE_ROOT = Path(tempfile.mkdtemp(prefix="crumb-probe-"))      # 캐시가 응답을 대신하지 않게
    us_yahoo.requests.Session = Counting
    checks = {}
    for step in (first, quote_after_401, summary_after_401, parallel_after_401):
        try:
            step(checks)
        except Exception as e:                                          # 한 단계가 죽어도 나머지는 본다
            checks[step.__name__ + "_error"] = False
            log(f"{step.__name__}: {type(e).__name__}: {str(e)[:300]}")
    ok = len(checks) == 4 and all(checks.values())
    print("RESULT " + json.dumps({"ok": ok, "checks": checks, "cookie_requests": count("cookie"),
                                  "crumb_requests": count("crumb"), "rejected_401": count("data", 401),
                                  "data_requests": count("data")}, ensure_ascii=False), flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
