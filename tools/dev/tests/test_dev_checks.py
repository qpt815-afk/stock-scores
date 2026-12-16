#!/usr/bin/env python3
"""JS 구문 검사(check_js)·앱 HTML 생성 검사(check_app_html)·smoke·web-smoke.yml 시험. 네트워크·비밀 없음.

  python -m unittest discover -s tools/dev/tests -p "test_dev_*.py" -v

node 가 필요한 시험은 node 가 없으면 건너뛴다. node 에는 도구가 만든 ASCII 임시 경로만 넘어간다.
"""
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import _devpath  # noqa: F401
import devlib
import preview_copy
import smoke

WORKFLOW = devlib.REPO_ROOT / ".github" / "workflows" / "web-smoke.yml"
HAS_NODE = shutil.which("node") is not None
RUN_RE = re.compile(r"^\s+run:\s*(.+?)\s*$")
NAME_RE = re.compile(r"^\s+- name:\s*(.+?)\s*$")
FAKE_GTAG = """\
<!-- analytics tag (test, not removable) -->
<script async src="https://www.googletagmanager.com/gtag/js?id=G-TEST000000"></script>
<script>
  window.dataLayer = window.dataLayer || [];
  function gtag(){dataLayer.push(arguments);}
  gtag('js', new Date());
  gtag('config', 'G-TEST000000');
</script>
"""


def env(**extra) -> dict:
    e = {k: v for k, v in os.environ.items() if k != devlib.SECRET_ENV}
    e.update({"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"})
    e.update(extra)
    return e


def run_tool(name: str, *args, environ=None, timeout=300):
    p = subprocess.run([sys.executable, "-B", str(devlib.DEV_DIR / name), *[str(a) for a in args]],
                       capture_output=True, env=environ or env(), timeout=timeout)
    return p.returncode, p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace")


def last_line(text: str) -> str:
    lines = [ln for ln in text.splitlines() if ln.strip()]
    return lines[-1] if lines else ""


def tree_hash(d: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(d.rglob("*")):
        if p.is_file():
            h.update(p.relative_to(d).as_posix().encode("utf-8") + b"\0" + p.read_bytes() + b"\0")
    return h.hexdigest()


def workflow_lines() -> list:
    return devlib.lf(WORKFLOW.read_bytes()).decode("utf-8").split("\n")


class Checks(unittest.TestCase):
    def tmp(self, prefix="mschk-") -> Path:
        d = tempfile.mkdtemp(prefix=prefix)
        self.addCleanup(shutil.rmtree, d, True)
        return Path(d)

    def app_source(self, html: str) -> Path:
        """실제 저장소 파일로 만든 임시 소스(index.html 만 시험이 준 것)."""
        t = self.tmp()
        with open(t / "index.html", "w", encoding="utf-8", newline="\n") as fp:
            fp.write(html)
        for f in ("engage.js", "ping.js", "privacy.html", "sw.js"):
            shutil.copyfile(devlib.REPO_ROOT / f, t / f)
        shutil.copytree(devlib.REPO_ROOT / "capacitor-app" / "scripts", t / "capacitor-app" / "scripts")
        shutil.copytree(devlib.REPO_ROOT / "capacitor-app" / "www", t / "capacitor-app" / "www")
        return t

    @unittest.skipUnless(HAS_NODE, "node 없음")
    def test_check_js_real_repo(self):
        html = devlib.lf((devlib.REPO_ROOT / "index.html").read_bytes()).decode("utf-8")
        inline = 4 if preview_copy.GTAG_RE.search(html) else 3                 # 웹에서 측정 태그 블록을 지운 뒤에는 3
        rc, out, err = run_tool("check_js.py")
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(last_line(out), f"check_js: 통과 — 파일 6 · 인라인 {inline}")
        for name in ("engage.js", "ping.js", "sw.js", "capacitor-app/scripts/make-app-html.js",
                     "capacitor-app/scripts/patch-android.js", "capacitor-app/www/ads.js", "index.html#inline1"):
            self.assertIn(f"OK   {name}", out)

    @unittest.skipUnless(HAS_NODE, "node 없음")
    def test_check_js_detects_syntax_error(self):
        t = self.tmp()
        for f in ("engage.js", "ping.js", "sw.js"):
            (t / f).write_text("var ok = 1;\n", encoding="utf-8")
        (t / "index.html").write_text('<!DOCTYPE html>\n<html><head>\n<meta charset="utf-8" />\n</head><body>\n'
                                      "<script>var fine = 1;</script>\n<script>\nvar = ;\n</script>\n</body></html>\n",
                                      encoding="utf-8")
        rc, out, err = run_tool("check_js.py", "--root", t)
        self.assertEqual(rc, 1, out + err)
        self.assertIn("OK   index.html#inline1 (줄 5)", out)
        self.assertRegex(out, r"FAIL index\.html#inline2 \(줄 6\) — .*Error")
        self.assertIn("원문 줄 7", out)
        self.assertEqual(last_line(out), "check_js: 실패 1건")

    @unittest.skipUnless(HAS_NODE, "node 없음")
    def test_check_app_html_real_repo(self):
        www = devlib.REPO_ROOT / "capacitor-app" / "www"
        before = tree_hash(www)
        rc, out, err = run_tool("check_app_html.py")
        self.assertEqual(rc, 0, out + err)
        pa = (devlib.REPO_ROOT / "capacitor-app" / "scripts" / "patch-android.js").read_text(encoding="utf-8")
        ver = re.search(r'VERSION_NAME\s*=\s*"([^"]+)"', pa).group(1)
        self.assertRegex(last_line(out), r"^check_app_html: 통과 — googletagmanager 0 · 앱 스크립트 3 · "
                                         rf"APP_VERSION {re.escape(ver)} · 앱 사본 불일치 [0-9]+$")
        self.assertIn("OK   저장소 capacitor-app/www/ 불변", out)
        self.assertEqual(tree_hash(www), before)
        rc, out, err = run_tool("check_app_html.py", "--expect-version", ver + ".999")
        self.assertEqual(rc, 1, out + err)

    @unittest.skipUnless(HAS_NODE, "node 없음")
    def test_check_app_html_detects_gtag_left(self):
        html = devlib.lf((devlib.REPO_ROOT / "index.html").read_bytes()).decode("utf-8")
        self.assertIn("<head>\n", html)
        self.assertIsNone(preview_copy.GTAG_RE.search(FAKE_GTAG))               # 제거 정규식이 못 지우는 블록
        t = self.app_source(html.replace("<head>\n", "<head>\n" + FAKE_GTAG, 1))
        before = tree_hash(t / "capacitor-app" / "www")
        rc, out, err = run_tool("check_app_html.py", "--root", t)
        self.assertEqual(rc, 1, out + err)
        self.assertRegex(out, r"FAIL 생성 index\.html: googletagmanager [1-9]")
        self.assertTrue(last_line(out).startswith("check_app_html: 실패"), out)
        self.assertEqual(tree_hash(t / "capacitor-app" / "www"), before)

    def test_non_ascii_temp_refused(self):
        bad = self.tmp() / "한글임시"
        bad.mkdir()
        e = env(TMPDIR=str(bad), TEMP=str(bad), TMP=str(bad))
        for tool in ("check_js.py", "check_app_html.py"):
            with self.subTest(tool=tool):
                rc, out, err = run_tool(tool, environ=e)
                self.assertEqual(rc, 2, out + err)
                self.assertIn("ASCII", err)
                self.assertNotRegex(out, r"(?m)^(OK|FAIL) ")                    # node 를 부르지 않았다
        self.assertEqual(list(bad.iterdir()), [])

    def test_workflow_matches_smoke_steps(self):
        lines = workflow_lines()
        runs = [m.group(1) for m in map(RUN_RE.match, lines) if m]
        runs = [r for r in runs if not r.startswith("python -m pip")]
        self.assertEqual(runs, [cmd for _, cmd in smoke.STEPS])
        names = [m.group(1) for m in map(NAME_RE.match, lines) if m]
        self.assertEqual([n for n in names if n[:2] in ("0)", "1)", "2)", "3)", "4)", "5)")],
                         [name for name, _ in smoke.STEPS])
        self.assertEqual(set(smoke.NODE_STEPS), {smoke.STEPS[1][0], smoke.STEPS[2][0]})

    def test_workflow_has_no_secrets(self):
        text = "\n".join(workflow_lines())
        self.assertNotIn("secrets", text)
        self.assertRegex(text, r"(?m)^permissions:\n  contents: read$")
        self.assertRegex(text, r"(?m)^  pull_request:$")
        self.assertIn("persist-credentials: false", text)
        self.assertIn("fetch-depth: 0", text)
        self.assertIn('- "!tools/push_state.json"', text)
        self.assertIn('- "!tools/alerts_log.json"', text)
        for bot_file in ('"scores.json"', '"candles.json"'):
            self.assertNotIn(bot_file, text)


if __name__ == "__main__":
    unittest.main()
