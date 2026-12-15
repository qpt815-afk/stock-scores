#!/usr/bin/env python3
"""_replay_shim — 푸시 재생의 자식 프로세스 진입점. devlib.replay 가 사본 폴더에서 부른다(직접 쓰지 않는다).

python -X utf8 -B _replay_shim.py <사본> <dry|sim|wait> <실패 토픽 쉼표목록> -- <push_alerts 인자…>

순서: 비밀 확인 → 네트워크 차단 → push_alerts 를 모듈로 적재 → Sender 감시(dry·wait) 또는 모의 발송(sim)
      → main() 호출 → <사본>/out/meta.json 기록.
종료 코드: push_alerts 의 종료 코드. 97 비밀이 있음, 98 dry 인데 비-dry 발송 시도, 99 적재·계약 오류.
"""
import importlib.util
import json
import os
import socket
import sys
import traceback

EXIT_SECRET, EXIT_NON_DRY, EXIT_CONTRACT = 97, 98, 99


def _flush():
    for s in (sys.stdout, sys.stderr):
        try:
            s.flush()
        except Exception:
            pass


def main():
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    argv = sys.argv[1:]
    if len(argv) < 4 or argv[3] != "--" or argv[1] not in ("dry", "sim", "wait"):
        print("usage: _replay_shim.py <사본> <dry|sim|wait> <실패 토픽> -- <인자…>", file=sys.stderr)
        return EXIT_CONTRACT
    sandbox, mode, fail_csv, pa_args = argv[0], argv[1], argv[2], argv[4:]
    fail_topics = {t for t in fail_csv.split(",") if t}
    out_dir = os.path.join(sandbox, "out")
    os.makedirs(out_dir, exist_ok=True)
    meta = {"exit": None, "network_attempts": [], "non_dry": False, "contract": None}

    def write_meta():
        with open(os.path.join(out_dir, "meta.json"), "w", encoding="utf-8", newline="\n") as fp:
            json.dump(meta, fp, ensure_ascii=False)

    def finish(code):
        meta["exit"] = code
        write_meta()
        _flush()
        return code

    # 1) 비밀이 있으면 시작하지 않는다(부모의 허용 목록 환경과 겹친 이중 안전장치).
    if os.environ.get("FCM_SERVICE_ACCOUNT", "").strip():
        print("replay: FCM_SERVICE_ACCOUNT 가 자식 환경에 있음 — 시작하지 않음", file=sys.stderr)
        return finish(EXIT_SECRET)

    # 2) 네트워크 차단: 시도는 기록하고 OSError 로 막는다(삼켜진 예외라도 기록이 남는다).
    def blocker(api, is_method):
        def blocked(*args, **kwargs):
            target = args[1] if is_method and len(args) > 1 else (args[0] if args and not is_method else None)
            meta["network_attempts"].append({"api": api, "target": repr(target)[:200]})
            write_meta()
            raise OSError("replay: network blocked")
        return blocked

    socket.socket.connect = blocker("socket.connect", True)
    socket.socket.connect_ex = blocker("socket.connect_ex", True)
    socket.socket.sendto = blocker("socket.sendto", True)
    socket.create_connection = blocker("socket.create_connection", False)
    socket.getaddrinfo = blocker("socket.getaddrinfo", False)
    socket.gethostbyname = blocker("socket.gethostbyname", False)
    socket.gethostbyname_ex = blocker("socket.gethostbyname_ex", False)

    # 3) push_alerts 를 사본에서 모듈로 적재한다(모듈 이름이 __main__ 이 아니라 자동 실행되지 않는다).
    here = os.path.normcase(os.path.dirname(os.path.abspath(__file__)))
    sys.path[:] = [p for p in sys.path if os.path.normcase(os.path.abspath(p or os.curdir)) != here]
    tools_dir = os.path.join(sandbox, "tools")
    sys.path.insert(0, tools_dir)
    pa_path = os.path.join(tools_dir, "push_alerts.py")
    try:
        spec = importlib.util.spec_from_file_location("push_alerts", pa_path)
        if spec is None or spec.loader is None:
            raise ImportError("spec 을 만들 수 없음")
        mod = importlib.util.module_from_spec(spec)
        sys.modules["push_alerts"] = mod
        spec.loader.exec_module(mod)
    except BaseException as e:
        traceback.print_exc()
        meta["contract"] = f"push_alerts 적재 실패 — {type(e).__name__}: {e}"[:300]
        return finish(EXIT_CONTRACT)
    for attr in ("Sender", "main"):
        if not callable(getattr(mod, attr, None)):
            meta["contract"] = f"push_alerts 에 {attr} 없음"
            return finish(EXIT_CONTRACT)
    Base = mod.Sender
    if not callable(getattr(Base, "send", None)):
        meta["contract"] = "push_alerts.Sender 에 send 없음"
        return finish(EXIT_CONTRACT)

    def default(o):
        return {"__unserializable__": f"{type(o).__name__}: {o!r}"[:200]}

    def nonstr_keys(o, path):
        bad = []
        if isinstance(o, dict):
            for k, v in o.items():
                p = f"{path}.{k}" if path else str(k)
                if not isinstance(k, str):
                    bad.append(p)
                bad.extend(nonstr_keys(v, p))
        elif isinstance(o, (list, tuple)):
            for i, v in enumerate(o):
                bad.extend(nonstr_keys(v, f"{path}[{i}]"))
        return bad

    def record(msg):
        rec = {"msg": msg}
        bad = nonstr_keys(msg, "")
        if bad:
            rec["nonstr_keys"] = bad
        try:
            line = json.dumps(rec, ensure_ascii=False, default=default)
        except (TypeError, ValueError) as e:
            line = json.dumps({"msg": {"__unserializable__": f"{type(e).__name__}: {e}"[:200]}}, ensure_ascii=False)
        with open(os.path.join(out_dir, "messages.jsonl"), "a", encoding="utf-8", newline="\n") as fp:
            fp.write(line + "\n")

    if mode in ("dry", "wait"):
        # 4) 발송을 기록하고, dry 가 아니면 즉시 멈춘다(원래 send 의 [dry-run] 출력은 그대로).
        orig_send = Base.send

        def watched_send(self, msg):
            record(msg)
            if getattr(self, "dry", None) is not True:
                meta["non_dry"] = True
                print("replay: dry 모드인데 Sender.dry 가 True 가 아님 — 발송 전에 멈춤", file=sys.stderr)
                finish(EXIT_NON_DRY)
                os._exit(EXIT_NON_DRY)
            return orig_send(self, msg)

        Base.send = watched_send
    else:
        # 5) 모의 발송: 부모의 비밀 없는 dry 초기화만 거치고 발송 코드는 없다. 성공으로 보고해 저장 경로를 사본 안에서 탄다.
        class SimSender(Base):
            def __init__(self, sa_json=None, dry=True):
                super().__init__(None, True)
                self.dry = False
                self.project = "replay-sim"
                print("· 재생 모의 발송 — 네트워크·비밀 없이 성공으로 간주")

            def send(self, msg):
                record(msg)
                topic = msg.get("topic") if isinstance(msg, dict) else None
                n = msg.get("notification") if isinstance(msg, dict) else None
                title = n.get("title") if isinstance(n, dict) else ""
                if isinstance(topic, str) and topic in fail_topics:
                    self.last_status = 500
                    self.failed = getattr(self, "failed", 0) + 1
                    print(f"  ✗ {topic} HTTP 500: replay-sim")
                    return False
                self.last_status = 200
                self.sent = getattr(self, "sent", 0) + 1
                print(f"  ✓ {topic}: {title}")
                return True

        mod.Sender = SimSender

    # 6) main() 호출
    sys.argv = [pa_path, *pa_args]
    try:
        rv = mod.main()
        code = int(rv) if isinstance(rv, int) else 0
    except SystemExit as e:
        if e.code is None:
            code = 0
        elif isinstance(e.code, int):
            code = int(e.code)
        else:
            print(e.code, file=sys.stderr)
            code = 1
    except BaseException:
        traceback.print_exc()
        code = 1
    # 7) 기록
    return finish(code)


if __name__ == "__main__":
    sys.exit(main())
