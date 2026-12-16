#!/usr/bin/env python3
"""문구 검사(lint_copy) 시험. 네트워크·비밀 없음, 쓰기는 임시 폴더만.

  python -m unittest discover -s tools/dev/tests -p "test_dev_*.py" -v

정본 단어표(lint_words.json)는 읽기만 한다. 허용 목록은 임시 파일을 만들어 ALLOW_PATH 를 바꿔 끼워 시험한다.
"""
import contextlib
import io
import json
import re
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _devpath  # noqa: F401
import devlib
import lint_copy as L

JS_VECTORS = (
    ('const a = "급등"; // 급등', 1),
    ("/* 추천 */ x = '추천';", 1),
    ('t = `${n}개 ${ok ? "급등" : "보합"}`', 1),
    ('re = /"추천/g; s = "정상"', 0),
    ('a = b / c; d = "최고" / 2', 1),
    ('x = "\\uAE09\\uB4F1"', 1),
    ("if (x) /추천/.test(y)", 0),
    ("return /최고/", 0),
)

PY_SRC = '''\
"""모듈 독스트링: 급등"""
import argparse


def f(name, ap):
    """함수 독스트링: 추천"""
    print("로그 급등")
    ap.add_argument("--x", help="추천")
    s = f"{name} 급등"
    return "최고"
'''

HTML_ONE = ('<title>최고의 앱</title><p>정상</p><script>var a="추천";</script><script src="x.js"></script>'
            '<style>.a{content:"급등"}</style><img alt="1위">')
HTML_MULTI = """\
<!DOCTYPE html>
<html><head>
<title>최고의 앱</title>
</head><body>
<p>정상</p>
<script>
var a = 1;
var b = "추천";
</script>
<script src="x.js"></script>
<style>.a{content:"급등"}</style>
<img alt="1위">
</body></html>
"""

FAKE_PUSH = '''\
"""문구 검사 연결 시험용 가짜 push_alerts(본문은 시험이 넣는다)."""
import argparse
import sys


class Sender:
    def __init__(self, sa_json, dry):
        self.dry = dry or not sa_json
        self.sent = 0
        self.failed = 0
        self.last_status = None

    def send(self, msg):
        print(f"  [dry-run] → {msg['topic']}: {msg['notification']['title']}")
        self.sent += 1
        return True


def main():
    ap = argparse.ArgumentParser()
    for a in ("--auto", "--dry-run", "--wait-for-brief"):
        ap.add_argument(a, action="store_true")
    for a in ("--now", "--scores", "--state"):
        ap.add_argument(a)
    args = ap.parse_args()
    sender = Sender(None, args.dry_run)
    sender.send({"topic": "brief_kr",
                 "notification": {"title": "시험 브리핑", "body": #BODY#},
                 "data": {"kind": "brief"},
                 # 브리핑 불변식(devlib): 팝업 채널 brief_alert + 팝업 값 — 문구 검사만 보려고 나머지는 통과하게 둔다
                 "android": {"priority": "high", "notification": {"channel_id": "brief_alert", "notification_priority": "PRIORITY_HIGH",
                                                                  "default_sound": True, "default_vibrate_timings": True}}})
    print("(dry-run: state 저장 안 함)")
    sys.exit(0)


if __name__ == "__main__":
    main()
'''


def run_main(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = L.main([str(a) for a in argv])
    return rc, out.getvalue(), err.getvalue()


def words_of(hits):
    return [h.word for h in hits]


def tmpdir(test) -> Path:
    d = tempfile.mkdtemp(prefix="mslint-")
    test.addCleanup(shutil.rmtree, d, True)
    return Path(d)


def write(p: Path, text: str) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="\n") as fp:
        fp.write(text)
    return p


class Lint(unittest.TestCase):
    def test_words_contract(self):
        repo, store = set(L.profile_words("repo")), set(L.profile_words("store"))
        for w in "수익률 적중 추천 급등 보장 확실 AI 1위 최고".split():
            self.assertIn(w, repo)
        self.assertNotIn("무료", repo)
        self.assertIn("무료", store)
        self.assertEqual(store - repo, {"무료"})
        self.assertEqual(set(L.profile_words("release-notes")), store)
        w = L.load_words()
        self.assertEqual(w["v"], 1)
        self.assertEqual([len(w["categories"][c]["words"]) for c in ("performance", "solicit", "hype", "ai", "free")],
                         [11, 10, 10, 3, 1])
        self.assertEqual(w["exceptions"], {"확실": {"not_after": ["불"]}})
        self.assertEqual([n for n, _ in L.get_profile("store").required], ["참고용", "투자 권유 아님", "원금 손실"])
        self.assertEqual(L.get_profile("repo").required, ())
        self.assertEqual(L.get_profile("repo").targets,
                         ("index.html", "engage.js", "tools/push_alerts.py", "privacy.html", "manifest.json",
                          "notice.json"))
        for text in ("정정: 12/08~12/11 미국 수치는 12/04 기준", "데이터 지연(12/04 기준)"):
            with self.subTest(text=text):
                self.assertEqual(L.check_text(text), [])
                self.assertEqual(L.check_text(text, profile="store"), [])

    def test_docstring_words_subset(self):
        p = devlib.REPO_ROOT / "tools" / "push_alerts.py"
        text = L.read_source(p) if p.is_file() else ""
        m = re.search(r"문구 규칙:[^\n]*?['\"‘“]([^'\"’”\n]+)['\"’”]", text)
        if m is None:
            return                                          # 줄이 없으면 통과
        listed = [w.strip() for w in m.group(1).split("·") if w.strip()]
        canon = {w for c in L.load_words()["categories"].values() for w in c["words"]}
        self.assertTrue(listed)
        self.assertEqual([w for w in listed if w not in canon], [], "독스트링 목록이 정본의 부분집합이 아님")

    def test_js_tokenizer_vectors(self):
        for src, want in JS_VECTORS:
            with self.subTest(src=src):
                self.assertEqual(len(L.segment_hits(L.segments_js(src))), want)
        self.assertEqual(words_of(L.segment_hits(L.segments_js('x = "\\uAE09\\uB4F1"'))), ["급등"])
        # 줄 번호: 줄 이음·템플릿 줄바꿈을 지나도 원문 줄
        src = 'var a = "첫째 \\\n둘째 추천";\nvar t = `가\n나 ${x} 최고`;\n/* 급등\n */ var r = /급락/;\n'
        self.assertEqual([(h.word, h.line) for h in L.segment_hits(L.segments_js(src, line0=10))],
                         [("추천", 11), ("최고", 13)])
        # 닫히지 않은 문자열·주석·정규식·템플릿은 조용히 넘기지 않는다
        for bad, line in (('a = 1;\nx = "abc', 2), ("/* 열린 주석", 1), ("x = 1;\ny = /abc", 2), ("t = `${a", 1)):
            with self.subTest(bad=bad):
                with self.assertRaises(L.ParseFailure) as cm:
                    L.segments_js(bad)
                self.assertEqual(cm.exception.line, line)
        d = tmpdir(self)
        rc, out, err = run_main("--root", d, write(d / "bad.js", 'var ok = 1;\nvar s = "닫히지 않음\n'))
        self.assertEqual(rc, 2, out + err)
        self.assertIn("구문 해석 실패 bad.js:2", err)

    def test_python_extraction(self):
        hits = L.segment_hits(L.segments_py(PY_SRC))
        self.assertEqual([(h.word, h.line) for h in hits], [("급등", 9), ("최고", 10)])
        with self.assertRaises(L.ParseFailure):
            L.segments_py("def f(:\n    pass\n")

    def test_html_extraction(self):
        self.assertEqual(sorted(words_of(L.segment_hits(L.segments_html(HTML_ONE)))), sorted(["최고", "추천", "1위"]))
        hits = L.segment_hits(L.segments_html(HTML_MULTI))
        self.assertEqual(sorted((h.line, h.word) for h in hits), [(3, "최고"), (8, "추천"), (12, "1위")])
        ld = '<script type="application/ld+json">\n{"name": "최고 앱", "급등": 1}\n</script>'
        self.assertEqual([(h.word, h.line) for h in L.segment_hits(L.segments_html(ld))], [("최고", 2)])
        self.assertEqual(L.segment_hits(L.segments_html("<!-- 주석 최고 --><p>정상</p>")), [])

    def test_react_block_skipped(self):
        react = '<script>/**\n * @license React\n * react.production.min.js\n */\nvar x = "최고";</script>'
        self.assertEqual(L.segment_hits(L.segments_html(react)), [])
        plain = '<script>/**\n * 라이선스 표시 없음\n */\nvar x = "최고";</script>'
        self.assertEqual(words_of(L.segment_hits(L.segments_html(plain))), ["최고"])
        late = "<script>/* " + "x" * 450 + ' @license React */ var x = "최고";</script>'
        self.assertEqual(words_of(L.segment_hits(L.segments_html(late))), ["최고"])   # 첫 400자 밖이면 건너뛰지 않는다

    def test_ascii_token_rule(self):
        def n(text):
            return len(L.check_text(text))

        self.assertEqual(n("AI"), 1)
        self.assertEqual(n("MAIN WAIT_FROM AIDL UNAVAILABLE"), 0)
        self.assertEqual(n("인공지능"), 1)
        self.assertEqual(n("11위"), 0)
        self.assertEqual(n("제1위"), 1)
        self.assertEqual(n("No.1"), 1)
        self.assertEqual(n("No.10"), 0)
        self.assertEqual(n("불확실"), 0)
        self.assertEqual(n("확실"), 1)
        self.assertEqual(words_of(L.check_text("수익률 10%")), ["수익률"])

    def test_allowlist_and_unused(self):
        d = tmpdir(self)
        idx = write(d / "index.html", "<p>보유 참고: 신호 후 5거래일 성과는 0 부근이었고, 급락 구간도 있었다</p>\n"
                                      "<p>정상 문구</p>\n")
        other = write(d / "other.html", "<p>평범한 문구</p>\n")
        allow = d / "allow.json"
        entries = [{"id": "A001", "file": "index.html", "words": ["성과", "급락"],
                    "context": "신호 후 5거래일 성과는 0 부근이었고", "reason": "시험", "until": "시험", "added": "2026-12-13"},
                   {"id": "A002", "file": "index.html", "words": ["최고"], "context": "없는 문맥",
                    "reason": "시험", "until": "시험", "added": "2026-12-13"}]
        write(allow, json.dumps({"v": 1, "entries": entries}, ensure_ascii=False))
        with mock.patch.object(L, "ALLOW_PATH", allow):
            fs = L.scan_file(idx, "repo", root=d)
            self.assertEqual([(h.word, h.allowed_by) for h in fs.hits], [("성과", "A001"), ("급락", "A001")])
            rc, out, err = run_main("--root", d, idx)
            self.assertEqual(rc, 0, out + err)
            self.assertIn("index.html:1: [허용 A001] '성과' (성과·보장)", out)
            self.assertIn("index.html: [경고] 안 쓰인 허용 A002", out)
            self.assertNotIn("[경고] 안 쓰인 허용 A001", out)
            self.assertIn("lint_copy[repo]: 파일 1 · 오류 0 · 경고 0 · 허용 2 · 안 쓰인 허용 1", out)
            rc, out, err = run_main("--root", d, "--strict", idx)
            self.assertEqual(rc, 1, out + err)
            rc, out, err = run_main("--root", d, "--strict", other)       # 다른 파일만 검사하면 안 쓰임으로 세지 않는다
            self.assertEqual(rc, 0, out + err)
            self.assertIn("· 안 쓰인 허용 0", out)
            self.assertNotIn("[경고] 안 쓰인 허용", out)
            # --json: 저장소(여기서는 --root) 안은 거부, 밖에는 v1 형식
            rc, out, err = run_main("--root", d, "--json", d / "out.json", idx)
            self.assertEqual(rc, 2, out + err)
            self.assertFalse((d / "out.json").exists())
            jd = tmpdir(self)
            rc, out, err = run_main("--root", d, "--json", jd / "lint.json", idx)
            self.assertEqual(rc, 0, out + err)
            doc = json.loads((jd / "lint.json").read_text(encoding="utf-8"))
            self.assertEqual((doc["v"], doc["tool"], doc["profile"]), (1, "lint_copy", "repo"))
            self.assertEqual(doc["summary"], {"files": 1, "errors": 0, "warnings": 0, "allowed": 2, "unused_allow": 1})
            self.assertEqual(doc["unused_allow"], [{"id": "A002", "file": "index.html"}])
            self.assertEqual({h["allowed_by"] for h in doc["hits"]}, {"A001"})
            # 문맥이 다르면 허용되지 않는다
            write(idx, "<p>성과 이야기</p>\n")
            rc, out, err = run_main("--root", d, idx)
            self.assertEqual(rc, 1, out + err)
            self.assertIn("index.html:1: [오류] '성과'", out)
        # 실제 허용 목록은 형식 검사만 본다(항목은 PR 마다 늘거나 줄 수 있어 고정하지 않는다)
        L.load_allow()

    def test_symmetry_warning(self):
        d = tmpdir(self)
        a = write(d / "a.html", "<p>점수 상승</p>\n")
        rc, out, err = run_main("--root", d, a)
        self.assertEqual(rc, 0, out + err)
        self.assertIn("a.html: [경고] 대칭 — '상승' 1회, '하락' 0회", out)
        self.assertIn("lint_copy[repo]: 파일 1 · 오류 0 · 경고 1 ·", out)
        b = write(d / "b.html", "<p>점수 상승</p>\n<p>점수 하락</p>\n")
        rc, out, err = run_main("--root", d, b)
        self.assertEqual(rc, 0, out + err)
        self.assertNotIn("대칭", out)
        self.assertIn("· 경고 0 ·", out)
        rc, out, err = run_main("--root", d, "--profile", "release-notes", a)   # 대칭 검사를 끈 프로필
        self.assertEqual(rc, 0, out + err)
        self.assertNotIn("대칭", out)

    def test_store_profile(self):
        d = tmpdir(self)
        lines = ["# 스토어 문안", "## 추천", "전 기능 무료", "본 정보는 참고용이며 투자 권유가 아닙니다.",
                 "투자에는 원금 손실 가능성이 있습니다."]
        md = write(d / "store.md", "\n".join(lines) + "\n")
        rc, out, err = run_main("--profile", "store", md)
        self.assertEqual(rc, 1, out + err)
        self.assertIn("store.md:3: [오류] '무료' (무료 강조)", out)
        self.assertNotIn("'추천'", out)                                  # 제목 줄은 무시
        self.assertNotIn("필수 고지 없음", out)
        self.assertIn("lint_copy[store]: 파일 1 · 오류 1 ·", out)
        write(md, "\n".join(lines[:2] + lines[3:]) + "\n")
        rc, out, err = run_main("--profile", "store", md)
        self.assertEqual(rc, 0, out + err)
        self.assertIn("lint_copy[store]: 파일 1 · 오류 0 ·", out)
        write(md, "\n".join(lines[:2] + lines[3:4]) + "\n")
        rc, out, err = run_main("--profile", "store", md)
        self.assertEqual(rc, 1, out + err)
        self.assertIn("store.md: [오류] 필수 고지 없음 — 원금 손실", out)
        self.assertIn("lint_copy[store]: 파일 1 · 오류 1 ·", out)
        write(md, "\n".join(lines) + "\n")
        rc, out, err = run_main("--profile", "store", "--lines", "4-5", md)    # 범위 밖의 '무료' 는 안 본다
        self.assertEqual(rc, 0, out + err)
        rc, out, err = run_main("--profile", "store")                         # store 는 파일을 인자로 준다
        self.assertEqual(rc, 2, out + err)

    def test_mask_names(self):
        self.assertEqual(L.check_text("🇺🇸 최고Corp 41→56점", mask=["최고Corp"]), [])
        self.assertEqual(words_of(L.check_text("🇺🇸 최고Corp 41→56점")), ["최고"])      # 대조군
        self.assertEqual(L.check_text("최고Corp·최고Corp홀딩스 점수", mask=("최고Corp", "최고Corp홀딩스")), [])
        self.assertEqual(words_of(L.check_text("최고Corp 급등", mask=["최고Corp"])), ["급등"])

    def test_replay_lint_hook(self):
        self.assertEqual(devlib.lint_status(), "lint_copy")
        d = tmpdir(self)

        def fake(body: str) -> Path:
            return write(d / body.encode("utf-8").hex()[:16] / "push_alerts.py",
                         FAKE_PUSH.replace("#BODY#", json.dumps(body, ensure_ascii=False)))

        r = devlib.replay("normal-1211pm", now="2026-12-14T08:30", mode="dry", push_alerts=fake("점수 변동 사실만 적은 본문"))
        self.assertEqual(r.lint, "lint_copy")
        self.assertTrue(r.ok, r.failures)                               # 대조군
        r = devlib.replay("normal-1211pm", now="2026-12-14T08:30", mode="dry", push_alerts=fake("오늘 급등 종목 추천"))
        lint = [f for f in r.failures if f.startswith("E_LINT")]
        self.assertEqual(len(lint), 2, r.failures)
        self.assertTrue(any("'급등' (hype)" in f for f in lint), lint)
        self.assertTrue(any("'추천' (solicit)" in f for f in lint), lint)


if __name__ == "__main__":
    unittest.main()
