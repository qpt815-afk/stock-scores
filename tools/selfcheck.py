#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
selfcheck.py — 매수스카우터 자기 점검
─────────────────────────────────────────────────────────────
앱이 받아 가는 데이터 · 로봇(워크플로) · 바깥 주소를 검사해 항목마다 ✅ 정상 / ⚠️ 주의 / 🚨 문제를 매긴다.
직전 결과와 비교해 '처음 관측 시각'과 '해결됨'을 계산하고, 결과를 selfcheck.json · selfcheck.md 로 쓴다.
워크플로(.github/workflows/self-check.yml)가 이 결과를 selfcheck-status 가지에 올리고,
Claude 예약작업이 매일 아침 그것을 읽어 형석님께 알린다. 판정은 전부 이 파일이 한다(세션은 전달만).

왜 있나: 깃허브 실패 메일은 읽히지 않았고, ① 로봇이 안 돈 경우 ② 성공으로 끝났지만 결과가 빈 경우
(2026-12-20 주간 발굴이 미국 목록을 잃고도 '성공') ③ 깃허브 밖의 고장(Supabase 일시중지)은 메일조차 없었다.

원칙
  - 문제를 찾아도 exit 0. 이 스크립트 자체가 죽을 때만 0 이 아니다.
  - 어떤 입력(파일 없음 · 깨진 JSON · API 오류)에도 예외로 끝나지 않고 그 항목을 보고한다.
  - 표준 라이브러리만 쓴다(설치 단계가 없으면 고장 날 곳도 하나 준다).
  - 새 데이터 파일 · 새 워크플로를 만들면 아래 EXPECT_DATA · EXPECT_WORKFLOWS 에 등록한다.
    등록하지 않으면 tools/dev/tests/test_selfcheck.py 가 실패한다(점검 없는 기능이 생기지 않게).

로컬:  python tools/selfcheck.py --out /tmp/sc            # 실제 상태로 한 번
       python tools/selfcheck.py --no-network --out /tmp/sc  # 저장소 파일만
"""
from __future__ import annotations

import argparse
import datetime as dt
import http.client
import json
import os
import re
import socket
import ssl
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

OK, WARN, FAIL = "ok", "warn", "fail"
KST = dt.timezone(dt.timedelta(hours=9))
UTC = dt.timezone.utc
ICON = {OK: "✅", WARN: "⚠️", FAIL: "🚨"}
_RANK = {OK: 0, WARN: 1, FAIL: 2}
_WEEKDAY = "월화수목금토일"

HISTORY_KEEP = 80        # 최근 점검 기록(하루 약 8회 → 열흘치)
RESOLVED_KEEP_DAYS = 8   # '최근 해결됨'을 남기는 기간(주간 요약용)
CARRY_MAX_HOURS = 72     # 이번에 판정하지 못한 열린 문제를 그대로 두는 최대 시간


@dataclass(frozen=True)
class Check:
    """점검 항목 하나의 판정. id 는 바뀌지 않는 이름('data.gems.us')이라 직전 결과와 이어 붙일 수 있다."""
    id: str
    group: str            # 데이터 · 로봇 · 푸시 · 스레드 · 바깥 · 점검
    title: str            # 정상이면 항목 이름, 아니면 무슨 일인지 한 줄
    status: str           # OK | WARN | FAIL
    detail: str = ""      # 근거(숫자 · 시각)
    impact: str = ""      # 앱 사용자에게 보이는 영향
    hint: str = ""        # 다음 행동
    confirm: bool = False  # True: 처음 본 FAIL 은 ⚠️(재확인 중)로 두고 다음 점검에서도 같으면 🚨 (네트워크 항목)


# ───────────────────────────── 시간 ─────────────────────────────
def parse_kst(s):
    """'YYYY-MM-DD HH:MM' 로 시작하는 한국 시각 문자열(뒤에 휴장 안내가 붙기도 한다) → 시각. 아니면 None."""
    if not isinstance(s, str):
        return None
    try:
        return dt.datetime.strptime(s[:16], "%Y-%m-%d %H:%M").replace(tzinfo=KST)
    except ValueError:
        return None


def parse_iso(s):
    """ISO 8601 시각(끝의 Z 허용) → 시각. 시간대가 없으면 UTC 로 본다. 아니면 None."""
    if not isinstance(s, str) or not s:
        return None
    try:
        t = dt.datetime.fromisoformat(s.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def age_hours(t: dt.datetime, now: dt.datetime) -> float:
    return (now - t).total_seconds() / 3600.0


def fmt_kst(t: dt.datetime) -> str:
    k = t.astimezone(KST)
    return f"{k.month}/{k.day}({_WEEKDAY[k.weekday()]}) {k:%H:%M}"


def fmt_span(hours: float) -> str:
    hours = max(0.0, hours)
    if hours < 1:
        return f"{int(round(hours * 60))}분"
    if hours < 48:
        return f"{int(hours)}시간"
    return f"{int(hours // 24)}일 {int(hours % 24)}시간"


def _iso(t: dt.datetime) -> str:
    return t.astimezone(UTC).isoformat(timespec="seconds")


# ───────────────────────────── 상태 병합 ─────────────────────────────
def _in_scope(id_: str, scopes) -> bool:
    return any(id_.startswith(s) for s in scopes)


def merge_state(prev, checks, scopes, now: dt.datetime, metrics=None) -> dict:
    """이번 판정(checks)을 직전 상태(prev)와 합쳐 새 상태(JSON v1)를 만든다.

    scopes: 이번에 실제로 판정한 id 머리말들('data.' 등). 직전에 열려 있던 문제가
      - scope 안인데 이번에 정상이거나 사라졌으면 → 해결됨
      - scope 밖이면(이번엔 판정하지 못함: 네트워크 생략 · 브리핑 창 밖) → 그대로 둔다(최대 72시간)
    confirm 항목의 FAIL 은 처음 한 번은 ⚠️(pending)로 내린다 — 일시적인 네트워크 오류로 알림이 가지 않게.
    """
    prev = prev if isinstance(prev, dict) else {}
    prev_open = prev.get("open") if isinstance(prev.get("open"), dict) else {}
    now_iso = _iso(now)
    scopes = list(scopes or [])

    rows, open_ = [], {}
    for c in checks:
        po = prev_open.get(c.id) if isinstance(prev_open.get(c.id), dict) else None
        status, pending = c.status, False
        if status == FAIL and c.confirm and not (po and (po.get("status") == FAIL or po.get("pending"))):
            status, pending = WARN, True
        row = {"id": c.id, "group": c.group, "title": c.title, "status": status,
               "detail": c.detail, "impact": c.impact, "hint": c.hint}
        if status != OK:
            row["since"] = (po or {}).get("since") or now_iso
            if pending:
                row["pending"] = True
            open_[c.id] = {k: v for k, v in row.items() if k != "id"} | {"last_seen": now_iso}
        rows.append(row)

    resolved = []
    for r in prev.get("resolved") if isinstance(prev.get("resolved"), list) else []:
        t = parse_iso(r.get("resolved_at")) if isinstance(r, dict) else None
        if t and age_hours(t, now) <= RESOLVED_KEEP_DAYS * 24:
            resolved.append(r)
    for id_, po in prev_open.items():
        if id_ in open_ or not isinstance(po, dict):
            continue
        if _in_scope(id_, scopes):
            resolved.append({"id": id_, "title": po.get("title", ""), "was": po.get("status"),
                             "since": po.get("since"), "resolved_at": now_iso})
            continue
        seen = parse_iso(po.get("last_seen")) or parse_iso(po.get("since"))
        if seen and age_hours(seen, now) <= CARRY_MAX_HOURS and po.get("status") in (WARN, FAIL):
            open_[id_] = dict(po)
            rows.append({"id": id_, "group": po.get("group", ""), "title": po.get("title", id_), "status": po["status"],
                         "detail": po.get("detail", ""), "impact": po.get("impact", ""), "hint": po.get("hint", ""),
                         "since": po.get("since") or now_iso, "carried": True})

    counts = {s: sum(1 for r in rows if r["status"] == s) for s in (OK, WARN, FAIL)}
    overall = FAIL if counts[FAIL] else WARN if counts[WARN] else OK
    history = [h for h in (prev.get("history") if isinstance(prev.get("history"), list) else []) if isinstance(h, dict)]
    history.append({"t": now_iso, "overall": overall,
                    "fail": sorted(r["id"] for r in rows if r["status"] == FAIL),
                    "warn": sorted(r["id"] for r in rows if r["status"] == WARN)})
    if metrics is None:
        metrics = prev.get("metrics") if isinstance(prev.get("metrics"), dict) else {}
    return {"v": 1, "checked_at": now_iso, "checked_at_kst": f"{now.astimezone(KST):%Y-%m-%d %H:%M}",
            "overall": overall, "counts": counts, "checks": rows, "open": open_, "resolved": resolved,
            "history": history[-HISTORY_KEEP:], "metrics": dict(metrics), "scopes": scopes}


# ───────────────────────────── 보고서 ─────────────────────────────
def _cell(s) -> str:
    return " ".join(str(s or "").split()).replace("|", "¦")


def _since_line(row: dict, now: dt.datetime) -> str:
    t = parse_iso(row.get("since"))
    return f"{fmt_kst(t)} ({fmt_span(age_hours(t, now))}째)" if t else "알 수 없음"


def render_markdown(state: dict) -> str:
    """상태(JSON v1) → 한국어 보고서. 문제 → 주의 → 최근 해결됨 → 전체 항목 순."""
    now = parse_iso(state.get("checked_at")) or dt.datetime.now(UTC)
    rows = state.get("checks") or []
    c = state.get("counts") or {}
    fails = [r for r in rows if r["status"] == FAIL]
    warns = [r for r in rows if r["status"] == WARN]
    head = " · ".join(p for p in (f"🚨 문제 {len(fails)}건" if fails else "", f"⚠️ 주의 {len(warns)}건" if warns else "") if p)
    out = [f"# 매수스카우터 자기 점검 — {head or '✅ 전부 정상'}",
           f"점검 시각 {state.get('checked_at_kst', '')} KST · 항목 {len(rows)}개 "
           f"(정상 {c.get(OK, 0)} · 주의 {c.get(WARN, 0)} · 문제 {c.get(FAIL, 0)})", ""]
    if fails:
        out.append("## 🚨 문제")
        for r in fails:
            out.append(f"### {r['title']}")
            out.append(f"- 처음 관측: {_since_line(r, now)}")
            for label, key in (("근거", "detail"), ("앱 영향", "impact"), ("다음 행동", "hint")):
                if r.get(key):
                    out.append(f"- {label}: {r[key]}")
            if r.get("carried"):
                out.append("- 이번 점검에서는 다시 판정하지 못해 직전 판정을 그대로 둡니다.")
            out.append("")
    if warns:
        out.append("## ⚠️ 주의")
        for r in warns:
            tail = " · 재확인 중(다음 점검에서도 같으면 문제로 올림)" if r.get("pending") else ""
            out.append(f"- **{r['title']}** — {r.get('detail') or '근거 없음'} (처음 관측 {_since_line(r, now)}){tail}")
            if r.get("hint"):
                out.append(f"  - 다음 행동: {r['hint']}")
        out.append("")
    resolved = [r for r in state.get("resolved") or [] if isinstance(r, dict)]
    if resolved:
        out.append(f"## 최근 해결됨 ({RESOLVED_KEEP_DAYS}일)")
        for r in reversed(resolved):
            t, s = parse_iso(r.get("resolved_at")), parse_iso(r.get("since"))
            out.append(f"- {fmt_kst(t) if t else '?'} 해결 · {r.get('title') or r.get('id')} "
                       f"({ICON.get(r.get('was'), '')} {fmt_kst(s) + '부터' if s else ''})")
        out.append("")
    out += ["## 전체 항목", "| 묶음 | 항목 | 상태 | 근거 |", "|---|---|---|---|"]
    for r in sorted(rows, key=lambda r: -_RANK[r["status"]]):
        out.append(f"| {_cell(r['group'])} | {_cell(r['title'])} | {ICON[r['status']]} | {_cell(r.get('detail'))} |")
    out += ["", "판정은 tools/selfcheck.py 가 한다. 점수 · 알림은 참고 정보이며 투자 권유가 아님."]
    return "\n".join(out) + "\n"


# ───────────────────────────── 데이터(앱이 받아 가는 파일) ─────────────────────────────
G_DATA = "데이터"
MARKETS = ("kr", "us")
MARKET_KO = {"kr": "한국", "us": "미국"}

# 앱(index.html · gems.js)이 raw.githubusercontent 에서 받아 가는 파일. 새 파일을 만들면 여기에 넣고 판정을 추가한다.
EXPECT_DATA = ("scores.json", "candles.json", "gems.json", "gems_timing.json", "gems_candles.json")
IGNORE_JSON = {"manifest.json"}      # 데이터가 아닌 파일(PWA 설정)

AGE_WARN_H, AGE_FAIL_H = 16, 26            # 점수 · 발굴 타이밍: 하루 두 번(05:47 · 19:13 KST) 갱신 → 정상 간격 최대 약 13시간
GEMS_AGE_WARN_D, GEMS_AGE_FAIL_D = 8, 10   # 발굴 목록: 주 1회(일요일 아침)
ROWS_WARN, ROWS_FAIL = 45, 30              # 시장별 50종목이 정상
MISSING_CANDLES_FAIL = 0.2

HINT_SCORES = "깃허브 Actions 의 'Daily v2.2 Scores' 실행 기록을 확인 — 클로드에게 \"점수 갱신이 멈췄어, 원인 찾아서 고쳐 줘\""
HINT_GEMS = "깃허브 Actions 의 'Weekly hidden gems' 실행 로그에서 '[{mk}] 실패'를 확인 — 클로드에게 \"발굴 {ko}편이 비었어, 원인 찾아서 고쳐 줘\""
HINT_TIMING = "깃허브 Actions 의 'Gems timing' 실행 기록을 확인 — 클로드에게 \"발굴 타이밍 점수가 이상해, 원인 찾아 줘\""


def _age_check(id_, name, t, now, impact, hint):
    """갱신 시각 t 의 나이를 AGE_WARN_H / AGE_FAIL_H 로 판정한다."""
    if t is None:
        return Check(id_, G_DATA, f"{name} 갱신 시각을 알 수 없음", FAIL, "as_of 를 읽지 못함", impact, hint)
    h = age_hours(t, now)
    status = FAIL if h > AGE_FAIL_H else WARN if h > AGE_WARN_H else OK
    detail = f"마지막 갱신 {fmt_kst(t)} ({fmt_span(h)} 전) · 기준 {AGE_WARN_H}시간 주의 / {AGE_FAIL_H}시간 문제"
    if status == OK:
        return Check(id_, G_DATA, f"{name} 갱신 시각", OK, detail)
    return Check(id_, G_DATA, f"{name}가 {fmt_span(h)}째 그대로", status, detail, impact, hint)   # name 은 '…점수'


def _date(s):
    try:
        return dt.date.fromisoformat(s) if isinstance(s, str) else None
    except ValueError:
        return None


def _weekdays_between(a: dt.date, b: dt.date) -> int:
    """a 다음 날부터 b 까지의 평일 수(휴장일은 모른다 — 그래서 이 값으로는 ⚠️ 까지만 매긴다)."""
    n, d = 0, a
    while d < b:
        d += dt.timedelta(days=1)
        n += d.weekday() < 5
    return n


def check_scores(scores, now: dt.datetime) -> list:
    if not isinstance(scores, dict) or not scores:
        return [Check("data.scores.file", G_DATA, "점수 파일을 읽지 못함", FAIL, "scores.json 이 없거나 깨짐",
                      "점수 탭이 비거나 옛 점수로 보임", HINT_SCORES)]
    out = [Check("data.scores.file", G_DATA, "점수 파일", OK, "읽힘"),
           _age_check("data.scores.age", "점수", parse_kst(scores.get("as_of")), now,
                      "앱 점수 탭에 옛 점수가 보이는 중", HINT_SCORES)]

    h = scores.get("health")
    if not isinstance(h, dict):
        out.append(Check("data.scores.health", G_DATA, "점수 엔진 건강 정보가 없음", WARN, "health 필드 없음(구버전 출력)"))
    else:
        streak = h.get("streak") if isinstance(h.get("streak"), int) else 0
        critical = [str(c) for c in h.get("critical") or []] if isinstance(h.get("critical"), list) else []
        why = "; ".join(critical[:4]) + (f" 외 {len(critical) - 4}건" if len(critical) > 4 else "")
        if streak >= 2:
            out.append(Check("data.scores.health", G_DATA, f"점수 엔진 치명 경고 {streak}회 연속", FAIL, why,
                             "일부 시장 점수가 옛 데이터로 고정돼 있을 수 있음", HINT_SCORES))
        elif streak == 1 or critical:
            out.append(Check("data.scores.health", G_DATA, "점수 엔진 치명 경고 1회", WARN,
                             why + " · 다음 갱신에서도 이어지면 문제로 올림"))
        else:
            out.append(Check("data.scores.health", G_DATA, "점수 엔진 자체 경고", OK, "없음"))

    trade = scores.get("trade_date") if isinstance(scores.get("trade_date"), dict) else {}
    session = scores.get("session") if isinstance(scores.get("session"), dict) else {}
    guard = scores.get("stale_guard") if isinstance(scores.get("stale_guard"), dict) else {}
    for mk in MARKETS:
        ko, id_, rows = MARKET_KO[mk], f"data.scores.{mk}", scores.get(mk)
        impact = f"점수 탭 {ko} 목록이 비거나 줄어 보임"
        if not isinstance(rows, list):
            out.append(Check(id_, G_DATA, f"{ko} 점수 목록이 없음", FAIL, f"scores.json 의 {mk} 가 목록이 아님", impact, HINT_SCORES))
            continue
        n = len(rows)
        td = trade.get(mk)
        conf = (session.get(mk) or {}).get("confirmed") if isinstance(session.get(mk), dict) else None
        detail = f"{n}종목 · 반영 거래일 {td or '기록 없음'}" + (f" · 야후 지연 방어 중({guard[mk]})" if guard.get(mk) else "")
        d_td, d_conf = _date(td), _date(conf)
        lag = _weekdays_between(d_td, d_conf) if d_td and d_conf else 0
        waiting = sum(1 for r in rows if isinstance(r, dict) and r.get("total") is None)
        if n < ROWS_FAIL:
            out.append(Check(id_, G_DATA, f"{ko} 점수 종목이 {n}개뿐", FAIL, detail + " · 정상 50", impact, HINT_SCORES))
        elif n < ROWS_WARN:
            out.append(Check(id_, G_DATA, f"{ko} 점수 종목이 {n}개로 줄었음", WARN, detail + " · 정상 50"))
        elif lag >= 2:
            out.append(Check(id_, G_DATA, f"{ko} 점수가 확정 거래일보다 평일 {lag}일 뒤처짐", WARN,
                             f"반영 {td} · 확정 {conf} · {n}종목 (휴장일이 끼면 정상일 수 있음)"))
        elif waiting > 0.2 * n:
            out.append(Check(id_, G_DATA, f"{ko} 점수 대기 종목이 많음", WARN, f"{waiting}/{n}종목이 데이터 대기"))
        else:
            out.append(Check(id_, G_DATA, f"{ko} 점수", OK, detail))
    return out


def _score_tickers(scores) -> list:
    if not isinstance(scores, dict):
        return []
    return [r["ticker"] for mk in MARKETS for r in (scores.get(mk) if isinstance(scores.get(mk), list) else [])
            if isinstance(r, dict) and isinstance(r.get("ticker"), str)]


def check_candles(candles, scores) -> list:
    stocks = candles.get("stocks") if isinstance(candles, dict) else None
    if not isinstance(stocks, dict) or not stocks:
        return [Check("data.candles", G_DATA, "차트 파일을 읽지 못함", FAIL, "candles.json 이 없거나 깨짐",
                      "점수 탭에서 종목을 펼쳐도 차트가 안 보임", HINT_SCORES)]
    tickers = _score_tickers(scores)
    missing = [t for t in tickers if not stocks.get(t)]
    if tickers and len(missing) > MISSING_CANDLES_FAIL * len(tickers):
        return [Check("data.candles", G_DATA, f"차트가 없는 종목이 {len(missing)}개", FAIL,
                      f"점수 {len(tickers)}종목 중 {len(missing)}종목의 차트 없음 (예: {', '.join(missing[:5])})",
                      "여러 종목에서 차트가 안 보임", HINT_SCORES)]
    if missing:
        return [Check("data.candles", G_DATA, f"차트가 없는 종목이 {len(missing)}개", WARN,
                      f"{', '.join(missing[:5])}" + (" 등" if len(missing) > 5 else ""))]
    return [Check("data.candles", G_DATA, "차트 파일", OK, f"{len(stocks)}종목")]


def _gems_count(v) -> int:
    return sum(len(x) for x in v.values() if isinstance(x, list))


def check_gems(gems, prev_metrics, now: dt.datetime):
    """발굴 목록(gems.json)을 시장별로 본다. 반환 (판정 목록, metrics) — metrics 는 시장별 마지막 정상 종목 수."""
    metrics = dict(prev_metrics) if isinstance(prev_metrics, dict) else {}
    if not isinstance(gems, dict) or not gems:
        return [Check("data.gems.file", G_DATA, "발굴 파일을 읽지 못함", FAIL, "gems.json 이 없거나 깨짐",
                      "발굴 탭에 '준비하고 있어요'만 보임", HINT_GEMS.format(mk="kr/us", ko=""))], metrics
    out = [Check("data.gems.file", G_DATA, "발굴 파일", OK, "읽힘")]
    by = gems.get("generated_at_by_market") if isinstance(gems.get("generated_at_by_market"), dict) else {}
    file_gen = parse_iso(gems.get("generated_at"))
    for mk in MARKETS:
        ko, id_, v = MARKET_KO[mk], f"data.gems.{mk}", gems.get(mk)
        prev = metrics.get(f"gems.{mk}.count") if isinstance(metrics.get(f"gems.{mk}.count"), int) else None
        impact = f"발굴 탭 {ko}편에 목록이 안 보임('아직 없어요')"
        hint = HINT_GEMS.format(mk=mk, ko=ko)
        if not isinstance(v, dict):
            what = "비어 있음(null)" if v is None else "모양이 다름"
            out.append(Check(id_, G_DATA, f"발굴 {ko}편 목록이 없음", FAIL,
                             f"gems.json 의 {mk} 가 {what}" + (f" · 파일 생성 {fmt_kst(file_gen)}" if file_gen else "")
                             + (f" · 직전에는 {prev}종목" if prev else ""), impact, hint))
            continue
        n = _gems_count(v)
        if n > 0:
            metrics[f"gems.{mk}.count"] = n
        gen = parse_iso(by.get(mk)) or file_gen
        days = age_hours(gen, now) / 24 if gen else None
        made = f"생성 {fmt_kst(gen)}" if gen else "생성일 기록 없음"
        if days is not None and days > GEMS_AGE_FAIL_D:
            out.append(Check(id_, G_DATA, f"발굴 {ko}편이 {int(days)}일째 그대로", FAIL,
                             f"{made} · 매주 일요일 아침에 새로 만들어져야 함", f"발굴 탭 {ko}편이 지난 목록 그대로", hint))
        elif days is None or days > GEMS_AGE_WARN_D:
            out.append(Check(id_, G_DATA, f"발굴 {ko}편이 {int(days)}일째 그대로" if days is not None else f"발굴 {ko}편 생성일을 알 수 없음",
                             WARN, f"{made} · {n}종목"))
        elif n == 0:
            out.append(Check(id_, G_DATA, f"발굴 {ko}편 후보가 0개", WARN,
                             f"{made} · 조건을 통과한 종목이 없거나 계산이 잘못됐을 수 있음" + (f" · 직전에는 {prev}종목" if prev else "")))
        elif prev and n < 0.5 * prev:
            out.append(Check(id_, G_DATA, f"발굴 {ko}편 후보가 크게 줄었음", WARN, f"{prev} → {n}종목 · {made}"))
        else:
            out.append(Check(id_, G_DATA, f"발굴 {ko}편", OK, f"{n}종목 · {made}"))
    return out, metrics


def check_gems_timing(timing, gems_candles, gems, now: dt.datetime) -> list:
    """발굴 타이밍 점수(gems_timing.json)와 발굴 차트(gems_candles.json). 목록이 없는 시장은 check_gems 가 보고하므로 건너뛴다."""
    impact = "발굴 카드에 매수 타이밍 점수가 안 보이거나 옛 값"
    if not isinstance(timing, dict) or not timing:
        return [Check("data.gems_timing.file", G_DATA, "발굴 타이밍 파일을 읽지 못함", FAIL,
                      "gems_timing.json 이 없거나 깨짐", impact, HINT_TIMING)]
    out = [Check("data.gems_timing.file", G_DATA, "발굴 타이밍 파일", OK, "읽힘"),
           _age_check("data.gems_timing.age", "발굴 타이밍 점수", parse_kst(timing.get("as_of")), now, impact, HINT_TIMING)]
    status = timing.get("status") if isinstance(timing.get("status"), dict) else {}
    counts = timing.get("counts") if isinstance(timing.get("counts"), dict) else {}
    trade = timing.get("trade_date") if isinstance(timing.get("trade_date"), dict) else {}
    session = timing.get("session") if isinstance(timing.get("session"), dict) else {}
    listed_total = 0
    for mk in MARKETS:
        v = gems.get(mk) if isinstance(gems, dict) else None
        if not isinstance(v, dict) or _gems_count(v) == 0:
            continue
        ko, id_, st = MARKET_KO[mk], f"data.gems_timing.{mk}", status.get(mk)
        c = counts.get(mk) if isinstance(counts.get(mk), dict) else {}
        listed, scored = (c.get(k) if isinstance(c.get(k), int) else 0 for k in ("listed", "scored"))
        listed_total += listed
        if st == "carry":
            # carry = 이번 수집이 절반 넘게 실패했거나 거래일이 거꾸로 가서 직전 값을 지킨 것(gems_timing.pick_market).
            # 밤사이 실행에서는 흔하고, 지킨 값의 거래일이 확정 세션과 같으면 최신이다 — 그보다 옛날일 때만 주의.
            td = trade.get(mk)
            conf = (session.get(mk) or {}).get("confirmed") if isinstance(session.get(mk), dict) else None
            if _date(td) and _date(conf) and _date(td) >= _date(conf):
                out.append(Check(id_, G_DATA, f"발굴 {ko}편 타이밍 점수", OK,
                                 f"{scored}/{listed}종목 · 직전 값 유지(carry) — 반영 거래일 {td} 은 최신"))
            else:
                out.append(Check(id_, G_DATA, f"발굴 {ko}편 타이밍 점수가 옛 값 그대로", WARN,
                                 f"상태 carry · 반영 거래일 {td or '알 수 없음'} · 확정 거래일 {conf or '알 수 없음'} · {scored}/{listed}종목"))
        elif st != "ok":
            out.append(Check(id_, G_DATA, f"발굴 {ko}편 타이밍 점수가 비었음", FAIL,
                             f"목록은 {_gems_count(v)}종목인데 타이밍 상태가 {st!r} · {scored}/{listed}종목",
                             f"발굴 탭 {ko}편 카드에 타이밍 점수가 없음", HINT_TIMING))
        elif scored < listed:
            out.append(Check(id_, G_DATA, f"발굴 {ko}편 타이밍 점수가 일부 비었음", WARN, f"{scored}/{listed}종목만 계산됨"))
        else:
            out.append(Check(id_, G_DATA, f"발굴 {ko}편 타이밍 점수", OK, f"{scored}/{listed}종목"))
    stocks = gems_candles.get("stocks") if isinstance(gems_candles, dict) else None
    if not isinstance(stocks, dict):
        out.append(Check("data.gems_candles", G_DATA, "발굴 차트 파일을 읽지 못함", FAIL, "gems_candles.json 이 없거나 깨짐",
                         "발굴 카드를 펼쳐도 차트가 안 보임", HINT_TIMING))
    elif listed_total and len(stocks) < 0.8 * listed_total:
        out.append(Check("data.gems_candles", G_DATA, "발굴 차트가 일부 없음", WARN, f"목록 {listed_total}종목 중 차트 {len(stocks)}종목"))
    else:
        out.append(Check("data.gems_candles", G_DATA, "발굴 차트 파일", OK, f"{len(stocks)}종목"))
    return out


_JSON_REF = re.compile(r"(?<![\w.\\])([A-Za-z0-9_-]+\.json)(?![\w(])")


def discover_data_files(repo_root) -> set:
    """앱 코드(저장소 루트의 index.html · *.js)에 이름이 나오는 .json 파일들. r.json() 같은 호출은 세지 않는다."""
    root, found = Path(repo_root), set()
    for p in [root / "index.html", *sorted(root.glob("*.js"))]:
        try:
            found |= set(_JSON_REF.findall(p.read_text(encoding="utf-8", errors="replace")))
        except OSError:
            continue
    return found


def check_inventory(repo_root) -> list:
    """앱이 쓰는 데이터 파일이 전부 점검 목록(EXPECT_DATA)에 있는지. 새 기능이 점검 없이 들어오는 것을 잡는다."""
    found = discover_data_files(repo_root)
    if not found:
        return [Check("data.inventory", G_DATA, "앱 코드에서 데이터 파일 이름을 찾지 못함", WARN,
                      "index.html · *.js 를 읽지 못했거나 구조가 바뀜")]
    unknown = sorted(found - set(EXPECT_DATA) - IGNORE_JSON)
    if not unknown:
        return [Check("data.inventory", G_DATA, "앱이 쓰는 데이터 파일 목록", OK, f"{len(found - IGNORE_JSON)}개 모두 점검 중")]
    return [Check(f"data.inventory.{f}", G_DATA, f"앱이 쓰는 데이터 파일 {f} 이 점검 목록에 없음", WARN,
                  "앱 코드에는 있는데 자기 점검이 보지 않는 파일",
                  hint="tools/selfcheck.py 의 EXPECT_DATA 에 등록하고 판정을 추가(데이터가 아니면 IGNORE_JSON 에)") for f in unknown]


# ───────────────────────────── 로봇(깃허브 워크플로) ─────────────────────────────
G_ROBOT = "로봇"

# 키는 워크플로 파일 이름. 새 워크플로를 만들면 여기에 등록한다(등록하지 않으면 시험이 실패하고, 점검도 ⚠️ 로 알린다).
#   gap_h: (주의, 문제) — 마지막 성공에서 이만큼(시간) 지나면. 문제 기준이 None 이면 주의까지만.
#          점수 갱신은 05:47 · 19:13 KST 라 정상 간격이 최대 13시간 26분 — 주의 기준은 여유를 둬 16시간.
#   critical: False 면 가장 높아도 ⚠️ (홍보 · 개발용)
#   on_change: 코드가 바뀔 때만 도는 것(간격을 보지 않고 최근 실패만 본다)
#   ontime_kst: 외부 스케줄러(cron-job.org)가 workflow_dispatch 로 정시에 돌리는 시각
#   manual / self: 판정하지 않는다
EXPECT_WORKFLOWS = {
    "daily-scores.yml": {"label": "점수 갱신", "gap_h": (16, 26), "critical": True, "ontime_kst": ("05:47", "19:13"),
                         "impact": "앱 점수가 갱신되지 않거나 일부 시장이 옛 데이터로 남음"},
    "push-alerts.yml": {"label": "푸시 알림", "gap_h": (16, 26), "critical": True,
                        "impact": "점수 변동 알림 · 아침 브리핑이 나가지 않음"},
    "gems-timing.yml": {"label": "발굴 타이밍", "gap_h": (16, 26), "critical": True,
                        "impact": "발굴 카드의 타이밍 점수 · 차트가 갱신되지 않음"},
    "gems-weekly.yml": {"label": "주간 발굴", "gap_h": (8 * 24, 10 * 24), "critical": True,
                        "impact": "발굴 목록이 지난주 것 그대로"},
    "threads-post.yml": {"label": "스레드 예약 글", "gap_h": (16, None), "critical": False,
                         "impact": "예약한 스레드 글이 올라가지 않음(앱에는 영향 없음)"},
    "web-smoke.yml": {"label": "코드 검사", "on_change": True, "critical": False,
                      "impact": "검사에 실패한 코드가 main 에 있음"},
    "gems-tests.yml": {"label": "발굴 시험", "on_change": True, "critical": False,
                       "impact": "시험에 실패한 발굴 코드가 main 에 있음 — 다음 주간 발굴 · 발굴 타이밍이 시험 단계에서 멈춤"},
    "pages-build-deployment": {"label": "웹앱 배포", "on_change": True, "critical": False,
                               "impact": "웹앱(github.io)에 최신 화면이 반영되지 않았을 수 있음"},
    "ios-testflight.yml": {"label": "아이폰 빌드", "manual": True},
    "self-check.yml": {"label": "자기 점검", "self": True},
}
ONTIME_TOLERANCE_MIN = 15
ONTIME_WINDOW_H = 26
_FAILED = ("failure", "timed_out", "startup_failure", "action_required")


def list_workflow_files(repo_root) -> list:
    return sorted(p.name for p in (Path(repo_root) / ".github" / "workflows").glob("*.y*ml"))


def _run_time(r):
    return parse_iso(r.get("created_at")) if isinstance(r, dict) else None


def check_workflows(wf_list, runs_by_file, workflow_files, now: dt.datetime) -> list:
    """wf_list: 깃허브 워크플로 목록(name · path · state). runs_by_file: 파일 이름 → 최근 실행(최신순, main 가지).
    둘 중 하나라도 None 이면 API 를 읽지 못한 것 — 'robot.api' ⚠️ 하나만 낸다(로봇별 직전 판정을 지우지 않는다)."""
    if not isinstance(wf_list, list) or not isinstance(runs_by_file, dict):
        return [Check("robot.api", G_ROBOT, "깃허브 실행 기록을 읽지 못함", WARN,
                      "API 응답이 없거나 한도 초과 — 로봇 항목은 직전 판정을 그대로 둠")]
    out = [Check(f"robot.unregistered.{f}", G_ROBOT, f"점검 목록에 없는 워크플로 {f}", WARN,
                 "저장소에는 있는데 자기 점검이 보지 않는 로봇",
                 hint="tools/selfcheck.py 의 EXPECT_WORKFLOWS 에 등록(예약 실행이면 기대 간격 gap_h 도)")
           for f in sorted(workflow_files or []) if f not in EXPECT_WORKFLOWS]
    states = {w["path"].rsplit("/", 1)[-1]: w.get("state") for w in wf_list
              if isinstance(w, dict) and isinstance(w.get("path"), str)}
    for f, exp in EXPECT_WORKFLOWS.items():
        if exp.get("manual") or exp.get("self"):
            continue
        label, id_ = exp["label"], f"robot.{f}"
        cap = FAIL if exp.get("critical") else WARN
        impact = exp.get("impact", "")
        hint = f"깃허브 Actions 의 '{label}' 실행 기록 확인 — 클로드에게 \"{label} 로봇이 이상해, 원인 찾아서 고쳐 줘\""
        state = states.get(f)
        if state is not None and state != "active":
            out.append(Check(id_, G_ROBOT, f"{label} 로봇이 깃허브에서 꺼져 있음", cap, f"상태 {state}", impact,
                             "깃허브 Actions 에서 해당 워크플로의 'Enable workflow' 를 눌러 다시 켜기"))
            continue
        runs = runs_by_file.get(f)
        if not isinstance(runs, list):
            out.append(Check(id_, G_ROBOT, f"{label} 로봇의 실행 기록을 읽지 못함", WARN, "API 가 이 워크플로의 기록을 주지 않음"))
            continue
        runs = [r for r in runs if isinstance(r, dict)]
        done = [r for r in runs if r.get("status") == "completed" and r.get("conclusion") not in ("skipped", "cancelled", None)
                and _run_time(r)]
        if not done:
            if any(r.get("conclusion") == "skipped" for r in runs):
                out.append(Check(id_, G_ROBOT, f"{label} 로봇이 건너뜀 상태", WARN,
                                 "최근 실행이 전부 건너뜀 — 저장소 변수(GEMS_PAUSED 등)로 멈춰 둔 것으로 보임"))
            elif exp.get("on_change"):
                out.append(Check(id_, G_ROBOT, f"{label} 로봇", OK, "최근 실행 없음(코드가 바뀔 때만 돎)"))
            else:
                out.append(Check(id_, G_ROBOT, f"{label} 로봇의 실행 기록이 없음", WARN, "최근 기록에 끝난 실행이 없음"))
            continue
        streak = next((i for i, r in enumerate(done) if r.get("conclusion") == "success"), len(done))
        last_ok = _run_time(done[streak]) if streak < len(done) else None
        ok_txt = f"마지막 성공 {fmt_kst(last_ok)}" if last_ok else "최근 기록에 성공 없음"
        if streak >= 1:
            first_fail, last_fail = _run_time(done[streak - 1]), _run_time(done[0])
            if streak >= 2:
                out.append(Check(id_, G_ROBOT, f"{label} 로봇이 {streak}회 연속 실패", cap,
                                 f"첫 실패 {fmt_kst(first_fail)} · 마지막 실패 {fmt_kst(last_fail)} · {ok_txt}", impact, hint))
            else:
                out.append(Check(id_, G_ROBOT, f"{label} 로봇이 최근 1회 실패", WARN,
                                 f"실패 {fmt_kst(last_fail)} · {ok_txt} · 다음에도 실패하면 올림", hint=hint))
        elif exp.get("on_change"):
            out.append(Check(id_, G_ROBOT, f"{label} 로봇", OK, ok_txt))
        else:
            gap = age_hours(last_ok, now)
            warn_h, fail_h = exp["gap_h"]
            status = cap if fail_h and gap > fail_h else WARN if gap > warn_h else OK
            if status == OK:
                out.append(Check(id_, G_ROBOT, f"{label} 로봇", OK, f"{ok_txt} ({fmt_span(gap)} 전)"))
            else:
                out.append(Check(id_, G_ROBOT, f"{label} 로봇이 {fmt_span(gap)}째 돌지 않음", status,
                                 f"{ok_txt} · 기준 {fmt_span(warn_h)}", impact, hint))
        if exp.get("ontime_kst"):
            out.append(_ontime_check(f, exp, runs, now))
    return out


def _ontime_check(f, exp, runs, now):
    """외부 스케줄러의 정시 실행이 들어오는지. 끊기면 깃허브 지연 실행(몇 시간 늦음)만 남아 푸시가 늦어진다."""
    slots = [int(s[:2]) * 60 + int(s[3:]) for s in exp["ontime_kst"]]
    n = 0
    for r in runs:
        t = _run_time(r)
        if r.get("event") != "workflow_dispatch" or not t or not 0 <= age_hours(t, now) <= ONTIME_WINDOW_H:
            continue
        k = t.astimezone(KST)
        n += any(abs(k.hour * 60 + k.minute - s) <= ONTIME_TOLERANCE_MIN for s in slots)
    times = " · ".join(exp["ontime_kst"])
    if n:
        return Check(f"robot.{f}.ontime", G_ROBOT, f"{exp['label']} 정시 실행", OK, f"최근 {ONTIME_WINDOW_H}시간에 {n}회 ({times} KST)")
    return Check(f"robot.{f}.ontime", G_ROBOT, f"{exp['label']} 정시 실행이 {ONTIME_WINDOW_H}시간째 없음", WARN,
                 f"{times} KST 에 외부 스케줄러(cron-job.org)가 돌려야 하는데 기록이 없음 — 지금은 깃허브 지연 실행만 도는 중",
                 "아침 브리핑 · 점수 알림이 몇 시간씩 늦어질 수 있음(2026-11 에 실제로 3~10시간 지연)",
                 "cron-job.org 의 실행 기록과 거기 넣은 깃허브 토큰의 만료를 확인")


# ───────────────────────────── 푸시 · 스레드 ─────────────────────────────
G_PUSH, G_THREADS = "푸시", "스레드"
BRIEF_JUDGE_HOUR = 16     # 아침 브리핑 창(평일 08:00~15:30 KST)이 닫힌 뒤에 그날 것을 판정한다


def check_push(push_state, scores, now: dt.datetime):
    """평일 아침 브리핑이 나갔는지. 판정할 수 없는 때(주말 · 16시 전 · 오늘 점수가 없어 휴장 여부를 모름)는 None —
    None 이면 직전 판정을 그대로 둔다(어제 저녁에 본 '안 나감'이 다음 날 아침 알림 때까지 남는다)."""
    k = now.astimezone(KST)
    if k.weekday() >= 5 or k.hour < BRIEF_JUDGE_HOUR:
        return None
    as_of = parse_kst(scores.get("as_of")) if isinstance(scores, dict) else None
    if as_of is None or as_of.date() != k.date():
        return None
    today, day = k.date().isoformat(), f"{k.month}/{k.day}({_WEEKDAY[k.weekday()]})"
    if not isinstance(push_state, dict):
        return [Check("push.brief", G_PUSH, "푸시 기록 파일을 읽지 못함", WARN, "tools/push_state.json 이 없거나 깨짐")]
    brief = push_state.get("brief") if isinstance(push_state.get("brief"), dict) else {}
    if brief.get("kr") == today:
        return [Check("push.brief", G_PUSH, "아침 브리핑", OK, f"{day} 발송 기록 있음")]
    us_closed = bool(scores.get("us_closed")) and scores.get("us_holiday") != "주말"   # 평일의 '주말' 표시는 휴장이 아님(push_alerts 와 같음)
    if scores.get("kr_closed") and us_closed:
        return [Check("push.brief", G_PUSH, "아침 브리핑", OK, f"{day} 두 시장 모두 휴장 — 브리핑 없는 날")]
    return [Check("push.brief", G_PUSH, f"{day} 아침 브리핑이 나가지 않음", FAIL,
                  f"마지막 발송 기록 {brief.get('kr') or '없음'} · 평일 08:30 KST 에 나가야 함(늦어도 15:30)",
                  "푸시를 켠 사용자가 아침 브리핑을 받지 못함",
                  "깃허브 Actions 의 'Push alerts' 그날 실행 로그에서 '[brief] 생략' 사유 확인 — 클로드에게 \"아침 브리핑이 안 나갔어, 원인 찾아 줘\"")]


_THREADS_BAD = {"failed": "게시 실패", "expired": "기한 만료(48시간 넘게 못 올림)", "blocked": "차단(글자 수 · 링크 · 금지 표현)"}
THREADS_OVERDUE_H = 3


def check_threads(queue, now: dt.datetime) -> list:
    """스레드 예약 글 대기열(promo/threads_queue.json). 홍보용이라 가장 높아도 ⚠️."""
    posts = queue.get("posts") if isinstance(queue, dict) else None
    if not isinstance(posts, list):
        return [Check("threads.queue", G_THREADS, "스레드 대기열을 읽지 못함", WARN, "promo/threads_queue.json 이 없거나 깨짐")]
    out, posted, waiting = [], 0, 0
    for p in posts:
        if not isinstance(p, dict) or p.get("id") is None:
            continue
        pid, st = str(p["id"]), p.get("status")
        try:
            due = dt.datetime.fromisoformat(str(p.get("publish_at"))).replace(tzinfo=KST)
        except ValueError:
            due = None
        when = f"예약 {fmt_kst(due)}" if due else "예약 시각 없음"
        if st in _THREADS_BAD:
            out.append(Check(f"threads.post.{pid}", G_THREADS, f"스레드 예약 글 {pid} {_THREADS_BAD[st]}", WARN,
                             f"{when}" + (f" · 오류 {p['error']}" if p.get("error") else ""),
                             hint="promo/threads_queue.json 에서 그 글의 status 를 지우면 다시 올림 — 클로드에게 \"실패한 스레드 글 확인해 줘\""))
        elif st == "posted":
            posted += 1
        elif due and age_hours(due, now) > THREADS_OVERDUE_H:
            out.append(Check(f"threads.post.{pid}", G_THREADS, f"스레드 예약 글 {pid} 이 {fmt_span(age_hours(due, now))} 지나도록 안 올라감",
                             WARN, f"{when} · 상태 {st or '대기'}",
                             hint="깃허브 Actions 의 'Threads promo posts' 실행 기록과 토큰 만료 확인"))
        else:
            waiting += 1
    return out or [Check("threads.queue", G_THREADS, "스레드 예약 글", OK, f"게시 {posted}건 · 대기 {waiting}건")]


# ───────────────────────────── 바깥(사이트 · 스토어 · Supabase · CDN) ─────────────────────────────
G_SITE = "바깥"
SITE = "https://maesuscouter.kr"
WEBAPP_URL = "https://qpt815-afk.github.io/stock-scores/"
PLAY_URL = "https://play.google.com/store/apps/details?id=com.havacompany.maesuscouter&hl=ko&gl=KR"
RAW_BASE = "https://raw.githubusercontent.com/qpt815-afk/stock-scores/main/"    # 앱이 데이터를 받아 가는 주소
APP_NAME = "매수 스카우터"
CERT_WARN_DAYS = 14
USER_AGENT = "Mozilla/5.0 (compatible; maesuscouter-selfcheck/1.0; +https://github.com/qpt815-afk/stock-scores)"


class Resp(NamedTuple):
    status: object     # HTTP 상태 코드. 연결조차 못 했으면 None
    body: bytes
    error: str = ""


def http_fetch(url, method="GET", headers=None, data=None, timeout=20, tries=3, sleep=time.sleep) -> Resp:
    """주소를 한 번 읽는다. 연결 실패와 5xx 는 잠깐 쉬었다 다시 시도하고(2초 · 5초), 4xx 는 그대로 돌려준다."""
    last = Resp(None, b"", "시도하지 않음")
    for i in range(max(1, tries)):
        if i:
            sleep((2, 5, 10)[min(i - 1, 2)])
        req = urllib.request.Request(url, data=data, method=method,
                                     headers={"User-Agent": USER_AGENT, "Cache-Control": "no-cache", **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return Resp(r.status, r.read())
        except urllib.error.HTTPError as e:
            last = Resp(e.code, e.read() or b"", str(e))
            if e.code < 500:
                return last
        except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as e:   # 연결 실패 · 끊긴 본문 · 시간 초과
            last = Resp(None, b"", str(getattr(e, "reason", e)) or type(e).__name__)
    return last


def cert_days_left(host, timeout=10):
    """host 의 TLS 인증서 만료까지 남은 날. 알 수 없으면 None."""
    try:
        with socket.create_connection((host, 443), timeout=timeout) as raw:
            with ssl.create_default_context().wrap_socket(raw, server_hostname=host) as s:
                return int((ssl.cert_time_to_seconds(s.getpeercert()["notAfter"]) - time.time()) // 86400)
    except (OSError, ValueError, KeyError):
        return None


def _text(b: bytes) -> str:
    return b.decode("utf-8", "replace")


def _same(a: bytes, b: bytes) -> bool:
    return a.replace(b"\r\n", b"\n").strip() == b.replace(b"\r\n", b"\n").strip()


def _page(id_, name, resp, impact, hint, must=None) -> Check:
    """우리 사이트의 페이지 하나: 200 이 아니면 🚨(재확인 뒤), 열리는데 있어야 할 글이 없으면 ⚠️."""
    if resp.status != 200:
        why = f"HTTP {resp.status}" if resp.status else f"응답 없음({resp.error})"
        return Check(id_, G_SITE, f"{name} 이(가) 열리지 않음", FAIL, why, impact, hint, confirm=True)
    if must and must not in _text(resp.body):
        return Check(id_, G_SITE, f"{name} 내용이 예상과 다름", WARN, f"열리지만 '{must}' 가 없음 ({len(resp.body)}바이트)", hint=hint)
    return Check(id_, G_SITE, name, OK, f"열림 ({len(resp.body)}바이트)")


def _repo_bytes(repo_root, name):
    try:
        return (Path(repo_root) / name).read_bytes()
    except OSError:
        return None


def _supabase_config(repo_root):
    """Supabase 주소 · 공개 키는 ping.js 한 곳에서만 관리한다(앱이 쓰는 값과 같은 것을 본다)."""
    src = _text(_repo_bytes(repo_root, "ping.js") or b"")
    url = re.search(r'SUPABASE_URL:\s*"(https://[^"]+)"', src)
    key = re.search(r'SUPABASE_KEY:\s*"([^"]+)"', src)
    return (url.group(1).rstrip("/"), key.group(1)) if url and key else None


def check_sites(fetch, repo_root) -> list:
    hint_site = "maesuscouter-site 저장소의 배포 상태와 도메인 연결 확인 — 클로드에게 \"사이트가 안 열려, 확인해 줘\""
    out = [
        _page("site.home", "첫 화면(maesuscouter.kr)", fetch(SITE + "/"), "홍보 링크로 들어온 사람이 빈 화면을 봄", hint_site, "매수"),
        _page("site.web", "앱 안내 페이지(/web/)", fetch(SITE + "/web/"), "웹 → 앱 안내가 끊김", hint_site, APP_NAME),
        _page("site.shortlink", "짧은 링크(/ytc)", fetch(SITE + "/ytc"), "쇼츠 · 블로그의 짧은 링크가 끊김", hint_site),
        _page("site.appads", "app-ads.txt", fetch(SITE + "/app-ads.txt"), "AdMob 광고 게재가 제한될 수 있음", hint_site, "google.com, pub-"),
    ]

    r = fetch(SITE + "/privacy.html")
    c = _page("site.privacy", "개인정보처리방침", r, "Play 정책상 이 주소가 항상 열려야 함", hint_site)
    mine = _repo_bytes(repo_root, "privacy.html")
    if c.status == OK and mine is not None and not _same(r.body, mine):
        c = Check("site.privacy", G_SITE, "사이트의 개인정보처리방침이 저장소 판과 다름", WARN,
                  f"사이트 {len(r.body)}바이트 · 저장소 {len(mine)}바이트 — 한쪽만 고쳐졌을 수 있음(2026-10-14 에 실제 발생)",
                  hint="두 저장소(stock-scores · maesuscouter-site)의 privacy.html 을 같은 판으로 맞추기")
    out.append(c)

    r = fetch(WEBAPP_URL)
    c = _page("site.webapp", "웹앱(github.io)", r, "앱 없이 웹으로 보는 사람이 화면을 못 봄",
              "깃허브 Pages 배포(pages-build-deployment) 실행 기록 확인")
    mine = _repo_bytes(repo_root, "index.html")
    if c.status == OK and mine is not None and not _same(r.body, mine):
        c = Check("site.webapp", G_SITE, "웹앱 화면이 저장소와 다름", WARN,
                  f"웹앱 {len(r.body)}바이트 · 저장소 {len(mine)}바이트 — 방금 바꿨다면 배포 중일 수 있음",
                  hint="계속 다르면 깃허브 Pages 배포 실행 기록 확인")
    out.append(c)

    r = fetch(PLAY_URL)
    if r.status == 404:
        out.append(Check("site.play", G_SITE, "플레이스토어 등록 페이지가 없음", FAIL, "HTTP 404",
                         "앱이 스토어에서 내려갔을 수 있음 — 새 설치 불가",
                         "Play Console 의 앱 상태와 구글이 보낸 정책 메일 확인", confirm=True))
    elif r.status != 200:
        out.append(Check("site.play", G_SITE, "플레이스토어 페이지를 확인하지 못함", WARN,
                         (f"HTTP {r.status}" if r.status else f"응답 없음({r.error})") + " — 자동 접속 차단일 수 있음"))
    elif APP_NAME not in _text(r.body):
        out.append(Check("site.play", G_SITE, "플레이스토어 페이지 내용이 예상과 다름", WARN, f"열리지만 '{APP_NAME}' 가 없음"))
    else:
        out.append(Check("site.play", G_SITE, "플레이스토어 등록 페이지", OK, "열림"))

    cfg = _supabase_config(repo_root)
    if not cfg:
        out.append(Check("site.supabase", G_SITE, "Supabase 주소를 찾지 못함", WARN, "ping.js 에서 SUPABASE_URL · SUPABASE_KEY 를 읽지 못함"))
    else:
        # push-alerts.yml 의 '깨우기'와 같은 요청: 토큰을 일부러 틀리게 보내 403 이 오면 프로젝트가 살아 있는 것
        r = fetch(cfg[0] + "/rest/v1/rpc/ms_weekly", method="POST", data=b'{"stats_token":"selfcheck"}',
                  headers={"apikey": cfg[1], "Content-Type": "application/json"})
        impact = "앱 사용 신호(핑)가 쌓이지 않아 주간 리포트 숫자가 비게 됨(2026-09~10 에 4주간 실제 발생)"
        if r.status is None:
            out.append(Check("site.supabase", G_SITE, "Supabase 가 응답하지 않음", FAIL, f"응답 없음({r.error}) — 일시중지됐을 수 있음",
                             impact, "Supabase 대시보드에서 프로젝트 상태를 확인하고 일시중지면 Restore", confirm=True))
        elif r.status == 404:
            out.append(Check("site.supabase", G_SITE, "Supabase 에 집계 함수가 없음", FAIL, "ms_weekly → HTTP 404",
                             impact, "supabase_measure_patch.sql 이 적용돼 있는지 확인", confirm=True))
        elif r.status >= 500:
            out.append(Check("site.supabase", G_SITE, "Supabase 서버 오류", WARN, f"HTTP {r.status}"))
        else:
            out.append(Check("site.supabase", G_SITE, "Supabase", OK, f"응답함(HTTP {r.status} · 403 이면 정상)"))
    return out


def check_cdn(fetch) -> list:
    """앱이 실제로 받아 가는 주소(raw.githubusercontent)에서 데이터 파일이 열리고 JSON 으로 읽히는지."""
    out = []
    for f in EXPECT_DATA:
        r = fetch(f"{RAW_BASE}{f}?t={int(time.time())}")
        problem = None
        if r.status != 200:
            problem = f"HTTP {r.status}" if r.status else f"응답 없음({r.error})"
        else:
            try:
                json.loads(r.body)
            except ValueError:
                problem = f"JSON 으로 읽히지 않음({len(r.body)}바이트)"
        if problem:
            out.append(Check(f"cdn.{f}", G_SITE, f"앱이 받는 주소에서 {f} 을(를) 읽지 못함", FAIL, problem,
                             "앱이 이 데이터를 받지 못해 해당 화면이 비거나 옛 값으로 보임",
                             "깃허브 상태(githubstatus.com)와 저장소 공개 설정 확인", confirm=True))
    return out or [Check("cdn", G_SITE, "앱이 받는 데이터 주소", OK, f"{len(EXPECT_DATA)}개 파일 모두 열리고 읽힘")]


def check_cert(days_left) -> list:
    if days_left is None:
        return []
    if days_left < CERT_WARN_DAYS:
        return [Check("site.cert", G_SITE, f"maesuscouter.kr 인증서가 {days_left}일 뒤 만료", WARN,
                      "보통 자동 갱신되지만 이 시점까지 안 됐으면 확인 필요", hint="도메인 · 호스팅의 인증서 자동 갱신 상태 확인")]
    return [Check("site.cert", G_SITE, "maesuscouter.kr 인증서", OK, f"만료까지 {days_left}일")]


# ───────────────────────────── 실행 ─────────────────────────────
G_SELF = "점검"
DEFAULT_REPO = "qpt815-afk/stock-scores"
RUNS_PER_WORKFLOW = 40     # 점수 갱신(하루 4회) 열흘치 · 스레드(하루 약 10회) 나흘치


def run_safely(checks, scopes, name, scope_list, fn, *args):
    """점검 하나를 돌려 checks · scopes 에 더한다. 예외는 ⚠️ 로 바꾸고(전체가 멈추지 않게), 그 범위는 '판정 안 함'으로 둔다.
    fn 이 None 을 돌려주면 판정 보류(범위를 더하지 않는다)."""
    try:
        got = fn(*args)
    except Exception as e:  # noqa: BLE001 — 어떤 오류든 보고서에 남기고 계속 간다
        checks.append(Check(f"selfcheck.internal.{name}", G_SELF, f"점검 코드 오류({name})", WARN, f"{type(e).__name__}: {e}",
                            hint="tools/selfcheck.py 의 해당 판정을 고쳐야 함 — 클로드에게 \"자기 점검 코드에 오류가 났어\""))
        return None
    if got is None:
        return None
    checks.extend(got)
    scopes.extend(scope_list)
    return got


def _load_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def load_workflow_runs(repo, token, fetch):
    """깃허브 API 에서 워크플로 목록과 워크플로별 최근 실행(main 가지)을 읽는다. 목록을 못 읽으면 (None, None)."""
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    if token:
        headers["Authorization"] = f"Bearer {token}"

    def get(path):
        r = fetch(f"https://api.github.com/repos/{repo}{path}", headers=headers)
        try:
            return json.loads(r.body) if r.status == 200 else None
        except ValueError:
            return None

    listed = get("/actions/workflows?per_page=100")
    wf = listed.get("workflows") if isinstance(listed, dict) else None
    if not isinstance(wf, list):
        return None, None
    runs = {}
    for w in wf:
        if not isinstance(w, dict) or not isinstance(w.get("path"), str):
            continue
        f = w["path"].rsplit("/", 1)[-1]
        exp = EXPECT_WORKFLOWS.get(f)
        if not exp or exp.get("manual") or exp.get("self"):
            continue
        got = get(f"/actions/workflows/{w.get('id')}/runs?per_page={RUNS_PER_WORKFLOW}&branch=main")
        if isinstance(got, dict) and isinstance(got.get("workflow_runs"), list):
            runs[f] = got["workflow_runs"]
    return wf, runs


def run_all(root, prev, now: dt.datetime, network=True, repo=DEFAULT_REPO, token="", fetch=http_fetch, cert=cert_days_left) -> dict:
    """모든 점검을 돌려 새 상태(JSON v1)를 만든다. network=False 면 저장소 파일만 본다(로봇 · 바깥은 직전 판정 유지)."""
    root = Path(root)
    data = {name: _load_json(root / name) for name in EXPECT_DATA}
    scores, gems = data["scores.json"], data["gems.json"]
    prev_metrics = prev.get("metrics") if isinstance(prev, dict) and isinstance(prev.get("metrics"), dict) else {}
    checks, scopes, box = [], ["selfcheck.internal."], {"metrics": dict(prev_metrics)}

    def gems_step():
        got, box["metrics"] = check_gems(gems, prev_metrics, now)
        return got

    def robots_step():
        wf, runs = load_workflow_runs(repo, token, fetch)
        return check_workflows(wf, runs, list_workflow_files(root), now)

    run_safely(checks, scopes, "scores", ["data.scores."], check_scores, scores, now)
    run_safely(checks, scopes, "candles", ["data.candles"], check_candles, data["candles.json"], scores)
    run_safely(checks, scopes, "gems", ["data.gems."], gems_step)
    run_safely(checks, scopes, "gems_timing", ["data.gems_timing.", "data.gems_candles"], check_gems_timing,
               data["gems_timing.json"], data["gems_candles.json"], gems, now)
    run_safely(checks, scopes, "inventory", ["data.inventory"], check_inventory, root)
    run_safely(checks, scopes, "push", ["push."], check_push, _load_json(root / "tools" / "push_state.json"), scores, now)
    run_safely(checks, scopes, "threads", ["threads."], check_threads, _load_json(root / "promo" / "threads_queue.json"), now)
    if network:
        got = run_safely(checks, scopes, "robots", [], robots_step)
        if got is not None:      # API 를 못 읽었으면 'robot.api' 만 판정한 것 — 로봇별 직전 판정은 그대로 둔다
            scopes.append("robot.api" if [c.id for c in got] == ["robot.api"] else "robot.")
        run_safely(checks, scopes, "sites", ["site."], lambda: check_sites(fetch, root) + check_cert(cert("maesuscouter.kr")))
        run_safely(checks, scopes, "cdn", ["cdn"], check_cdn, fetch)
    return merge_state(prev, checks, scopes, now, box["metrics"])


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):       # 콘솔이 cp949 여도 한글 · 이모지에서 죽지 않게
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(prog="selfcheck", description="매수스카우터 자기 점검 — 데이터 · 로봇 · 바깥 주소를 검사해 보고서를 쓴다")
    ap.add_argument("--repo", default=str(Path(__file__).resolve().parents[1]), help="저장소 폴더(기본: 이 파일의 저장소)")
    ap.add_argument("--prev", help="직전 결과 selfcheck.json — '처음 관측'과 '해결됨'을 잇는 데 쓴다")
    ap.add_argument("--out", help="selfcheck.json · selfcheck.md 를 쓸 폴더")
    ap.add_argument("--now", help="기준 시각(ISO 8601) — 시험용")
    ap.add_argument("--no-network", action="store_true", help="저장소 파일만 본다(로봇 · 바깥 주소 생략)")
    ap.add_argument("--github-repo", default=os.environ.get("GITHUB_REPOSITORY") or DEFAULT_REPO, help="owner/name")
    args = ap.parse_args(argv)
    now = parse_iso(args.now) if args.now else dt.datetime.now(UTC)
    if now is None:
        ap.error("--now 는 ISO 8601 시각이어야 합니다(예: 2026-12-23T13:40:00+00:00)")

    prev = _load_json(args.prev) if args.prev else {}
    state = run_all(args.repo, prev, now, network=not args.no_network, repo=args.github_repo,
                    token=os.environ.get("GITHUB_TOKEN", ""))
    report = render_markdown(state)
    if args.out:
        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        (out / "selfcheck.json").write_text(json.dumps(state, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        (out / "selfcheck.md").write_text(report, encoding="utf-8")
    print(report)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        try:
            with open(summary, "a", encoding="utf-8") as fp:
                fp.write(report)
        except OSError:
            pass
    return 0     # 문제를 찾아도 0 — 알림은 결과 파일을 읽는 쪽이 한다. 0 이 아닌 종료는 이 스크립트가 죽었다는 뜻


if __name__ == "__main__":
    sys.exit(main())
