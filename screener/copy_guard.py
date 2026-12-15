# -*- coding: utf-8 -*-
"""공개 출력물(gems.json·report.html·app_preview.html) 문구·필드 검사 — '성과 표시 금지' 원칙.

서비스의 성과(목록에 든 뒤의 수익률, 적중률·승률, 백테스트 결과, 지수 대비 초과수익 등)는
어디에도 싣지 않는다. 종목 자체의 사실 지표(1년 주가 변동, 고점 대비 하락폭 등)는 싣되
'수익률'이라는 말을 쓰지 않는다. 원칙 문서: 기획 폴더 활성화_20261210/성과표시/원칙_성과표시금지.md

금칙어는 저장소 문구 검사기(tools/dev/lint_words.json, WS7 R0-01b)의 performance·solicit·hype·ai
분류를 그대로 옮겼다. 그 파일이 main 에 들어오면 이 목록을 그쪽으로 바꾼다(정본은 하나여야 한다).
다른 점: '수익성'(회계 용어)과 '불확실'은 금칙어가 아니다.

쓰는 곳
- screener/tests: 고정 입력으로 만든 출력물을 검사한다(데이터 없이 CI 에서 돈다).
- run.py: 실제 실행 결과를 쓴 뒤 검사하고, 걸리면 실패로 끝내 주간 워크플로가 gems.json 을 커밋하지 않게 한다.
"""
import json
import re

# 한글 단어는 부분 문자열로 찾는다. ASCII 단어는 앞뒤가 영숫자가 아닐 때만(파수AI 같은 회사 이름은 따로 뺀다).
BANNED_WORDS = {
    "performance": ["수익률", "수익", "적중", "승률", "보장", "확실", "백테스트", "성과", "트랙 레코드", "트랙레코드",
                    "무위험", "초과수익", "backtest", "outperform", "win rate", "hit rate", "CAGR"],
    "solicit": ["추천", "매수하세요", "매도하세요", "사세요", "파세요", "강력 매수", "강력매수", "목표가", "무조건", "필승"],
    "hype": ["급등", "급락", "폭등", "폭락", "대박", "1위", "최고", "최상", "독보적", "No.1"],
    "ai": ["AI", "인공지능", "에이아이"],
}
# 금칙어 바로 뒤·앞 글자가 이것이면 다른 낱말이다: 수익성(profitability), 불확실(uncertain).
NOT_BEFORE = {"수익": ("성",)}
NOT_AFTER = {"확실": ("불",)}

# gems.json 의 키(중첩 포함)에 성과 성격의 이름이 있으면 안 된다. ret_1y·A_MAX_1Y_RETURN 같은 이름도 막는다.
BANNED_KEY = re.compile(
    r"(?i)(?:^|_)(?:ret|rets|return|returns|perf|performance|backtest|bt|excess|alpha|hit|hits|hitrate|"
    r"winrate|win|wins|cagr|gain|gains|profit_since|since_pick|track_record)(?:_|$|\d)")

# 종목 이름처럼 데이터 제공처에서 온 고유명사 값은 문구가 아니라서 검사하지 않는다.
PROPER_KEYS = {"name", "ticker", "code", "exchange", "sector"}


def _ascii_word(w):
    return w[:1].isascii() and w[:1].isalnum() and w[-1:].isascii() and w[-1:].isalnum()


def find_words(text):
    """text 에서 금칙어를 찾는다. 반환: [(분류, 단어, 앞뒤 문맥)]."""
    hits = []
    for cat, words in BANNED_WORDS.items():
        for w in words:
            pat = (r"(?<![A-Za-z0-9])" + re.escape(w) + r"(?![A-Za-z0-9])") if _ascii_word(w) else re.escape(w)
            for m in re.finditer(pat, text):
                nxt, prv = text[m.end():m.end() + 1], text[m.start() - 1:m.start()] if m.start() else ""
                if nxt and nxt in NOT_BEFORE.get(w, ()):
                    continue
                if prv and prv in NOT_AFTER.get(w, ()):
                    continue
                ctx = text[max(0, m.start() - 20):m.end() + 20].replace("\n", " ")
                hits.append((cat, w, ctx))
    return hits


def _walk(obj, path=""):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield ("key", f"{path}.{k}" if path else str(k), str(k))
            if k in PROPER_KEYS:
                continue
            yield from _walk(v, f"{path}.{k}" if path else str(k))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from _walk(v, f"{path}[{i}]")
    elif isinstance(obj, str):
        yield ("str", path, obj)


def proper_names(result):
    """결과에 든 종목 이름·코드 등(검사에서 뺄 고유명사)."""
    names = set()
    for kind, _, v in _walk_all(result):
        if kind == "proper" and v:
            names.add(v)
    return names


def _walk_all(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in PROPER_KEYS and isinstance(v, str):
                yield ("proper", k, v)
            else:
                yield from _walk_all(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk_all(v)


def check_result(result):
    """gems.json 으로 쓸 dict 를 검사한다. 반환: 위반 설명 문자열 목록(빈 목록이면 통과)."""
    out = []
    for kind, path, v in _walk(result):
        if kind == "key":
            if BANNED_KEY.search(v):
                out.append(f"성과 성격의 필드 이름: {path}")
        else:
            for cat, w, ctx in find_words(v):
                out.append(f"금칙어 '{w}'({cat}) at {path}: …{ctx}…")
    return out


def check_html(html, exempt=()):
    """HTML 문서 전체(텍스트·내장 데이터·스크립트)를 검사한다. exempt 의 고유명사는 먼저 지운다."""
    text = html
    for n in sorted(exempt, key=len, reverse=True):
        text = text.replace(n, " ").replace(json.dumps(n, ensure_ascii=False)[1:-1], " ")
    return [f"금칙어 '{w}'({cat}): …{ctx}…" for cat, w, ctx in find_words(text)]


def check_outputs(result, html_paths):
    """run.py 에서 실제 출력물을 검사한다. 반환: 위반 목록."""
    from pathlib import Path
    errs = [f"gems.json: {e}" for e in check_result(result)]
    names = proper_names(result)
    for p in html_paths:
        p = Path(p)
        if p.exists():
            errs += [f"{p.name}: {e}" for e in check_html(p.read_text(encoding="utf-8"), names)]
    return errs
