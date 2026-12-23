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

import datetime as dt
from dataclasses import dataclass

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
