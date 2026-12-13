#!/usr/bin/env python3
"""replay_push — tools/push_alerts.py 를 비밀·네트워크 없이 정해진 시각들로 재생하고 발송 내용과 불변식을 확인한다.

  python tools/dev/replay_push.py                                  # 기본 행렬(manifest 의 사례 × 기본 now)
  python tools/dev/replay_push.py --case 'inc0-*' --now 2026-12-08T08:30 --verbose
  python tools/dev/replay_push.py --list
  python tools/dev/replay_push.py --baseline-ref origin/main [--diff-ignore '\\(\\d{2}/\\d{2}\\)'] [--fail-on-diff]

- push_alerts 는 어떤 모드에서도 --dry-run 과 빈 비밀로만, 임시 사본(msreplay-*) 안에서 실행된다.
  FCM_SERVICE_ACCOUNT 가 비어 있지 않으면 시작하지 않는다(exit 3).
- 모드: dry(기본) · sim(모의 발송 — 성공으로 보고해 사본 안 state 저장 경로를 탄다) · wait(--wait-for-brief).
- 저장소의 scores.json · tools/push_state.json · tools/alerts_log.json 이 실행 앞뒤로 같아야 한다(E_REPO_TOUCHED).
종료 코드: 0 통과 · 1 불변식 실패(또는 --fail-on-diff 의 차이) · 2 사용법·환경 오류 · 3 비밀이 있어 시작 거부.
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import shutil
import sys
import tempfile
import unicodedata
from itertools import zip_longest
from pathlib import Path

import devlib

REPO_FILES = ("scores.json", "tools/push_state.json", "tools/alerts_log.json")


class UsageError(Exception):
    pass


def repo_snapshot(root: Path) -> dict:
    snap = {}
    for rel in REPO_FILES:
        p = root / rel
        snap[rel] = devlib.sha256_hex(p.read_bytes()) if p.is_file() else None
    return snap


def plan_runs(args) -> list:
    """[(Case, now, mode), ...] — manifest 순서, 사례 안에서는 now 순."""
    names = devlib.case_names()
    nows = sorted(set(args.now))
    for n in nows:
        if not devlib.NOW_RE.fullmatch(n):
            raise UsageError(f"--now 는 KST 'YYYY-MM-DDTHH:MM' 형식: {n}")
    if args.case:
        explicit, picked = set(), set()
        for pat in args.case:
            if pat in names:
                explicit.add(pat)
                picked.add(pat)
                continue
            hits = [n for n in names if fnmatch.fnmatchcase(n, pat)]
            if not hits:
                raise UsageError(f"알 수 없는 사례: {pat}")
            picked.update(hits)
        selected = [n for n in names if n in picked]
    else:
        explicit = set()
        selected = list(dict.fromkeys(name for name, _, _ in devlib.default_matrix()))
    runs, no_now = [], []
    for name in selected:
        case = devlib.load_case(name)
        case_nows = nows or case.nows
        if not case_nows:
            if name in explicit:
                raise UsageError(f"{name}: 기본 now 없음 — --now 를 준다")
            no_now.append(name)
            continue
        mode = case.mode if (case.kind == "wait" or not args.mode) else args.mode
        runs.extend((case, now, mode) for now in case_nows)
    if not runs:
        raise UsageError(f"{', '.join(no_now) or '(없음)'}: 기본 now 없음 — --now 를 준다")
    return runs


def print_list() -> None:
    m = devlib.manifest()
    rows = [("이름", "종류", "기준", "now", "쓰는 항목")]
    for kind, key in (("fixture", "fixtures"), ("derived", "derived"), ("sim", "sim"), ("wait", "wait")):
        for e in m.get(key) or []:
            base = e["source_sha"][:7] if kind == "fixture" else e.get("base", "")
            rows.append((e["name"], kind, base, ", ".join(e.get("nows") or []) or "-",
                         ", ".join(e.get("used_by") or []) or "-"))
    def width(s):   # 화면 폭(한글 등 전각은 2칸)
        return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in s)

    w = [max(width(r[i]) for r in rows) for i in range(4)]
    for r in rows:
        print("  ".join(r[i] + " " * (w[i] - width(r[i])) for i in range(4)) + "  " + r[4])


def run_line(r) -> str:
    c, ml = r.counts(), r.max_len()
    status = "OK" if r.ok else "FAIL"
    brief_len = ml["brief_body"] if c["brief"] else "-"
    e = "-" if r.exit_code is None else r.exit_code
    return (f"{status:<4} {r.case or '(custom)':<22} {r.now} {r.mode:<4} exit={e} kr={c['score_kr']} "
            f"us={c['score_us']} brief={c['brief']} brief_len={brief_len} score_body_max={ml['score_body']} "
            f"title_max={ml['title']}")


def message_line(m) -> str:
    n = m.get("notification") if isinstance(m, dict) and isinstance(m.get("notification"), dict) else {}
    data = m.get("data") if isinstance(m, dict) else None
    topic = m.get("topic") if isinstance(m, dict) else None
    return f"{topic} | {n.get('title')} | {n.get('body')} | {json.dumps(data, ensure_ascii=False, separators=(',', ':'))}"


def signature(r, ignores) -> tuple:
    def clean(s):
        for rx in ignores:
            s = rx.sub("", s)
        return s
    bm = r.by_market
    return (bm["kr"], bm["us"], len(r.brief_messages)), [clean(message_line(m)) for m in r.messages]


def materialize_ref(repo: Path, ref: str, dest: Path):
    """REF 의 tools/*.py 를 dest/tools 에 꺼낸다 → (push_alerts 경로, 커밋 sha)."""
    sha = devlib.git_text(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
    if not sha:
        raise UsageError(f"기준 ref 를 찾지 못함: {ref}")
    listing = devlib.git_text(repo, "ls-tree", "--name-only", sha, "tools/") or ""
    files = [p for p in listing.splitlines() if p.endswith(".py") and p.count("/") == 1]
    if "tools/push_alerts.py" not in files:
        raise UsageError(f"{ref} 에 tools/push_alerts.py 가 없음")
    (dest / "tools").mkdir(parents=True, exist_ok=True)
    for rel in files:
        (dest / rel).write_bytes(devlib.git(repo, "cat-file", "blob", f"{sha}:{rel}"))
    return dest / "tools" / "push_alerts.py", sha


def main(argv=None) -> int:
    devlib.setup_stdout()
    if os.environ.get(devlib.SECRET_ENV, "").strip():
        print(devlib.SECRET_REFUSAL, file=sys.stderr)
        return 3
    ap = argparse.ArgumentParser(prog="replay_push", description="push_alerts.py 재생(비밀·네트워크 없음)")
    ap.add_argument("--case", action="append", default=[], metavar="이름|glob", help="사례(여러 번, glob 허용)")
    ap.add_argument("--now", action="append", default=[], metavar="YYYY-MM-DDTHH:MM", help="고른 사례의 now 를 이 값들로(KST)")
    ap.add_argument("--mode", choices=["dry", "sim"], help="대기 사례가 아닌 것의 모드")
    ap.add_argument("--push-alerts", metavar="경로", help="재생할 파일(기본 tools/push_alerts.py)")
    ap.add_argument("--json", metavar="출력.json", help="결과 전체를 JSON 으로(저장소 밖 경로)")
    ap.add_argument("--list", action="store_true", help="사례 표를 출력하고 끝낸다")
    ap.add_argument("--verbose", action="store_true", help="메시지마다 topic | title | body | data 출력")
    ap.add_argument("--baseline-ref", metavar="git-ref", help="이 ref 의 push_alerts 와 결과 비교(정보)")
    ap.add_argument("--diff-ignore", action="append", default=[], metavar="정규식", help="비교 전에 양쪽에서 지울 부분")
    ap.add_argument("--fail-on-diff", action="store_true", help="기준 대비 차이가 있으면 exit 1")
    ap.add_argument("--root", metavar="폴더", help="저장소 루트(기본: 이 파일 기준, 시험용)")
    args = ap.parse_args(argv)

    root = Path(args.root).resolve() if args.root else devlib.REPO_ROOT
    try:
        if args.list:
            print_list()
            return 0
        if (args.diff_ignore or args.fail_on_diff) and not args.baseline_ref:
            raise UsageError("--diff-ignore·--fail-on-diff 는 --baseline-ref 와 함께만 쓴다")
        try:
            ignores = [re.compile(x) for x in args.diff_ignore]
        except re.error as e:
            raise UsageError(f"--diff-ignore 정규식 오류: {e}")
        runs = plan_runs(args)
        pa = Path(args.push_alerts).resolve() if args.push_alerts else root / "tools" / "push_alerts.py"
        if not pa.is_file():
            raise UsageError(f"push_alerts 파일 없음: {pa.as_posix()}")
        json_out = Path(args.json).resolve() if args.json else None
        if json_out is not None and devlib.is_within(json_out, root):
            raise UsageError("저장소 안에는 쓰지 않습니다 — --json 은 저장소 밖 경로로")
        base_repo = None
        if args.baseline_ref:
            base_repo = root if devlib.is_git_root(root) else devlib.history_repo()
            if base_repo is None or devlib.git_text(base_repo, "rev-parse", "--git-dir") is None:
                raise UsageError("git 저장소가 없어 --baseline-ref 를 쓸 수 없음(MS_DEV_REPO 로 지정)")
    except (UsageError, ValueError, FileNotFoundError) as e:
        print(f"replay_push: {e}", file=sys.stderr)
        return 2

    base_dir = None
    try:
        base_pa = base_sha = None
        if args.baseline_ref:
            base_dir = Path(tempfile.mkdtemp(prefix="msbase-"))
            try:
                base_pa, base_sha = materialize_ref(base_repo, args.baseline_ref, base_dir)
            except UsageError as e:
                print(f"replay_push: {e}", file=sys.stderr)
                return 2
        n_cases = len({c.name for c, _, _ in runs})
        pa_sha = devlib.sha256_hex(devlib.lf(pa.read_bytes()))[:12]
        print(f"replay_push: push_alerts={devlib.rel_or_abs(pa, root)} (sha256 {pa_sha}) · 케이스 {n_cases} · 실행 {len(runs)}")
        lint = devlib.lint_status()
        print("문구 검사: lint_copy 사용" if lint == "lint_copy" else "문구 검사: 생략(lint_copy 없음)")
        repo_before = repo_snapshot(root)
        results, diffs = [], []
        for case, now, mode in runs:
            r = devlib.replay(case, now=now, mode=mode, push_alerts=pa)
            results.append(r)
            print(run_line(r))
            for fl in r.failures:
                print(f"     - {fl}")
            if args.verbose:
                for m in r.messages:
                    print(f"    {message_line(m)}")
            if base_pa is not None:
                rb = devlib.replay(case, now=now, mode=mode, push_alerts=base_pa)
                (bc, bm), (cc, cm) = signature(rb, ignores), signature(r, ignores)
                if (bc, bm) != (cc, cm):
                    items = [(x, y) for x, y in zip_longest(bm, cm) if x != y][:3]
                    diffs.append({"case": case.name, "now": now, "mode": mode,
                                  "base_counts": {"score_kr": bc[0], "score_us": bc[1], "brief": bc[2]},
                                  "counts": {"score_kr": cc[0], "score_us": cc[1], "brief": cc[2]},
                                  "items": [{"base": x, "now": y} for x, y in items]})
        if base_pa is not None:
            print(f"기준 대비 차이: 실행 {len(runs)} 중 {len(diffs)}")
            print(f"  기준: {args.baseline_ref} = {base_sha[:7]}"
                  + (f" · 비교 전 지움: {' · '.join(args.diff_ignore)}" if args.diff_ignore else ""))
            for d in diffs:
                b, c = d["base_counts"], d["counts"]
                print(f"  {d['case']} {d['now']} {d['mode']}: kr {b['score_kr']}→{c['score_kr']} · "
                      f"us {b['score_us']}→{c['score_us']} · brief {b['brief']}→{c['brief']}")
                for it in d["items"]:
                    print(f"    - 기준: {it['base']}")
                    print(f"    + 지금: {it['now']}")
        repo_after = repo_snapshot(root)
        touched = [rel for rel in REPO_FILES if repo_before[rel] != repo_after[rel]]
        if touched:
            print(f"E_REPO_TOUCHED: 저장소 파일이 바뀜 — {', '.join(touched)}")
        else:
            print("저장소 파일 불변 확인: " + " · ".join(rel for rel in REPO_FILES if repo_after[rel] is not None))
        passed = sum(1 for r in results if r.ok)
        if json_out is not None:
            doc = {"v": 1, "tool": "replay_push",
                   "push_alerts": {"path": devlib.rel_or_abs(pa, root), "sha256_12": pa_sha},
                   "lint": lint, "runs": [r.to_json() for r in results],
                   "summary": {"cases": n_cases, "runs": len(results), "passed": passed,
                               "failed": len(results) - passed},
                   "repo_untouched": not touched}
            if base_pa is not None:
                doc["baseline"] = {"ref": args.baseline_ref, "sha": base_sha, "runs": len(runs),
                                   "diff_runs": len(diffs), "diffs": diffs}
            json_out.parent.mkdir(parents=True, exist_ok=True)
            with open(json_out, "w", encoding="utf-8", newline="\n") as fp:
                json.dump(doc, fp, ensure_ascii=False, indent=1)
                fp.write("\n")
        print(f"요약: 케이스 {n_cases} · 실행 {len(results)} · 통과 {passed} · 실패 {len(results) - passed}")
        failed = passed != len(results) or bool(touched) or (args.fail_on_diff and bool(diffs))
        return 1 if failed else 0
    finally:
        if base_dir is not None:
            shutil.rmtree(base_dir, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
