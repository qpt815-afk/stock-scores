#!/usr/bin/env python3
"""lint_copy — 사용자에게 보일 수 있는 문구에서 금칙어를 찾는다.

  python tools/dev/lint_copy.py                                    # repo 프로필 기본 대상(저장소 루트 기준)
  python tools/dev/lint_copy.py tools/push_alerts.py                # 파일 지정(형식은 확장자로)
  python tools/dev/lint_copy.py --profile store --lines 4-32 문안.md
  python tools/dev/lint_copy.py --text "검사할 문장"
  python tools/dev/lint_copy.py --list-words

- 금칙어·대칭 쌍·필수 고지·프로필의 정본은 같은 폴더의 lint_words.json, 예외는 lint_allow.json 하나다.
- 사용자에게 보일 수 있는 문자열만 본다.
    JS        문자열과 템플릿 리터럴의 문자 부분, ${ } 안의 식(주석·정규식 리터럴 제외)
    Python    문자열 상수(f-string 조각 포함). 독스트링과 print·add_argument·ArgumentParser 호출 안은 제외
    HTML      <script>·<style> 밖 텍스트, title·alt·aria-label·placeholder·content·value·label 속성,
              src 없는 인라인 스크립트(첫 400자에 React 라이선스 표시가 있으면 통째로 제외), ld+json
    JSON      문자열 값(키 제외)
    Markdown  --lines 범위의 줄(store 프로필은 # 제목 줄 제외) · 그 밖의 확장자는 텍스트 줄
- 다른 도구는 check_text(text, profile="repo", mask=(), file="<text>") 를 쓴다(푸시 재생의 E_LINT 등).
- 표준 라이브러리만 쓴다. 파일은 읽기만 하고 --json 은 저장소 밖에만 쓴다.
종료 코드: 0 오류 없음(경고만 있어도 0) · 1 오류 1개 이상(또는 --strict 의 안 쓰인 허용) · 2 설정·사용법·해석 오류.
"""
from __future__ import annotations

import argparse
import ast
import bisect
import json
import re
import sys
import unicodedata
import warnings
from html.parser import HTMLParser
from pathlib import Path
from typing import NamedTuple

DEV_DIR = Path(__file__).resolve().parent
REPO_ROOT = DEV_DIR.parents[1]
WORDS_PATH = DEV_DIR / "lint_words.json"
ALLOW_PATH = DEV_DIR / "lint_allow.json"

MASK_TOKEN = "〈종목〉"
REACT_MARK = "@license React"
REACT_SCAN = 400
CONTEXT_CHARS = 15
SEVERITIES = ("error", "warn")
SEVERITY_TAG = {"error": "오류", "warn": "경고"}
KIND_BY_SUFFIX = {".html": "html", ".htm": "html", ".js": "js", ".mjs": "js", ".py": "py", ".json": "json",
                  ".md": "md"}
HTML_TEXT_ATTRS = ("title", "alt", "aria-label", "placeholder", "content", "value", "label")
JS_SCRIPT_TYPES = frozenset({"", "text/javascript", "application/javascript", "module", "text/ecmascript",
                             "application/ecmascript", "application/x-javascript"})
JSON_SCRIPT_TYPES = frozenset({"application/ld+json"})
JS_REGEX_KEYWORDS = frozenset({"return", "typeof", "instanceof", "in", "of", "new", "delete", "void", "throw",
                               "case", "do", "else", "yield", "await"})
PY_SKIP_CALLS = frozenset({"print", "add_argument", "ArgumentParser"})
HEADING_RE = re.compile(r" {0,3}#")
LINES_RE = re.compile(r"\s*([0-9]+)\s*(?:-\s*([0-9]+)\s*)?")
TEXT_FILE = "<text>"


class LintError(Exception):
    """설정·사용법·해석 오류(exit 2)."""


class ParseFailure(LintError):
    """닫히지 않은 문자열·주석·정규식, 구문 오류. line 은 원문 기준 줄 번호."""

    def __init__(self, line: int, why: str = ""):
        super().__init__(why)
        self.line = line
        self.why = why


class Segment(NamedTuple):
    """사용자에게 보일 수 있는 문자열 조각. breaks 는 원문 줄이 바뀌는 지점(해독된 글자 위치)."""
    text: str
    line: int
    breaks: tuple = ()

    def line_at(self, i: int) -> int:
        return self.line + bisect.bisect_right(self.breaks, i)


class Hit(NamedTuple):
    file: str
    line: int
    word: str
    category: str
    severity: str
    context: str
    allowed_by: str | None = None


class Profile(NamedTuple):
    name: str
    labels: dict             # {범주: 라벨}
    matchers: tuple          # ((단어, 범주, 심각도, 정규식), ...)
    symmetry: tuple          # ((A, B), ...) — 대칭 검사를 끈 프로필은 ()
    required: tuple          # ((이름, 정규식), ...)
    skip_headings: bool
    targets: tuple


class FileScan(NamedTuple):
    file: str                # 표시 이름: 저장소 안이면 루트 기준 상대 경로, 밖이면 파일 이름
    path: str
    kind: str
    segments: int
    hits: list               # [Hit] — 허용 목록이 맞으면 allowed_by 가 채워진다
    symmetry: list           # [((A, B), (A 횟수, B 횟수))] — 한쪽만 나온 쌍(경고)
    text: str                # 조각을 줄바꿈으로 이은 것(필수 고지 검사용)
    allow_applied: bool


def _setup_stdout() -> None:
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def _nl_breaks(text: str) -> tuple:
    return tuple(m.end() for m in re.finditer("\n", text))


def _within(p, root) -> bool:
    try:
        Path(p).resolve().relative_to(Path(root).resolve())
        return True
    except ValueError:
        return False


# ─────────────────────────── 단어표 · 허용 목록 ───────────────────────────
_WORDS: dict = {}
_PROFILES: dict = {}


def _read_json(path: Path, what: str):
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        raise LintError(f"{what} 파일 없음: {path.as_posix()}") from None
    except OSError as e:
        raise LintError(f"{what} 파일을 읽지 못함: {path.as_posix()} — {e}") from None
    try:
        return json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError) as e:
        raise LintError(f"{what} 파일을 해석하지 못함: {path.as_posix()} — {e}") from None


def _check_words(d, where: str) -> None:
    def bad(why):
        raise LintError(f"금칙어 정본 형식 오류({where}): {why}")

    if not isinstance(d, dict) or d.get("v") != 1:
        bad("v 는 1 이어야 한다")
    cats = d.get("categories")
    if not isinstance(cats, dict) or not cats:
        bad("categories 가 비었음")
    for name, c in cats.items():
        ws = c.get("words") if isinstance(c, dict) else None
        if not isinstance(ws, list) or not ws or not all(isinstance(w, str) and w.strip() for w in ws):
            bad(f"범주 {name} 의 words")
        if c.get("severity", "error") not in SEVERITIES:
            bad(f"범주 {name} 의 severity")
    req = d.get("required") or {}
    if not isinstance(req, dict):
        bad("required")
    for name, r in req.items():
        try:
            re.compile(r["regex"])
        except (TypeError, KeyError, re.error) as e:
            bad(f"필수 고지 {name} 의 regex — {e}")
    sym = d.get("symmetry") or []
    if not isinstance(sym, list) or not all(isinstance(x, list) and len(x) == 2
                                            and all(isinstance(w, str) and w for w in x) for x in sym):
        bad("symmetry")
    exc = d.get("exceptions") or {}
    if not isinstance(exc, dict):
        bad("exceptions")
    for w, e in exc.items():
        if not isinstance(e, dict) or not all(isinstance(x, str) and x for x in e.get("not_after") or []):
            bad(f"exceptions.{w}")
    profs = d.get("profiles")
    if not isinstance(profs, dict) or not profs:
        bad("profiles 가 비었음")
    for name, pr in profs.items():
        if not isinstance(pr, dict):
            bad(f"프로필 {name}")
        for c in pr.get("categories") or []:
            if c not in cats:
                bad(f"프로필 {name} 의 범주 {c!r} 가 없음")
        for r in pr.get("required") or []:
            if r not in req:
                bad(f"프로필 {name} 의 필수 고지 {r!r} 가 없음")
        if not all(isinstance(t, str) and t for t in pr.get("targets") or []):
            bad(f"프로필 {name} 의 targets")


def load_words(path=None) -> dict:
    """lint_words.json(v1). 돌려주는 dict 는 고치지 않는다(캐시를 같이 쓴다)."""
    p = Path(path) if path else WORDS_PATH
    try:
        st = p.stat()
    except OSError:
        raise LintError(f"금칙어 정본 파일 없음: {p.as_posix()}") from None
    key = (str(p.resolve()), st.st_mtime_ns, st.st_size)
    if key not in _WORDS:
        d = _read_json(p, "금칙어 정본")
        _check_words(d, p.as_posix())
        _WORDS[key] = d
    return _WORDS[key]


def load_allow(path=None) -> list:
    """lint_allow.json(v1) → [{id, file, words, context, reason, until, added}]."""
    p = Path(path) if path else ALLOW_PATH
    d = _read_json(p, "허용 목록")
    if not isinstance(d, dict) or d.get("v") != 1 or not isinstance(d.get("entries"), list):
        raise LintError(f"허용 목록 형식 오류({p.as_posix()}): v 는 1, entries 는 목록")
    out, seen = [], set()
    for e in d["entries"]:
        ok = (isinstance(e, dict) and isinstance(e.get("id"), str) and e["id"] and isinstance(e.get("file"), str)
              and e["file"] and isinstance(e.get("words"), list) and e["words"]
              and all(isinstance(w, str) and w for w in e["words"])
              and isinstance(e.get("context"), str) and e["context"])
        if not ok:
            raise LintError(f"허용 목록 형식 오류({p.as_posix()}): 항목 {e!r:.80}")
        if e["id"] in seen:
            raise LintError(f"허용 목록 형식 오류({p.as_posix()}): id 가 겹침 {e['id']}")
        seen.add(e["id"])
        out.append({"id": e["id"], "file": e["file"], "words": tuple(e["words"]), "context": e["context"],
                    "reason": e.get("reason", ""), "until": e.get("until", ""), "added": e.get("added", "")})
    return out


def word_regex(word: str, not_after=()):
    """한글·기호 단어는 부분 문자열. ASCII 영숫자로 시작·끝나면 그쪽에 ASCII 단어 경계를 붙인다."""
    rx = re.escape(word)
    if word[0].isascii() and word[0].isalnum():
        rx = r"(?<![A-Za-z0-9_])" + rx
    if word[-1].isascii() and word[-1].isalnum():
        rx += r"(?![A-Za-z0-9_])"
    for x in not_after:
        rx = "(?<!" + re.escape(x) + ")" + rx
    return re.compile(rx)


def get_profile(name: str = "repo", words: dict | None = None) -> Profile:
    d = words if words is not None else load_words()
    cached = _PROFILES.get((id(d), name))
    if cached is not None and cached[0] is d:
        return cached[1]
    profs = d["profiles"]
    if name not in profs:
        raise LintError(f"프로필 없음: {name} (있는 것: {', '.join(profs)})")
    pr = profs[name]
    exc = d.get("exceptions") or {}
    labels, matchers = {}, []
    for cat in pr.get("categories") or []:
        c = d["categories"][cat]
        labels[cat] = c.get("label", cat)
        for w in c["words"]:
            matchers.append((w, cat, c.get("severity", "error"), word_regex(w, (exc.get(w) or {}).get("not_after") or ())))
    sym = tuple(tuple(x) for x in d.get("symmetry") or []) if pr.get("symmetry") else ()
    req = tuple((r, re.compile(d["required"][r]["regex"])) for r in pr.get("required") or [])
    prof = Profile(name, labels, tuple(matchers), sym, req, bool(pr.get("markdown_skip_headings")),
                   tuple(pr.get("targets") or ()))
    _PROFILES[(id(d), name)] = (d, prof)
    return prof


def profile_words(name: str = "repo") -> list:
    return [m[0] for m in get_profile(name).matchers]


# ─────────────────────────── 적중 ───────────────────────────
def apply_mask(text: str, mask=()) -> str:
    """mask 의 문자열(종목명 등)을 〈종목〉 으로 바꾼다(긴 것부터)."""
    if isinstance(mask, str):
        mask = (mask,)
    names = {m for m in (mask or ()) if isinstance(m, str) and m.strip()}
    for m in sorted(names, key=lambda x: (-len(x), x)):
        text = text.replace(m, MASK_TOKEN)
    return text


def _hits(segments, prof: Profile, file: str) -> list:
    """[(Hit, 조각 원문)]. 같은 조각에서 겹치는 적중은 가장 긴 단어 하나만 센다."""
    out = []
    for seg in segments:
        text = seg.text
        found = []
        for word, cat, sev, rx in prof.matchers:
            for m in rx.finditer(text):
                found.append((m.start(), m.end(), word, cat, sev))
        if not found:
            continue
        found.sort(key=lambda f: (f[0] - f[1], f[0]))
        chosen = []
        for f in found:
            if all(f[1] <= c[0] or f[0] >= c[1] for c in chosen):
                chosen.append(f)
        for s, e, word, cat, sev in sorted(chosen):
            ctx = " ".join((text[max(0, s - CONTEXT_CHARS):s] + text[s:e] + text[e:e + CONTEXT_CHARS]).split())
            out.append((Hit(file, seg.line_at(s), word, cat, sev, ctx), text))
    return out


def segment_hits(segments, profile="repo", file: str = TEXT_FILE) -> list:
    """조각 목록의 적중(허용 목록 미적용)."""
    prof = profile if isinstance(profile, Profile) else get_profile(profile)
    return [h for h, _ in _hits(segments, prof, file)]


def check_text(text, profile="repo", mask=(), file=TEXT_FILE) -> list:
    """문장 하나를 검사한다(허용 목록 미적용) → [Hit]. mask 의 문자열은 먼저 〈종목〉 으로 가린다."""
    prof = profile if isinstance(profile, Profile) else get_profile(profile)
    t = apply_mask(str(text), mask)
    return [h for h, _ in _hits([Segment(t, 1, _nl_breaks(t))], prof, file)]


# ─────────────────────────── 추출: 줄 단위 ───────────────────────────
def _line_segments(src: str, lines, skip_headings: bool) -> list:
    out = []
    for no, ln in enumerate(src.split("\n"), 1):
        if lines and not (lines[0] <= no <= lines[1]):
            continue
        if skip_headings and HEADING_RE.match(ln):
            continue
        if ln.strip():
            out.append(Segment(ln, no))
    return out


def segments_md(src: str, lines=None, skip_headings: bool = False) -> list:
    return _line_segments(src, lines, skip_headings)


def segments_txt(src: str, lines=None) -> list:
    return _line_segments(src, lines, False)


# ─────────────────────────── 추출: Python ───────────────────────────
def segments_py(src: str) -> list:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(src)
    except SyntaxError as e:
        raise ParseFailure(e.lineno or 1, f"파이썬 구문 오류 — {e.msg}") from None
    skip = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) \
                    and isinstance(body[0].value.value, str):
                skip.add(id(body[0].value))
        elif isinstance(node, ast.Call):
            f = node.func
            name = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else None
            if name in PY_SKIP_CALLS:
                for sub in ast.walk(node):
                    if isinstance(sub, ast.Constant):
                        skip.add(id(sub))
    found = []
    # f-string 조각의 줄 번호: 3.12+ 는 조각 자리, 3.11 이하는 f-string 이 시작하는 줄(여러 줄 이어붙임에서만 다르다).
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value and id(node) not in skip:
            line = getattr(node, "lineno", None) or 1
            end = getattr(node, "end_lineno", None) or line
            breaks = _nl_breaks(node.value) if end > line else ()
            found.append((line, getattr(node, "col_offset", 0) or 0, Segment(node.value, line, breaks)))
    found.sort(key=lambda x: (x[0], x[1]))
    return [s for _, _, s in found]


# ─────────────────────────── 추출: JSON ───────────────────────────
def segments_json(src: str, line0: int = 1) -> list:
    try:
        json.loads(src)
    except json.JSONDecodeError as e:
        raise ParseFailure(line0 + e.lineno - 1, f"JSON 오류 — {e.msg}") from None
    out, s, n, i, line = [], src, len(src), 0, line0
    while i < n:
        c = s[i]
        if c == "\n":
            line += 1
        elif c == '"':
            j = i + 1
            while j < n and s[j] != '"':
                j += 2 if s[j] == "\\" else 1
            val = json.loads(s[i:j + 1])
            k = j + 1
            while k < n and s[k] in " \t\r\n":
                k += 1
            if val and not (k < n and s[k] == ":"):
                out.append(Segment(val, line))
            i = j + 1
            continue
        i += 1
    return out


# ─────────────────────────── 추출: JS ───────────────────────────
_JS_SIMPLE_ESC = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f", "v": "\v"}
_HEX = frozenset("0123456789abcdefABCDEF")


def _is_hex(s: str) -> bool:
    return bool(s) and all(c in _HEX for c in s)


def _digit(c: str) -> bool:
    return len(c) == 1 and "0" <= c <= "9"


def _id_start(c: str) -> bool:
    return c == "$" or c == "_" or c.isalpha()


def _id_part(c: str) -> bool:
    if c.isascii():
        return c.isalnum() or c == "$" or c == "_"
    return c.isalnum() or c in "‌‍" or unicodedata.category(c) in ("Mn", "Mc", "Pc", "Nd")


class _JSLexer:
    """문자열·템플릿 문자 부분만 조각으로 모은다. 주석·정규식 리터럴은 건너뛴다.

    '/' 는 직전 유효 토큰이 없거나, ')' ']' 를 뺀 구두점·연산자('}' 포함)이거나, 정규식 앞 키워드면 정규식,
    식별자·숫자·')'·']'·문자열·템플릿·정규식 리터럴 뒤면 나눗셈으로 본다."""

    def __init__(self, src: str, line0: int):
        self.s, self.n, self.i, self.line = src, len(src), 0, line0
        self.prev = None          # ("p", 기호) | ("id", 이름) | ("num",) | ("str",) | ("tpl",) | ("re",)
        self.exprs = []           # 열린 ${ … } 마다 [안쪽 { 깊이, 시작 줄]
        self.segs = []

    def run(self) -> list:
        s, n = self.s, self.n
        while self.i < n:
            c = s[self.i]
            if c == "\n":
                self.line += 1
                self.i += 1
            elif c.isspace() or c == "﻿":
                self.i += 1
            elif c == "/":
                nx = s[self.i + 1:self.i + 2]
                if nx == "/":
                    j = s.find("\n", self.i)
                    self.i = n if j < 0 else j
                elif nx == "*":
                    j = s.find("*/", self.i + 2)
                    if j < 0:
                        raise ParseFailure(self.line, "닫히지 않은 주석")
                    self.line += s.count("\n", self.i, j)
                    self.i = j + 2
                elif self._regex_ok():
                    self._regex()
                    self.prev = ("re",)
                else:
                    self.i += 1
                    self.prev = ("p", "/")
            elif c == '"' or c == "'":
                self._string(c)
                self.prev = ("str",)
            elif c == "`":
                self.i += 1
                self._template()
            elif _id_start(c):
                j = self.i + 1
                while j < n and _id_part(s[j]):
                    j += 1
                self.prev = ("id", s[self.i:j])
                self.i = j
            elif _digit(c) or (c == "." and _digit(s[self.i + 1:self.i + 2])):
                self._number()
                self.prev = ("num",)
            elif c == "{":
                if self.exprs:
                    self.exprs[-1][0] += 1
                self.i += 1
                self.prev = ("p", "{")
            elif c == "}":
                if self.exprs and self.exprs[-1][0] == 0:
                    self.exprs.pop()
                    self.i += 1
                    self._template()
                else:
                    if self.exprs:
                        self.exprs[-1][0] -= 1
                    self.i += 1
                    self.prev = ("p", "}")
            else:
                self.i += 1
                self.prev = ("p", c)
        if self.exprs:
            raise ParseFailure(self.exprs[-1][1], "닫히지 않은 템플릿 식")
        return self.segs

    def _regex_ok(self) -> bool:
        p = self.prev
        if p is None:
            return True
        if p[0] == "p":
            return p[1] not in (")", "]")
        if p[0] == "id":
            return p[1] in JS_REGEX_KEYWORDS
        return False

    def _emit(self, out: list, line: int, breaks: list) -> None:
        if out:
            self.segs.append(Segment("".join(out), line, tuple(breaks)))

    def _read_u(self, j: int):
        """s[j] == 'u' 인 이스케이프 → (코드 포인트|None, 다음 위치)."""
        s = self.s
        if s[j + 1:j + 2] == "{":
            end = s.find("}", j + 2)
            h = s[j + 2:end] if end > 0 else ""
            if h and len(h) <= 6 and _is_hex(h) and int(h, 16) <= 0x10FFFF:
                return int(h, 16), end + 1
            return None, j + 1
        h = s[j + 1:j + 5]
        if len(h) == 4 and _is_hex(h):
            return int(h, 16), j + 5
        return None, j + 1

    def _escape(self, out: list, breaks: list, start_line: int) -> None:
        s, n = self.s, self.n
        j = self.i + 1
        if j >= n:
            raise ParseFailure(start_line, "닫히지 않은 문자열")
        e = s[j]
        if e == "\n":                                   # 줄 이음
            self.line += 1
            breaks.append(len(out))
            self.i = j + 1
        elif e in _JS_SIMPLE_ESC:
            out.append(_JS_SIMPLE_ESC[e])
            self.i = j + 1
        elif e == "0" and not _digit(s[j + 1:j + 2]):
            out.append("\0")
            self.i = j + 1
        elif e == "x" and _is_hex(s[j + 1:j + 3]) and len(s[j + 1:j + 3]) == 2:
            out.append(chr(int(s[j + 1:j + 3], 16)))
            self.i = j + 3
        elif e == "u":
            cp, k = self._read_u(j)
            if cp is None:                              # 잘못된 이스케이프는 글자 그대로(구문 검사는 node 몫)
                out.append(e)
                self.i = j + 1
                return
            if 0xD800 <= cp <= 0xDBFF and s[k:k + 2] == "\\u":
                lo, k2 = self._read_u(k + 1)
                if lo is not None and 0xDC00 <= lo <= 0xDFFF:
                    cp, k = 0x10000 + ((cp - 0xD800) << 10) + (lo - 0xDC00), k2
            out.append(chr(cp))
            self.i = k
        else:                                           # \' \" \\ \` \$ 와 그 밖의 글자
            out.append(e)
            self.i = j + 1

    def _string(self, q: str) -> None:
        s, n = self.s, self.n
        start_line = self.line
        self.i += 1
        out, breaks = [], []
        while True:
            if self.i >= n:
                raise ParseFailure(start_line, "닫히지 않은 문자열")
            c = s[self.i]
            if c == q:
                self.i += 1
                break
            if c == "\n":
                raise ParseFailure(start_line, "닫히지 않은 문자열")
            if c == "\\":
                self._escape(out, breaks, start_line)
                continue
            out.append(c)
            self.i += 1
        self._emit(out, start_line, breaks)

    def _template(self) -> None:
        """템플릿 문자 부분(` 다음 또는 ${ } 다음부터)을 ` 나 ${ 까지 읽는다."""
        s, n = self.s, self.n
        start_line = self.line
        out, breaks = [], []
        while True:
            if self.i >= n:
                raise ParseFailure(start_line, "닫히지 않은 템플릿 리터럴")
            c = s[self.i]
            if c == "`":
                self.i += 1
                self._emit(out, start_line, breaks)
                self.prev = ("tpl",)
                return
            if c == "$" and s[self.i + 1:self.i + 2] == "{":
                self.i += 2
                self._emit(out, start_line, breaks)
                self.exprs.append([0, self.line])
                self.prev = ("p", "${")
                return
            if c == "\\":
                self._escape(out, breaks, start_line)
                continue
            out.append(c)
            self.i += 1
            if c == "\n":
                self.line += 1
                breaks.append(len(out))

    def _regex(self) -> None:
        s, n = self.s, self.n
        start_line = self.line
        j = self.i + 1
        in_class = False
        while True:
            if j >= n or s[j] == "\n":
                raise ParseFailure(start_line, "닫히지 않은 정규식")
            c = s[j]
            if c == "\\":
                if j + 1 >= n or s[j + 1] == "\n":
                    raise ParseFailure(start_line, "닫히지 않은 정규식")
                j += 2
                continue
            if in_class:
                if c == "]":
                    in_class = False
            elif c == "[":
                in_class = True
            elif c == "/":
                j += 1
                break
            j += 1
        while j < n and _id_part(s[j]):
            j += 1
        self.i = j

    def _number(self) -> None:
        s, n, j = self.s, self.n, self.i
        radix = s[j:j + 2].lower() in ("0x", "0b", "0o")
        while j < n:
            c = s[j]
            if c.isascii() and (c.isalnum() or c in "_."):
                j += 1
            elif c in "+-" and not radix and s[j - 1] in "eE":
                j += 1
            else:
                break
        self.i = j


def segments_js(src: str, line0: int = 1) -> list:
    return _JSLexer(src, line0).run()


# ─────────────────────────── 추출: HTML ───────────────────────────
class _HTMLCollector(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.texts, self.attr_texts, self.scripts = [], [], []
        self._raw = None                                # 열린 <script>·<style>

    def handle_starttag(self, tag, attrs):
        self._open(tag, attrs, False)

    def handle_startendtag(self, tag, attrs):
        self._open(tag, attrs, True)

    def _open(self, tag, attrs, self_closing):
        line = self.getpos()[0]
        amap = {}
        for k, v in attrs:
            amap.setdefault((k or "").lower(), "" if v is None else v)
        for k in HTML_TEXT_ATTRS:
            v = amap.get(k)
            if v and v.strip():
                self.attr_texts.append(Segment(v, line))
        if tag in ("script", "style") and not self_closing:
            raw = self.get_starttag_text() or ""
            self._raw = {"tag": tag, "line": line + raw.count("\n"), "attrs": amap, "parts": []}

    def handle_endtag(self, tag):
        r = self._raw
        if r is not None and tag == r["tag"]:
            if tag == "script":
                self.scripts.append({"line": r["line"], "attrs": r["attrs"], "content": "".join(r["parts"])})
            self._raw = None

    def handle_data(self, data):
        if self._raw is not None:
            self._raw["parts"].append(data)
        elif data.strip():
            self.texts.append(Segment(data, self.getpos()[0], _nl_breaks(data)))


def _collect_html(src: str) -> _HTMLCollector:
    c = _HTMLCollector()
    c.feed(src)
    c.close()
    return c


def script_type(attrs: dict) -> str:
    return (attrs.get("type") or "").split(";")[0].strip().lower()


def is_js_script(attrs: dict) -> bool:
    return script_type(attrs) in JS_SCRIPT_TYPES


def html_scripts(src: str) -> list:
    """<script> 요소 목록 [{line(내용이 시작하는 줄), attrs, content}] — check_js 와 같이 쓴다."""
    return _collect_html(src).scripts


def segments_html(src: str) -> list:
    c = _collect_html(src)
    segs = list(c.texts) + list(c.attr_texts)
    for sc in c.scripts:
        a = sc["attrs"]
        if "src" in a:
            continue
        typ = script_type(a)
        if typ in JS_SCRIPT_TYPES:
            if REACT_MARK in sc["content"][:REACT_SCAN]:
                continue
            segs.extend(segments_js(sc["content"], line0=sc["line"]))
        elif typ in JSON_SCRIPT_TYPES:
            segs.extend(segments_json(sc["content"], line0=sc["line"]))
    segs.sort(key=lambda s: s.line)
    return segs


# ─────────────────────────── 파일 검사 ───────────────────────────
def kind_of(path) -> str:
    return KIND_BY_SUFFIX.get(Path(path).suffix.lower(), "txt")


def display_name(path, root=None) -> str:
    p = Path(path).resolve()
    try:
        return p.relative_to(Path(root or REPO_ROOT).resolve()).as_posix()
    except ValueError:
        return p.name


def read_source(path, display: str | None = None) -> str:
    """바이트로 읽어 UTF-8 로 해독하고 줄바꿈을 LF 로 맞춘다."""
    p = Path(path)
    name = display or p.as_posix()
    try:
        data = p.read_bytes()
    except OSError as e:
        raise LintError(f"{name}: 읽지 못함 — {e}") from None
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise LintError(f"{name}: UTF-8 로 읽을 수 없음") from None
    if text.startswith("﻿"):
        text = text[1:]
    return text.replace("\r\n", "\n").replace("\r", "\n")


def segments_of(text: str, kind: str, lines=None, skip_headings: bool = False) -> list:
    if kind == "md":
        return segments_md(text, lines, skip_headings)
    if kind == "txt":
        return segments_txt(text, lines)
    segs = {"html": segments_html, "js": segments_js, "py": segments_py, "json": segments_json}[kind](text)
    if lines:
        segs = [s for s in segs if lines[0] <= s.line <= lines[1]]
    return segs


def _symmetry(segs, prof: Profile) -> list:
    out = []
    for a, b in prof.symmetry:
        na = sum(s.text.count(a) for s in segs)
        nb = sum(s.text.count(b) for s in segs)
        if (na == 0) != (nb == 0):
            out.append(((a, b), (na, nb)))
    return out


def scan_file(path, profile="repo", lines=None, *, root=None, allow=None) -> FileScan:
    """파일 하나를 검사한다. 허용 목록(allow, 기본 lint_allow.json)이 맞는 적중은 allowed_by 가 채워진다."""
    prof = profile if isinstance(profile, Profile) else get_profile(profile)
    p = Path(path)
    display = display_name(p, root)
    text = read_source(p, display)
    kind = kind_of(p)
    try:
        segs = segments_of(text, kind, lines, prof.skip_headings)
    except ParseFailure as e:
        raise LintError(f"구문 해석 실패 {display}:{e.line}" + (f" — {e.why}" if e.why else "")) from None
    entries = load_allow() if allow is None else allow
    mine = [e for e in entries if e["file"] == display]
    hits = []
    for h, seg_text in _hits(segs, prof, display):
        for e in mine:
            if h.word in e["words"] and e["context"] in seg_text:
                h = h._replace(allowed_by=e["id"])
                break
        hits.append(h)
    return FileScan(display, p.as_posix(), kind, len(segs), hits, _symmetry(segs, prof),
                    "\n".join(s.text for s in segs), True)


def scan_text(text: str, profile="repo") -> FileScan:
    prof = profile if isinstance(profile, Profile) else get_profile(profile)
    t = str(text).replace("\r\n", "\n")
    segs = [Segment(t, 1, _nl_breaks(t))] if t.strip() else []
    hits = [h for h, _ in _hits(segs, prof, TEXT_FILE)]
    return FileScan(TEXT_FILE, TEXT_FILE, "txt", len(segs), hits, _symmetry(segs, prof), t, False)


def format_hit(h: Hit, prof: Profile) -> str:
    tag = f"허용 {h.allowed_by}" if h.allowed_by else SEVERITY_TAG.get(h.severity, h.severity)
    return f"{h.file}:{h.line}: [{tag}] '{h.word}' ({prof.labels.get(h.category, h.category)}) … {h.context} …"


def parse_lines(spec: str):
    m = LINES_RE.fullmatch(spec or "")
    if not m:
        raise LintError(f"--lines 는 A-B 형식(1부터): {spec!r}")
    a = int(m.group(1))
    b = int(m.group(2)) if m.group(2) else a
    if a < 1 or b < a:
        raise LintError(f"--lines 범위가 잘못됨: {spec!r}")
    return a, b


def print_words(words: dict) -> None:
    exc = words.get("exceptions") or {}
    for name in words["profiles"]:
        prof = get_profile(name, words)
        req = " · ".join(n for n, _ in prof.required) or "없음"
        print(f"[{name}] 대칭 검사 {'켬' if prof.symmetry else '끔'} · 필수 고지 {req}"
              + (" · Markdown 제목 줄 제외" if prof.skip_headings else "")
              + (f" · 기본 대상 {', '.join(prof.targets)}" if prof.targets else ""))
        for cat, label in prof.labels.items():
            print(f"  {label}({cat}): {', '.join(m[0] for m in prof.matchers if m[1] == cat)}")
    for w, e in exc.items():
        print(f"예외: '{w}' 바로 앞이 {'·'.join(repr(x) for x in e.get('not_after') or [])} 이면 제외")
    print("대칭 쌍: " + ", ".join(f"{a}/{b}" for a, b in words.get("symmetry") or []))


def _run(args) -> int:
    root = Path(args.root).resolve() if args.root else REPO_ROOT
    words = load_words()
    if args.list_words:
        print_words(words)
        return 0
    prof = get_profile(args.profile, words)
    lines = parse_lines(args.lines) if args.lines else None
    json_out = Path(args.json).resolve() if args.json else None
    if json_out is not None and _within(json_out, root):
        raise LintError("저장소 안에는 쓰지 않습니다 — --json 은 저장소 밖 경로로")
    allow = load_allow()
    if args.files:
        targets = []
        for f in args.files:
            p = Path(f)
            if not p.is_file():
                raise LintError(f"{f}: 없음")
            targets.append((p, False))
    elif args.text is None:
        if not prof.targets:
            raise LintError(f"검사할 파일이 없음 — {prof.name} 프로필은 파일을 인자로 준다")
        targets = [(root / t, True) for t in prof.targets]
    else:
        targets = []

    scans, files_json = [], []

    def report(fs: FileScan) -> None:
        scans.append(fs)
        files_json.append({"file": fs.file, "segments": fs.segments, "skipped": False})
        for h in fs.hits:
            print(format_hit(h, prof))
        for (a, b), (na, nb) in fs.symmetry:
            print(f"{fs.file}: [경고] 대칭 — '{a}' {na}회, '{b}' {nb}회")

    for p, default in targets:
        if default and not p.is_file():
            name = display_name(p, root)
            print(f"{name}: 없음 — 건너뜀")
            files_json.append({"file": name, "segments": 0, "skipped": True})
            continue
        report(scan_file(p, prof, lines, root=root, allow=allow))
    if args.text is not None:
        report(scan_text(args.text, prof))

    required_missing = []
    if prof.required and scans:
        joined = "\n".join(fs.text for fs in scans)
        label = scans[0].file if len(scans) == 1 else "(검사한 파일 전체)"
        for name, rx in prof.required:
            if not rx.search(joined):
                required_missing.append({"file": label, "name": name})
                print(f"{label}: [오류] 필수 고지 없음 — {name}")
    scanned = {fs.file for fs in scans if fs.allow_applied}
    used = {h.allowed_by for fs in scans for h in fs.hits if h.allowed_by}
    unused = [e for e in allow if e["file"] in scanned and e["id"] not in used]
    for e in unused:
        print(f"{e['file']}: [경고] 안 쓰인 허용 {e['id']}")
    all_hits = [h for fs in scans for h in fs.hits]
    errors = sum(1 for h in all_hits if h.severity == "error" and not h.allowed_by) + len(required_missing)
    warns = sum(len(fs.symmetry) for fs in scans) + sum(1 for h in all_hits if h.severity == "warn" and not h.allowed_by)
    allowed = sum(1 for h in all_hits if h.allowed_by)
    print(f"lint_copy[{prof.name}]: 파일 {len(scans)} · 오류 {errors} · 경고 {warns} · 허용 {allowed} · "
          f"안 쓰인 허용 {len(unused)}")
    if json_out is not None:
        doc = {"v": 1, "tool": "lint_copy", "profile": prof.name, "files": files_json,
               "hits": [h._asdict() for h in all_hits],
               "warnings": [{"file": fs.file, "kind": "symmetry", "pair": list(pair), "counts": list(cnt)}
                            for fs in scans for pair, cnt in fs.symmetry],
               "required_missing": required_missing,
               "unused_allow": [{"id": e["id"], "file": e["file"]} for e in unused],
               "summary": {"files": len(scans), "errors": errors, "warnings": warns, "allowed": allowed,
                           "unused_allow": len(unused)}}
        json_out.parent.mkdir(parents=True, exist_ok=True)
        with open(json_out, "w", encoding="utf-8", newline="\n") as fp:
            json.dump(doc, fp, ensure_ascii=False, indent=1)
            fp.write("\n")
    if errors:
        return 1
    return 1 if (args.strict and unused) else 0


def main(argv=None) -> int:
    _setup_stdout()
    ap = argparse.ArgumentParser(prog="lint_copy", description="사용자 문구 금칙어 검사(정본 lint_words.json)")
    ap.add_argument("files", nargs="*", metavar="파일", help="검사할 파일(없으면 repo 프로필 기본 대상)")
    ap.add_argument("--profile", default="repo", help="repo | store | release-notes")
    ap.add_argument("--lines", metavar="A-B", help="이 줄 범위만(1부터, 양끝 포함)")
    ap.add_argument("--text", metavar="문장", help="문장 하나를 검사(허용 목록 미적용)")
    ap.add_argument("--strict", action="store_true", help="안 쓰인 허용 항목이 있으면 exit 1")
    ap.add_argument("--json", metavar="출력.json", help="결과를 JSON 으로(저장소 밖 경로)")
    ap.add_argument("--list-words", action="store_true", help="프로필별 단어표를 출력하고 끝낸다")
    ap.add_argument("--root", metavar="폴더", help="저장소 루트(기본: 이 파일 기준, 시험용)")
    args = ap.parse_args(argv)
    try:
        return _run(args)
    except LintError as e:
        print(f"lint_copy: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
