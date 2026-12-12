# 스레드 홍보 글 자동 게시

승인된 스레드 글을 예약 시각에 공식 Threads API로 올린다. 워크플로: `.github/workflows/threads-post.yml`, 스크립트: `tools/threads_post.py`.

## 흐름

1. 매주 다음 주 스레드 글 2~3개를 Claude가 보여 주고, 형석님이 한 번 승인한다.
2. 승인된 글만 `threads_queue.json`의 `posts`에 들어간다. **이 파일이 main에 있다 = 승인된 글.**
3. 워크플로가 매시 :23에 돌며 예약 시각이 지난 글을 올리고 결과를 같은 파일에 커밋한다(GitHub 예약 실행이라 몇십 분 늦을 수 있다).

## 글 형식

```json
{
  "posts": [
    {
      "id": "2026-W51-1",
      "publish_at": "2026-12-15T20:30",
      "text": "본문 (500자 이하, 링크 5개 이하)",
      "link_attachment": "https://play.google.com/store/apps/details?id=com.havacompany.maesuscouter&referrer=utm_source%3Dthreads"
    }
  ]
}
```

- `publish_at`: 한국 시각. `link_attachment`는 선택(없으면 본문 첫 링크가 미리보기가 된다).
- 실행 결과로 `status`가 붙는다: `posted`(올라감, `permalink` 기록) · `failed`(오류, `error` 기록) · `expired`(예약에서 48시간 넘게 지나 안 올림) · `blocked`(500자·링크 한도 초과 또는 금지 표현).
- 금지 표현: 매수 신호, 적중률, 수익 인증, 오를 종목, 놓치면, 수익 보장 등(투자 권유로 읽힐 말). 걸리면 올리지 않는다.
- 다시 올리려면 `status`를 지우거나 `queued`로 바꾼다.

## 처음 한 번 준비 (형석님)

1. **스레드 계정**: 인스타 @maesuscouter로 스레드 프로필을 연다(이미 있으면 생략). 토큰 자동 갱신이 되도록 공개 프로필로 둔다.
2. **Meta 앱 만들기**: https://developers.facebook.com/apps → 앱 만들기 → 사용 사례 **"Threads API 액세스"** 선택 → 앱 이름(예: maesuscouter-promo). 비즈니스 연결은 건너뛰어도 된다.
3. **권한**: 사용 사례 → Threads API → 맞춤 설정에서 `threads_basic`, `threads_content_publish`를 켠다.
4. **테스터 추가**: 앱 역할 → 역할 → 사람 추가 → **Threads 테스터** → @maesuscouter. 그다음 스레드 앱의 설정 → 계정 → 웹사이트 권한 → 초대에서 수락한다.
5. **토큰 발급**: 사용 사례 → Threads API → 설정의 사용자 토큰 생성기에서 @maesuscouter 토큰을 만든다(장기 토큰, 60일).
6. **비밀값 넣기**: 이 저장소 Settings → Secrets and variables → Actions → New repository secret → 이름 `THREADS_ACCESS_TOKEN`, 값은 5번 토큰.
7. **확인**: Actions → *Threads promo posts* → Run workflow → `mode=check`. `토큰 정상 — 계정 @maesuscouter`가 나오면 끝. 게시는 하지 않는다.

앱은 개발 모드 그대로 둬도 된다(역할이 있는 본인 계정은 앱 검수 없이 쓸 수 있다고 Meta 문서에 나옴).

## 토큰 갱신

- 매월 1일·15일 09:37 KST에 자동 갱신한다(장기 토큰은 24시간 이상 지나고 만료 전이면 갱신 가능).
- 갱신 응답이 같은 토큰이면 그대로 끝. 새 문자열이 오면 `GH_SECRETS_PAT`(선택, 이 저장소 Secrets 쓰기 권한이 있는 GitHub 토큰)가 있을 때만 비밀값을 바꾸고, 없으면 실행이 실패로 표시된다. 그때는 5번처럼 토큰을 다시 발급해 넣는다.
