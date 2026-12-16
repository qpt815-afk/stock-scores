#!/usr/bin/env python3
"""smoke — 비밀 없는 CI(.github/workflows/web-smoke.yml)의 검사 단계를 로컬에서 같은 순서로 돌린다.

  python tools/dev/smoke.py
  python tools/dev/smoke.py --skip-node      # node 가 필요한 1)·2) 를 건너뜀으로

- STEPS 는 web-smoke.yml 의 run 명령과 같은 목록이다(test_dev_checks 가 순서까지 대조한다).
- 명령의 python 은 지금 쓰는 인터프리터(sys.executable)로 바꾸고, 자식 환경에서 FCM_SERVICE_ACCOUNT 를 뺀다.
- 실패해도 끝까지 돌리고 마지막 줄에 합계를 쓴다. 실패가 있으면 exit 1.
"""
from __future__ import annotations

import argparse
import os
import shlex
import subprocess
import sys
import time

import devlib

STEPS = [
    ("0) fixture 무결성", "python tools/dev/fixtures_build.py --check"),
    ("1) JS 구문 검사", "python tools/dev/check_js.py"),
    ("2) 앱 HTML 생성 검사", "python tools/dev/check_app_html.py"),
    ("3) 푸시 재생", "python tools/dev/replay_push.py"),
    ("4) 문구 검사", "python tools/dev/lint_copy.py"),
    ("5) 단위 시험", 'python -m unittest discover -s tools/dev/tests -p "test_*.py" -v'),
]
NODE_STEPS = ("1) JS 구문 검사", "2) 앱 HTML 생성 검사")


def step_argv(cmd: str) -> list:
    argv = shlex.split(cmd)
    if argv and argv[0] == "python":
        argv[0] = sys.executable
    return argv


def child_env() -> dict:
    env = dict(os.environ)
    env.pop(devlib.SECRET_ENV, None)
    env.update({"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"})
    return env


def main(argv=None) -> int:
    devlib.setup_stdout()
    ap = argparse.ArgumentParser(prog="smoke", description="web-smoke CI 단계를 로컬에서 같은 순서로")
    ap.add_argument("--skip-node", action="store_true", help="node 가 필요한 1)·2) 를 건너뛴다")
    args = ap.parse_args(argv)
    root = devlib.REPO_ROOT
    results = []
    for name, cmd in STEPS:
        if args.skip_node and name in NODE_STEPS:
            print(f"== {name}: 건너뜀(--skip-node)", flush=True)
            results.append("skip")
            continue
        print(f"== {name}: {cmd}", flush=True)
        t0 = time.monotonic()
        rc = subprocess.run(step_argv(cmd), cwd=str(root), env=child_env()).returncode
        sys.stdout.flush()
        took = time.monotonic() - t0
        if rc == 0:
            print(f"-> {name} 통과 ({took:.1f}초)", flush=True)
            results.append("pass")
        else:
            print(f"-> {name} 실패 (exit {rc}, {took:.1f}초)", flush=True)
            results.append("fail")
    p, f, s = results.count("pass"), results.count("fail"), results.count("skip")
    print(f"smoke: {len(STEPS)}단계 중 통과 {p} · 실패 {f} · 건너뜀 {s}")
    return 1 if f else 0


if __name__ == "__main__":
    sys.exit(main())
