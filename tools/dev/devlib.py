#!/usr/bin/env python3
"""devlib — tools/dev 검증 도구의 공용 도우미 (fixture · 푸시 재생 · git 이력 · 모듈 적재).

다른 시험 파일은 이렇게 쓴다(tools/dev 에는 __init__.py 가 없다):

    import _devpath  # noqa: F401   (tools/dev 를 import 경로에 넣는다)
    import devlib

    r = devlib.replay("inc0-1209am+force-us", now="2026-12-09T08:30")
    assert r.ok, r.failures

규칙
  - 표준 라이브러리만 쓴다.
  - 저장소 안에는 쓰지 않는다. 재생 사본은 tempfile.gettempdir() 아래(msreplay-*)에 만들고 끝나면 지운다.
  - 네트워크를 쓰지 않는다(git 은 로컬 저장소만 읽는다). 비밀을 읽지 않는다.
    FCM_SERVICE_ACCOUNT 가 비어 있지 않으면 재생을 시작하지 않는다.

push_alerts.py 가 재생을 위해 지키는 것
  1. import 해도 부작용이 없다(`if __name__ == "__main__": main()` 만).
  2. main() 은 sys.argv 를 읽고 --auto --dry-run --wait-for-brief --now --scores --state 를 받는다.
  3. FCM 발송은 모두 Sender(sa_json, dry).send(msg) -> bool 을 거친다. Sender 는 dry·sent·failed 속성을 가진다.
     그 밖의 Sender 속성은 main 이 getattr(sender, 이름, None) 으로 읽는다.
  4. 시각은 --now 하나에서만 얻는다.
  5. dry-run 에서는 파일을 쓰지 않고 네트워크를 쓰지 않는다.
  6. 모듈 최상위·dry·모의 경로의 import 는 표준 라이브러리와 tools/*.py 만 쓴다.
  7. state 를 쓸지는 sender.dry 하나로 판단한다.
"""
from __future__ import annotations

import dataclasses
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import types
from collections import namedtuple
from pathlib import Path

DEV_DIR = Path(__file__).resolve().parent
REPO_ROOT = DEV_DIR.parents[1]
FIXTURES_DIR = DEV_DIR / "fixtures"
SHIM = DEV_DIR / "_replay_shim.py"

LIMITS = {"title": 80, "score_body": 120, "brief_body": 160, "state_max_bytes": 40960, "fcm_payload_bytes": 4096}
HISTORY_UNTIL = "799676ec8df80a159678fa575914bdce70d76e47"   # 216커밋 창의 끝(그 시점 scores.json 최신은 e5ba948)
HISTORY_COUNT = 216
REPLAY_TIMEOUT = 60

KINDS = ("fixture", "derived", "sim", "wait")
_MANIFEST_KEY = {"fixture": "fixtures", "derived": "derived", "sim": "sim", "wait": "wait"}
MODE_OF_KIND = {"fixture": "dry", "derived": "dry", "sim": "sim", "wait": "wait"}
MODES = ("dry", "sim", "wait")
FIXTURE_FILES = ("scores.json", "push_state.json")
NOW_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}")

SECRET_ENV = "FCM_SERVICE_ACCOUNT"
SECRET_REFUSAL = ("replay_push: FCM_SERVICE_ACCOUNT 가 비어 있지 않아 시작하지 않습니다 — 재생은 비밀 없이만 돕니다. "
                  "env -u FCM_SERVICE_ACCOUNT 로 다시 실행하세요.")
# 재생 자식 프로세스에 넘기는 환경 변수(허용 목록). 비밀·토큰은 절대 넘기지 않는다.
CHILD_ENV_KEYS = ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP", "HOME", "USERPROFILE",
                  "LANG", "LC_ALL")
CHILD_ENV_EXTRA = {"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1",
                   "PYTHONHASHSEED": "0"}

# 메시지 불변식
MSG_KEYS = frozenset({"topic", "notification", "data", "android", "apns", "webpush", "fcm_options"})
TOPIC_RE = re.compile(r"[A-Za-z0-9\-_.~%]{1,900}")
DELTA_RE = re.compile(r"[+-]?[0-9]+(\.[0-9]+)?")
DATA_KINDS = ("score", "brief", "test")
MARKETS = ("kr", "us")
# 안드로이드 알림 채널 — push_alerts.py 와 같아야 한다. 브리핑은 팝업 채널 brief_alert(그 변경이 main 에 들어간 뒤 첫 브리핑부터)
# (예전 "brief" 는 기본 중요도라 팝업 없이 상태바에만 들어갔다). 옛 앱은 이 채널이 없어 매니페스트 기본(score)으로 뜬다.
SCORE_CHANNEL = "score"
BRIEF_CHANNEL = "brief_alert"
# 브리핑 팝업 값 — push_alerts.BRIEF_POPUP 과 같아야 한다(채널 없는 안드로이드 7 에서도 팝업). 값과 JSON 타입까지 본다.
BRIEF_POPUP = {"notification_priority": "PRIORITY_HIGH", "default_sound": True, "default_vibrate_timings": True}


def setup_stdout() -> None:
    """콘솔이 cp949 여도 국기 이모지 등에서 죽지 않게 stdout·stderr 를 UTF-8 로 바꾼다."""
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def git_blob_sha1(data: bytes) -> str:
    """git hash-object 와 같은 블롭 id."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def lf(data: bytes) -> bytes:
    """CRLF → LF (비교용 정규화)."""
    return data.replace(b"\r\n", b"\n")


def topic_of(ticker) -> str:
    """push_alerts.topic_of 와 같은 규칙: 's_' + [^A-Za-z0-9] → '_'."""
    return "s_" + re.sub(r"[^A-Za-z0-9]", "_", str(ticker))


def read_json_bytes(data: bytes):
    return json.loads(data.decode("utf-8"))


def posix(p) -> str:
    return Path(p).as_posix()


def rel_or_abs(p, root=None) -> str:
    """root 안이면 root 기준 상대 경로, 아니면 절대 경로(둘 다 / 구분)."""
    p = Path(p).resolve()
    root = Path(root or REPO_ROOT).resolve()
    try:
        return p.relative_to(root).as_posix()
    except ValueError:
        return p.as_posix()


def is_within(p, root) -> bool:
    try:
        Path(p).resolve().relative_to(Path(root).resolve())
        return True
    except ValueError:
        return False


# ─────────────────────────── manifest · 사례 ───────────────────────────
_MANIFEST_CACHE: dict = {}
_BYTES_CACHE: dict = {}


def read_manifest(path) -> dict:
    """manifest.json 을 바이트로 읽어 UTF-8 로 해독한다(v1)."""
    path = Path(path)
    m = read_json_bytes(path.read_bytes())
    if not isinstance(m, dict) or m.get("v") != 1:
        raise ValueError(f"manifest 버전을 읽을 수 없음(v1 만 지원): {posix(path)}")
    return m


def manifest(fixtures_dir=None) -> dict:
    """fixture 목록(manifest.json). 돌려주는 값은 사본이라 고쳐도 된다."""
    d = Path(fixtures_dir) if fixtures_dir else FIXTURES_DIR
    key = str(d.resolve())
    if key not in _MANIFEST_CACHE:
        _MANIFEST_CACHE[key] = read_manifest(d / "manifest.json")
    return json.loads(json.dumps(_MANIFEST_CACHE[key]))


def _entries(m: dict):
    for kind in KINDS:
        for e in m.get(_MANIFEST_KEY[kind]) or []:
            yield kind, e


def case_names(kind=None) -> list:
    """사례 이름(manifest 순서). kind: None|"fixture"|"derived"|"sim"|"wait"."""
    if kind is not None and kind not in KINDS:
        raise ValueError(f"kind 는 {KINDS} 중 하나: {kind!r}")
    return [e["name"] for k, e in _entries(manifest()) if kind is None or k == kind]


def kind_of(name: str) -> str:
    for k, e in _entries(manifest()):
        if e["name"] == name:
            return k
    raise ValueError(f"사례 없음: {name}")


def fixture_file(name: str, file: str) -> Path:
    """기본 fixture 파일 경로. 존재 여부는 확인하지 않는다(호출한 쪽이 exists() 로 본다)."""
    names = [e["name"] for e in manifest()["fixtures"]]
    if name not in names or file not in FIXTURE_FILES:
        raise ValueError(f"fixture 없음 — WS7 계약 fixtures 확인: {name}/{file}")
    return FIXTURES_DIR / name / file


def _fixture_bytes(name: str, file: str) -> bytes:
    p = fixture_file(name, file)
    key = str(p)
    if key not in _BYTES_CACHE:
        if not p.is_file():
            raise FileNotFoundError(f"fixture 없음 — WS7 계약 fixtures 확인: {name}/{file}")
        _BYTES_CACHE[key] = p.read_bytes()
    return _BYTES_CACHE[key]


@dataclasses.dataclass
class Case:
    name: str
    kind: str                      # fixture | derived | sim | wait
    base: str | None               # 파생·모의·대기의 기준 fixture 이름(기본 fixture 는 None)
    scores: dict
    state: dict | None
    nows: list
    mode: str                      # dry | sim | wait
    scores_bytes: bytes | None = None   # 바뀌지 않은 기본 fixture 면 원래 파일 바이트
    state_bytes: bytes | None = None
    used_by: tuple = ()
    note: str = ""
    source_sha: str | None = None


def _apply_ops(obj: dict, ops) -> None:
    for op in ops or []:
        keys = str(op["path"]).split(".")
        if op["op"] == "set":
            d = obj
            for k in keys[:-1]:
                if d.get(k) is None:
                    d[k] = {}
                if not isinstance(d[k], dict):
                    raise ValueError(f"set 경로 중간이 dict 가 아님: {op['path']}")
                d = d[k]
            d[keys[-1]] = json.loads(json.dumps(op["value"]))
        elif op["op"] == "del":
            d = obj
            for k in keys[:-1]:
                d = d.get(k) if isinstance(d, dict) else None
            if isinstance(d, dict):
                d.pop(keys[-1], None)
        else:
            raise ValueError(f"알 수 없는 연산: {op.get('op')!r}")


def force_pending(scores: dict, state, market: str, count: int, delta, since: str) -> dict:
    """scores[market] 를 파일 순서대로 보며 ticker 가 문자열이고 total 이 숫자인 첫 count 행을
    '기준선 = total - delta, 첫 거래일 since 에 같은 방향 변동을 본' 상태로 만든다."""
    if state is None:
        state = {"last": {}, "brief": {}}
    if not isinstance(state.get("last"), dict):
        state["last"] = {}
    if not isinstance(state.get("pending"), dict):
        state["pending"] = {}
    if not isinstance(state["pending"].get(market), dict):
        state["pending"][market] = {}
    last, pend = state["last"], state["pending"][market]
    picked = 0
    for r in scores.get(market) or []:
        if picked >= count:
            break
        if not isinstance(r, dict):
            continue
        t, total = r.get("ticker"), r.get("total")
        if not isinstance(t, str) or isinstance(total, bool) or not isinstance(total, (int, float)):
            continue
        last[t] = {"total": total - delta, "gate": r.get("gate_v3_0") or r.get("gate") or "", "date": since}
        pend[t] = {"dir": 1 if delta > 0 else -1, "n": 1, "td": since}
        picked += 1
    return state


def _apply_state_ops(scores: dict, state, ops):
    for op in ops or []:
        if op.get("op") != "force_pending":
            raise ValueError(f"알 수 없는 state 연산: {op.get('op')!r}")
        state = force_pending(scores, state, op["market"], int(op["count"]), op["delta"], op["since"])
    return state


def load_case(name: str) -> Case:
    """사례 하나를 깊은 복사로 만든다(원본 파일·다른 호출의 객체는 바뀌지 않는다)."""
    m = manifest()
    for kind, e in _entries(m):
        if e["name"] == name:
            break
    else:
        raise ValueError(f"사례 없음: {name}")
    if kind == "fixture":
        sb = _fixture_bytes(name, "scores.json")
        stb = _fixture_bytes(name, "push_state.json") if "push_state.json" in (e.get("files") or {}) else None
        return Case(name=name, kind=kind, base=None, scores=read_json_bytes(sb),
                    state=read_json_bytes(stb) if stb is not None else None,
                    nows=sorted(e.get("nows") or []), mode="dry", scores_bytes=sb, state_bytes=stb,
                    used_by=tuple(e.get("used_by") or ()), note=e.get("note", ""), source_sha=e.get("source_sha"))
    base_name = e["base"]
    if base_name not in [f["name"] for f in m["fixtures"]]:
        raise ValueError(f"{name}: 기준 fixture 없음: {base_name}")
    base = load_case(base_name)
    ops, state_ops = e.get("ops") or [], e.get("state_ops") or []
    scores, state = base.scores, base.state
    _apply_ops(scores, ops)
    state = _apply_state_ops(scores, state, state_ops)
    return Case(name=name, kind=kind, base=base_name, scores=scores, state=state,
                nows=sorted(e.get("nows") or []), mode=MODE_OF_KIND[kind],
                scores_bytes=None if ops else base.scores_bytes,
                state_bytes=None if state_ops else base.state_bytes,
                used_by=tuple(e.get("used_by") or ()), note=e.get("note", ""), source_sha=base.source_sha)


def load_fixture(name: str):
    """(scores, state|None) 깊은 복사. 파생·모의·대기 이름도 된다."""
    c = load_case(name)
    return c.scores, c.state


def default_matrix() -> list:
    """기본 재생 행렬 [(사례 이름, now, mode), ...] — 기본 → 파생 → 모의 → 대기, 사례 안에서는 now 순."""
    out = []
    for kind, e in _entries(manifest()):
        for now in sorted(e.get("nows") or []):
            out.append((e["name"], now, MODE_OF_KIND[kind]))
    return out


def facts_of(scores: dict, state) -> dict:
    """manifest 의 facts 와 같은 식으로 fixture 사실을 다시 계산한다."""
    sc, st = scores, state
    td, ses, sg = sc.get("trade_date"), sc.get("session"), sc.get("stale_guard")
    dq, h = sc.get("data_quality"), sc.get("health")
    if st is None:
        stf = None
    else:
        pend = st.get("pending")
        stf = {"format": "pending" if "pending" in st else "no-pending",
               "pending": {m: len(pend.get(m) or {}) for m in MARKETS} if isinstance(pend, dict) else None,
               "brief_kr": (st.get("brief") or {}).get("kr"),
               "last": len(st.get("last") or {})}
    return {
        "as_of16": sc["as_of"][:16],
        "as_of_suffix": len(sc["as_of"]) > 16,
        "keys": len(sc),
        "trade_date": {"kr": td.get("kr"), "us": td.get("us")} if isinstance(td, dict) else None,
        "confirmed": {m: (ses.get(m) or {}).get("confirmed") for m in MARKETS} if isinstance(ses, dict) else None,
        "intraday": {m: (ses.get(m) or {}).get("intraday") for m in MARKETS} if isinstance(ses, dict) else None,
        "stale_guard": sorted(sg) if isinstance(sg, dict) and sg else None,
        "us_filled": sc.get("us_filled"),
        "closed": {"kr": bool(sc.get("kr_closed")), "us": bool(sc.get("us_closed"))},
        "holiday": {"kr": sc.get("kr_holiday"), "us": sc.get("us_holiday")},
        "rows": {"kr": len(sc.get("kr") or []), "us": len(sc.get("us") or [])},
        "data_quality": {m: (dq.get(m) or {}).get("status") for m in MARKETS} if isinstance(dq, dict) else None,
        "health": {"status": h.get("status"), "streak": h.get("streak")} if isinstance(h, dict) else None,
        "state": stf,
    }


# ─────────────────────────── 문구 검사 연결(lint_copy 가 있으면) ───────────────────────────
_LINT: dict = {}


def _lint_load():
    """(모듈|None, 오류문|None). tools/dev/lint_copy.py 가 없으면 (None, None)."""
    if "v" not in _LINT:
        p = DEV_DIR / "lint_copy.py"
        mod, err = None, None
        if p.is_file():
            try:
                cur = sys.modules.get("lint_copy")
                if cur is not None and Path(getattr(cur, "__file__", "") or "").resolve() == p.resolve():
                    mod = cur
                else:
                    mod = import_from_path(p, "lint_copy")
                if not callable(getattr(mod, "check_text", None)):
                    mod, err = None, "lint_copy.check_text 없음"
            except Exception as e:  # 적재 실패는 조용히 넘기지 않고 E_LINT 로 드러낸다
                mod, err = None, f"lint_copy 적재 실패 — {type(e).__name__}: {e}"
        _LINT["v"] = (mod, err) if (mod or err) else (None, None)
    return _LINT["v"]


def lint_status() -> str:
    """'lint_copy'(문구 검사 켜짐) 또는 'skipped'(lint_copy 없음)."""
    mod, err = _lint_load()
    return "lint_copy" if (mod or err) else "skipped"


def _hit_get(h, key):
    return h.get(key) if isinstance(h, dict) else getattr(h, key, None)


# ─────────────────────────── 재생 ───────────────────────────
@dataclasses.dataclass
class ReplayResult:
    case: str | None
    kind: str
    now: str
    mode: str
    exit_code: int | None
    stdout: str
    stderr: str
    messages: list
    message_notes: list
    network_attempts: list
    written_files: dict
    deleted_files: list
    state_before_bytes: bytes | None
    state_after_bytes: bytes | None
    meta: dict
    fail_topics: tuple = ()
    timed_out: bool = False
    mask_names: tuple = ()
    push_alerts: str = ""
    lint: str = "skipped"
    failures: list = dataclasses.field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.failures

    @property
    def score_messages(self) -> list:
        return [m for m in self.messages if _kind(m) == "score"]

    @property
    def brief_messages(self) -> list:
        return [m for m in self.messages if _kind(m) == "brief"]

    @property
    def by_market(self) -> dict:
        out = {"kr": 0, "us": 0}
        for m in self.score_messages:
            mk = m["data"].get("market")
            if mk in out:
                out[mk] += 1
        return out

    @property
    def state_before(self):
        return _json_or_none(self.state_before_bytes)

    @property
    def state_after(self):
        return _json_or_none(self.state_after_bytes)

    @property
    def state_changed(self) -> bool:
        return self.state_before_bytes != self.state_after_bytes

    @property
    def state_bytes_after(self):
        return None if self.state_after_bytes is None else len(self.state_after_bytes)

    @property
    def sim_failed(self) -> int:
        """모의 발송에서 fail_topics 로 실패시킨 발송 수."""
        if self.mode != "sim":
            return 0
        return sum(1 for m in self.messages if _topic(m) in self.fail_topics)

    @property
    def sim_sent(self) -> int:
        return len(self.messages) - self.sim_failed if self.mode == "sim" else 0

    @property
    def stdout_tail(self) -> list:
        return self.stdout.splitlines()[-5:]

    def counts(self) -> dict:
        bm = self.by_market
        return {"score_kr": bm["kr"], "score_us": bm["us"], "brief": len(self.brief_messages),
                "messages": len(self.messages)}

    def max_len(self) -> dict:
        def mx(msgs, key):
            vals = [len(_notif(m).get(key)) for m in msgs if isinstance(_notif(m).get(key), str)]
            return max(vals) if vals else 0
        return {"brief_body": mx(self.brief_messages, "body"), "score_body": mx(self.score_messages, "body"),
                "title": mx(self.messages, "title")}

    def to_json(self) -> dict:
        return {
            "case": self.case, "kind": self.kind, "now": self.now, "mode": self.mode,
            "exit_code": self.exit_code, "ok": self.ok, "failures": list(self.failures),
            "counts": self.counts(), "max_len": self.max_len(),
            "messages": self.messages,
            "state": {"before_sha256": None if self.state_before_bytes is None else sha256_hex(self.state_before_bytes),
                      "after_sha256": None if self.state_after_bytes is None else sha256_hex(self.state_after_bytes),
                      "changed": self.state_changed},
            "written_files": sorted(self.written_files),
            "network_attempts": self.network_attempts,
            "stdout_tail": self.stdout_tail,
        }


def _json_or_none(b):
    if b is None:
        return None
    try:
        return read_json_bytes(b)
    except Exception:
        return None


def _notif(m) -> dict:
    n = m.get("notification") if isinstance(m, dict) else None
    return n if isinstance(n, dict) else {}


def _data(m):
    return m.get("data") if isinstance(m, dict) else None


def _kind(m):
    d = _data(m)
    return d.get("kind") if isinstance(d, dict) else None


def _topic(m):
    t = m.get("topic") if isinstance(m, dict) else None
    return t if isinstance(t, str) else None


def child_env() -> dict:
    """재생 자식 환경(허용 목록 + 고정값)."""
    env = {k: os.environ[k] for k in CHILD_ENV_KEYS if os.environ.get(k) is not None}
    env.update(CHILD_ENV_EXTRA)
    return env


_UNSET = object()


def _to_bytes(x, what: str):
    if x is None:
        return None
    if isinstance(x, (bytes, bytearray)):
        return bytes(x)
    if isinstance(x, (dict, list)):
        return json.dumps(x, ensure_ascii=False, indent=1).encode("utf-8")
    if isinstance(x, str):
        return x.encode("utf-8")
    if isinstance(x, os.PathLike):
        return Path(x).read_bytes()
    raise TypeError(f"{what}: dict·list·bytes·str·Path 만 됩니다 ({type(x).__name__})")


def _names_of(scores) -> tuple:
    names = []
    if isinstance(scores, dict):
        for mk in MARKETS:
            for r in scores.get(mk) or []:
                n = r.get("name") if isinstance(r, dict) else None
                if isinstance(n, str) and n.strip() and n not in names:
                    names.append(n)
    return tuple(names)


def _sandbox_path(sb: Path, rel: str) -> Path:
    p = Path(rel)
    if p.is_absolute() or ".." in p.parts or not p.parts:
        raise ValueError(f"extra_files 경로는 사본 안 상대 경로만: {rel!r}")
    return sb.joinpath(*p.parts)


def _snapshot(sb: Path) -> dict:
    snap = {}
    for p in sb.rglob("*"):
        if not p.is_file():
            continue
        rel = p.relative_to(sb).as_posix()
        parts = rel.split("/")
        if parts[0] == "out" or "__pycache__" in parts:
            continue
        snap[rel] = sha256_hex(p.read_bytes())
    return snap


def _push_args(mode: str, now: str, sb: Path) -> list:
    scores, state = str(sb / "in" / "scores.json"), str(sb / "in" / "push_state.json")
    if mode == "wait":
        return ["--wait-for-brief", "--dry-run", "--now", now, "--state", state]
    # dry·sim 모두 --dry-run 과 빈 비밀로만 실행한다. sim 은 SimSender 가 dry=False 로 보고해 사본 안 저장 경로를 탄다.
    return ["--auto", "--dry-run", "--now", now, "--scores", scores, "--state", state]


def _read_jsonl(p: Path):
    msgs, notes = [], []
    if p.is_file():
        for line in p.read_bytes().decode("utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                msgs.append(None)
                notes.append(["(기록 해독 실패)"])
                continue
            msgs.append(rec.get("msg") if isinstance(rec, dict) else None)
            notes.append(list(rec.get("nonstr_keys") or []) if isinstance(rec, dict) else [])
    return msgs, notes


def replay(case=None, *, scores=_UNSET, state=_UNSET, now=None, mode=None, extra_args=(), extra_files=None,
           fail_topics=(), push_alerts=None, timeout=REPLAY_TIMEOUT) -> ReplayResult:
    """push_alerts.py 를 사본에서 한 번 재생한다.

    case        사례 이름(또는 load_case 결과). 없으면 scores·state 를 직접 준다.
    scores      dict·bytes·Path. 생략하면 사례의 scores.
    state       dict·bytes·Path·None. 생략하면 사례의 state, None 이면 state 파일 없이 실행.
    now         KST 'YYYY-MM-DDTHH:MM'. 생략하면 사례의 첫 기본 now.
    mode        dry | sim | wait. 생략하면 사례의 모드(기본 fixture·파생 dry).
    extra_args  push_alerts 인자 끝에 붙인다.
    extra_files {사본 안 상대 경로: bytes|str|dict} — 실행 전에 둔다(예: tools/alerts_log.json).
    fail_topics 모의 발송(sim)에서 HTTP 500 으로 실패시킬 토픽.
    push_alerts 재생할 파일(기본 저장소 tools/push_alerts.py). 같은 폴더의 다른 *.py 도 사본에 복사한다.
    """
    if os.environ.get(SECRET_ENV, "").strip():
        raise RuntimeError(SECRET_REFUSAL)
    c = case if isinstance(case, Case) else (load_case(case) if case is not None else None)
    if scores is _UNSET:
        sc_bytes = None if c is None else (c.scores_bytes if c.scores_bytes is not None else _to_bytes(c.scores, "scores"))
        sc_obj = None if c is None else c.scores
    else:
        sc_bytes = _to_bytes(scores, "scores")
        sc_obj = scores if isinstance(scores, dict) else _json_or_none(sc_bytes)
    if state is _UNSET:
        st_bytes = None if c is None else (c.state_bytes if c.state_bytes is not None else _to_bytes(c.state, "state"))
    else:
        st_bytes = _to_bytes(state, "state")
    if now is None:
        if c is None or not c.nows:
            raise ValueError(f"{c.name if c else '(사례 없음)'}: 기본 now 없음 — now 를 준다")
        now = c.nows[0]
    if not isinstance(now, str) or not NOW_RE.fullmatch(now):
        raise ValueError(f"now 는 KST 'YYYY-MM-DDTHH:MM' 형식: {now!r}")
    mode = mode or (c.mode if c else "dry")
    if mode not in MODES:
        raise ValueError(f"mode 는 {MODES} 중 하나: {mode!r}")
    pa = Path(push_alerts) if push_alerts else REPO_ROOT / "tools" / "push_alerts.py"
    if not pa.is_file():
        raise FileNotFoundError(f"push_alerts 파일 없음: {posix(pa)}")
    fail_topics = tuple(str(t) for t in (fail_topics or ()))
    if any("," in t for t in fail_topics):
        raise ValueError("fail_topics 에는 쉼표를 쓸 수 없다")

    sb = Path(tempfile.mkdtemp(prefix="msreplay-"))
    try:
        tools = sb / "tools"
        tools.mkdir()
        (tools / "push_alerts.py").write_bytes(pa.read_bytes())
        for p in sorted(pa.resolve().parent.glob("*.py")):   # 같은 폴더의 보조 모듈(하위 폴더 tools/dev 는 제외된다)
            if p.name == "push_alerts.py" or p.resolve() == pa.resolve():
                continue
            (tools / p.name).write_bytes(p.read_bytes())
        (sb / "in").mkdir()
        if sc_bytes is not None:
            (sb / "in" / "scores.json").write_bytes(sc_bytes)
        if st_bytes is not None:
            (sb / "in" / "push_state.json").write_bytes(st_bytes)
        for rel, content in (extra_files or {}).items():
            dest = _sandbox_path(sb, rel)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(_to_bytes(content, f"extra_files[{rel!r}]") or b"")
        (sb / "out").mkdir()
        before = _snapshot(sb)
        cmd = [sys.executable, "-X", "utf8", "-B", str(SHIM), str(sb), mode, ",".join(fail_topics), "--",
               *_push_args(mode, now, sb), *[str(a) for a in extra_args]]
        timed_out = False
        try:
            p = subprocess.run(cmd, cwd=str(sb), env=child_env(), capture_output=True, timeout=timeout)
            rc, out_b, err_b = p.returncode, p.stdout, p.stderr
        except subprocess.TimeoutExpired as e:
            rc, out_b, err_b, timed_out = None, e.stdout or b"", e.stderr or b"", True
        after = _snapshot(sb)
        written = {rel: (sb / rel).read_bytes() for rel, h in after.items() if before.get(rel) != h}
        deleted = sorted(rel for rel in before if rel not in after)
        meta = _json_or_none((sb / "out" / "meta.json").read_bytes()) if (sb / "out" / "meta.json").is_file() else None
        meta = meta if isinstance(meta, dict) else {}
        msgs, notes = _read_jsonl(sb / "out" / "messages.jsonl")
        st_after_p = sb / "in" / "push_state.json"
        st_after = st_after_p.read_bytes() if st_after_p.is_file() else None
    finally:
        shutil.rmtree(sb, ignore_errors=True)

    exit_code = meta.get("exit") if isinstance(meta.get("exit"), int) else rc
    r = ReplayResult(
        case=c.name if c else None, kind=c.kind if c else "custom", now=now, mode=mode, exit_code=exit_code,
        stdout=out_b.decode("utf-8", errors="replace").replace("\r\n", "\n"),
        stderr=err_b.decode("utf-8", errors="replace").replace("\r\n", "\n"),
        messages=msgs, message_notes=notes, network_attempts=list(meta.get("network_attempts") or []),
        written_files=written, deleted_files=deleted, state_before_bytes=st_bytes, state_after_bytes=st_after,
        meta=meta, fail_topics=fail_topics, timed_out=timed_out, mask_names=_names_of(sc_obj),
        push_alerts=rel_or_abs(pa), lint=lint_status())
    r.failures = check_invariants(r)
    return r


def _is_argparse_error(r: ReplayResult) -> bool:
    return r.exit_code == 2 and re.search(r"(?m)^usage: ", r.stderr) is not None and ": error: " in r.stderr


def _last_line(text: str) -> str:
    lines = [ln for ln in text.splitlines() if ln.strip()]
    return lines[-1][:200] if lines else ""


def check_invariants(r: ReplayResult) -> list:
    """재생 결과에서 불변식 위반 목록 ["<코드>: <설명>", ...] 을 다시 계산한다."""
    f = []
    dry_like = r.mode in ("dry", "wait")
    if r.timed_out:
        f.append(f"E_TIMEOUT: {REPLAY_TIMEOUT}초 초과")
    contract = r.meta.get("contract")
    if contract:
        f.append(f"E_CONTRACT: {contract}")
    elif r.exit_code == 99 and not r.meta:
        f.append("E_CONTRACT: 재생 껍데기가 push_alerts 를 적재하지 못함(exit 99)")
    elif _is_argparse_error(r):
        f.append(f"E_CONTRACT: 인자 거부(argparse) — {_last_line(r.stderr)}")
    if r.meta.get("non_dry"):
        f.append("E_NON_DRY: dry 모드인데 Sender.dry 가 True 가 아닌 상태로 발송 시도")
    if not any(x.startswith(("E_TIMEOUT", "E_CONTRACT", "E_NON_DRY")) for x in f):
        expected = 1 if (r.mode == "sim" and r.sim_failed >= 1 and r.sim_sent == 0) else 0
        if r.exit_code != expected:
            tail = _last_line(r.stderr) or _last_line(r.stdout)
            f.append(f"E_EXIT: 종료 코드 {r.exit_code} ≠ 기대 {expected}" + (f" — {tail}" if tail else ""))
    if dry_like:
        st_rel = "in/push_state.json"
        if st_rel in r.written_files or st_rel in r.deleted_files:
            how = ("새로 생김" if r.state_before_bytes is None else
                   "사라짐" if st_rel in r.deleted_files else "바이트가 바뀜")
            f.append(f"E_STATE_WRITE: {st_rel} {how}")
        stray = sorted((set(r.written_files) | set(r.deleted_files)) - {st_rel})
        if stray:
            f.append(f"E_STRAY_WRITE: 사본 안에서 파일이 생기거나 바뀜 — {', '.join(stray)}")
    if r.network_attempts:
        first = ", ".join(f"{a.get('api')}({a.get('target')})" for a in r.network_attempts[:3])
        f.append(f"E_NETWORK: 네트워크 시도 {len(r.network_attempts)}건 — {first}")
    lint_mod, lint_err = _lint_load()
    briefs = 0
    for i, m in enumerate(r.messages):
        f.extend(_check_message(i, m, r.message_notes[i] if i < len(r.message_notes) else [], lint_mod, lint_err,
                                r.mask_names))
        if _kind(m) == "brief":
            briefs += 1
    if briefs >= 2:
        f.append(f"E_MULTI_BRIEF: 한 실행에 brief {briefs}건")
    if r.mode == "sim":
        f.extend(_check_sim_state(r))
    return f


def _check_message(i: int, m, notes, lint_mod, lint_err, mask) -> list:
    f = []
    if not isinstance(m, dict):
        return [f"E_MSG_SHAPE: 메시지 {i} 가 dict 가 아님({type(m).__name__})"]
    extra = sorted(set(map(str, m)) - MSG_KEYS)
    if extra:
        f.append(f"E_MSG_SHAPE: 메시지 {i} 최상위 키 허용 밖 — {', '.join(extra)}")
    topic = m.get("topic")
    if not isinstance(topic, str) or not TOPIC_RE.fullmatch(topic):
        f.append(f"E_MSG_SHAPE: 메시지 {i} topic 이 없거나 형식이 아님 — {topic!r}"[:200])
    n = m.get("notification")
    title = body = None
    if not isinstance(n, dict):
        f.append(f"E_MSG_SHAPE: 메시지 {i} notification 이 dict 가 아님")
    else:
        title, body = n.get("title"), n.get("body")
        for key, val in (("title", title), ("body", body)):
            if not isinstance(val, str) or not val:
                f.append(f"E_MSG_SHAPE: 메시지 {i} notification.{key} 가 비었거나 문자열이 아님")
    for path in notes or []:
        code = "E_DATA_TYPE" if path == "data" or str(path).startswith("data.") else "E_MSG_SHAPE"
        f.append(f"{code}: 메시지 {i} 문자열이 아닌 키 — {path}")
    d = m.get("data")
    kind = None
    if not isinstance(d, dict):
        f.append(f"E_DATA_TYPE: 메시지 {i} data 가 dict 가 아님")
    else:
        bad = [f"{k!r}={v!r}" for k, v in d.items() if not isinstance(k, str) or not isinstance(v, str)]
        if bad:
            f.append(f"E_DATA_TYPE: 메시지 {i} 문자열이 아닌 키·값 — {', '.join(bad)}"[:300])
        kind = d.get("kind")
        if kind not in DATA_KINDS:
            f.append(f"E_KIND: 메시지 {i} data.kind={kind!r}")
        if "install_id" in d:
            f.append(f"E_INSTALL_ID: 메시지 {i} data 에 install_id")
        android = m.get("android") if isinstance(m.get("android"), dict) else {}
        an = android.get("notification") if isinstance(android.get("notification"), dict) else {}
        channel = an.get("channel_id")
        if kind == "score":
            miss = [k for k in ("kind", "ticker", "market", "delta") if k not in d]
            why = []
            if miss:
                why.append(f"빠진 키 {', '.join(miss)}")
            if "ticker" in d and topic != topic_of(d.get("ticker")):
                why.append(f"topic {topic!r} ≠ {topic_of(d.get('ticker'))!r}")
            if "market" in d and d.get("market") not in MARKETS:
                why.append(f"market={d.get('market')!r}")
            if "delta" in d and not (isinstance(d.get("delta"), str) and DELTA_RE.fullmatch(d["delta"])):
                why.append(f"delta={d.get('delta')!r}")
            if channel != SCORE_CHANNEL:
                why.append(f"channel_id={channel!r}")
            if why:
                f.append(f"E_TOPIC: 메시지 {i} score — {'; '.join(why)}")
        elif kind == "brief":
            why = []
            if topic != "brief_kr":
                why.append(f"topic={topic!r}")
            if channel != BRIEF_CHANNEL:
                why.append(f"channel_id={channel!r}")
            off = [k for k, v in BRIEF_POPUP.items() if an.get(k) != v or type(an.get(k)) is not type(v)]
            if off:
                why.append("팝업 값 " + ", ".join(f"{k}={an.get(k)!r}" for k in off))
            if why:
                f.append(f"E_TOPIC: 메시지 {i} brief — {'; '.join(why)}")
            if "ticker" in d:
                f.append(f"E_BRIEF_TICKER: 메시지 {i} brief data 에 ticker")
    if isinstance(title, str) and len(title) > LIMITS["title"]:
        f.append(f"E_LEN: 메시지 {i} 제목 {len(title)}자 > {LIMITS['title']}")
    if isinstance(body, str):
        lim = LIMITS["score_body"] if kind == "score" else LIMITS["brief_body"] if kind == "brief" else None
        if lim is not None and len(body) > lim:
            f.append(f"E_LEN: 메시지 {i} {kind} 본문 {len(body)}자 > {lim}")
    try:
        size = len(json.dumps({"notification": n, "data": d}, ensure_ascii=False).encode("utf-8"))
    except (TypeError, ValueError):
        size = None
    if size is not None and size > LIMITS["fcm_payload_bytes"]:
        f.append(f"E_PAYLOAD_SIZE: 메시지 {i} {size}바이트 > {LIMITS['fcm_payload_bytes']}")
    if lint_err:
        f.append(f"E_LINT: {lint_err}")
    elif lint_mod is not None:
        for key, val in (("제목", title), ("본문", body)):
            if not isinstance(val, str) or not val:
                continue
            for h in lint_mod.check_text(val, profile="repo", mask=tuple(mask)) or []:
                if _hit_get(h, "severity") == "error" and not _hit_get(h, "allowed_by"):
                    f.append(f"E_LINT: 메시지 {i} {key} '{_hit_get(h, 'word')}' ({_hit_get(h, 'category')})")
    return f


def _check_sim_state(r: ReplayResult) -> list:
    if r.state_after_bytes is None:
        return ["E_SIM_STATE: 모의 실행 뒤 state 파일이 없음"]
    f = []
    st = r.state_after
    if not isinstance(st, dict):
        return ["E_SIM_STATE: state 가 JSON 객체가 아님"]
    if not isinstance(st.get("last"), dict):
        f.append("E_SIM_STATE: state.last 가 dict 가 아님")
    if len(r.state_after_bytes) > LIMITS["state_max_bytes"]:
        f.append(f"E_SIM_STATE: state {len(r.state_after_bytes)}바이트 > {LIMITS['state_max_bytes']}")
    if r.state_changed and not str(st.get("updated_at") or "").startswith(r.now[:10]):
        f.append(f"E_SIM_STATE: 바뀐 state 의 updated_at={st.get('updated_at')!r} 가 {r.now[:10]} 로 시작하지 않음")
    return f


# ─────────────────────────── git 이력 ───────────────────────────
HistoryEntry = namedtuple("HistoryEntry", "sha committed_at data")


class HistoryUnavailable(Exception):
    """git 이력이 없음(.git 없음·얕은 클론·창 끝 커밋 없음·개수 부족). 이력 시험은 skip 한다."""


def git_env() -> dict:
    env = dict(os.environ)
    env["MSYS_NO_PATHCONV"] = "1"
    env.pop(SECRET_ENV, None)
    return env


def git(repo, *args, check=True):
    """git -C repo <args> 의 stdout 바이트. 실패하면 check=True 면 CalledProcessError, 아니면 None."""
    p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, env=git_env())
    if p.returncode != 0:
        if check:
            raise subprocess.CalledProcessError(p.returncode, p.args, p.stdout, p.stderr)
        return None
    return p.stdout


def git_text(repo, *args):
    out = git(repo, *args, check=False)
    return None if out is None else out.decode("utf-8", errors="replace").strip()


def is_git_root(path) -> bool:
    """path 가 git 작업 트리의 맨 위인지(.git 파일·폴더가 있고 rev-parse 가 같은 곳을 가리킴)."""
    path = Path(path)
    if not (path / ".git").exists():
        return False
    top = git_text(path, "rev-parse", "--show-toplevel")
    try:
        return bool(top) and Path(top).resolve() == path.resolve()
    except OSError:
        return False


def has_commit(repo, sha: str) -> bool:
    return git(repo, "cat-file", "-e", f"{sha}^{{commit}}", check=False) is not None


def history_repo():
    """이력을 읽을 저장소: MS_DEV_REPO → (얕지 않은 클론이고 창 끝 커밋이 있으면) REPO_ROOT → None."""
    env = os.environ.get("MS_DEV_REPO", "").strip()
    if env:
        return Path(env)
    if (REPO_ROOT / ".git").exists() and git_text(REPO_ROOT, "rev-parse", "--is-shallow-repository") == "false" \
            and has_commit(REPO_ROOT, HISTORY_UNTIL):
        return REPO_ROOT
    return None


def take_repo_arg(argv=None):
    """argv(기본 sys.argv)에서 '--repo 경로'·'--repo=경로' 를 빼내 MS_DEV_REPO 에 넣는다. 경로를 돌려준다."""
    argv = sys.argv if argv is None else argv
    found = None
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--repo" and i + 1 < len(argv):
            found = argv[i + 1]
            del argv[i:i + 2]
            continue
        if a.startswith("--repo="):
            found = a.split("=", 1)[1]
            del argv[i]
            continue
        i += 1
    if found:
        os.environ["MS_DEV_REPO"] = found
    return found


def _history_commits(repo, until: str, count: int, path: str) -> list:
    if repo is None:
        raise HistoryUnavailable("git 이력 없음 — MS_DEV_REPO 또는 --repo 로 저장소를 지정")
    shallow = git_text(repo, "rev-parse", "--is-shallow-repository")
    if shallow is None:
        raise HistoryUnavailable(f"git 저장소가 아님: {posix(repo)}")
    if shallow == "true":
        raise HistoryUnavailable("얕은 클론 — 이력이 모자람")
    if not has_commit(repo, until):
        raise HistoryUnavailable(f"창 끝 커밋 없음: {until}")
    out = git_text(repo, "log", "--format=%H%x09%cI", "-n", str(count), until, "--", path)
    rows = [ln.split("\t", 1) for ln in (out or "").splitlines() if "\t" in ln]
    if len(rows) < count:
        raise HistoryUnavailable(f"{path} 를 바꾼 커밋이 {len(rows)}개뿐(필요 {count})")
    return [(sha, at) for sha, at in rows]


def iter_scores_history(repo=None, until=HISTORY_UNTIL, count=HISTORY_COUNT, path="scores.json"):
    """scores_history 와 같지만 한 번에 하나씩 읽는다(최신 → 과거)."""
    repo = history_repo() if repo is None else repo
    commits = _history_commits(repo, until, count, path)
    proc = subprocess.Popen(["git", "-C", str(repo), "cat-file", "--batch"], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, env=git_env())
    try:
        for sha, at in commits:
            proc.stdin.write(f"{sha}:{path}\n".encode("utf-8"))
            proc.stdin.flush()
            header = proc.stdout.readline().split()
            if len(header) != 3 or header[1] != b"blob":
                raise HistoryUnavailable(f"{sha[:7]}:{path} 를 읽지 못함")
            size = int(header[2])
            data = b""
            while len(data) < size:
                chunk = proc.stdout.read(size - len(data))
                if not chunk:
                    raise HistoryUnavailable(f"{sha[:7]}:{path} 가 중간에 끊김")
                data += chunk
            proc.stdout.read(1)   # 내용 뒤 줄바꿈
            yield HistoryEntry(sha, at, read_json_bytes(data))
    finally:
        try:
            proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        proc.stdout.close()


def scores_history(repo=None, until=HISTORY_UNTIL, count=HISTORY_COUNT, path="scores.json") -> list:
    """path 를 바꾼 커밋 중 until 부터 거꾸로 count 개 → [HistoryEntry(sha, committed_at, data)] (최신 → 과거)."""
    return list(iter_scores_history(repo, until, count, path))


# ─────────────────────────── 모듈 적재 ───────────────────────────
def import_from_path(path, name: str, stub_missing=()):
    """파일을 모듈로 적재한다(__name__ 이 '__main__' 이 아니라 main 은 실행되지 않는다).
    stub_missing 에 든 모듈이 설치돼 있지 않으면 빈 모듈로 채워 import 만 통과시킨다."""
    for mod_name in stub_missing or ():
        if mod_name in sys.modules:
            continue
        try:
            found = importlib.util.find_spec(mod_name) is not None
        except (ImportError, ValueError):
            found = False
        if found:
            continue
        parts = mod_name.split(".")
        for n in range(1, len(parts) + 1):
            sub = ".".join(parts[:n])
            if sub not in sys.modules:
                stub = types.ModuleType(sub)
                stub.__devlib_stub__ = True
                sys.modules[sub] = stub
                if n > 1:
                    setattr(sys.modules[".".join(parts[:n - 1])], parts[n - 1], stub)
    path = Path(path)
    spec = importlib.util.spec_from_file_location(name, str(path))
    if spec is None or spec.loader is None:
        raise ImportError(f"모듈로 적재할 수 없음: {posix(path)}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return module
