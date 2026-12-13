#!/usr/bin/env python3
"""check_app_html — 앱 www 생성 스크립트(make-app-html.js)를 ASCII 임시 폴더의 복사본으로 돌려 생성물을 검사한다.

  python tools/dev/check_app_html.py
  python tools/dev/check_app_html.py --expect-version 3.6

- 임시 폴더 T: T/web ← 루트 index.html·engage.js·ping.js·privacy.html·sw.js,
  T/capacitor-app/scripts ← capacitor-app/scripts/*.js, T/capacitor-app/www ← capacitor-app/www 의 파일들.
- node T/capacitor-app/scripts/make-app-html.js 를 cwd=T, MS_WEB_ROOT=T/web 으로 실행한다. 저장소 www 는 건드리지 않는다.
- 검사: 종료 코드 0 · 생성 index.html 에 측정 태그 0건 · 앱 스크립트 3개가 정확히 1번씩 이 순서로 engage.js 앞 ·
  www/ping.js APP_VERSION == patch-android.js VERSION_NAME(--expect-version 과도) · www/engage.js·privacy.html·sw.js == 루트 ·
  저장소 capacitor-app/www 불변. 생성물과 저장소 www 의 차이는 경고(::warning::)만.
종료 코드: 0 통과 · 1 검사 실패 · 2 환경 오류(node 없음·임시 경로).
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

WEB_FILES = ("index.html", "engage.js", "ping.js", "privacy.html", "sw.js")
SAME_AS_ROOT = ("engage.js", "privacy.html", "sw.js")
COMPARE_WWW = ("index.html", "engage.js", "ping.js", "privacy.html", "sw.js")
SCRIPTS_DIR = "capacitor-app/scripts"
WWW_DIR = "capacitor-app/www"
MAKE_SCRIPT = "make-app-html.js"
APP_TAGS = ('<script src="ads.bundle.js"></script>', '<script src="ads.js"></script>',
            '<script src="native.bundle.js"></script>')
ENGAGE_TAG = '<script src="engage.js"></script>'
VERSION_RE = re.compile(r'VERSION_NAME\s*=\s*"([^"]+)"')
APP_VERSION_RE = re.compile(r'APP_VERSION\s*:\s*"([^"]*)"')
TAG_DOMAIN = "googletagmanager"
TAG_CALL = "gtag("
NODE_TIMEOUT = 120


class CheckError(Exception):
    """환경 오류(exit 2)."""


def tree_hashes(d: Path) -> dict:
    if not d.is_dir():
        return {}
    return {p.relative_to(d).as_posix(): devlib.sha256_hex(p.read_bytes()) for p in sorted(d.rglob("*")) if p.is_file()}


def _text(p: Path) -> str:
    return devlib.lf(p.read_bytes()).decode("utf-8", "replace")


def _copy_files(src: Path, dst: Path, names=None) -> None:
    dst.mkdir(parents=True, exist_ok=True)
    if names is None:
        names = [p.name for p in sorted(src.iterdir()) if p.is_file()] if src.is_dir() else []
    for n in names:
        if (src / n).is_file():
            shutil.copyfile(src / n, dst / n)


def run(root: Path, expect_version=None, keep: bool = False) -> int:
    base = tempfile.gettempdir()
    if not base.isascii():
        raise CheckError(f"임시 경로에 ASCII 가 아닌 문자가 있어 node 를 부르지 않습니다: {Path(base).as_posix()}")
    node = shutil.which("node")
    if not node:
        raise CheckError("node 가 없습니다(PATH 확인)")
    if not (root / SCRIPTS_DIR / MAKE_SCRIPT).is_file():
        raise CheckError(f"{SCRIPTS_DIR}/{MAKE_SCRIPT} 가 없습니다: {root.as_posix()}")
    www_before = tree_hashes(root / WWW_DIR)
    t = Path(tempfile.mkdtemp(prefix="msapp-"))
    fails = []

    def check(ok: bool, desc: str) -> None:
        print(("OK   " if ok else "FAIL ") + desc)
        if not ok:
            fails.append(desc)

    try:
        if not str(t).isascii():
            raise CheckError(f"임시 경로에 ASCII 가 아닌 문자가 있어 node 를 부르지 않습니다: {t.as_posix()}")
        _copy_files(root, t / "web", WEB_FILES)
        _copy_files(root / SCRIPTS_DIR, t / SCRIPTS_DIR, [p.name for p in sorted((root / SCRIPTS_DIR).glob("*.js"))])
        _copy_files(root / WWW_DIR, t / WWW_DIR)
        env = dict(os.environ)
        env.pop(devlib.SECRET_ENV, None)
        env["MS_WEB_ROOT"] = str(t / "web")
        p = subprocess.run([node, str(t / SCRIPTS_DIR / MAKE_SCRIPT)], cwd=str(t), capture_output=True, env=env,
                           timeout=NODE_TIMEOUT)
        out = (p.stdout + p.stderr).decode("utf-8", "replace")
        check(p.returncode == 0, f"make-app-html.js 종료 코드 {p.returncode}")
        if p.returncode != 0:
            for ln in out.strip().splitlines()[-8:]:
                print("     " + ln)
        www = t / WWW_DIR
        gen_idx = www / "index.html"
        html = _text(gen_idx) if gen_idx.is_file() else ""
        n_tag, n_call = html.count(TAG_DOMAIN), html.count(TAG_CALL)
        check(gen_idx.is_file() and n_tag == 0 and n_call == 0,
              f"생성 index.html: {TAG_DOMAIN} {n_tag} · {TAG_CALL} {n_call}")
        counts = [html.count(tag) for tag in APP_TAGS]
        pos = [html.find(tag) for tag in APP_TAGS]
        eng = html.find(ENGAGE_TAG)
        order_ok = all(c == 1 for c in counts) and eng >= 0 and pos == sorted(pos) and pos[-1] < eng
        n_app = sum(1 for c in counts if c == 1) if order_ok else 0
        check(order_ok, "앱 스크립트 3개(ads.bundle.js·ads.js·native.bundle.js) 1번씩 · 순서 · engage.js 앞 — 횟수 "
              + "/".join(str(c) for c in counts))
        pa = root / SCRIPTS_DIR / "patch-android.js"
        m = VERSION_RE.search(_text(pa)) if pa.is_file() else None
        want = m.group(1) if m else None
        gp = www / "ping.js"
        m2 = APP_VERSION_RE.search(_text(gp)) if gp.is_file() else None
        got = m2.group(1) if m2 else None
        ver_ok = want is not None and got == want and (expect_version is None or got == expect_version)
        check(ver_ok, f"www/ping.js APP_VERSION {got} · VERSION_NAME {want}"
              + (f" · 기대 {expect_version}" if expect_version is not None else ""))
        for f in SAME_AS_ROOT:
            g, r = www / f, root / f
            same = g.is_file() and r.is_file() and devlib.lf(g.read_bytes()) == devlib.lf(r.read_bytes())
            check(same, f"www/{f} == 루트 {f}")
        www_after = tree_hashes(root / WWW_DIR)
        check(www_after == www_before, f"저장소 {WWW_DIR}/ 불변")
        mismatch = 0
        for f in COMPARE_WWW:
            g, r = www / f, root / WWW_DIR / f
            if not g.is_file():
                continue
            if not r.is_file() or devlib.lf(g.read_bytes()) != devlib.lf(r.read_bytes()):
                mismatch += 1
                print(f"::warning::앱 사본({WWW_DIR}/{f})이 웹 정본과 다릅니다 — 다음 앱 빌드의 npm run html 에서 맞춰집니다")
        if keep:
            print(f"임시 폴더 유지: {t.as_posix()}")
    finally:
        if not keep:
            shutil.rmtree(t, ignore_errors=True)
    if fails:
        print(f"check_app_html: 실패 {len(fails)}건")
        return 1
    print(f"check_app_html: 통과 — {TAG_DOMAIN} {n_tag} · 앱 스크립트 {n_app} · APP_VERSION {got} · 앱 사본 불일치 {mismatch}")
    return 0


def main(argv=None) -> int:
    devlib.setup_stdout()
    ap = argparse.ArgumentParser(prog="check_app_html", description="앱 www 생성 스크립트를 임시 폴더에서 돌려 검사")
    ap.add_argument("--expect-version", help="www/ping.js APP_VERSION 이 이 값이어야 한다(예: 3.6)")
    ap.add_argument("--root", help="저장소 루트(기본: 이 파일 기준, 시험용)")
    ap.add_argument("--keep", action="store_true", help="임시 폴더를 남기고 경로를 출력한다")
    args = ap.parse_args(argv)
    root = Path(args.root).resolve() if args.root else devlib.REPO_ROOT
    try:
        return run(root, args.expect_version, args.keep)
    except CheckError as e:
        print(f"check_app_html: {e}", file=sys.stderr)
        return 2
    except subprocess.TimeoutExpired as e:
        print(f"check_app_html: node 가 {e.timeout}초 안에 끝나지 않음", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
