#!/usr/bin/env python3
"""
threads_post.py — 승인된 스레드(Threads) 홍보 글을 예약 시각에 공식 Threads API 로 올린다.  2026-12-12

흐름
  1. 매주 형석님이 승인한 글만 promo/threads_queue.json 의 posts 에 들어간다(이 파일이 main 에 있다 = 승인됨).
  2. 워크플로(.github/workflows/threads-post.yml)가 한 시간마다 이 스크립트를 부른다.
  3. publish_at(KST)이 지난 queued 글을 올리고, 결과(posted / failed / expired / blocked)를 같은 파일에 적는다.

안전장치
  - THREADS_ACCESS_TOKEN 이 없으면 자동으로 dry-run(출력만, 실패 아님).
  - 예약 시각에서 EXPIRE_HOURS(48시간) 넘게 지난 글은 올리지 않고 expired 로 둔다(며칠 뒤 갑자기 올라가는 일 방지).
  - 한 번 실행에 최대 MAX_PER_RUN(3)건.
  - 500자·링크 5개 한도(Threads 규칙)를 넘거나, 투자 권유로 읽힐 표현(BANNED)이 있으면 blocked 로 두고 올리지 않는다.
  - 토큰은 출력하지 않는다.

사용
  python tools/threads_post.py              # 예약 시각이 지난 글 올리기
  python tools/threads_post.py --dry-run    # 올리지 않고 무엇을 올릴지만 출력
  python tools/threads_post.py --check      # 토큰 확인: 계정 이름과 24시간 게시 한도만 출력(게시 없음)
  python tools/threads_post.py --refresh    # 장기 토큰(60일) 갱신. 새 문자열이면 GH_SECRETS_PAT 로 저장소 비밀값을 바꾼다
  (--now 2026-12-15T09:00 : 시각 판단 시험용, KST)
환경변수
  THREADS_ACCESS_TOKEN : 스레드 장기 액세스 토큰(Meta 앱 > Threads 사용 사례에서 발급). 없으면 dry-run.
  GH_SECRETS_PAT       : (선택) --refresh 때 토큰 문자열이 바뀌면 비밀값을 갱신할 GitHub 토큰(이 저장소 Secrets 쓰기 권한).
  GITHUB_REPOSITORY    : Actions 가 넣어 줌(owner/repo).
  THREADS_API_HOST     : 기본 graph.threads.com
"""
import argparse
import base64
import datetime as dt
import json
import os
import re
import sys
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
QUEUE = ROOT / "promo" / "threads_queue.json"
KST = dt.timezone(dt.timedelta(hours=9))
HOST = os.environ.get("THREADS_API_HOST", "graph.threads.com").strip() or "graph.threads.com"
API = f"https://{HOST}/v1.0"
EXPIRE_HOURS = 48
MAX_PER_RUN = 3
MAX_CHARS = 500
MAX_LINKS = 5
# 지킬 원칙(홍보 계획 문서 2절): 투자 권유·수익 보장으로 읽힐 표현은 올리지 않는다.
BANNED = ["매수 신호", "매수신호", "적중률", "수익 인증", "수익인증", "오를 종목", "놓치면", "수익 보장", "무조건 오"]
URL_RE = re.compile(r"https?://\S+")


def now_kst(arg):
    if arg:
        return dt.datetime.fromisoformat(arg).replace(tzinfo=KST)
    return dt.datetime.now(KST)


def parse_when(s):
    t = dt.datetime.fromisoformat(s)
    return t if t.tzinfo else t.replace(tzinfo=KST)


def text_length(text):
    # Threads 는 이모지를 UTF-8 바이트 길이로 센다. 나머지 글자는 1자로 본다.
    return sum(len(ch.encode("utf-8")) if ord(ch) > 0xFFFF else 1 for ch in text)


def problems(post):
    text = post.get("text", "")
    out = []
    if not text.strip():
        out.append("본문이 비어 있음")
    n = text_length(text)
    if n > MAX_CHARS:
        out.append(f"{n}자 — 500자 초과")
    links = set(URL_RE.findall(text))
    if post.get("link_attachment"):
        links.add(post["link_attachment"])
    if len(links) > MAX_LINKS:
        out.append(f"링크 {len(links)}개 — 5개 초과")
    hit = [w for w in BANNED if w in text]
    if hit:
        out.append("금지 표현: " + ", ".join(hit))
    return out


def api(method, path, token, **params):
    params["access_token"] = token
    url = f"{API}/{path}"
    for attempt in range(2):
        r = requests.request(method, url, params=params if method == "GET" else None,
                             data=params if method != "GET" else None, timeout=30)
        if r.status_code < 500 or attempt == 1:
            break
        time.sleep(5)
    try:
        body = r.json()
    except ValueError:
        body = {"raw": r.text[:300]}
    if r.status_code != 200 or "error" in body:
        err = body.get("error", body)
        msg = err.get("message", str(err)) if isinstance(err, dict) else str(err)
        raise RuntimeError(f"HTTP {r.status_code}: {msg}"[:400])
    return body


def me(token):
    return api("GET", "me", token, fields="id,username")


def publish(token, user_id, post):
    params = {"media_type": "TEXT", "text": post["text"]}
    if post.get("link_attachment"):
        params["link_attachment"] = post["link_attachment"]
    container = api("POST", f"{user_id}/threads", token, **params)["id"]
    # 문서 권장: 컨테이너 생성 뒤 처리될 때까지 기다렸다가 게시(평균 30초). 상태를 보며 최대 60초.
    for _ in range(12):
        time.sleep(5)
        st = api("GET", container, token, fields="status,error_message")
        if st.get("status") == "FINISHED":
            break
        if st.get("status") in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"컨테이너 {st.get('status')}: {st.get('error_message', '')}"[:400])
    media_id = api("POST", f"{user_id}/threads_publish", token, creation_id=container)["id"]
    link = ""
    try:
        link = api("GET", media_id, token, fields="permalink").get("permalink", "")
    except RuntimeError:
        pass
    return media_id, link


def load_queue():
    if not QUEUE.exists():
        return {"posts": []}
    return json.loads(QUEUE.read_text(encoding="utf-8"))


def save_queue(q):
    QUEUE.write_text(json.dumps(q, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def run_posts(token, dry, now):
    q = load_queue()
    posts = q.get("posts", [])
    due = []
    changed = False
    for p in posts:
        if p.get("status", "queued") != "queued":
            continue
        when = parse_when(p["publish_at"])
        if when > now:
            continue
        if now - when > dt.timedelta(hours=EXPIRE_HOURS):
            print(f"[expired] {p.get('id')} — 예약 {p['publish_at']} 에서 {EXPIRE_HOURS}시간 넘게 지나 올리지 않음")
            if not dry:
                p["status"] = "expired"
                changed = True
            continue
        bad = problems(p)
        if bad:
            print(f"[blocked] {p.get('id')} — " + " / ".join(bad))
            if not dry:
                p["status"] = "blocked"
                p["error"] = " / ".join(bad)
                changed = True
            continue
        due.append(p)

    if not due:
        print("올릴 글 없음")
    failed = 0
    user_id = None
    for p in due[:MAX_PER_RUN]:
        preview = p["text"].replace("\n", " ")[:60]
        if dry:
            print(f"[dry-run] {p.get('id')} ({p['publish_at']}) {preview}…")
            continue
        try:
            if user_id is None:
                user_id = me(token)["id"]
            media_id, link = publish(token, user_id, p)
            p.update(status="posted", posted_at=dt.datetime.now(KST).isoformat(timespec="seconds"),
                     media_id=media_id, permalink=link)
            p.pop("error", None)
            print(f"[posted] {p.get('id')} {link or media_id}")
        except RuntimeError as e:
            failed += 1
            p.update(status="failed", error=str(e))
            print(f"[failed] {p.get('id')} — {e}")
        changed = True
    if len(due) > MAX_PER_RUN:
        print(f"남은 {len(due) - MAX_PER_RUN}건은 다음 실행에서")
    if changed:
        save_queue(q)
    return 1 if failed else 0


def run_check(token):
    info = me(token)
    lim = api("GET", f"{info['id']}/threads_publishing_limit", token, fields="quota_usage,config")
    data = (lim.get("data") or [{}])[0]
    total = (data.get("config") or {}).get("quota_total", "?")
    print(f"토큰 정상 — 계정 @{info.get('username')} · 24시간 게시 {data.get('quota_usage', '?')}/{total}")
    return 0


def update_secret(new_token):
    pat = os.environ.get("GH_SECRETS_PAT", "").strip()
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    if not pat or not repo:
        return False
    from nacl import encoding, public  # pip install pynacl (refresh 때만)
    h = {"Authorization": f"Bearer {pat}", "Accept": "application/vnd.github+json"}
    key = requests.get(f"https://api.github.com/repos/{repo}/actions/secrets/public-key", headers=h, timeout=30)
    key.raise_for_status()
    k = key.json()
    box = public.SealedBox(public.PublicKey(k["key"].encode(), encoding.Base64Encoder()))
    enc = base64.b64encode(box.encrypt(new_token.encode())).decode()
    r = requests.put(f"https://api.github.com/repos/{repo}/actions/secrets/THREADS_ACCESS_TOKEN", headers=h,
                     json={"encrypted_value": enc, "key_id": k["key_id"]}, timeout=30)
    r.raise_for_status()
    return True


def run_refresh(token):
    r = requests.get(f"https://{HOST}/refresh_access_token",
                     params={"grant_type": "th_refresh_token", "access_token": token}, timeout=30)
    body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    if r.status_code != 200 or "access_token" not in body:
        err = body.get("error", {})
        print(f"::error::토큰 갱신 실패 HTTP {r.status_code}: {err.get('message', '') if isinstance(err, dict) else err}")
        return 1
    days = int(body.get("expires_in", 0)) // 86400
    new = body["access_token"]
    if new == token:
        print(f"토큰 갱신됨 — 같은 토큰, 약 {days}일 유효")
        return 0
    if update_secret(new):
        print(f"토큰 갱신됨 — 새 토큰을 저장소 비밀값 THREADS_ACCESS_TOKEN 에 저장, 약 {days}일 유효")
        return 0
    print("::error::갱신된 토큰이 새 문자열이라 저장소 비밀값을 바꿔야 합니다. GH_SECRETS_PAT 를 넣거나 "
          "Meta 앱에서 토큰을 다시 발급해 THREADS_ACCESS_TOKEN 에 넣어 주세요(기존 토큰은 원래 만료일까지 유효).")
    return 1


def wait_for_next(now, max_minutes):
    """예약 시각이 max_minutes 안에 있는 queued 글이 있으면 그 시각까지 기다린다(게시는 안 함).

    GitHub 예약 실행(cron)은 몇 시간씩 늦거나 빠지는 일이 잦아서, 매일 정시에 도는
    점수 갱신(workflow_run) 뒤에 이 대기를 걸어 예약 시각에 맞춰 올린다.
    """
    q = load_queue()
    nxt = None
    for p in q.get("posts", []):
        if p.get("status", "queued") != "queued":
            continue
        when = parse_when(p["publish_at"])
        if now < when <= now + dt.timedelta(minutes=max_minutes):
            nxt = when if nxt is None or when < nxt else nxt
    if nxt is None:
        print(f"{max_minutes}분 안에 예약된 글 없음 — 기다리지 않음")
        return 0
    secs = (nxt - now).total_seconds() + 30
    print(f"다음 예약 {nxt.isoformat(timespec='minutes')} 까지 {int(secs // 60)}분 대기")
    time.sleep(0 if os.environ.get("THREADS_NO_SLEEP") else secs)
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--refresh", action="store_true")
    ap.add_argument("--now", default="")
    ap.add_argument("--wait-max", type=int, default=0,
                    help="이 분 안에 예약된 글이 있으면 그 시각까지 기다리기만 하고 끝낸다")
    a = ap.parse_args()
    if a.wait_max:
        return wait_for_next(now_kst(a.now), a.wait_max)
    token = os.environ.get("THREADS_ACCESS_TOKEN", "").strip()
    if a.check or a.refresh:
        if not token:
            print("THREADS_ACCESS_TOKEN 없음 — 아직 설정 전이라 건너뜀")
            return 0
        return run_check(token) if a.check else run_refresh(token)
    dry = a.dry_run or not token
    if not token:
        print("THREADS_ACCESS_TOKEN 없음 — dry-run 으로만 확인")
    return run_posts(token, dry, now_kst(a.now))


if __name__ == "__main__":
    sys.exit(main())
