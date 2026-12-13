#!/usr/bin/env python3
"""check_js — 웹·앱 JS 를 ASCII 임시 폴더에 복사(인라인 스크립트는 추출)해 node --check 로 구문만 검사한다.

  python tools/dev/check_js.py
  python tools/dev/check_js.py --extra 다른파일.js

- 대상: 루트 engage.js·ping.js·sw.js(없으면 실패), capacitor-app/scripts/*.js, capacitor-app/www/ads.js(없으면 건너뜀),
  index.html 의 src 없는 인라인 <script>(type 이 없거나 JS).
- node 에는 ASCII 임시 경로만 넘긴다(저장소 경로가 한글이어도 돈다). 임시 경로가 ASCII 가 아니면 node 를 부르지 않고 exit 2.
종료 코드: 0 통과 · 1 구문 오류 1건 이상 · 2 환경 오류(node 없음·임시 경로).
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import devlib
import lint_copy

ROOT_JS = ("engage.js", "ping.js", "sw.js")
SCRIPTS_DIR = "capacitor-app/scripts"
OPTIONAL_JS = ("capacitor-app/www/ads.js",)
NODE_TIMEOUT = 60
ERR_LINE_RE = re.compile(r"^\s*[A-Za-z]*Error\b")
LOC_RE = re.compile(r":([0-9]+)\s*$")


class CheckError(Exception):
    """환경 오류(exit 2)."""


def ascii_tempdir() -> str:
    """tempfile 의 임시 폴더가 ASCII 인지 먼저 본다(아무것도 만들기 전에)."""
    base = tempfile.gettempdir()
    if not base.isascii():
        raise CheckError(f"임시 경로에 ASCII 가 아닌 문자가 있어 node 를 부르지 않습니다: {Path(base).as_posix()}")
    return base


def find_node() -> str:
    node = shutil.which("node")
    if not node:
        raise CheckError("node 가 없습니다(PATH 확인)")
    return node


def node_env() -> dict:
    env = dict(os.environ)
    env.pop(devlib.SECRET_ENV, None)
    return env


def _safe_name(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", s)


def node_error(out: str):
    """node --check 출력 → (오류 줄, 임시 파일 기준 줄 번호|None)."""
    lines = [ln.rstrip() for ln in out.splitlines()]
    msg = next((ln.strip() for ln in lines if ERR_LINE_RE.match(ln)), None)
    if msg is None:
        msg = next((ln.strip() for ln in lines if ln.strip()), "(출력 없음)")
    loc = None
    if lines:
        m = LOC_RE.search(lines[0])
        if m:
            loc = int(m.group(1))
    return msg, loc


def collect(root: Path, extra=()) -> list:
    """[(표시 이름, 임시 파일 이름, 내용 바이트|None(없음), 인라인 시작 줄|None)]."""
    items = []
    for name in ROOT_JS:
        p = root / name
        items.append((name, _safe_name(name), p.read_bytes() if p.is_file() else None, None))
    sd = root / SCRIPTS_DIR
    for p in sorted(sd.glob("*.js")) if sd.is_dir() else []:
        rel = f"{SCRIPTS_DIR}/{p.name}"
        items.append((rel, _safe_name(rel.replace("/", "__")), p.read_bytes(), None))
    for rel in OPTIONAL_JS:
        p = root / rel
        if p.is_file():
            items.append((rel, _safe_name(rel.replace("/", "__")), p.read_bytes(), None))
    for i, x in enumerate(extra or (), 1):
        p = Path(x)
        items.append((devlib.rel_or_abs(p, root), f"extra_{i}_{_safe_name(p.name)}",
                      p.read_bytes() if p.is_file() else None, None))
    idx = root / "index.html"
    if idx.is_file():
        try:
            src = lint_copy.read_source(idx, "index.html")
        except lint_copy.LintError as e:
            raise CheckError(str(e)) from None
        n = 0
        for sc in lint_copy.html_scripts(src):
            if "src" in sc["attrs"] or not lint_copy.is_js_script(sc["attrs"]):
                continue
            n += 1
            items.append((f"index.html#inline{n} (줄 {sc['line']})", f"inline_{n}_L{sc['line']}.js",
                          sc["content"].encode("utf-8"), sc["line"]))
    return items


def run(root: Path, extra=(), keep: bool = False) -> int:
    ascii_tempdir()
    node = find_node()
    items = collect(root, extra)
    tmp = Path(tempfile.mkdtemp(prefix="mscheck-"))
    try:
        if not str(tmp).isascii():
            raise CheckError(f"임시 경로에 ASCII 가 아닌 문자가 있어 node 를 부르지 않습니다: {tmp.as_posix()}")
        fails, files, inline = 0, 0, 0
        for display, fname, data, start in items:
            if data is None:
                print(f"FAIL {display} — 파일 없음")
                fails += 1
                continue
            (tmp / fname).write_bytes(data)
            p = subprocess.run([node, "--check", fname], cwd=str(tmp), capture_output=True, env=node_env(),
                               timeout=NODE_TIMEOUT)
            if p.returncode == 0:
                print(f"OK   {display}")
                if start is None:
                    files += 1
                else:
                    inline += 1
                continue
            msg, loc = node_error(p.stderr.decode("utf-8", "replace") + p.stdout.decode("utf-8", "replace"))
            where = ""
            if loc is not None:
                where = f" · 원문 줄 {start + loc - 1}" if start is not None else f" · 줄 {loc}"
            print(f"FAIL {display} — {msg}{where}")
            fails += 1
        if keep:
            print(f"임시 폴더 유지: {tmp.as_posix()}")
    finally:
        if not keep:
            shutil.rmtree(tmp, ignore_errors=True)
    if fails:
        print(f"check_js: 실패 {fails}건")
        return 1
    print(f"check_js: 통과 — 파일 {files} · 인라인 {inline}")
    return 0


def main(argv=None) -> int:
    devlib.setup_stdout()
    ap = argparse.ArgumentParser(prog="check_js", description="웹·앱 JS 구문 검사(node --check, ASCII 임시 폴더)")
    ap.add_argument("--extra", action="append", default=[], metavar="파일", help="더 검사할 JS 파일(여러 번)")
    ap.add_argument("--root", help="저장소 루트(기본: 이 파일 기준, 시험용)")
    ap.add_argument("--keep", action="store_true", help="임시 폴더를 남긴다")
    args = ap.parse_args(argv)
    root = Path(args.root).resolve() if args.root else devlib.REPO_ROOT
    try:
        return run(root, args.extra, args.keep)
    except CheckError as e:
        print(f"check_js: {e}", file=sys.stderr)
        return 2
    except subprocess.TimeoutExpired as e:
        print(f"check_js: node 가 {e.timeout}초 안에 끝나지 않음", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
