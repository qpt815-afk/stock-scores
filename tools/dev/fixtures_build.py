#!/usr/bin/env python3
"""fixtures_build — tools/dev/fixtures 의 무결성·출처를 확인하고(기본), git 이력에서 fixture 를 꺼낸다.

  python tools/dev/fixtures_build.py [--check]                     # manifest 블롭 id 와 파일 바이트 대조(쓰기 없음)
  python tools/dev/fixtures_build.py --verify-history --repo <경로>  # 출처 커밋의 블롭과 manifest 대조(쓰기 없음)
  python tools/dev/fixtures_build.py --extract --repo <경로> [--force]

- fixture 는 이미 공개된 git 이력 블롭을 바이트 그대로 담는다. 같은 폴더 .gitattributes 의 '* -text' 로 줄바꿈 변환을 막는다.
- --extract 만 tools/dev/fixtures/ 에 쓴다(파일은 'wb' 로 — 셸 리다이렉트로 만들지 않는다).
종료 코드: 0 통과 · 1 이력 대조 불일치 · 2 사용법·환경 오류(파일 없음, 무결성 깨짐, git 이력 없음).
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import devlib

KIND_LABEL = (("fixtures", "기본"), ("derived", "파생"), ("sim", "모의"), ("wait", "대기"))


def files_of(m: dict) -> list:
    """[(이름, 파일, 출처 sha, 저장소 경로, 블롭, 바이트)]"""
    out = []
    for e in m["fixtures"]:
        for fname, info in (e.get("files") or {}).items():
            out.append((e["name"], fname, e["source_sha"], info["from"], info["blob"], info["bytes"]))
    return out


def has_no_text_rule(fx_dir: Path) -> bool:
    p = fx_dir / ".gitattributes"
    if not p.is_file():
        return False
    return any(ln.strip() == "* -text" for ln in p.read_bytes().decode("utf-8", errors="replace").splitlines())


def counts_line(m: dict, n_files: int) -> str:
    parts = [f"{label} {len(m.get(key) or [])}" for key, label in KIND_LABEL]
    return " · ".join(parts) + f" · 파일 {n_files}"


def check(fx_dir: Path) -> int:
    try:
        m = devlib.read_manifest(fx_dir / "manifest.json")
    except (OSError, ValueError) as e:
        print(f"fixtures: manifest 를 읽지 못함 — {e}")
        return 2
    problems, warnings = [], []
    names = [e["name"] for key, _ in KIND_LABEL for e in (m.get(key) or [])]
    dup = sorted({n for n in names if names.count(n) > 1})
    if dup:
        problems.append(f"이름이 겹침: {', '.join(dup)}")
    base_names = {e["name"] for e in m["fixtures"]}
    for key, _ in KIND_LABEL[1:]:
        for e in m.get(key) or []:
            if e.get("base") not in base_names:
                problems.append(f"{e['name']}: 기준 {e.get('base')!r} 이 기본 fixture 가 아님")
    if not has_no_text_rule(fx_dir):
        problems.append(".gitattributes 에 '* -text' 줄이 없음")
    files = files_of(m)
    for name, fname, _sha, _src, blob, _size in files:
        p = fx_dir / name / fname
        if not p.is_file():
            problems.append(f"{name}/{fname}: fixture 없음 — WS7 계약 fixtures 확인")
            continue
        data = p.read_bytes()
        if devlib.git_blob_sha1(data) == blob:
            continue
        if blob in (devlib.git_blob_sha1(devlib.lf(data)), devlib.git_blob_sha1(data.replace(b"\n", b"\r\n"))):
            warnings.append(f"{name}/{fname}: 줄바꿈이 바뀜(.gitattributes 확인)")
            continue
        problems.append(f"{name}/{fname}: 블롭 {devlib.git_blob_sha1(data)} ≠ manifest {blob}")
    for w in warnings:
        print(f"[경고] {w}")
    if problems:
        for pr in problems:
            print(f"  - {pr}")
        print(f"fixtures: {counts_line(m, len(files))} · 무결성 실패 {len(problems)}")
        return 2
    print(f"fixtures: {counts_line(m, len(files))} · 무결성 OK")
    return 0


def _history_ready(repo) -> str | None:
    """이력을 읽을 수 없으면 이유, 읽을 수 있으면 None."""
    if devlib.git_text(repo, "rev-parse", "--git-dir") is None:
        return f"git 저장소가 아님: {devlib.posix(repo)}"
    return None


def verify_history(repo, fx_dir: Path) -> int:
    m = devlib.read_manifest(fx_dir / "manifest.json")
    why = _history_ready(repo)
    if why:
        print(f"이력 대조: {why}")
        return 2
    files = files_of(m)
    missing = sorted({sha for _n, _f, sha, *_ in files if not devlib.has_commit(repo, sha)})
    if missing:
        print(f"이력 대조: 출처 커밋이 이력에 없음(얕은 클론?) — {', '.join(s[:7] for s in missing)}")
        return 2
    bad = []
    for name, fname, sha, src, blob, _size in files:
        got = devlib.git_text(repo, "rev-parse", f"{sha}:{src}")
        if got != blob:
            bad.append(f"{name}/{fname}: 이력 {sha[:7]}:{src} = {got or '(없음)'} ≠ manifest {blob}")
    for b in bad:
        print(f"  - {b}")
    print(f"이력 대조: 파일 {len(files) - len(bad)}/{len(files)} 일치")
    return 1 if bad else 0


def extract(repo, fx_dir: Path, force: bool) -> int:
    m = devlib.read_manifest(fx_dir / "manifest.json")
    if not has_no_text_rule(fx_dir):
        print("추출: tools/dev/fixtures/.gitattributes 에 '* -text' 가 없음 — 먼저 만든 뒤 추출한다")
        return 2
    why = _history_ready(repo)
    if why:
        print(f"추출: {why}")
        return 2
    files = files_of(m)
    problems, blobs = [], {}
    for name, fname, sha, src, blob, size in files:
        got = devlib.git_text(repo, "rev-parse", f"{sha}:{src}")
        if got != blob:
            problems.append(f"{name}/{fname}: 이력 {sha[:7]}:{src} = {got or '(없음)'} ≠ manifest {blob}")
            continue
        data = devlib.git(repo, "cat-file", "blob", blob, check=False)
        if data is None or devlib.git_blob_sha1(data) != blob or len(data) != size:
            problems.append(f"{name}/{fname}: 블롭 {blob} 를 읽지 못함(또는 크기 {size} 와 다름)")
            continue
        dest = fx_dir / name / fname
        if dest.is_file() and dest.read_bytes() != data and not force:
            problems.append(f"{name}/{fname}: 기존 파일이 다름 — --force 없이는 덮어쓰지 않음")
            continue
        blobs[(name, fname)] = data
    if problems:
        for pr in problems:
            print(f"  - {pr}")
        print(f"추출: 실패 {len(problems)} — 아무것도 쓰지 않음")
        return 2
    for (name, fname), data in blobs.items():
        dest = fx_dir / name / fname
        if dest.is_file() and dest.read_bytes() == data:
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        with open(dest, "wb") as fp:
            fp.write(data)
    print(f"추출: 파일 {len(blobs)} · 이력 대조 {len(blobs)}/{len(files)}")
    return 0


def main(argv=None) -> int:
    devlib.setup_stdout()
    ap = argparse.ArgumentParser(prog="fixtures_build", description="fixture 무결성·출처 확인과 추출")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--check", action="store_true", help="무결성 검사(기본)")
    g.add_argument("--extract", action="store_true", help="git 이력에서 fixture 를 꺼내 쓴다")
    g.add_argument("--verify-history", action="store_true", help="쓰기 없이 출처 블롭만 대조")
    ap.add_argument("--repo", metavar="경로", help="이력을 읽을 git 저장소")
    ap.add_argument("--force", action="store_true", help="--extract 에서 다른 기존 파일을 덮어쓴다")
    ap.add_argument("--root", metavar="폴더", help="저장소 루트(기본: 이 파일 기준, 시험용)")
    args = ap.parse_args(argv)
    fx_dir = (Path(args.root).resolve() / "tools" / "dev" / "fixtures") if args.root else devlib.FIXTURES_DIR
    if (args.extract or args.verify_history) and not args.repo:
        print("fixtures_build: --extract·--verify-history 에는 --repo 가 필요합니다", file=sys.stderr)
        return 2
    try:
        if args.extract:
            return extract(Path(args.repo), fx_dir, args.force)
        if args.verify_history:
            return verify_history(Path(args.repo), fx_dir)
        return check(fx_dir)
    except (OSError, ValueError) as e:
        print(f"fixtures_build: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
