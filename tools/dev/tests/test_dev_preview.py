#!/usr/bin/env python3
"""미리보기 사본(preview_copy) 시험. 네트워크·비밀 없음, 서빙하지 않음, 쓰기는 임시 폴더만.

  python -m unittest discover -s tools/dev/tests -p "test_dev_*.py" -v

임시 소스는 시험이 만든 작은 index.html·ping.js·engage.js 이고, 측정 ID 는 가짜(G-TEST000000)다.
실제 저장소 시험은 tempfile 의 임시 폴더를 시험 폴더로 바꿔 기본 출력 경로까지 확인한다.
"""
import contextlib
import datetime
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _devpath  # noqa: F401
import devlib
import preview_copy as P

RAW = "https://raw.githubusercontent.com/qpt815-afk/stock-scores/main/"
GTAG_BLOCK = """\
<!-- Google tag (gtag.js) -->
<script async src="https://www.googletagmanager.com/gtag/js?id=G-TEST000000"></script>
<script>
  window.dataLayer = window.dataLayer || [];
  function gtag(){dataLayer.push(arguments);}
  gtag('js', new Date());
  gtag('config', 'G-TEST000000');
</script>
"""
INDEX = """\
<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="utf-8" />
<title>시험 화면</title>
#GTAG#<link rel="stylesheet" href="https://cdn.jsdelivr.net/gh/example/font.css" />
</head>
<body>
<div id="root"></div>
<script src="engage.js"></script>
<script src="ping.js"></script>
<script>
const SCORES_URL = "#RAW#scores.json";
const CANDLES_URL = "#RAW#candles.json";
#EXTRA#if ("serviceWorker" in navigator) navigator.serviceWorker.register("sw.js").catch(() => {});
</script>
</body>
</html>
"""
PING = ('var CONFIG = { SUPABASE_URL: "https://example-project.supabase.co", APP_VERSION: "web" };\n'
        "window.MSPing = { event: function () {}, installId: function () { return 'x'; } };\n")
ENGAGE = ("function ev(name, meta) { try { if (window.MSPing && window.MSPing.event) "
          "window.MSPing.event(name, meta); } catch (e) {} }\n")
SOURCE_FILES = ("index.html", "engage.js", "ping.js", "sw.js", "candles.json")
NEEDLES = tuple(n for _, n in P.CHECKS)
CSP_META = f'<meta http-equiv="Content-Security-Policy" content="{P.CSP}">'


def write(p: Path, text: str) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="\n") as fp:
        fp.write(text)
    return p


def make_source(d: Path, gtag=True, extra="", engage=ENGAGE) -> Path:
    html = INDEX.replace("#GTAG#", GTAG_BLOCK if gtag else "").replace("#RAW#", RAW).replace("#EXTRA#", extra)
    write(d / "index.html", html)
    write(d / "engage.js", engage)
    write(d / "ping.js", PING)
    write(d / "sw.js", "self.addEventListener('fetch', function () {});\n")
    write(d / "candles.json", '{"v": "시험 candles"}\n')
    write(d / "notes.md", "# 복사하지 않는 파일\n")
    return d


def run_main(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = P.main([str(a) for a in argv])
    return rc, out.getvalue(), err.getvalue()


def manifest_of(out: Path) -> dict:
    return json.loads((out / P.MANIFEST_NAME).read_text(encoding="utf-8"))


def git(repo: Path, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, env=devlib.git_env(), check=True)


def _writable_retry(func, path, _exc) -> None:
    """rmtree 가 지우지 못한 경로만 쓰기 가능으로 바꿔 한 번 더 지운다(링크·정션 너머는 건드리지 않는다)."""
    with contextlib.suppress(OSError):
        os.chmod(path, stat.S_IRWXU)
        func(path)


def rmtree_force(d) -> None:
    """임시 폴더를 지운다. git 객체처럼 읽기 전용인 파일도 지운다(Windows 의 rmtree 는 그냥은 못 지운다)."""
    key = "onexc" if sys.version_info >= (3, 12) else "onerror"
    with contextlib.suppress(OSError):
        shutil.rmtree(d, **{key: _writable_retry})


class Preview(unittest.TestCase):
    def tmp(self, prefix="msprevt-") -> Path:
        d = tempfile.mkdtemp(prefix=prefix)
        self.addCleanup(rmtree_force, d)
        return Path(d)

    def test_preview_minimal_tree(self):
        src, outs = make_source(self.tmp()), self.tmp()
        out = outs / "p1"
        rc, so, se = run_main("--root", src, "--out", out)
        self.assertEqual(rc, 0, so + se)
        self.assertIn(P.check_line({k: 0 for k, _ in P.CHECKS}), so)
        self.assertTrue(so.rstrip().endswith(f"preview_dir={out.absolute().as_posix()}"), so)
        html = (out / "index.html").read_text(encoding="utf-8")
        charset = '<meta charset="utf-8" />'
        self.assertEqual(html.index(CSP_META), html.index(charset) + len(charset))      # CSP 는 charset 바로 뒤
        self.assertEqual(html.index(P.GUARD_TAG), html.index(CSP_META) + len(CSP_META))  # 가드는 그다음
        self.assertIn("connect-src 'self'", html)
        self.assertIn('"./__fixtures/scores.json"', html)
        self.assertIn('"./__fixtures/candles.json"', html)
        ping = (out / "ping.js").read_text(encoding="utf-8")
        for s in ("__msPingLog", "preview-install-id", "[preview-ping]"):
            self.assertIn(s, ping)
        self.assertNotIn("supabase", ping)
        self.assertEqual((out / "__fixtures" / "scores.json").read_bytes(),
                         devlib.fixture_file("normal-1211pm", "scores.json").read_bytes())
        self.assertEqual((out / "__fixtures" / "candles.json").read_bytes(), (src / "candles.json").read_bytes())
        self.assertTrue((out / P.MARKER).is_file())
        self.assertTrue((out / P.UNREGISTER_NAME).is_file())
        self.assertFalse((out / "notes.md").exists())
        man = manifest_of(out)
        self.assertEqual((man["v"], man["tool"], man["fixture"]), (1, "preview_copy", "normal-1211pm"))
        self.assertEqual(man["rewrites"], {"gtag_blocks_removed": 1, "raw_urls": 2, "ping": "stub"})
        self.assertEqual(man["self_check"], {"gtm": 0, "ga": 0, "ga_id": 0, "supabase": 0, "raw_github": 0,
                                             "gtag_call": 0})
        self.assertEqual((man["missing"], man["skipped_untracked"]), ([], []))
        self.assertEqual(man["data"]["candles.json"]["from"], "candles.json")
        self.assertEqual(man["data"]["scores.json"]["sha256"],
                         devlib.sha256_hex((out / "__fixtures" / "scores.json").read_bytes()))
        self.assertTrue(man["created_at"].endswith("+09:00"))
        # 같은 출력 폴더로 다시 만들면 표식을 보고 비운 뒤 새로 만든다
        write(out / "old_leftover.txt", "지난 실행의 찌꺼기")
        rc, so, se = run_main("--root", src, "--out", out)
        self.assertEqual(rc, 0, so + se)
        self.assertFalse((out / "old_leftover.txt").exists())
        if shutil.which("git") is None:
            self.skipTest("git 없음 — git 필터 사례는 건너뜀")
        # git 필터: 작업 트리 맨 위면 추적(색인) 파일만, 추적 안 된 루트 파일은 skipped_untracked
        repo = self.tmp("msprevgit-")
        for f in SOURCE_FILES:
            shutil.copyfile(src / f, repo / f)
        git(repo, "init", "-q")
        git(repo, "add", "--", *SOURCE_FILES)                  # 커밋은 하지 않는다(ls-files 는 색인을 읽는다)
        write(repo / "untracked_dash.html", "<p>추적되지 않는 대시보드</p>\n")
        rc, so, se = run_main("--root", repo, "--out", outs / "p2")
        self.assertEqual(rc, 0, so + se)
        self.assertFalse((outs / "p2" / "untracked_dash.html").exists())
        self.assertEqual(manifest_of(outs / "p2")["skipped_untracked"], ["untracked_dash.html"])
        # 같은 소스를 git 밖 폴더로 복사하면 필터 없음
        plain = self.tmp("msprevplain-")
        for f in SOURCE_FILES + ("untracked_dash.html",):
            shutil.copyfile(repo / f, plain / f)
        rc, so, se = run_main("--root", plain, "--out", outs / "p3")
        self.assertEqual(rc, 0, so + se)
        self.assertTrue((outs / "p3" / "untracked_dash.html").is_file())
        self.assertEqual(manifest_of(outs / "p3")["skipped_untracked"], [])
        # git 저장소의 하위 폴더를 --root 로 주면(toplevel ≠ root) 필터를 쓰지 않는다
        outer = self.tmp("msprevouter-")
        git(outer, "init", "-q")
        sub = outer / "sub"
        sub.mkdir()
        for f in SOURCE_FILES + ("untracked_dash.html",):
            shutil.copyfile(repo / f, sub / f)
        rc, so, se = run_main("--root", sub, "--out", outs / "p4")
        self.assertEqual(rc, 0, so + se)
        self.assertTrue((outs / "p4" / "index.html").is_file())
        self.assertEqual(manifest_of(outs / "p4")["skipped_untracked"], [])

    def test_refuse_out_inside_root(self):
        src = make_source(self.tmp())
        rc, so, se = run_main("--root", src, "--out", src / "inside")
        self.assertEqual(rc, 2, so + se)
        self.assertIn("preview_copy: 저장소 안에는 사본을 만들지 않습니다 — --out 을 저장소 밖 ASCII 경로로", se)
        self.assertFalse((src / "inside").exists())
        rc, so, se = run_main("--out", devlib.REPO_ROOT / "__preview_inside__")       # 실제 저장소도 같다
        self.assertEqual(rc, 2, so + se)
        self.assertFalse((devlib.REPO_ROOT / "__preview_inside__").exists())

    def test_refuse_non_ascii_out(self):
        src, outs = make_source(self.tmp()), self.tmp()
        rc, so, se = run_main("--root", src, "--out", outs / "미리보기")
        self.assertEqual(rc, 2, so + se)
        self.assertIn("preview_copy: ASCII 가 아닌 경로는 쓰지 않습니다", se)
        self.assertFalse((outs / "미리보기").exists())

    def test_refuse_unmarked_dir(self):
        src, out = make_source(self.tmp()), self.tmp()
        write(out / "keep.txt", "지우면 안 되는 파일")
        rc, so, se = run_main("--root", src, "--out", out)
        self.assertEqual(rc, 2, so + se)
        self.assertIn("preview_copy: 표식 없는 기존 폴더는 지우지 않습니다", se)
        self.assertEqual(sorted(p.name for p in out.iterdir()), ["keep.txt"])
        self.assertEqual((out / "keep.txt").read_text(encoding="utf-8"), "지우면 안 되는 파일")
        empty = self.tmp()                                                       # 빈 폴더는 써도 된다
        rc, so, se = run_main("--root", src, "--out", empty)
        self.assertEqual(rc, 0, so + se)

    def test_selfcheck_fails_on_leftover_domain(self):
        leftover = ENGAGE + 'var x = "https://www.googletagmanager.com/gtag/js";\n'
        src, outs = make_source(self.tmp(), engage=leftover), self.tmp()
        rc, so, se = run_main("--root", src, "--out", outs / "p")
        self.assertEqual(rc, 1, so + se)
        self.assertIn("googletagmanager.com 1", so)
        self.assertIn("남은 곳: engage.js", so)
        man = manifest_of(outs / "p")                                              # 실패해도 manifest 는 쓴다
        self.assertEqual(man["self_check"]["gtm"], 1)

    def test_missing_data_recorded(self):
        extra = f'const NOTICE_URL = "{RAW}notice.json";\n'
        src, outs = make_source(self.tmp(), extra=extra), self.tmp()
        rc, so, se = run_main("--root", src, "--out", outs / "p")
        self.assertEqual(rc, 0, so + se)
        man = manifest_of(outs / "p")
        self.assertEqual(man["missing"], ["notice.json"])
        self.assertEqual(man["rewrites"]["raw_urls"], 3)
        self.assertFalse((outs / "p" / "__fixtures" / "notice.json").exists())
        dd = self.tmp()
        write(dd / "notice.json", '{"v": 1, "items": []}\n')
        write(dd / "candles.json", '{"v": "data-dir candles"}\n')      # candles.json 은 --data-dir 을 보지 않는다
        rc, so, se = run_main("--root", src, "--out", outs / "q", "--data-dir", dd)
        self.assertEqual(rc, 0, so + se)
        man = manifest_of(outs / "q")
        self.assertEqual(man["missing"], [])
        self.assertEqual((outs / "q" / "__fixtures" / "notice.json").read_bytes(), (dd / "notice.json").read_bytes())
        self.assertEqual((outs / "q" / "__fixtures" / "candles.json").read_bytes(), (src / "candles.json").read_bytes())
        self.assertEqual(man["data"]["candles.json"]["from"], "candles.json")

    def test_guard_contains_no_denied_domain(self):
        src, outs = make_source(self.tmp()), self.tmp()
        rc, so, se = run_main("--root", src, "--out", outs / "a")
        self.assertEqual(rc, 0, so + se)
        guard = (outs / "a" / P.GUARD_NAME).read_text(encoding="utf-8")
        for f in (P.GUARD_NAME, P.UNREGISTER_NAME, P.MANIFEST_NAME, "ping.js"):
            text = (outs / "a" / f).read_text(encoding="utf-8")
            for needle in NEEDLES:
                self.assertNotIn(needle, text, f"{f} 에 {needle}")
        for s in ("window.__msBlocked", "location.origin", "XMLHttpRequest.prototype.open", "sendBeacon",
                  "ServiceWorkerContainer.prototype.register", "window.__PREVIEW__"):
            self.assertIn(s, guard)
        self.assertNotIn("FakeDate", guard)
        rc, so, se = run_main("--root", src, "--out", outs / "b", "--clock", "2026-12-14T08:30", "--keep-sw",
                              "--offline-fonts")
        self.assertEqual(rc, 0, so + se)
        guard = (outs / "b" / P.GUARD_NAME).read_text(encoding="utf-8")
        self.assertIn("FakeDate", guard)
        self.assertIn(str(P.parse_clock("2026-12-14T08:30")), guard)
        utc = datetime.datetime(2026, 12, 13, 23, 30, tzinfo=datetime.timezone.utc)   # 08:30 KST = 전날 23:30 UTC
        self.assertEqual(P.parse_clock("2026-12-14T08:30"), int(utc.timestamp()) * 1000)
        self.assertNotIn("ServiceWorkerContainer", guard)
        self.assertNotIn("unregister", guard)
        self.assertIn('"clock": "2026-12-14T08:30"', guard)
        self.assertIn('"keep_sw": true', guard)
        html = (outs / "b" / "index.html").read_text(encoding="utf-8")
        self.assertNotIn("cdn.jsdelivr.net", html)
        man = manifest_of(outs / "b")
        self.assertEqual((man["clock"], man["keep_sw"], man["offline_fonts"]), ("2026-12-14T08:30", True, True))
        rc, so, se = run_main("--root", src, "--out", outs / "c", "--clock", "2026-13-01T08:30")
        self.assertEqual(rc, 2, so + se)

    def test_preview_real_repo(self):
        tmp = self.tmp()
        with mock.patch.object(tempfile, "tempdir", str(tmp)):
            rc, so, se = run_main()                                              # 옵션 없음
            self.assertEqual(rc, 0, so + se)
            out = tmp / "msprev" / "normal-1211pm"
            self.assertIn(f"preview_dir={out.absolute().as_posix()}", so)
            man = manifest_of(out)
            self.assertEqual(man["fixture"], "normal-1211pm")
            self.assertEqual(set(man["self_check"].values()), {0})
            self.assertEqual(man["rewrites"]["ping"], "stub")
            # 데이터 주소 수는 고정값이 아니다(데이터 파일이 늘면 는다. 예: gems.js 의 gems.json).
            # 사본에 복사된 루트 .html·.js 원본(스텁으로 바뀌는 ping.js 제외)에서 직접 센 수와 같아야 한다.
            prefix = b"https://raw.githubusercontent.com/qpt815-afk/stock-scores/main/"
            want = sum((devlib.REPO_ROOT / p.name).read_bytes().count(prefix) for p in out.iterdir()
                       if p.is_file() and p.name.endswith(P.REWRITE_SUFFIXES) and p.name != "ping.js"
                       and (devlib.REPO_ROOT / p.name).is_file())
            self.assertGreaterEqual(want, 2)                                       # index.html 의 scores.json·candles.json
            self.assertEqual(man["rewrites"]["raw_urls"], want)
            self.assertEqual(man["missing"], [])
            self.assertTrue({"scores.json", "candles.json"} <= set(man["data"]), sorted(man["data"]))
            for rel, info in man["data"].items():                                  # 바꾼 주소마다 __fixtures 에 그 파일
                blob = (out / P.FIXTURES_SUBDIR / rel).read_bytes()
                self.assertEqual(devlib.sha256_hex(blob), info["sha256"], rel)
            fx = devlib.fixture_file("normal-1211pm", "scores.json")
            self.assertEqual((out / "__fixtures" / "scores.json").read_bytes(), fx.read_bytes())
            for f in ("index.html", "engage.js", "ping.js", "sw.js", "manifest.json", "privacy.html", "icon-192.png",
                      P.GUARD_NAME, P.UNREGISTER_NAME, "__fixtures/candles.json", P.MARKER):
                self.assertTrue((out / f).is_file(), f)
            for f in ("scores.json", "candles.json", "engine.py", "README.md"):
                self.assertFalse((out / f).exists(), f)
            rc, so, se = run_main("--scores", fx)                                  # --scores 만
            self.assertEqual(rc, 0, so + se)
            custom = tmp / "msprev" / "custom"
            self.assertIsNone(manifest_of(custom)["fixture"])
            self.assertEqual((custom / "__fixtures" / "scores.json").read_bytes(), fx.read_bytes())
        self.assertNotEqual(os.path.realpath(tempfile.gettempdir()), os.path.realpath(tmp))


if __name__ == "__main__":
    unittest.main()
