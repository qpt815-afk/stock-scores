#!/usr/bin/env python3
"""preview_copy — 지표에 아무것도 기록하지 않는 웹 미리보기 사본을 저장소 밖 임시 폴더에 만든다.

  python tools/dev/preview_copy.py                          # fixture normal-1211pm → <임시>/msprev/normal-1211pm
  python tools/dev/preview_copy.py --fixture legacy-1014am --clock 2026-10-14T09:30
  python tools/dev/preview_copy.py --scores 파일.json        # 출력 폴더 이름 custom, manifest fixture null
  python tools/dev/preview_copy.py --serve                   # 만든 뒤 127.0.0.1:8765 로만 서빙(사람이 화면 볼 때)

- 원본 저장소 파일은 읽기만 한다. 원본 index.html 을 브라우저로 여는 경로는 없다.
- 사본에서: 측정 태그 블록 제거, 데이터 주소를 ./__fixtures/ 로, ping.js 는 네트워크 없는 스텁,
  <meta charset> 바로 뒤에 CSP(connect-src 'self')와 가드 스크립트(같은 출처 밖 요청 차단·SW 무력화).
- 끝에 자가 점검으로 사본 전체에서 차단 대상 문자열을 세고, 하나라도 남으면 exit 1.
- 출력 폴더는 저장소 밖 ASCII 경로만, 표식(__PREVIEW_COPY__)이 없는 기존 폴더는 지우지 않는다.
종료 코드: 0 통과 · 1 자가 점검 실패 · 2 사용법·환경 오류(거부 포함).
"""
from __future__ import annotations

import argparse
import datetime as dt
import functools
import http.server
import json
import re
import shutil
import sys
import tempfile
from pathlib import Path

import devlib

MARKER = "__PREVIEW_COPY__"
MANIFEST_NAME = "preview_manifest.json"
GUARD_NAME = "__preview_guard.js"
UNREGISTER_NAME = "__unregister_sw.html"
FIXTURES_SUBDIR = "__fixtures"
DEFAULT_FIXTURE = "normal-1211pm"
CUSTOM_NAME = "custom"
DEFAULT_PORT = 8765
KST = dt.timezone(dt.timedelta(hours=9))
CLOCK_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}")

COPY_SUFFIXES = (".html", ".js", ".json", ".png", ".svg", ".ico", ".webmanifest", ".css")
NEVER_COPY = ("scores.json", "candles.json")
REWRITE_SUFFIXES = (".html", ".js")
CHECK_SUFFIXES = (".html", ".js", ".json", ".css")

# make-app-html.js 의 측정 태그 제거 정규식과 같은 식(1회).
GTAG_RE = re.compile(r'<!-- Google tag \(gtag\.js\) -->\s*<script async src="https://www\.googletagmanager\.com/gtag/js\?id=[^"]+"></script>\s*<script>[\s\S]*?gtag\(\'config\'[^<]*</script>\s*')
RAW_RE = re.compile(r"https://raw\.githubusercontent\.com/qpt815-afk/stock-scores/main/([A-Za-z0-9_./-]*)")
CHARSET_RE = re.compile(r"""<meta\s+charset\s*=\s*["']?utf-8["']?\s*/?>""", re.I)
FONT_LINK_RE = re.compile(r"^[ \t]*<link\b[^>]*https://cdn\.jsdelivr\.net[^>]*>[ \t]*\r?\n?", re.M)
FONT_CDN = "https://cdn.jsdelivr.net"

CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
       "font-src 'self' data: https://cdn.jsdelivr.net; img-src 'self' data: blob:; connect-src 'self'; "
       "worker-src 'self'; object-src 'none'; base-uri 'self'")
GUARD_TAG = f'<script src="{GUARD_NAME}"></script>'

# 자가 점검: (manifest 의 중립 키, 셀 문자열). 이 표의 문자열은 사본에 쓰는 파일 어디에도 넣지 않는다.
CHECKS = (("gtm", "googletagmanager.com"), ("ga", "google-analytics.com"), ("ga_id", "G-C6XM7GZFSP"),
          ("supabase", "supabase.co"), ("raw_github", "raw.githubusercontent.com"), ("gtag_call", "gtag("))

PING_STUB = """\
/* 미리보기 사본 전용 핑 스텁(tools/dev/preview_copy.py 가 만든다). 네트워크로 아무것도 보내지 않는다. */
(function () {
  "use strict";
  window.__msPingLog = [];
  function event(name, meta, opts) {
    window.__msPingLog.push({ name: name, meta: meta ?? null, opts: opts ?? null, t: Date.now() });
    try { console.log("[preview-ping]", name, JSON.stringify(meta || {})); } catch (e) {}
    return Promise.resolve({ ok: true, preview: true });
  }
  window.MSPing = {
    event: event,
    installId: function () { return "preview-install-id"; },
    platform: function () { return "web"; },
    version: "web"
  };
})();
"""

GUARD_HEAD = """\
/* 미리보기 사본 전용 가드(tools/dev/preview_copy.py 가 만든다). 같은 출처 밖으로 나가는 요청을 막고 기록한다. */
(function () {
  "use strict";
  window.__PREVIEW__ = __PREVIEW_INFO__;
  window.__msBlocked = [];
  var ORIGIN = location.origin;
  function sameOrigin(u) {
    try { return new URL(String(u), location.href).origin === ORIGIN; } catch (e) { return false; }
  }
  function block(api, url) {
    window.__msBlocked.push({ api: api, url: String(url), t: Date.now() });
    try { console.warn("[preview-guard] 차단", api, String(url)); } catch (e) {}
  }
  if (window.fetch) {
    var realFetch = window.fetch;
    window.fetch = function (input, init) {
      var url = (input && typeof input === "object" && "url" in input) ? input.url : input;
      if (!sameOrigin(url)) {
        block("fetch", url);
        return Promise.reject(new TypeError("preview-guard: 같은 출처 밖 요청 차단"));
      }
      return realFetch.apply(this, arguments);
    };
  }
  if (window.XMLHttpRequest) {
    var realOpen = XMLHttpRequest.prototype.open;
    XMLHttpRequest.prototype.open = function (method, url) {
      if (!sameOrigin(url)) {
        block("xhr", url);
        throw new Error("preview-guard: 같은 출처 밖 요청 차단");
      }
      return realOpen.apply(this, arguments);
    };
  }
  if (navigator.sendBeacon) {
    var realBeacon = navigator.sendBeacon.bind(navigator);
    navigator.sendBeacon = function (url, data) {
      if (!sameOrigin(url)) { block("beacon", url); return false; }
      return realBeacon(url, data);
    };
  }
"""

GUARD_SW = """\
  // 서비스 워커 무력화(--keep-sw 를 주면 이 부분이 없다): 기존 등록 해제 + 새 등록은 아무것도 하지 않는다.
  if ("serviceWorker" in navigator) {
    try {
      navigator.serviceWorker.getRegistrations().then(function (rs) {
        rs.forEach(function (r) { r.unregister(); });
      }).catch(function () {});
    } catch (e) {}
    try {
      ServiceWorkerContainer.prototype.register = function () { return Promise.resolve(null); };
    } catch (e) {}
  }
"""

GUARD_CLOCK = """\
  // 시각 이동(--clock): 인자 없는 new Date()·Date.now() 가 __CLOCK__ KST 에서 흐르기 시작한다.
  (function () {
    var RealDate = Date, START = RealDate.now(), BASE = __BASE_MS__;
    function now() { return BASE + (RealDate.now() - START); }
    function FakeDate() {
      if (!(this instanceof FakeDate)) return new RealDate(now()).toString();
      var args = arguments.length ? Array.prototype.slice.call(arguments) : [now()];
      return new (Function.prototype.bind.apply(RealDate, [null].concat(args)))();
    }
    FakeDate.prototype = RealDate.prototype;
    FakeDate.now = now;
    FakeDate.parse = RealDate.parse;
    FakeDate.UTC = RealDate.UTC;
    window.Date = FakeDate;
  })();
"""

GUARD_TAIL = "})();\n"

UNREGISTER_HTML = """\
<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="utf-8" />
<title>미리보기 서비스 워커 해제</title>
</head>
<body>
<pre id="out">해제 중…</pre>
<script>
(async function () {
  var lines = [];
  try {
    if ("serviceWorker" in navigator) {
      var regs = await navigator.serviceWorker.getRegistrations();
      for (var i = 0; i < regs.length; i++) { await regs[i].unregister(); lines.push("해제: " + regs[i].scope); }
      lines.push("서비스 워커 " + regs.length + "개 해제");
    } else {
      lines.push("서비스 워커 기능 없음");
    }
    if (window.caches) {
      var keys = await caches.keys();
      for (var j = 0; j < keys.length; j++) { await caches.delete(keys[j]); }
      lines.push("캐시 " + keys.length + "개 비움");
    }
  } catch (e) {
    lines.push("오류: " + e);
  }
  document.getElementById("out").textContent = lines.join("\\n");
})();
</script>
</body>
</html>
"""


class PreviewError(Exception):
    def __init__(self, msg: str, code: int = 2):
        super().__init__(msg)
        self.code = code


def _decode(data: bytes) -> str:
    return data.decode("utf-8", "surrogateescape")


def _encode(text: str) -> bytes:
    return text.encode("utf-8", "surrogateescape")


def _write_text(path: Path, text: str) -> None:
    with open(path, "w", encoding="utf-8", newline="\n") as fp:
        fp.write(text)


def parse_clock(clock: str | None):
    """'YYYY-MM-DDTHH:MM'(KST) → epoch 밀리초. 없으면 None."""
    if clock is None:
        return None
    if not CLOCK_RE.fullmatch(clock):
        raise PreviewError(f"preview_copy: --clock 은 YYYY-MM-DDTHH:MM(KST) 형식: {clock!r}")
    try:
        t = dt.datetime.strptime(clock, "%Y-%m-%dT%H:%M").replace(tzinfo=KST)
    except ValueError:
        raise PreviewError(f"preview_copy: --clock 날짜가 잘못됨: {clock!r}") from None
    return int(t.timestamp() * 1000)


def guard_js(fixture, clock, keep_sw: bool) -> str:
    info = json.dumps({"fixture": fixture, "clock": clock, "keep_sw": bool(keep_sw)}, ensure_ascii=False)
    out = GUARD_HEAD.replace("__PREVIEW_INFO__", info)
    if not keep_sw:
        out += GUARD_SW
    base = parse_clock(clock)
    if base is not None:
        out += GUARD_CLOCK.replace("__BASE_MS__", str(base)).replace("__CLOCK__", clock)
    return out + GUARD_TAIL


def tracked_root_files(root: Path):
    """git 필터: root 가 git 작업 트리의 맨 위일 때만 추적되는 루트 파일 이름 집합, 아니면 None."""
    top = devlib.git_text(root, "rev-parse", "--show-toplevel")
    if not top:
        return None
    try:
        if Path(top).resolve() != root.resolve():
            return None
    except OSError:
        return None
    out = devlib.git(root, "ls-files", "-z", check=False)
    if out is None:
        return None
    return {p for p in out.decode("utf-8", "replace").split("\0") if p and "/" not in p}


def _prepare_out(root: Path, out: Path) -> None:
    if devlib.is_within(out, root):
        raise PreviewError("preview_copy: 저장소 안에는 사본을 만들지 않습니다 — --out 을 저장소 밖 ASCII 경로로")
    if devlib.is_within(root, out):
        raise PreviewError("preview_copy: 저장소를 품은 폴더는 쓰지 않습니다 — --out 을 저장소 밖 ASCII 경로로")
    if not str(out).isascii():
        raise PreviewError("preview_copy: ASCII 가 아닌 경로는 쓰지 않습니다")
    if out.exists():
        if not out.is_dir():
            raise PreviewError(f"preview_copy: --out 이 폴더가 아닙니다: {out.as_posix()}")
        if any(out.iterdir()):
            if not (out / MARKER).is_file():
                raise PreviewError("preview_copy: 표식 없는 기존 폴더는 지우지 않습니다")
            shutil.rmtree(out)
    out.mkdir(parents=True, exist_ok=True)
    _write_text(out / MARKER, "preview_copy 가 만든 미리보기 사본(다시 실행하면 지우고 새로 만든다)\n")


def _scores_source(root: Path, fixture, scores):
    """(바이트, from 표기)."""
    if scores is not None:
        p = Path(scores)
        return p.read_bytes(), devlib.rel_or_abs(p, root)
    case = devlib.load_case(fixture)
    if case.scores_bytes is not None:
        src = devlib.fixture_file(case.base or case.name, "scores.json")
        return case.scores_bytes, devlib.rel_or_abs(src, root)
    data = (json.dumps(case.scores, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    return data, f"fixture {case.name}(기준 {case.base}, 직렬화)"


def _data_source(root: Path, rel: str, fixture, scores, candles, data_dir):
    """__fixtures/<rel> 에 넣을 (바이트, from 표기) 또는 None."""
    if rel == "scores.json":
        return _scores_source(root, fixture, scores)
    if rel == "candles.json":
        if candles is not None:
            return Path(candles).read_bytes(), devlib.rel_or_abs(candles, root)
        if fixture is not None:
            case = devlib.load_case(fixture)
            fx = devlib.FIXTURES_DIR / (case.base or case.name) / "candles.json"
            if fx.is_file():
                return fx.read_bytes(), devlib.rel_or_abs(fx, root)
    if rel != "candles.json" and data_dir is not None and (Path(data_dir) / rel).is_file():
        p = Path(data_dir) / rel
        return p.read_bytes(), devlib.rel_or_abs(p, root)
    if (root / rel).is_file():
        return (root / rel).read_bytes(), rel
    return None


def _safe_rel(rel: str) -> bool:
    parts = rel.split("/")
    return bool(rel) and not rel.startswith("/") and all(p not in ("", ".", "..") for p in parts)


def self_check(out) -> tuple:
    """사본의 .html .js .json .css 에서 차단 대상 문자열을 센다 → ({중립 키: 개수}, [(파일, 셀 문자열, 개수)])."""
    out = Path(out)
    counts = {k: 0 for k, _ in CHECKS}
    offenders = []
    for p in sorted(out.rglob("*")):
        if not p.is_file() or p.suffix.lower() not in CHECK_SUFFIXES:
            continue
        text = p.read_bytes().decode("utf-8", "replace")
        for key, needle in CHECKS:
            n = text.count(needle)
            if n:
                counts[key] += n
                offenders.append((p.relative_to(out).as_posix(), needle, n))
    return counts, offenders


def check_line(counts: dict) -> str:
    return "점검: " + " · ".join(f"{needle} {counts[key]}" for key, needle in CHECKS)


def build_preview(root, out, fixture=DEFAULT_FIXTURE, scores=None, candles=None, data_dir=None, keep_sw=False,
                  offline_fonts=False, clock=None) -> dict:
    """사본을 만들고 preview_manifest.json 내용(dict)을 돌려준다. 자가 점검 실패는 결과의 ok=False 로 알린다.
    fixture 와 scores 를 함께 주면 scores 가 이긴다(manifest fixture 는 null). 거부·입력 오류는 PreviewError."""
    root = Path(root).resolve()
    out = Path(out).absolute()
    if scores is not None:
        fixture = None
    # 입력부터 확인한다(출력 폴더를 건드리기 전에).
    if not (root / "index.html").is_file():
        raise PreviewError(f"preview_copy: index.html 이 없습니다: {root.as_posix()}")
    if scores is not None and not Path(scores).is_file():
        raise PreviewError(f"preview_copy: --scores 파일 없음: {scores}")
    if candles is not None and not Path(candles).is_file():
        raise PreviewError(f"preview_copy: --candles 파일 없음: {candles}")
    if data_dir is not None and not Path(data_dir).is_dir():
        raise PreviewError(f"preview_copy: --data-dir 폴더 없음: {data_dir}")
    if fixture is not None:
        try:
            devlib.load_case(fixture)
        except (ValueError, FileNotFoundError) as e:
            raise PreviewError(f"preview_copy: {e}") from None
    parse_clock(clock)
    _prepare_out(root, out)

    # 2) 루트 바로 아래 파일 복사(git 작업 트리 맨 위면 추적 파일만)
    tracked = tracked_root_files(root)
    copied, skipped = [], []
    for p in sorted(root.iterdir(), key=lambda x: x.name):
        if not p.is_file() or not p.name.endswith(COPY_SUFFIXES) or p.name in NEVER_COPY:
            continue
        if tracked is not None and p.name not in tracked:
            skipped.append(p.name)
            continue
        shutil.copyfile(p, out / p.name)
        copied.append(p.name)

    # 4) ping.js 는 스텁
    _write_text(out / "ping.js", PING_STUB)

    # 3) index.html: 측정 태그 제거 → (아래에서 데이터 주소) → CSP·가드
    idx = out / "index.html"
    html = _decode(idx.read_bytes())
    html, gtag_removed = GTAG_RE.subn("", html, count=1)
    m = CHARSET_RE.search(html)
    if not m:
        raise PreviewError('preview_copy: index.html 에 <meta charset="utf-8" /> 가 없어 CSP 를 넣을 수 없습니다')
    csp = CSP
    if offline_fonts:
        html = FONT_LINK_RE.sub("", html)
        csp = csp.replace(" " + FONT_CDN, "")
    head = f'<meta http-equiv="Content-Security-Policy" content="{csp}">' + GUARD_TAG
    html = html[:m.end()] + head + html[m.end():]
    idx.write_bytes(_encode(html))

    # 3) 데이터 주소: 사본의 모든 .html·.js
    raw_count, paths = 0, set()
    for p in sorted(out.iterdir(), key=lambda x: x.name):
        if not p.is_file() or not p.name.endswith(REWRITE_SUFFIXES):
            continue
        text = _decode(p.read_bytes())
        found = RAW_RE.findall(text)
        if not found:
            continue
        paths.update(found)
        text, n = RAW_RE.subn(lambda mm: "./" + FIXTURES_SUBDIR + "/" + mm.group(1), text)
        raw_count += n
        p.write_bytes(_encode(text))

    # 5) 가드, 7) SW 해제 페이지
    _write_text(out / GUARD_NAME, guard_js(fixture, clock, keep_sw))
    _write_text(out / UNREGISTER_NAME, UNREGISTER_HTML)

    # 6) __fixtures/
    data, missing = {}, []
    for rel in sorted(paths):
        src = _data_source(root, rel, fixture, scores, candles, data_dir) if _safe_rel(rel) else None
        if src is None:
            missing.append(rel)
            continue
        blob, label = src
        dst = out / FIXTURES_SUBDIR / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(blob)
        data[rel] = {"from": label, "sha256": devlib.sha256_hex(blob)}

    # 8) 자가 점검(manifest 를 쓰기 전에), 9) manifest
    counts, offenders = self_check(out)
    man = {"v": 1, "tool": "preview_copy", "root": root.as_posix(), "fixture": fixture, "clock": clock,
           "keep_sw": bool(keep_sw), "offline_fonts": bool(offline_fonts), "data": data, "missing": missing,
           "skipped_untracked": sorted(skipped),
           "rewrites": {"gtag_blocks_removed": gtag_removed, "raw_urls": raw_count, "ping": "stub"},
           "self_check": counts, "created_at": dt.datetime.now(KST).isoformat(timespec="seconds")}
    with open(out / MANIFEST_NAME, "w", encoding="utf-8", newline="\n") as fp:
        json.dump(man, fp, ensure_ascii=False, indent=1)
        fp.write("\n")
    return {"manifest": man, "out": out, "copied": copied, "offenders": offenders, "ok": not offenders}


class _NoStoreHandler(http.server.SimpleHTTPRequestHandler):
    extensions_map = {**http.server.SimpleHTTPRequestHandler.extensions_map,
                      ".js": "text/javascript", ".json": "application/json", ".html": "text/html",
                      ".css": "text/css", ".webmanifest": "application/manifest+json", ".svg": "image/svg+xml"}

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()


def serve(out, port: int = DEFAULT_PORT) -> None:
    """사본 폴더만 127.0.0.1 에 서빙한다(바인드 주소는 바꿀 수 없다)."""
    handler = functools.partial(_NoStoreHandler, directory=str(Path(out)))
    with http.server.ThreadingHTTPServer(("127.0.0.1", int(port)), handler) as httpd:
        print(f"서빙: http://127.0.0.1:{int(port)}/index.html (Ctrl+C 로 종료, 끝나면 /__unregister_sw.html)",
              flush=True)
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass


def main(argv=None) -> int:
    devlib.setup_stdout()
    ap = argparse.ArgumentParser(prog="preview_copy", description="지표 제외 웹 미리보기 사본을 저장소 밖에 만든다")
    src = ap.add_mutually_exclusive_group()
    src.add_argument("--fixture", help=f"fixture 이름(기본 {DEFAULT_FIXTURE})")
    src.add_argument("--scores", help="scores.json 으로 쓸 파일")
    ap.add_argument("--candles", help="candles.json 으로 쓸 파일")
    ap.add_argument("--data-dir", help="그 밖의 데이터 파일(scores.json·candles.json 제외)을 찾을 폴더(데이터 주소 경로 기준)")
    ap.add_argument("--out", help="출력 폴더(저장소 밖 ASCII 경로, 기본 <임시>/msprev/<이름>)")
    ap.add_argument("--root", help="저장소 루트(기본: 이 파일 기준, 시험용)")
    ap.add_argument("--keep-sw", action="store_true", help="서비스 워커를 무력화하지 않는다")
    ap.add_argument("--offline-fonts", action="store_true", help="글꼴 CDN 링크를 지운다")
    ap.add_argument("--clock", help="YYYY-MM-DDTHH:MM(KST) 부터 흐르는 시계")
    ap.add_argument("--serve", nargs="?", type=int, const=DEFAULT_PORT, metavar="포트",
                    help=f"만든 뒤 127.0.0.1 로 서빙(기본 포트 {DEFAULT_PORT})")
    args = ap.parse_args(argv)

    root = Path(args.root).resolve() if args.root else devlib.REPO_ROOT
    fixture = None if args.scores else (args.fixture or DEFAULT_FIXTURE)
    name = fixture if fixture is not None else CUSTOM_NAME
    out = Path(args.out) if args.out else Path(tempfile.gettempdir()) / "msprev" / name
    try:
        res = build_preview(root, out, fixture=fixture, scores=args.scores, candles=args.candles,
                            data_dir=args.data_dir, keep_sw=args.keep_sw, offline_fonts=args.offline_fonts,
                            clock=args.clock)
    except PreviewError as e:
        print(str(e), file=sys.stderr)
        return e.code
    man = res["manifest"]
    rw = man["rewrites"]
    print(f"preview_copy: 데이터 {man['fixture'] or CUSTOM_NAME} · 루트 파일 {len(res['copied'])}개 복사 · "
          f"측정 태그 제거 {rw['gtag_blocks_removed']} · 데이터 주소 {rw['raw_urls']} · 핑 스텁"
          + (" · SW 유지" if man["keep_sw"] else "") + (f" · 시계 {man['clock']} KST" if man["clock"] else ""))
    if man["skipped_untracked"]:
        print("추적되지 않아 뺀 루트 파일: " + ", ".join(man["skipped_untracked"]))
    for rel, d in man["data"].items():
        print(f"데이터: {FIXTURES_SUBDIR}/{rel} ← {d['from']}")
    for rel in man["missing"]:
        print(f"데이터 없음(404): {FIXTURES_SUBDIR}/{rel}")
    print(check_line(man["self_check"]))
    for f, needle, n in res["offenders"]:
        print(f"  남은 곳: {f} — {needle} {n}")
    print(f"preview_dir={res['out'].as_posix()}")
    if not res["ok"]:
        return 1
    if args.serve is not None:
        serve(res["out"], args.serve)
    return 0


if __name__ == "__main__":
    sys.exit(main())
