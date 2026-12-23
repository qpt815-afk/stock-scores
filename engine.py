#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
v3.2 매수타이밍 점수 엔진 (A 추세추종 / B 바닥회복 / C 박스권·돌파대기 / EXCLUDE 검토제외)
─────────────────────────────────────────────────────────────

[v3.2 — 점검에서 찾은 9건 수정 · 유형별 배점·기준점수(GATE_PARAMS)는 무변경]
  · 점수가 달라질 수 있는 것은 2번(저점 이탈)·3번(신규 상장) 판정과 4번(실적 값)·1번(날짜별 지수) 입력. 나머지는 표시·필드.
  · 5번 회복 신호 중복: '5일선 상향전환'은 '5일 등락률>0'과 수식상 같은 조건 → 행에 실제 조건 recovery_conditions(0~2개)를
    싣고 B 사유에서 개수를 뺌. 점수·게이트·recovery_signal_count/items는 그대로.
  · 2번 20일 저점 이탈: 오늘 종가 < 오늘을 뺀 직전 20봉 저가 최저(prior_low_20d)면 이탈(broke_low_20d). 이탈일 B는 손절거리
    0점, 이탈일 검토제외는 '최근 20일 저점 이탈', 이탈일 C는 위험주의. A 게이트는 그대로.
  · 3번 신규 상장: 상장 1년 미만(야후 firstTradeDate)은 A·B·C보다 먼저 검토제외(SHORT_HISTORY, 0점). 확정 봉 21개 미만 등으로
    행이 없는 종목은 scores.json skipped에 사유를 남김.
  · 9번 화면 불일치: 상한 전 합계 total_before_cap·깎은 상한 cap_applied, 영업이익 증감 값의 갈래 op_profit_yoy_basis를
    행에 실음(점수 그대로). 화면은 상한·환율 설명 줄, 정렬 5종(종합·펀더·등락률·손절폭·시총순), 이격도 ★ 제거, 흑자전환·적자·
    상한값은 숫자 대신 말로 표기, 좁은 화면 두 줄 요약.
  · 7번 A유형 최대 점수: 거래량 만점(오른 날)과 모멘텀 만점(눌림일)은 같은 날 받을 수 없어 최대 98점(한국 방어주)·96점
    (한국 일반)·93점(미국). 규칙은 그대로, 문서화만.
  · 8번 수급위험 근거: market_risk_basis('foreign_flow'|'no_flow_data')·market_risk_adj를 싣고, 수급 자료가 없는 유형 A 는 상세
    수급위험 칸에 '자료 없음(중립 5점)'으로 표시. 점수 그대로.
  · 4번 낡은 실적: 행에 실적 기간 fund_period_end·fund_fy_month·fund_due·fund_stale을 싣고 낡으면 표시와 health.warnings
    (점수 규칙 그대로). DART에 '영업이익' 계정이 없으면 같은 보고서의 법인세차감전 순이익('세전이익')을 쓰고 옛 보고서로
    내려가지 않음. 낡은 값·금융사 세전이익 값은 야후 기간이 더 늦으면 야후 값을 씀. 새 값의 기간이 직전 행보다 이르면 직전 값 유지
    (같은 출처끼리, 세전이익끼리는 DART·야후 사이도. 직전 값의 수집일이 120일 안일 때).
  · 1번 지수 기준일: 행마다 자기 마지막 봉 날짜의 지수 추세를 씀. 확정 세션 지수 종가를 index_closes(60세션)에 쌓아 빈 봉을
    메우고, 기준일을 맞추지 못한 시장은 직전 데이터를 유지. 시황 지수 카드·차트도 같은 계열을 종목 기준일까지만 보여 줌.
  · 6번 한국 저녁 거래량·수급: flow_as_of·flow_includes_td·vol_provisional로 잠정만 표시(점수·게이트·알림·실행 시각 그대로).

[v3.1 데이터 무결성 보강 — 2026-10-05 점검 반영 · 점수 규칙·배점·게이트는 무변경]
  · 장중 미확정 봉 차단: 거래소 세션(exchange_calendars) 마감 + SESSION_BUFFER_MIN이 지난 날까지의
    봉만 사용(confirmed_session). 지연된 예약 실행이 장중에 돌아도 실시간가·부분 거래량을 종가로
    커밋하지 않음 — 종목·지수·외국인 수급 모두 같은 기준. 실행 기록: data['session'].
  · 0 이하 가격 봉 제거(2026-09-28 Yahoo O/H/L=0 봉 → 한국 전 종목 손절폭 100%·B ok→risk 사고).
  · 52주 고저를 meta(fiftyTwoWeekHigh/Low) 대신 확정 일봉의 고가·저가로 계산 — meta는 실행 시각의
    장중가가 섞여 같은 종가에서도 실행마다 점수·게이트가 달라졌음(결정론 위반).
  · 펀더(op_profit_yoy) 출처 우선순위: DART → Yahoo → 직전 scores.json 값 이월(120일) → inputs.csv
    (yoy_as_of 기준 120일). inputs.csv의 lock=1만 자동값보다 우선. 행에 op_profit_yoy·fund_source·
    fund_as_of·fund_period 기록. (예전: CSV에 값이 있으면 Yahoo를 건너뛰어 미국 대형주 8종목이
    6월 값에 고정 — AAPL 게이트 오판). 적자 구간 YoY는 fund_rules.py로 한·미 공통 규칙.
  · DART 보고서 탐색을 연도마다 사업보고서 우선으로(4분기 실적 영구 누락 해소).
  · 외국인 수급: 네이버 모바일 JSON으로 교체(기존 페이지가 SPA로 바뀌어 09-10부터 0종목이었음).
    성공이 절반 미만이면 전 종목 중립. inputs.csv의 foreign_flow 열은 더 이상 읽지 않음(6월 수동값).
  · 한국 유니버스 정규화: 우선주 → 보통주(009155→009150, 006405→006400 등), KT ADR 매핑,
    미매핑 ADR·비KRX 티커 제외, 중복 제거 후 상위 N 재정렬. 랭킹 수집 실패 시 직전 유니버스 이월.
  · 커밋 전 검증(validate_output): 행 수·지수·손절폭 이상·데이터대기 과다면 그 시장을 직전 데이터로
    복원(data_quality=DEGRADED). 치명 이상은 health.streak로 누적 → healthcheck.py가 2회 연속이면
    워크플로를 실패시켜 GitHub 실패 메일로 알림.
  · 역행 가드: 타임스탬프 대신 거래소 현지 '거래일'로 비교, 새 데이터 행이 비면 역행으로 처리.
  · 환율 조회 실패 시 직전 값 이월(fx_source=carry) — 실패하면 페널티가 0으로 튀던 문제.

[v3.1 — A·B 게이트 기준을 시장별(한국/미국)로 분리 — 2026-08-30 성과 감사 반영]
  · 근거: v3.0 신호 2026-07-01~08-21 구간 백테스트(신호일 종가 진입·20거래일 보유, 진입일 중복 제거).
    - 미국 A유형(기준충족의 98%)은 나스닥 대비 -2.0%p·같은날 유니버스 대비 -1.6%p(t=-4.9)로 유의 열위.
      기준점수 60→70으로 좁히면 평균 +0.69→+1.53%·승률 55.9→59.6%로 개선(그래도 지수 초과는 아님).
    - 미국 B유형은 지수 대비 +6.7%p로 최상위였으나 '손절폭>10% → 손절폭과대' 컷과 총점 70 조건이
      추천 경로를 막음(하루 평균 1.1종목). 특히 손절폭 10~15% & 회복>=2 구간이 +11.6%로 가장 좋았음.
    - 한국은 현행 규칙 유효(기준충족 코스피 대비 +8.0%p) → 무변경. A 70 상향은 표본 2건뿐이라 보류.
  · 변경(GATE_PARAMS): 미국 A 기준점수 60→70. 미국 B 손절폭 컷 10→15%·기준점수 70→65
    (넓은 손절폭이 손절거리 점수 최대 10점을 깎는 것을 상쇄). 한국은 60/70/10% 그대로.
  · stop_loss_gate '과대(over)' 기준도 시장별: 한국 10%·미국 15%.
  · 검토제외(EXCLUDE)·C유형 게이트는 무변경 — 배제 필터는 두 시장 모두 유효 확인(t=-7.45/-3.71).
  · 점수 배점·필드 구조 무변경. score_version만 v3.1로 (프론트 호환 유지).
  · 재검증(2026-10-05, backtest/ledger.py — git 이력 정본 스냅샷·20거래일·유니버스 대비):
    - 결정 당시 알 수 있던 정보(20일 완결 신호)로 계산하면 위 근거 22항목 중 13 재현·7 부분·2 불일치
      ('미국 B 하루 1.1종목'은 어떤 해석으로도 맞지 않음). 예: 미국 A ok 유니버스 대비 -1.50%p,
      한국 ok 코스피 대비 +8.07%p, 미국 B 지수 대비 +6.58%p.
    - 결정 이후 실현분은 효과가 줄었다: 미국 A 강등 행(총점 60~69) -1.08%p(CI 0 포함), 미국 B 승격 행
      +1.85%p, 한국 ok +1.67%p. 세 변경 모두 사전등록 기준(겹치지 않는 에피소드≥30·종목≥10·거래일≥60·
      CI 3종 모두 0 제외·전후반 부호 일치) 미달 → 파라미터 현행 유지·관찰 지속. 판정 갱신은 이 스크립트로.

[v3.0 — NONE을 C(관찰후보)와 EXCLUDE(검토제외)로 분리]
  · 분류 4분기: A·B는 v2.9와 동일, 기존 NONE 중 '박스권 수렴·돌파대기' 조건을 만족하면 C로 승격,
    나머지는 EXCLUDE. (classify_v3)
  · C유형(합100): 펀더15·가격안정20·박스20·수렴15·거래량15·시장10·손절5. 기본은 관찰후보 —
    거래량 동반 박스 상단 돌파일 때만 기준충족(ok), 보통은 수렴대기(setup)/돌파대기(breakout_watch).
  · EXCLUDE: 사용자 화면용 total=0으로 덮어쓰고(raw_total_before_exclude에 원점수 보존),
    gate=exclude/검토제외 + exclude_reason_code(NO_STRATEGY_MATCH·BROKEN_LOW·STOP_LOSS_TOO_WIDE 등).
  · 신규 게이트: setup(수렴대기)·breakout_watch(돌파대기)·exclude(검토제외). final_gate_v3 우선순위 적용.
  · scores.json에 type_v3_0·gate_v3_0·c_*·box/range/vol 지표·raw_total_before_exclude 등 신규 필드 추가
    (기존 v2.9 type/gate/type_v2_9/항목 필드는 호환 유지). 프론트는 display_label 우선 표시.

[v2.9 — 분류 3분기·B 게이트 강화·손절거리·시장추세·중립 라벨]
  · 분류 A/B/NONE: A 조건에 '현재가 >= 20일선 x 0.97' 추가, B는 '낙폭>=20% & 52주위치<=60%'
    저가권 후보만, 둘 다 아니면 NONE(검토제외) — 애매한 종목을 억지로 B에 넣지 않음.
  · B 게이트 강화: 회복신호 0→대기, 1→회복초기(상한59), 2개↑ & 총점>=70 & 손절폭<=10%만 기준충족.
    회복은 독립 점수(0/8/18/25). 손절거리(stop_loss_pct=최근 20일 저점 기준) 신설·게이트화.
  · A 배점 재조정(펀더20·시장추세15·정배열15·이격도15·거래량15·모멘텀10·수급위험10), 이격도 만점밴드
    축소(-3~+4%), 시장지수 약세(20일선 아래·하락)면 A 상한 69·기준충족 보류.
  · B 배점(펀더20·가격매력25·회복25·수급반전10·시장안정10·손절10). 펀더 30→20 공통 축소.
  · 라벨 중립화: 기준충족/대기/회복초기/과열주의/데이터대기/검토제외/위험주의(‘투자가능’ 등 권유표현 폐기).
    scores.json에 type_v2_9·gate_v2_9·display_label·gate_reason·stop_loss_pct 등 신규필드 추가
    (기존 type/gate/항목 필드는 호환 유지).

[v2.8 — 유형 B 회복확인(falling knife 방지) + 모멘텀 재설계]
  · 유형 B에 회복확인(recovery_signal: 종가>MA5 · MA5 상향전환 · 5일수익률>0, 0~3개) 도입.
    - '싸다' 점수(52주위치+낙폭)를 회복강도로 가중(0.30/0.65/0.85/1.0) → 바닥 확인 없이
      싸기만 한 추락주는 점수 급감. 회복 신호 0개면 점수와 무관하게 게이트 '관망(below)'.
  · momentum_B 곡선을 회복 방향으로 뒤집음: 만점을 '보합/약하락' → '완만한 반등(+1.5~5%)'으로.
    급등(+7%↑)은 추격 과열로 감점. ("떨어질 때 말고 회복할 때 사라"는 목적에 정렬)
  · 배점 합=100 불변(펀더30·위치22·낙폭18·모멘텀18·시장위험12); 위치·낙폭은 회복 가중 후 값.
하루 1회 실행 → 한국/미국 시총 상위 종목 시세를 받아 종합점수·등급 계산 → scores.json

[v2.4 — 배점 정규화 + A·B 균형]
  · 항목 배점을 유형별 합=정확히 100으로 재설계(이전엔 96/93이라 만점이 100이 아니었음).
    - 유형 A(추세추종): 펀더 30 · 이격도 16 · 정배열 14 · 거래량 10 · 모멘텀 10 · 시장위험 20
    - 유형 B(역추세):   펀더 30 · 52주위치 22 · 낙폭 18 · 모멘텀 15 · 시장위험 15
  · #1 보정: 유형 A 이격도가 'MA20 부근(얕은 눌림)'에 만점 → A의 자기모순(강세라 이격도≈0) 해소.
    → A·B 평균점수가 균형(캐시 검증: KR 64.0 vs 64.1).
  · 게이트: 종합 60점 이상 = 투자가능(중립 표기). 유형 A 고점 과열(이격도 최저)은 과열주의.
    ('강력매수' 등 권유성 표현은 쓰지 않음 — 참고용 정보)

[자동 계산 — 시세에서 바로]
  유형 A/B 분류, 이격도/정배열/거래량, 모멘텀, 52주위치/낙폭(유형 B),
  환율 페널티(-12/-6/0), 이격도 과열 게이트, 60점 투자가능 컷오프.

[유일한 외부 입력 — inputs.csv]
  op_profit_yoy : 영업이익 YoY(%) — 최근 공시 보고서의 당기 vs 전기 동기(단일 기간 비교, TTM 아님)
                   ← 펀더멘털 점수의 입력 (분기 공시 주기, 매일 안 변함)
                   · 한국 DART(사업보고서 우선) → Yahoo 분기(전년 동분기) → 직전값 이월 → CSV 순
                   · CSV 값은 yoy_as_of 기준 CSV_YOY_MAX_AGE_DAYS가 지나면 무시, lock=1이면 최우선
  (foreign_flow 열은 폐기 — 수급은 foreign_flow.py 자동 수집 전용, 실패 시 neutral)
  high_vol, defensive, import_heavy, bonus    ← 선택 플래그 (기본 0)
  값 없으면 시장위험은 중립(기본 12/9)으로, op_profit_yoy 없으면 total=null(상장 1년 미만은 실적이 없어도 0점 검토제외).

휴장일: holidays 라이브러리로 한국(KRX)·미국(NYSE) 휴장을 감지해 안내 문구를 scores.json에 넣음.
데이터 소스(키 불필요): 랭킹=companiesmarketcap, 시세·일봉·52주=Yahoo chart API,
                         영업이익=Yahoo fundamentals-timeseries API, 외국인 수급=네이버 증권 모바일
"""
import requests, json, time, os, csv, datetime, re, collections
import fund_rules            # 실적 기간 종료일·다음 보고서 기한·낡음(4번, dart·us_earnings 와 같은 공용 규칙)

# ── 장중(미확정) 봉 판정 ─────────────────────────────────────
# 세션 마감 후 이 시간이 지나야 그날 봉을 '확정'으로 본다(Yahoo 종가 반영 지연 대비).
# 05:47 KST 실행(20:47 UTC)은 서머타임 중 미국 마감 47분 뒤라 통과, 11월 겨울시간엔 마감 전이라
# 미국 당일 봉을 쓰지 않고 다음 실행(19:13 KST)에서 반영된다 — 의도된 동작.
SESSION_BUFFER_MIN = 20
MARKET_CAL = {"kr": "XKRX", "us": "XNYS"}
MARKET_TZ = {"kr": "Asia/Seoul", "us": "America/New_York"}
CONFIRMED = {}               # 시장별 마지막 확정 세션 날짜(datetime.date) — main()에서 채움
CSV_YOY_MAX_AGE_DAYS = 120   # inputs.csv 영업이익 YoY 폴백의 유효기간
INPUT_ISSUES = []            # load_inputs가 발견한 inputs.csv 문제(헬스 치명 사유로 올림)
CARRY_YOY_MAX_AGE_DAYS = 120 # 직전 scores.json에서 이월하는 YoY의 유효기간
KST = datetime.timezone(datetime.timedelta(hours=9))

# ── 신규 상장(결정 B 기본안) ─────────────────────────────────
# 상장 1년 미만이면 52주 고저가 상장 직후 값에 묶여 B 판정이 왜곡된다(SPCX: 06-12 상장, 52주 창 130봉) → 검토제외.
# 판정은 야후 meta.firstTradeDate(에포크 초, 1970년 전 상장은 음수)와 마지막 확정 봉 시각을 초끼리 비교한다.
# 날짜 문자열은 EPOCH + timedelta 로만 만든다 — 윈도우 Python 의 fromtimestamp 는 음수 초에 OSError 를 낸다.
EPOCH = datetime.datetime(1970, 1, 1, tzinfo=datetime.timezone.utc)
LISTED_MIN_SEC = 365 * 86400   # 마지막 확정 봉 시각 − 상장 시각이 이보다 작으면 '상장 1년 미만'
MIN_HISTORY_BARS = 21          # 점수 계산에 필요한 최소 확정 봉 수(20일선 · 오늘을 뺀 직전 20봉 저점)
HISTORY_SHORT = {}             # 티커 → 확정 봉이 모자라 fetch_history 가 None 을 준 사유(봉 수 · 첫 봉 날짜 · 상장일 · 문구)
SKIP_FETCH_FAIL = "시세 수집 실패"   # scores.json skipped 사유: 응답 오류 · 쓸 종가 없음 · 그 밖의 예외

# ── 지수와 종목의 기준일 맞춤 ────────────────────────────────
# 야후 지수 일봉은 직전 세션의 종가가 비는 일이 잦다(한국은 0시부터 오전, 때로 오후까지). 날짜별 지수 종가를 scores.json
# index_closes 에 쌓아 빈 날을 메우고, 각 행은 자기 마지막 봉 날짜의 지수 추세를 쓴다.
INDEX_SYMBOL = {"kr": "^KS11", "us": "^GSPC"}   # 점수에 쓰는 지수(발굴 탭 gems_timing.INDEX 와 같다)
INDEX_KEEP = 60              # index_closes 에 남기는 최근 세션 수
INDEX_STORE = None           # {기호: {날짜: 종가}}. main 은 직전 scores.json 에서 넣는다. None = 아직 안 읽음({} 와 다르다)
INDEX_CHARTS = None          # main 이 {} 로 켜면 지수 응답을 기호마다 한 번만 받는다(추세·카드·저장이 같은 계열)
INDEX_DIAG = {}              # 시장 → {reason, raw_last}: index_trend 가 None 을 준 사유(data_quality 로 간다)
LAG_CRITICAL_HOURS = 3       # 확정 세션 마감 뒤 이 시간이 지나도 종목 시세가 그 전 날짜면 치명

def _tz(market):
    from zoneinfo import ZoneInfo
    return ZoneInfo(MARKET_TZ[market])

def _epoch_date(sec, market):
    """에포크 초(음수 가능) → 그 시장 현지 날짜 'YYYY-MM-DD'. 범위를 벗어난 값은 None."""
    try:
        return (EPOCH + datetime.timedelta(seconds=sec)).astimezone(_tz(market)).date().isoformat()
    except (OverflowError, ValueError, OSError):
        return None

def _first_trade_ts(meta):
    """야후 meta.firstTradeDate → 에포크 초(int). 없거나 숫자가 아니면 None('상장 1년 미만 아님'으로 본다)."""
    v = (meta or {}).get("firstTradeDate")
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not -1e11 < v < 1e11:
        return None
    return int(v)

def listed_under_1y(h):
    """상장 1년 미만: 마지막 확정 봉 시각 − 상장 시각 < 365일(초끼리 비교). 상장 시각을 모르면(키 없음 — 발굴 탭의
    가짜 히스토리 포함) '짧지 않음'. 52주 창 봉 수로 대신 세지 않는다(한국 정상 종목도 휴장·누락으로 239봉이 나온다)."""
    lt, last = h.get("listed_ts"), h.get("last_ts")
    return lt is not None and last is not None and last - lt < LISTED_MIN_SEC

def _short_reason(n, listed_ts, last_ts):
    """확정 봉이 MIN_HISTORY_BARS 보다 적을 때의 skipped 사유. 상장 1년 안쪽이면 '상장 N거래일 — …'.
    쓸 종가가 없거나 상장일을 모르거나 상장 1년이 넘은 종목의 짧은 응답은 시세 문제라 '시세 수집 실패'
    ('상장 0거래일' 같은 거짓 문구를 만들지 않는다)."""
    if n > 0 and listed_ts is not None and last_ts - listed_ts < LISTED_MIN_SEC:
        return f"상장 {n}거래일 — 점수 계산에 {MIN_HISTORY_BARS}거래일 필요"
    return SKIP_FETCH_FAIL

def _today_kst():
    return datetime.datetime.now(KST).date()

def _now_kst():
    return datetime.datetime.now(KST)

def _age_days(iso, today):
    """'YYYY-MM-DD' → today까지 경과일. 파싱 불가면 None."""
    try:
        return (today - datetime.date.fromisoformat(str(iso)[:10])).days
    except Exception:
        return None

def confirmed_session(market, now=None):
    """시장의 '마지막 확정 세션' 날짜(거래소 현지 날짜)와 장중 여부.
    세션 마감 + SESSION_BUFFER_MIN이 지난 가장 최근 세션만 확정으로 본다.
    returns (date|None, intraday). 판정 실패 시 (None, False) — 이때는 봉을 자르지 않음(종전 동작)."""
    try:
        import exchange_calendars as xc, pandas as pd
        cal = xc.get_calendar(MARKET_CAL[market])
        now = now if now is not None else pd.Timestamp.now(tz="UTC")
        base = now.tz_convert(None).normalize()
        buf = pd.Timedelta(minutes=SESSION_BUFFER_MIN)
        sessions = cal.sessions_in_range(base - pd.Timedelta(days=20), base + pd.Timedelta(days=1))
        intraday = False
        for s in reversed(sessions):
            if cal.session_close(s) + buf <= now:
                return s.date(), intraday
            if cal.session_open(s) <= now:
                intraday = True        # 진행 중이거나 마감 직후 버퍼 안
        return None, intraday
    except Exception as e:
        print(f"::warning::{market} 세션 판정 실패 — 장중 봉 차단 생략: {e}")
        return None, False

# ── 한국 저녁 거래량·수급 잠정(6번, 결정 H 기본안: 점수·알림·실행 시각은 그대로, 표시만) ─────────
# 정규장 뒤에도 시간외·NXT 거래가 이어져 저녁 실행의 거래량·외국인 수급은 다음 날 아침까지 바뀐다(종가는 확정).
# 야후가 확정값으로 바꾸는 시각은 12/18·12/19 아침 관측으로 06:50 KST → 폴 간격 10분을 더해 07:00.
VOL_FINAL_KST = datetime.time(7, 0)          # 거래일 다음 날 이 시각 전은 잠정
VOL_CHECK_UNTIL_KST = datetime.time(9, 0)    # 다음 거래일 이 시각 전까지는 야후·네이버 일 거래량이 다르면 잠정

def _next_session(market, day):
    """day 다음 첫 거래일(거래소 달력). 달력을 못 쓰면 None."""
    try:
        import exchange_calendars as xc, pandas as pd
        d = pd.Timestamp(day)
        days = xc.get_calendar(MARKET_CAL[market]).sessions_in_range(d + pd.Timedelta(days=1), d + pd.Timedelta(days=30))
        return days[0].date() if len(days) else None
    except Exception:
        return None

def vol_provisional(day, yahoo_vol, naver_volumes, now):
    """한국 행의 거래량·수급이 아직 바뀔 수 있는가(행 필드 vol_provisional). day = 행의 거래일 'YYYY-MM-DD',
    yahoo_vol = 그날 야후 거래량, naver_volumes = 네이버 {날짜: 일 거래량}(없으면 None), now = 시간대 있는 시각.
    · 확정 세션을 모르면 True(어느 행이 마지막 세션인지 모른다) · 행의 거래일이 마지막 확정 세션이 아니면 False
    · 다음 날 07:00 KST 전이면 True
    · 다음 거래일 09:00 KST 전이고 야후와 네이버의 그날 거래량이 다르면 True. 네이버 값이 없으면 시각 조건만 본다.
      다음 거래일을 모르면 기한 전으로 본다(틀려도 잠정 쪽)."""
    conf = CONFIRMED.get("kr")
    if conf is None or not day:
        return True
    if day != conf.isoformat():
        return False
    at = lambda d, t: datetime.datetime.combine(d, t, tzinfo=KST)
    if now < at(conf + datetime.timedelta(days=1), VOL_FINAL_KST):
        return True
    naver = (naver_volumes or {}).get(day)
    if naver is None or naver == yahoo_vol:
        return False
    nxt = _next_session("kr", conf)
    return nxt is None or now < at(nxt, VOL_CHECK_UNTIL_KST)

def _at(arr, i):
    return arr[i] if arr is not None and i < len(arr) else None

def _bars(res, market):
    """Yahoo chart 결과 → 확정 일봉 [(ts, o, h, l, c, v)].
    · close가 없거나 0 이하인 봉 제거
    · o/h/l 중 0 이하가 있으면 그 봉의 OHLC는 버리고 close만 사용(손절폭·박스 계산 오염 방지)
    · CONFIRMED[market]보다 뒤 날짜(장중 미확정)의 봉 제거"""
    q = res["indicators"]["quote"][0]
    ts = res.get("timestamp") or []
    cut = CONFIRMED.get(market)
    tz = _tz(market) if cut else None
    out = []
    for i, t in enumerate(ts):
        c = _at(q.get("close"), i)
        if c is None or c <= 0:
            continue
        if cut and datetime.datetime.fromtimestamp(t, tz).date() > cut:
            continue
        o, h, l = (_at(q.get(k), i) for k in ("open", "high", "low"))
        if any(x is not None and x <= 0 for x in (o, h, l)):
            o = h = l = None
        out.append((t, o, h, l, c, _at(q.get("volume"), i)))
    return out

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
YF = "https://query1.finance.yahoo.com/v8/finance/chart/{sym}?range=1y&interval=1d"
CMC = {
    "us": "https://companiesmarketcap.com/usa/largest-companies-in-the-usa-by-market-cap/",
    "kr": "https://companiesmarketcap.com/south-korea/largest-companies-in-south-korea-by-market-cap/",
}

# 미국 주요 휴장일 영문 → 한글
US_KO = {
    "New Year's Day": "신정", "Martin Luther King Jr. Day": "마틴 루터 킹 데이",
    "Washington's Birthday": "워싱턴 탄생일", "Good Friday": "성금요일",
    "Memorial Day": "메모리얼 데이", "Juneteenth National Independence Day": "준틴스",
    "Independence Day": "독립기념일", "Labor Day": "노동절",
    "Thanksgiving Day": "추수감사절", "Christmas Day": "크리스마스",
}

# 한국 종목 6자리 코드 → 한글 이름 (Yahoo 폴백 전 우선 적용)
KR_NAMES = {
    # ── 삼성그룹 ──
    "005930": "삼성전자", "005935": "삼성전자우", "207940": "삼성바이오로직스",
    "006400": "삼성SDI", "006405": "삼성SDI우", "009150": "삼성전기",
    "009155": "삼성전기우", "028260": "삼성물산",
    "018260": "삼성에스디에스", "032830": "삼성생명", "000810": "삼성화재",
    "016360": "삼성증권", "010140": "삼성중공업",
    # ── SK그룹 ──
    "000660": "SK하이닉스", "034730": "SK", "096770": "SK이노베이션",
    "402340": "SK스퀘어", "017670": "SK텔레콤",
    "326030": "SK바이오팜", "285130": "SK케미칼",
    # ── 현대·기아그룹 ──
    "005380": "현대차", "000270": "기아", "012330": "현대모비스",
    "086280": "현대글로비스", "064350": "현대로템", "267270": "HD현대",
    "009540": "HD한국조선해양", "329180": "HD현대중공업",
    "267260": "HD현대일렉트릭", "000720": "현대건설", "307950": "현대오토에버",
    # ── LG그룹 ──
    "373220": "LG에너지솔루션", "051910": "LG화학", "066570": "LG전자",
    "003550": "LG", "011070": "LG이노텍", "032640": "LG유플러스",
    # ── 금융 ──
    "105560": "KB금융", "055550": "신한지주", "086790": "하나금융지주",
    "316140": "우리금융지주", "138040": "메리츠금융지주", "024110": "IBK기업은행",
    "088350": "한화생명", "001450": "현대해상", "005830": "DB손해보험",
    "006800": "미래에셋증권", "029780": "삼성카드",
    # ── 한화그룹 ──
    "012450": "한화에어로스페이스", "042660": "한화오션", "272210": "한화시스템",
    "009830": "한화솔루션",
    # ── 포스코그룹 ──
    "005490": "POSCO홀딩스", "003670": "포스코퓨처엠", "047050": "포스코인터내셔널",
    # ── IT·플랫폼 ──
    "035420": "NAVER", "035720": "카카오", "323410": "카카오뱅크",
    "377300": "카카오페이", "293490": "카카오게임즈", "259960": "크래프톤",
    "036570": "엔씨소프트", "251270": "넷마블", "263750": "펄어비스",
    "352820": "하이브",
    # ── 반도체·소재 ──
    "042700": "한미반도체", "086520": "에코프로", "247540": "에코프로비엠",
    "022100": "포스코DX", "010130": "고려아연", "000100": "유한양행",
    # ── 방산·에너지·인프라 ──
    "047810": "한국항공우주", "079550": "LIG넥스원", "015760": "한국전력", "036460": "한국가스공사",
    "010120": "LS일렉트릭", "298040": "효성중공업", "011200": "HMM",
    "003490": "대한항공", "180640": "한진칼",
    # ── 기타 코스피 ──
    "068270": "셀트리온", "091990": "셀트리온헬스케어", "196170": "알테오젠",
    "033780": "KT&G", "030200": "KT", "034020": "두산에너빌리티",
    "000150": "두산", "241560": "두산밥캣", "011170": "롯데케미칼",
    "004990": "롯데지주", "001040": "CJ", "097950": "CJ제일제당",
    "139480": "이마트", "271560": "오리온", "021240": "코웨이",
    "090430": "아모레퍼시픽", "002790": "아모레G", "161390": "한국타이어앤테크놀로지",
    "006360": "GS건설", "078930": "GS", "035250": "강원랜드",
    "000990": "DB하이텍", "010950": "에쓰오일",
}

# companiesmarketcap가 한국 종목을 미국 ADR 티커로 줄 때 → 한국 거래소 티커로 치환
# (이름·원화 시세 모두 한국 기준으로 나오게 함)
KR_ADR = {
    "KB": "105560.KS",   # KB금융
    "SHG": "055550.KS",  # 신한지주
    "KEP": "015760.KS",  # 한국전력
    "PKX": "005490.KS",  # POSCO홀딩스
    "WF": "316140.KS",   # 우리금융지주
    "SKM": "017670.KS",  # SK텔레콤
    "KT": "030200.KS",   # KT (2026-07-29~31 USD 가격으로 한국 행에 섞였던 사례)
    "LPL": "034220.KS",  # LG디스플레이
}

# 우선주 → 보통주. 시총 랭킹 사이트가 보통주 대신 우선주 코드를 주는 경우가 있음
# (삼성전기우·삼성SDI우가 수개월간 보통주 대신 유니버스에 있었음 — 거래대금 수십~수백 분의 1).
# 표에 없는 코드도 6번째 자리 5/7/9(우·우B·우C) 규칙으로 보통주(0)로 치환한다.
PREF_TO_COMMON = {"009155.KS": "009150.KS", "006405.KS": "006400.KS", "005935.KS": "005930.KS",
                  "005385.KS": "005380.KS", "051915.KS": "051910.KS", "066575.KS": "066570.KS",
                  "003555.KS": "003550.KS"}
_KRX_RE = re.compile(r"^[0-9A-Z]{6}\.(KS|KQ)$")
_PREF_RE = re.compile(r"^\d{5}[579]\.(KS|KQ)$")

# ── 휴장일 감지 ──────────────────────────────────────────────
def holiday_status():
    """오늘 한국(KRX)·미국(NYSE) 증시 휴장 여부 → (kr_closed, kr_name, us_closed, us_name).
    개·휴장 판정은 거래소 공식 캘린더(exchange_calendars)로 정확히(제헌절 개장·연말 휴장 등 반영),
    휴장 '이름'은 holidays에서 가져옴. 문제 시 '열림'으로 간주(안전·파이프라인 안 깨짐)."""
    try:
        import exchange_calendars as xc, holidays, pandas as pd
        from zoneinfo import ZoneInfo
        kd = datetime.datetime.now(ZoneInfo("Asia/Seoul")).date()
        ud = datetime.datetime.now(ZoneInfo("America/New_York")).date()
        kr_closed = not xc.get_calendar("XKRX").is_session(pd.Timestamp(kd))
        us_closed = not xc.get_calendar("XNYS").is_session(pd.Timestamp(ud))
        kr_name = us_name = None
        if kr_closed:
            kr_name = holidays.country_holidays("KR", years=kd.year, language="ko").get(kd) \
                      or ("주말" if kd.weekday() >= 5 else "휴장")
        if us_closed:
            un = holidays.financial_holidays("XNYS", years=ud.year).get(ud)
            if un:
                un = un.replace(" (observed)", "")   # '관측' 접미 제거 후 한글 매핑
            us_name = (US_KO.get(un, un) if un else None) or ("주말" if ud.weekday() >= 5 else "휴장")
        return kr_closed, kr_name, us_closed, us_name
    except Exception as e:
        print(f"  ! 휴장 확인 건너뜀: {e}")
        return False, None, False, None

def notices(kr_c, kr_n, us_c, us_n):
    """returns (as_of용 짧은 접미, 전체 안내문)."""
    short, full = [], []
    if kr_c:
        short.append(f"한국장 휴장({kr_n})")
        full.append(f"🛑 오늘은 한국 증시 휴장일({kr_n})이라 한국 종목 시세가 갱신되지 않습니다")
    if us_c:
        short.append(f"미국장 휴장({us_n})")
        full.append(f"🛑 오늘은 미국 증시 휴장일({us_n})이라 미국 종목 시세가 갱신되지 않습니다")
    s = ("🛑 " + " · ".join(short)) if short else ""
    return s, "   ".join(full)

# ── 데이터 수집 ──────────────────────────────────────────────
_TICKER_RE = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")   # 미국 티커·ADR 티커(KB, SHG 등)


def _valid_ticker(t):
    return bool(_KRX_RE.match(t) or _TICKER_RE.match(t))


def _ranking_ticker(code_el, rank):
    """company-code 칸에서 티커만 꺼낸다.
    2026-12-06경부터 companiesmarketcap가 같은 칸에 순위 숫자를 함께 넣어 '1AAPL'·'7KB'·'1005930.KS'처럼
    붙어 나오는 문제 대응. ① 하위 태그(순위 span 등)를 뺀 직접 텍스트 → ② 앞에 붙은 순위 숫자 제거.
    올바른 티커(예: 373220.KS)는 절대 자르지 않으며, 끝내 해석이 안 되면 ''를 돌려준다."""
    direct = "".join(code_el.find_all(string=True, recursive=False)).strip()
    for t in (direct, code_el.get_text(strip=True)):
        if not t:
            continue
        if _valid_ticker(t):
            return t
        cands = [str(rank)] + [t[:k] for k in (1, 2, 3)]
        for p in cands:
            if p.isdigit() and t.startswith(p) and _valid_ticker(t[len(p):]):
                return t[len(p):]
    return ""


def fetch_ranking(market, top=30, retries=3):
    """시총 랭킹 상위 top. HTTP 오류·Cloudflare 챌린지·빈 표는 재시도, 끝내 실패하면 [] (main이 이월 처리)."""
    from bs4 import BeautifulSoup
    last = None
    for i in range(retries):
        try:
            r = requests.get(CMC[market], headers=UA, timeout=25)
            r.raise_for_status()
            if "cf-chl" in r.text or "Just a moment" in r.text[:3000]:
                raise RuntimeError("Cloudflare 챌린지 페이지")
            soup = BeautifulSoup(r.text, "html.parser")
            out = []
            for tr in soup.select("table tbody tr"):
                nm, code = tr.select_one(".company-name"), tr.select_one(".company-code")
                if nm and code:
                    t = _ranking_ticker(code, len(out) + 1)
                    if not t:
                        print(f"::warning::{market} 랭킹 티커 해석 불가 — 건너뜀: {code.get_text(strip=True)!r}")
                        continue
                    out.append({"rank": len(out)+1, "name": nm.text.strip(), "ticker": t})
                if len(out) >= top: break
            if out:
                return out
            last = RuntimeError("랭킹 표 0행")
        except Exception as e:
            last = e
        time.sleep(3 * (i + 1))
    print(f"::warning::{market} 랭킹 수집 실패({retries}회): {last}")
    return []

def normalize_kr(stocks, top):
    """한국 랭킹 정규화: ADR → KRX 티커, 우선주 → 보통주, 비KRX 티커 제외, 중복 제거, 상위 top 재정렬."""
    out, seen = [], set()
    for s in stocks:
        t = KR_ADR.get(s["ticker"], s["ticker"])
        t = PREF_TO_COMMON.get(t, t)
        if _PREF_RE.match(t):
            t = t[:5] + "0" + t[6:]
        if not _KRX_RE.match(t):
            print(f"::warning::한국 랭킹의 비KRX 티커 제외: {s['ticker']} ({s.get('name')})")
            continue
        if t in seen:
            continue
        if t != s["ticker"]:
            print(f"  · 티커 정규화 {s['ticker']} → {t}")
        seen.add(t)
        out.append({**s, "ticker": t})
    out = out[:top]
    for i, s in enumerate(out):
        s["rank"] = i + 1
    return out

def fetch_history(sym, market, candle_days=120):
    HISTORY_SHORT.pop(sym, None)                       # 앞선 호출의 사유가 남지 않게(응답 오류로 끝나도)
    res = requests.get(YF.format(sym=sym), headers=UA, timeout=20).json()["chart"]["result"][0]
    # 확정 일봉만 사용(_bars): close·timestamp를 쌍으로 거르고(가격은 전일·시각은 당일 어긋남 방지),
    # 0 이하 가격 봉과 장중 미확정 봉을 제거한다.
    bars = _bars(res, market)
    closes = [b[4] for b in bars]
    meta = res.get("meta") or {}
    listed_ts = _first_trade_ts(meta)                  # 야후 상장 시각(에포크 초, 1970년 전은 음수) 또는 None
    listed_date = _epoch_date(listed_ts, market) if listed_ts is not None else None
    if len(closes) < MIN_HISTORY_BARS:
        # 반환 모양은 그대로(None). 행이 없는 사유는 build_market 이 scores.json skipped 로 옮긴다.
        HISTORY_SHORT[sym] = {"bars": len(closes),
                              "first_date": _epoch_date(bars[0][0], market) if bars else None,
                              "listed_date": listed_date,
                              "reason": _short_reason(len(closes), listed_ts, bars[-1][0] if bars else None)}
        return None
    vols = [b[5] for b in bars if b[5] is not None]
    ma = lambda n: sum(closes[-n:])/n
    # 캔들차트용 OHLC (시·고·저·종 모두 있는 날만, 최근 candle_days개)
    ohlc = [[round(b[1], 2), round(b[2], 2), round(b[3], 2), round(b[4], 2)]
            for b in bars if None not in (b[1], b[2], b[3])]
    # 52주 고저: 확정 일봉의 고가·저가로 직접 계산. meta(fiftyTwoWeekHigh/Low)는 '실행 시각'부터 거꾸로
    # 52주를 세고 장중가도 섞여, 같은 종가인데 실행 요일·시각마다 값(→ B 분류·점수)이 달라졌다.
    # 창은 마지막 확정 봉 기준 정확히 52주(364일, 경계일 제외)로 고정 → 결정론.
    cutoff = bars[-1][0] - 364 * 86400
    yr = [b for b in bars if b[0] > cutoff]
    highs = [b[2] for b in yr if b[2] is not None] or [b[4] for b in yr]
    lows = [b[3] for b in yr if b[3] is not None] or [b[4] for b in yr]
    # 20일 저점 이탈 판정 기준: 오늘을 뺀 직전 20봉 저가의 최저(반올림 전). 저가가 없는 봉(_bars 가 시·고·저를 버린
    # 봉 포함)은 종가를 쓴다. ohlc 는 시·고·저가 모두 있는 봉만 담아 날짜가 빠질 수 있으므로 확정 봉 전체에서 센다.
    prior_low = min((b[3] if b[3] is not None else b[4]) for b in bars[-21:-1])
    last_vol = bars[-1][5] if bars[-1][5] is not None else (vols[-1] if vols else None)
    return {
        "close": closes[-1], "prev": closes[-2],
        "chg_pct": (closes[-1]-closes[-2])/closes[-2]*100,
        "ma20": ma(20), "ma60": ma(60) if len(closes) >= 60 else None,
        "ma5": ma(5),
        "ma5_prev": sum(closes[-6:-1])/5 if len(closes) >= 6 else None,
        "ret5": (closes[-1]-closes[-6])/closes[-6]*100 if len(closes) >= 6 else None,
        "hi52": max(max(highs), closes[-1]),
        "lo52": min(min(lows), closes[-1]),
        "prior_low_20d": prior_low,
        "vol": last_vol,
        # 마지막 확정 봉의 거래량 원값(없으면 None) — 6번 네이버 비교용. 'vol'(점수)은 없으면 앞 봉 값이다.
        "last_bar_vol": bars[-1][5],
        "avg_vol5": (sum(vols[-5:])/5) if len(vols) >= 5 else None,
        "avg_vol20": (sum(vols[-20:])/20) if len(vols) >= 20 else None,
        "ohlc": ohlc[-candle_days:],
        "yahoo_name": (meta.get("shortName") or "").strip(),
        "last_ts": bars[-1][0],    # 마지막 '확정' 캔들 시각(역행 방지 가드용)
        "dates": [_epoch_date(b[0], market) for b in bars[-30:]],   # 최근 30봉 날짜 — 지수에 '있어야 할 세션' 계산용
        "bars_52w": len(yr),       # 52주 고저를 잰 창(위 cutoff)의 확정 봉 수 — 신규 상장은 240봉보다 훨씬 적다
        "listed_ts": listed_ts,    # 야후 meta.firstTradeDate(초) — 상장 1년 미만 판정(listed_under_1y)용
        "listed_date": listed_date,  # 그 날짜(시장 현지 'YYYY-MM-DD'), 없으면 None
    }

def fetch_fx(old=None):
    """원/달러 환율. returns (fx, source). 조회 실패 시 직전 scores.json 값을 이월(source='carry') —
    예전엔 None이 되어 미국 환율 페널티가 0으로 튀었다."""
    for i in range(2):
        try:
            v = requests.get(YF.format(sym="KRW=X"), headers=UA, timeout=15).json()["chart"]["result"][0]["meta"]["regularMarketPrice"]
            if v and v > 0:
                return v, "live"
        except Exception as e:
            print(f"  ! 환율 조회 실패({i+1}): {e}")
        time.sleep(2)
    prev = (old or {}).get("fx_usdkrw")
    if prev:
        print(f"::warning::환율 조회 실패 — 직전 값 {prev} 이월")
        return prev, "carry"
    return None, "none"

def load_inputs(path="inputs.csv", today=None):
    """inputs.csv(수동 폴백·플래그).
    · op_profit_yoy: 자동 수집(DART·Yahoo)과 직전값 이월이 모두 실패했을 때만 쓰는 최후 폴백.
      yoy_as_of 기준 CSV_YOY_MAX_AGE_DAYS가 지났거나 기준일이 없으면 버린다.
      lock=1이면 fund_source='lock'으로 자동 수집보다 우선(정말 고정해야 할 종목만).
    · foreign_flow·flow_net5·flow_as_of·flow_includes_td·naver_volume 열은 읽지 않는다(수급·수집 날짜·네이버 거래량은
      자동 수집 전용, 실패 시 neutral). 수집 날짜가 새면 수집이 실패한 행이 market_risk_basis 'foreign_flow'(외국인 수급
      반영)로 잘못 보인다(8번).
    · high_vol·defensive·import_heavy·bonus 플래그는 그대로 사용."""
    d = {}
    if not os.path.exists(path):
        return d
    today = today or _today_kst()
    # utf-8-sig: Excel 'CSV UTF-8'·PowerShell 5.1 Set-Content가 붙이는 BOM이 있어도 헤더를 읽는다
    # (BOM이 있으면 첫 열 이름이 '\ufeffticker'가 되어 모든 행이 조용히 버려졌음)
    lines = [ln for ln in open(path, encoding="utf-8-sig").read().splitlines() if ln.strip()]
    for r in csv.DictReader(lines):
        t = (r.get("ticker") or "").strip()
        if not t:
            continue
        row = {k.strip(): (v.strip() if isinstance(v, str) else v) for k, v in r.items() if k}
        for k in ("foreign_flow", "flow_net5", "flow_as_of", "flow_includes_td", "naver_volume"):
            row.pop(k, None)
        if row.get("op_profit_yoy") not in (None, "", "NA"):
            asof = row.get("yoy_as_of") or ""
            age = _age_days(asof, today)
            if row.get("lock") in ("1", "true", "True"):
                row.update({"fund_source": "lock", "fund_as_of": asof or None, "fund_period": "수동 고정"})
            elif age is not None and age <= CSV_YOY_MAX_AGE_DAYS:
                row.update({"fund_source": "csv", "fund_as_of": asof, "fund_period": "수동 입력"})
            else:
                row["op_profit_yoy"] = ""          # 기한 지난(또는 기준일 없는) 수동값 폐기
        d[t] = row
    if len(lines) > 1 and not d:
        msg = "inputs.csv를 읽었지만 0행 — 헤더(ticker 열)·인코딩 확인 필요"
        print(f"::warning::{msg}")
        INPUT_ISSUES.append(msg)
    return d

def _fund_origin(r):
    """행의 펀더 값이 원래 어디서 왔나(dart/yahoo). 이월값은 fund_origin에 원출처를 보존한다."""
    src = (r or {}).get("fund_source")
    if src in ("dart", "yahoo"):
        return src
    if src == "carry":
        return (r or {}).get("fund_origin")
    return None

# ── 실적 기간 낡음(4번, 결정 C 기본안: 점수 유지 + 낡음 표시) ──────────────────
# 낡음 = 기준일 > 다음 보고서 기한 + 여유 7일(fund_rules). 기준일은 시계가 아니라 그 시장의 확정 세션(CONFIRMED) —
# 모르면 판정하지 않는다. 유니버스(main 만 universe=True, 상장 1년 이상)는 한국 45/90 · 미국 40/60일, 그 밖은 늦은 쪽
# 한국 60/90 · 미국 45/90일. 결산월은 한국 12월, 미국은 야후 연간 시계열(모르면 연간 기한). 점수·게이트·라벨은 낡음과 상관없다.
FUND_STALE_TEXT = "실적 기간 오래됨"
FUND_SKIP_TEXT = "확정 세션을 몰라 실적 기간 판정 생략"
FUND_AUTO = ("dart", "yahoo", "carry")         # 기간·낡음을 보는 출처(수동 입력 csv·수동 고정 lock 은 판정에서 뺀다)

def _ticker_market(t):
    return "kr" if str(t or "").endswith((".KS", ".KQ")) else "us"

def _confirmed_ref(market):
    """낡음 기준일: 그 시장의 확정 세션(date). 모르면 None → 판정 생략."""
    return fund_rules.to_date(CONFIRMED.get(market))

def _fy_or_none(v):
    return v if isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= 12 else None

def _fund_end(c):
    """값의 기간 종료일 'YYYY-MM-DD': fund_period_end, 없으면 fund_period 문자열에서(옛 행·발굴 탭 행에는 이 필드가 없다)."""
    d = fund_rules.to_date((c or {}).get("fund_period_end"))
    return d.isoformat() if d else fund_rules.period_end((c or {}).get("fund_period"))

def _fund_fy(c, market):
    """결산월: 기록값, 없으면 한국 12월(유니버스·발굴 전부 12월 결산), 미국은 None(연간 기한 — 틀려도 늦게 잡는 쪽)."""
    fy = _fy_or_none((c or {}).get("fund_fy_month"))
    return fy if fy is not None else (12 if market == "kr" else None)

def fund_period_facts(c, market, late=True):
    """(fund_period_end, fund_fy_month, fund_stale, fund_due). 자동 수집값(dart·yahoo·carry)만 — 수동 입력·고정·값 없음·
    기간을 모르는 값은 (None, None, False, None). 기한은 확정 세션을 몰라도 구하고 낡음은 확정 세션이 있을 때만. 예외를 내지 않는다
    (build_market 은 예외가 난 행을 버린다)."""
    try:
        if c.get("op_profit_yoy") in (None, "", "NA") or c.get("fund_source") not in FUND_AUTO:
            return None, None, False, None
        end = _fund_end(c)
        if not end:
            return None, None, False, None
        fy = _fund_fy(c, market)
        due = fund_rules.due_date(end, fy, market, late)
        return end, fy, fund_rules.is_stale(due, _confirmed_ref(market)), due
    except Exception:
        return None, None, False, None

def _carry_from(cur, t, o, origin):
    """직전 행 o 의 자동 수집값을 이월값으로(fund_source 'carry', 수집일·기간은 직전 값의 것). 기간 종료일·결산월도 함께 —
    그래야 이월 실행과 수집 실행의 낡음 판정이 엇갈리지 않는다(발굴 탭 직전 행에는 두 필드가 없어 기간은 fund_period 에서).
    값의 갈래(op_profit_yoy_basis)도 직전 값의 것(9번 보완) — 직전 행에 없으면 null(모름)."""
    c = dict(cur)
    c.update({"ticker": t, "op_profit_yoy": o["op_profit_yoy"], "op_profit_yoy_basis": o.get("op_profit_yoy_basis"),
              "fund_source": "carry", "fund_origin": origin,
              "fund_as_of": o.get("fund_as_of"), "fund_period": o.get("fund_period"),
              "fund_period_end": _fund_end(o), "fund_fy_month": _fy_or_none(o.get("fund_fy_month"))})
    c.pop("fund_refetch", None)
    return c

def _regressed(cur, o, origin, origins, today):
    """역행 방지(GS형): 오늘 새로 받은 값(dart·yahoo)의 기간 종료일이 직전 행보다 이르면 True. 정의가 같은 값끼리만 —
    같은 출처끼리는 늘, 출처가 달라도 둘 다 '세전이익'(금융사 C-2)이면 비교하되 그것은 야후 단계 뒤 호출({dart, yahoo} ⊆ origins)
    에서만(첫 호출에서 하면 야후가 새 값을 낼 기회도 없이 옛 야후 행이 이월된다). 되돌릴 값도 이월 한도(수집일 120일) 안이어야 한다."""
    if o.get("op_profit_yoy") is None or origin not in origins:
        return False
    pretax = lambda p: "세전이익" in str(p or "")
    if cur.get("fund_source") != origin and not (pretax(cur.get("fund_period")) and pretax(o.get("fund_period"))
                                                 and {"dart", "yahoo"} <= set(origins)):
        return False
    age = _age_days(o.get("fund_as_of"), today)
    if age is None or age > CARRY_YOY_MAX_AGE_DAYS:
        return False
    new_end, old_end = _fund_end(cur), _fund_end(o)
    return bool(new_end and old_end and new_end < old_end)

def _needs_refetch(c, t, universe):
    """다시 받기 표시(us_earnings 가 읽는다): 낡은 자동 수집값(확정 세션을 알 때만), 그리고 원출처 DART 의 '세전이익' 값
    (결정 C-2 권장 — 야후가 더 새 분기를 먼저 내는 경우를 놓치지 않게 날짜와 상관없이 늘)."""
    if c.get("op_profit_yoy") in (None, "", "NA") or c.get("fund_source") not in FUND_AUTO:
        return False
    if _fund_origin(c) == "dart" and "세전이익" in str(c.get("fund_period") or ""):
        return True
    mk = _ticker_market(t)
    end = _fund_end(c)
    return bool(end) and fund_rules.is_stale(fund_rules.due_date(end, _fund_fy(c, mk), mk, not universe), _confirmed_ref(mk))

def _mark_refetch(inp, t, universe):
    c = inp.get(t)
    if not isinstance(c, dict):
        return
    try:
        need = _needs_refetch(c, t, universe)
    except Exception:
        need = False
    if need and c.get("fund_refetch") is not True:
        inp[t] = dict(c, fund_refetch=True)          # 받은 dict 를 제자리에서 바꾸지 않는다
    elif not need and "fund_refetch" in c:
        c = dict(c)
        c.pop("fund_refetch")
        inp[t] = c

def carry_fundamentals(stocks, inp, old_rows, today=None, origins=("dart", "yahoo"), universe=False):
    """자동 수집이 실패한 종목에 직전 scores.json의 자동 수집값을 이월(CARRY_YOY_MAX_AGE_DAYS 이내).
    origins: 이월할 원출처. 한국은 DART 직후 origins=('dart',)로 먼저 불러, DART가 일시 실패해도
    정의가 다른 Yahoo 값으로 갈아타지 않게 한다(실행마다 펀더·게이트가 깜빡이던 문제).
    fund_as_of는 원래 수집일을 유지하므로 이월이 유효기간을 넘어 연장되지 않는다.
    CSV 수동값이 이월값보다 최근이면 CSV를 유지한다. 반환: 이월한 종목 수(역행 방지로 되돌린 종목 포함).
    종목마다 순서(4번): ① 역행 방지(오늘 받은 값의 기간이 직전 행보다 이르면 직전 값을 이월로) ② 지금의 이월(기간 종료일·결산월도)
    ③ 다시 받기 표시(fund_refetch) — ①·②를 거쳐 inp 에 남은 값마다. universe=True 는 main 만(시총 상위 유니버스 기한)."""
    today = today or _today_kst()
    prev = {r.get("ticker"): r for r in (old_rows or []) if isinstance(r, dict)}
    n = 0
    for s in stocks:
        t = s["ticker"]
        cur = inp.get(t, {})
        o = prev.get(t) or {}
        origin = _fund_origin(o)
        if cur.get("fund_source") in ("dart", "yahoo"):
            if _regressed(cur, o, origin, origins, today):
                inp[t] = _carry_from(cur, t, o, origin)
                n += 1
        elif cur.get("fund_source") not in ("lock", "carry") and o.get("op_profit_yoy") is not None and origin in origins:
            age = _age_days(o.get("fund_as_of"), today)
            csv_newer = cur.get("fund_source") == "csv" and str(cur.get("fund_as_of") or "") >= str(o.get("fund_as_of") or "")
            if age is not None and age <= CARRY_YOY_MAX_AGE_DAYS and not csv_newer:   # CSV가 더 최근이면 CSV 유지
                inp[t] = _carry_from(cur, t, o, origin)
                n += 1
        _mark_refetch(inp, t, universe)
    return n

def foreign_flow_fallback(kr_stocks, inp, filled):
    """외국인 수급이 절반 미만 성공(filled < 종목 수의 절반)이면 전 종목 중립 + 수집 날짜·합계(flow_as_of·flow_includes_td·
    flow_net5) 삭제 → 'failed'. 아니면 'ok'(아무것도 바꾸지 않는다). 지운 행은 build_row 의 market_risk_basis 가
    'no_flow_data'(8번). 네이버 거래량(naver_volume)은 수급 판정과 상관없어 남긴다(6번).
    main 이 수급 수집 직후에 부른다(발굴 탭 gems_timing._foreign_flow 에도 같은 처리가 있다)."""
    if not kr_stocks or filled >= 0.5 * len(kr_stocks):
        return "ok"
    print(f"::warning::외국인 수급 자동수집 {filled}/{len(kr_stocks)}종목 — 전 종목 중립 처리")
    for s in kr_stocks:
        row = inp.get(s["ticker"])
        if row:
            row["foreign_flow"] = "neutral"
            row.pop("flow_net5", None); row.pop("flow_as_of", None); row.pop("flow_includes_td", None)
    return "failed"

# ════════════════════════════════════════════════════════════════
# v2.9 점수 규칙 — A(추세추종) / B(바닥회복) / NONE(검토제외) + 보수적 게이트
# ════════════════════════════════════════════════════════════════
def classify(h):
    """A: 강세 추세 + 20일선 근처/위 · B: 충분히 조정받은 저가권 후보 · NONE: 그 외(검토제외)."""
    hi, lo, c, ma20, ma60 = h.get("hi52"), h.get("lo52"), h["close"], h["ma20"], h.get("ma60")
    if hi and c >= hi*0.80 and ma60 and ma20 > ma60 and c >= ma20*0.97:
        return "A"
    dd = (hi - c)/hi*100 if hi else 0.0
    pos = (c - lo)/(hi - lo)*100 if (hi and lo is not None and hi != lo) else 50.0
    if dd >= 20 and pos <= 60:
        return "B"
    return "NONE"

def fundamental(yoy, bonus=0):
    # v2.9: 배점 30→20 축소(타이밍 엔진이라 펀더 비중↓). 영업이익 YoY → 점수.
    if yoy is None: return None
    t = [(40,20),(25,17),(12,14),(0,10),(-15,5)]; base = 2
    for thr, val in t:
        if yoy >= thr: base = val; break
    return min(20, base + bonus)

def disparity_score(d):
    # v2.9: cap 15. A 추세추종 — 20일선 부근(-3~+4%)이 최적, 크게 아래면 추세손상 감점.
    #       (유형 B 점수엔 미반영 — 표시·과열게이트용으로만 계산)
    if d <= -18: return 2         # 20일선 한참 아래 — 추세 손상
    if d <= -8:  return 5
    if d <= -3:  return 9
    if d <= 4:   return 15        # 20일선 부근 = 최적
    if d <= 10:  return 9
    if d <= 18:  return 5
    return 1                      # 과열/추격

def alignment_score(price, ma20, ma60):
    # v2.9: cap 15.
    if ma60 is None: return 15 if price > ma20 else 7
    if price < ma60: return 0
    if price > ma20 and ma20 > ma60: return 15
    return 7

def volume_score(vol, avg20, up):
    # v2.9: cap 15 (거래량/돌파). 평균 대비 거래 급증한 상승일 = 돌파.
    if not avg20: return 7
    r = vol/avg20
    if up and r >= 1.5: return 15
    if up and r >= 1.0: return 12
    if r >= 0.7: return 8
    return 4

def momentum_A(chg):
    # v2.9: cap 10. 추격 억제 — 얕은 눌림(-4~-1%)이 최적.
    if chg >= 8: return 2
    if chg >= 4: return 4
    if chg >= 1: return 6
    if chg >= -1: return 8
    if chg >= -4: return 10
    if chg >= -8: return 6
    return 3

def momentum_B(chg):
    # v2.8: cap 18. 회복 방향으로 재설계 — '바닥 찍고 완만히 반등'(+1.5~5%)이 최적 진입.
    #        보합·하락은 '아직 회복 아님'으로 감점, 급등(+7%↑)은 추격 과열로 감점.
    #        (v2.5는 보합/약하락에 만점이라 "회복할 때 사라"는 의도와 정반대였음 → 수정)
    if chg >= 10:  return 4     # 급등 추격 — 과열
    if chg >= 7:   return 8
    if chg >= 5:   return 13
    if chg >= 1.5: return 18    # 완만한 반등 = 최적 진입
    if chg >= 0.5: return 15
    if chg >= -1:  return 10    # 보합 — 회복 미확인
    if chg >= -4:  return 6     # 약하락 — 아직 하락 중
    return 3                    # 급락 — 명백히 하락

def recovery_signal(h):
    # v2.8: 유형 B '하락 멈춤 + 회복' 확인. 아래 3개 신호 충족 개수(0~3)로 강도 산출.
    #   · 종가 > MA5          (단기 평균 위로 복귀)
    #   · MA5 > 직전 MA5       (단기 평균 상향 전환)
    #   · 최근 5일 수익률 > 0   (단기 추세 반등)
    # 0개 = 아직 하락 중 → final_gate에서 '관망(below)' 처리('떨어질 때 사지 않기').
    # 1~3개 = '싸다' 점수(위치·낙폭)에 가중치(0.65/0.85/1.0)로 반영(아래 build_row).
    sig = 0
    if h.get("ma5") and h["close"] > h["ma5"]: sig += 1
    if h.get("ma5") and h.get("ma5_prev") and h["ma5"] > h["ma5_prev"]: sig += 1
    if h.get("ret5") is not None and h["ret5"] > 0: sig += 1
    return sig

# 수급위험 가감 — 행의 market_risk_adj 에 이 순서로 적는다(8번). 외국인 수급(매수 +3 · 매도 -3)은 수급 자체라 이 목록이 아니다.
MARKET_RISK_ADJ = (("high_vol", -3), ("defensive", 2), ("import_heavy", -2))

def market_risk_parts(flow, high_vol, defensive, import_heavy, usdkrw, scale20=True):
    """수급위험 점수와 실제로 가감한 항목 목록(market_risk_adj)을 한 곳에서 만든다(8번 — 점수와 목록이 어긋나지 않게).
    수입 비중(import_heavy)은 A 공식(scale20)에서 환율 1,520원 이상일 때만 — B·C·검토제외의 레거시 값(scale20=False)에는 없다."""
    s = 5
    if flow == "sell": s -= 3
    elif flow == "buy": s += 3
    hit = {"high_vol": bool(high_vol), "defensive": bool(defensive),
           "import_heavy": bool(scale20 and import_heavy and usdkrw and usdkrw >= 1520)}
    s += sum(d for k, d in MARKET_RISK_ADJ if hit[k])
    return max(0, min(10, s)), [k for k, _ in MARKET_RISK_ADJ if hit[k]]

def market_risk(flow, high_vol, defensive, import_heavy, usdkrw, scale20=True):
    # v2.9: 수급/위험 (cap 10). 중립 5, 외국인 매수+방어주면 만점. flow는 매일 자동 수집.
    return market_risk_parts(flow, high_vol, defensive, import_heavy, usdkrw, scale20)[0]

def market_risk_basis(market, c):
    """수급위험의 근거(8번 행 필드 market_risk_basis): 그 행에 이번 실행의 외국인 수급 신호가 있었으면 'foreign_flow',
    없었으면 'no_flow_data'(중립 5점에 가감만). 판정은 inp 의 수집 날짜(flow_as_of)로 한다 — foreign_flow.enrich 가 성공한
    종목에만 쓰고, 절반 미만 성공이면 foreign_flow_fallback 이 지우고, load_inputs 는 읽지 않는다. 미국은 자료가 없어 늘 'no_flow_data'."""
    if market == "kr" and c.get("flow_as_of") and c.get("foreign_flow") in ("buy", "sell", "neutral"):
        return "foreign_flow"
    return "no_flow_data"

def pos_52w(price, lo, hi):
    # v2.4: cap 22.
    if hi == lo: return 13
    p = (price-lo)/(hi-lo)*100
    return 22 if p <= 20 else 18 if p <= 40 else 13 if p <= 60 else 8 if p <= 80 else 4

def drawdown_score(price, hi):
    # v2.4: cap 18.
    dd = (hi-price)/hi*100
    return 18 if dd >= 40 else 14 if dd >= 30 else 10 if dd >= 20 else 6 if dd >= 10 else 3

def fx_penalty(usdkrw):
    if not usdkrw: return 0
    return -12 if usdkrw >= 1520 else (-6 if usdkrw >= 1490 else 0)

# ── v2.9 신규 항목/게이트 helper ─────────────────────────────
def recovery_items(h):
    # 표시용: 충족된 회복 신호 이름 목록.
    it = []
    if h.get("ma5") and h["close"] > h["ma5"]: it.append("종가>5일선")
    if h.get("ma5") and h.get("ma5_prev") and h["ma5"] > h["ma5_prev"]: it.append("5일선 상향전환")
    if h.get("ret5") is not None and h["ret5"] > 0: it.append("5일수익률>0")
    return it

def recovery_conditions(h):
    # 표시용: 충족한 '실제' 회복 조건 이름(0~2개) → 행의 recovery_conditions·recovery_condition_count.
    # 옛 3신호 중 'MA5 > 직전 MA5'는 (오늘 종가 − 5봉 전 종가)/5 > 0, 곧 '5일 등락률>0'과 수식상 같은 조건이라
    # 실제 조합은 4가지뿐이다(옛 개수 0·1·2·3 = 없음·종가>5일선만·5일 등락률>0만·둘 다).
    # 5일 등락률 하나로 판정해 부동소수 합산 순서로 두 신호가 갈릴 여지를 없앤다.
    # 점수·게이트는 옛 개수(recovery_signal)를 그대로 쓴다 — 배포된 앱과 backtest/ledger.py가 recovery_signal_count를 읽는다.
    it = []
    if h.get("ma5") and h["close"] > h["ma5"]: it.append("종가>5일선")
    if h.get("ret5") is not None and h["ret5"] > 0: it.append("5일 등락률>0")
    return it

def recovery_score_B(n):
    # v2.9: 회복확인을 독립 점수로 분리 (cap 25). 신호 1개는 게이트에서 watch까지만 허용.
    return {0: 0, 1: 8, 2: 18, 3: 25}.get(n, 0)

def price_attraction_B(price, lo, hi):
    # v2.9: '가격 매력' = (52주 위치 + 낙폭, 0~40)을 25점으로 스케일.
    raw = pos_52w(price, lo, hi) + drawdown_score(price, hi)
    return round(raw / 40 * 25)

def volume_flow_B(vol, avg20, up, flow):
    # v2.9: 거래량/수급 반전 (cap 10). 상승일 거래 증가 + 외국인 매수.
    s = 0
    if avg20:
        r = vol / avg20
        if up and r >= 1.2: s += 6
        elif up and r >= 0.9: s += 4
        elif r >= 0.7: s += 2
    else:
        s += 2
    if flow == "buy": s += 4
    elif flow == "neutral": s += 2
    return min(10, s)

def market_stability_B(mkt):
    # v2.9: 시장/업종 안정 (cap 10). 시장지수 추세 점수(0~15)를 10점으로 스케일.
    if not mkt: return 5
    return round(mkt["score"] / 15 * 10)

def stop_loss_calc(price, ohlc):
    # v2.9: 최근 20거래일 저가의 최저값 기준 손절폭(%). 데이터 부족 시 (None, None).
    lows = [c[2] for c in (ohlc or []) if len(c) >= 3][-20:]
    if len(lows) < 5 or not price: return None, None
    rl = min(lows)
    return round(rl, 2), round((price - rl) / price * 100, 2)

def stop_loss_score_B(slp):
    # v2.9: 손익비/손절거리 (cap 10).
    if slp is None: return 3
    if slp <= 5:  return 10
    if slp <= 8:  return 7
    if slp <= 10: return 4
    return 0

def stop_loss_gate(slp, market="kr"):
    if slp is None: return "unknown", "최근 20일 저점 데이터 부족"
    cap = 15 if market == "us" else 10   # v3.1: '과대' 기준 시장별(한국 10%·미국 15%)
    if slp <= 5:  return "good", f"손절폭 {slp}% (양호)"
    if slp <= 8:  return "ok",   f"손절폭 {slp}% (허용)"
    if slp <= cap: return "warn", f"손절폭 {slp}% (경고)"
    return "over", f"손절폭 {slp}% ({cap}% 초과 — 과대)"

def _index_series(res, market, stored=None, upto=None):
    """지수 계열 [(날짜 'YYYY-MM-DD', o, h, l, c, 출처)](날짜순)과 야후 원본의 마지막 봉 날짜 raw_last. 날짜는 거래소 현지 기준.
    출처: 'bar' 야후 확정 일봉 · 'store' index_closes 저장값 · 'meta' 개장 전 보정. 같은 날은 bar > store > meta.
    · meta 보정: 장 마감 직후 마지막 일봉 close 가 아직 null(미확정 표기)이면 meta.regularMarketPrice 를 그 세션의 종가로
      덧붙인다(지수값이 전일에 멈추던 버그 보정). 그 세션이 '확정'(CONFIRMED)일 때만 — 장중에는 실시간 지수를 종가로 붙이지
      않는다(예전엔 KST 고정이라 미국 지수에서 전일 종가가 새 거래일로 복제되기도 했음).
    · upto 뒤 날짜는 버린다(None 이면 그대로).
    · raw_last: 종가가 null 인 봉과 meta 로 확인한 세션도 '있는 봉'으로 센다. 확정 세션 뒤(장중)는 세지 않는다."""
    by_date = {_epoch_date(t, market): (o, h, l, c, "bar") for t, o, h, l, c, _v in _bars(res, market)}
    yahoo_last = max(by_date) if by_date else None
    for d, c in (stored or {}).items():
        by_date.setdefault(d, (None, None, None, c, "store"))
    cut = CONFIRMED.get(market)
    cut = cut.isoformat() if cut else None
    meta = res.get("meta") or {}
    rmp, rmt = meta.get("regularMarketPrice"), meta.get("regularMarketTime")
    meta_day = None
    if yahoo_last and rmp and rmp > 0 and rmt:
        rd = _epoch_date(rmt, market)
        if cut is not None:
            ok = yahoo_last < rd <= cut
        else:   # 세션 판정 실패 시 종전 조건(마지막 원본 봉이 null)으로만 보정
            closes = res["indicators"]["quote"][0]["close"]
            ok = bool(closes) and closes[-1] is None and rd > yahoo_last
        if ok:
            meta_day = rd
            by_date.setdefault(rd, (None, None, None, rmp, "meta"))
    seen = [_epoch_date(t, market) for t in res.get("timestamp") or []] + [meta_day]
    raw_last = max((d for d in seen if d and (cut is None or d <= cut)), default=None)
    return [(d, *by_date[d]) for d in sorted(by_date) if upto is None or d <= upto], raw_last

def _yf_chart(sym, tries=3, timeout=20):
    """Yahoo chart 결과(result[0]). 일시 오류(429·타임아웃 등)는 백오프 재시도 — 지수처럼
    한 번의 실패가 시장 전체 판정에 영향을 주는 요청에 사용."""
    last = None
    for i in range(tries):
        try:
            return requests.get(YF.format(sym=sym), headers=UA, timeout=timeout).json()["chart"]["result"][0]
        except Exception as e:
            last = e
            time.sleep(2 * (i + 1))
    raise last

def _index_chart(sym):
    """지수 chart 응답. INDEX_CHARTS 가 켜져 있으면(main) 기호마다 한 번만 받는다."""
    if INDEX_CHARTS is None:
        return _yf_chart(sym)
    if sym not in INDEX_CHARTS:
        INDEX_CHARTS[sym] = _yf_chart(sym)
    return INDEX_CHARTS[sym]

def _clean_store(x):
    """index_closes 모양 {기호: {'YYYY-MM-DD': 양수 종가}}만 남긴다(날짜순). 그 밖의 값·깨진 모양은 버린다."""
    out = {}
    for sym, days in (x.items() if isinstance(x, dict) else ()):
        if not isinstance(days, dict):
            continue
        good = {d: days[d] for d in sorted(k for k in days if isinstance(k, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", k))
                if isinstance(days[d], (int, float)) and not isinstance(days[d], bool) and 0 < days[d] < float("inf")}
        if good:
            out[sym] = good
    return out

def _index_store():
    """지수 저장소. main 을 거치지 않는 호출(발굴 탭)은 처음 한 번 현재 폴더의 scores.json 에서 읽는다(없거나 깨졌으면 빈 것)."""
    global INDEX_STORE
    if INDEX_STORE is None:
        d = _load_json("scores.json")
        INDEX_STORE = _clean_store(d.get("index_closes") if isinstance(d, dict) else None)
    return INDEX_STORE

def _expected_sessions(market, end, sessions=None, n=25):
    """지수에 '있어야 할 세션' — end 까지 최근 n개. sessions(종목 다수가 봉을 가진 날짜)가 있으면 그것으로 센다.
    거래소 달력은 없을 때만 쓴다(exchange_calendars 4.13.2 는 2026-06-03·07-17 한국 휴장을 모른다)."""
    if sessions is not None:
        days = sorted(d for d in sessions if d <= end)
    else:
        try:
            import exchange_calendars as xc, pandas as pd
            e = pd.Timestamp(end)
            cal = xc.get_calendar(MARKET_CAL[market])
            days = [s.date().isoformat() for s in cal.sessions_in_range(e - pd.Timedelta(days=60), e)]
        except Exception:
            days = []
    return days[-n:]

def _index_fail(market, reason, raw_last):
    INDEX_DIAG[market] = {"reason": f"{reason} — 직전 데이터 유지", "raw_last": raw_last}
    return None

def index_trend(sym, market, upto=None, sessions=None, strict=False):
    """v2.9: 시장지수 추세. 20일선 위/아래 + 20일선 기울기로 점수(0~15)·약세 게이트 산출.
    · 계열 = 야후 확정 일봉 + index_closes 저장값 + 개장 전 meta 보정, upto(기본 확정 세션)까지. CONFIRMED 를 모르면
      기본값으로는 자르지 않고, 마지막 날짜도 검사하지 않는다.
    · strict(main): 마지막 날짜가 upto 에 닿지 못하면 None(직전 데이터 유지). 아니면(발굴 탭의 2인자 호출) 가진 봉으로
      계산하고 trade_date 로 실제 기준일을 밝힌다.
    · 최근 25세션의 빈 날은 있는 종가로 계산하고 missing 에 적는다. sessions 는 _expected_sessions 참고.
    · None 이면 INDEX_DIAG[market] 에 사유와 raw_last 를 남긴다."""
    INDEX_DIAG.pop(market, None)
    cut = CONFIRMED.get(market)
    if upto is None and cut is not None:
        upto = cut.isoformat()
    store = _index_store()          # try 밖에서 읽는다 — 읽기 쪽 오류를 '지수 수집 실패'로 삼키지 않게
    raw_last = None
    try:
        res = _index_chart(sym)
        pts, raw_last = _index_series(res, market, store.get(sym), upto)
        last = pts[-1][0] if pts else None
        if strict and cut is not None and last != upto:
            has_bar = upto in [_epoch_date(t, market) for t in res.get("timestamp") or []]
            why = "야후 빈 봉" if has_bar else "야후에 그날 봉 없음"
            return _index_fail(market, f"지수 {upto} 종가 없음({why}, 저장값 없음)", raw_last)
        cl = [p[4] for p in pts]
        if len(cl) < 25:
            return _index_fail(market, f"지수 일봉 부족({len(cl)}개)", raw_last)
        ma20 = sum(cl[-20:]) / 20
        ma20_prev = sum(cl[-25:-5]) / 20
        close = cl[-1]; rising = ma20 > ma20_prev; above = close > ma20
        if   above and rising: sc, weak = 15, False
        elif above:            sc, weak = 10, False
        elif rising:           sc, weak = 7,  False
        else:                  sc, weak = 3,  True
        have = {p[0] for p in pts}
        missing = [d for d in _expected_sessions(market, last, sessions) if pts[0][0] <= d < last and d not in have]
        return {"score": sc, "weak": weak, "above": above, "rising": rising,
                "close": round(close, 2), "ma20": round(ma20, 1),
                "trade_date": last,                                          # 이 추세의 기준일
                "filled": [p[0] for p in pts[-25:] if p[5] == "store"],      # 저장값으로 메운 날
                "missing": missing, "raw_last": raw_last}
    except Exception:
        return _index_fail(market, "지수 수집 실패", raw_last)

# 유형별 기준점수 (보수적: B를 더 높게)
PASS_CUT = 60       # (레거시 호환용 별칭)
PASS_CUT_A = 60
PASS_CUT_B = 70

# 내부 게이트 코드 → 사용자 중립 표시명 (‘투자가능/매수/추천’ 등 권유 표현 금지)
GATE_LABEL = {"ok": "기준충족", "below": "대기", "watch": "회복초기", "hot": "과열주의",
              "pending": "데이터대기", "none": "검토제외", "risk": "위험주의"}
# 신규 게이트 코드 → 기존(v2.8) 프론트 호환 코드 (ok/below/hot/pending만 사용)
LEGACY_GATE = {"ok": "ok", "below": "below", "hot": "hot", "pending": "pending",
               "watch": "below", "none": "below", "risk": "below"}

def final_gate(typ, total, disp_pct, rec, slp, mkt_weak):
    """v2.9 게이트 — 우선순위대로 (code, 표시명, 사유) 반환.
    code: pending/none/below/watch/risk/hot/ok. 권유성 표현은 쓰지 않음."""
    if total is None:
        return "pending", GATE_LABEL["pending"], "영업이익 YoY 데이터 없음"
    if typ == "NONE":
        return "none", GATE_LABEL["none"], "A·B 조건 모두 불충족으로 검토제외"
    if typ == "B":
        if rec == 0:
            return "below", GATE_LABEL["below"], "회복 신호 0개 — 아직 하락 중"
        if rec == 1:
            return "watch", GATE_LABEL["watch"], "회복 신호 1개 — 회복초기, 기준충족 보류"
        if slp is not None and slp > 10:
            return "risk", "손절폭과대", f"회복은 확인됐으나 손절폭 {slp}%가 10% 초과"
        if total >= PASS_CUT_B and rec >= 2 and (slp is not None and slp <= 10):
            return "ok", GATE_LABEL["ok"], f"B유형 회복확인({rec}개)·점수({total})·손절폭 조건 충족"
        if slp is None:
            return "below", GATE_LABEL["below"], "손절폭 데이터 부족 — 보수적으로 기준충족 보류"
        return "below", GATE_LABEL["below"], f"B유형 기준점수(70) 미달 (현재 {total})"
    if typ == "A":
        if disp_pct is not None and disp_pct > 18:
            return "hot", GATE_LABEL["hot"], "20일선 대비 +18% 초과 — 고점 추격 위험"
        if mkt_weak:
            return "watch", "시장약세", "시장지수가 20일선 아래·하락 — 기준충족 보류"
        if total >= PASS_CUT_A:
            return "ok", GATE_LABEL["ok"], f"A유형 추세·점수({total}) 기준 충족"
        return "below", GATE_LABEL["below"], f"A유형 기준점수(60) 미달 (현재 {total})"
    return "below", GATE_LABEL["below"], "기준 미달"

# ── 한글 여부 판별 ──────────────────────────────────────────
def _has_korean(s):
    return any('가' <= c <= '힣' for c in (s or ""))

# ════════════════════════════════════════════════════════════════
# v3.0 — C유형(박스권/수렴/돌파대기) 신설 + EXCLUDE(검토제외, total 0) 4분류
# ════════════════════════════════════════════════════════════════
def box_vol_metrics(h):
    """OHLC·거래량에서 박스권/변동성/거래량 지표 계산.
    broke_low(20일 저점 이탈) = 오늘 종가 < 오늘을 뺀 직전 20봉 저가의 최저(prior_low_20d, 반올림 전 값끼리 · 같으면 이탈 아님).
    예전에는 오늘 저가를 넣은 20봉 최저(recent_low_20d, 2자리 반올림)와 비교해 거의 성립하지 않았다(오늘 저가 ≤ 오늘 종가)."""
    ohlc = h.get("ohlc") or []; close = h["close"]
    o = {"recent_high_20d": None, "recent_low_20d": None, "previous_high_20d": None,
         "range20_pct": None, "range60_pct": None, "box_position_pct": None, "ma_spread_pct": None,
         "vol_ratio": None, "vol5_ratio": None, "near_box_top": False, "breakout_signal": False,
         "volume_compression": False, "broke_low": False, "prior_low_20d": None}
    if h.get("ma20") and h.get("ma60") and close:
        o["ma_spread_pct"] = round(abs(h["ma20"]-h["ma60"])/close*100, 2)
    last20 = ohlc[-20:]
    if len(last20) >= 10:
        rh = max(c[1] for c in last20); rl = min(c[2] for c in last20)
        o["recent_high_20d"] = round(rh, 2); o["recent_low_20d"] = round(rl, 2)
        if rh > rl: o["box_position_pct"] = round((close-rl)/(rh-rl)*100, 1)
        if close: o["range20_pct"] = round((rh-rl)/close*100, 2)
    prev20 = ohlc[-21:-1]
    pl = h.get("prior_low_20d")          # fetch_history 가 확정 봉에서 센 값
    if len(prev20) >= 10:
        ph = max(c[1] for c in prev20); o["previous_high_20d"] = round(ph, 2)
        o["near_box_top"] = close >= ph*0.95
        if pl is None:                   # 키가 없는 히스토리(발굴 탭 시험의 가짜 등)는 ohlc 의 직전 20봉 저가로
            pl = min(c[2] for c in prev20)
    if pl is not None:
        o["prior_low_20d"] = pl
        o["broke_low"] = close < pl
    last60 = ohlc[-60:]
    if len(last60) >= 30 and close:
        o["range60_pct"] = round((max(c[1] for c in last60)-min(c[2] for c in last60))/close*100, 2)
    av20 = h.get("avg_vol20"); av5 = h.get("avg_vol5"); tv = h.get("vol")
    if av20 and tv: o["vol_ratio"] = round(tv/av20, 2)
    if av20 and av5: o["vol5_ratio"] = round(av5/av20, 2)
    if o["vol5_ratio"] is not None: o["volume_compression"] = o["vol5_ratio"] <= 0.8
    if o["previous_high_20d"] and o["vol_ratio"] is not None:
        o["breakout_signal"] = (close > o["previous_high_20d"] and o["vol_ratio"] >= 1.2)
    return o

def classify_v3(h, m, slp):
    """A / B / C / EXCLUDE. A·B는 v2.9와 동일, NONE을 C(후보)와 EXCLUDE로 분리.
    상장 1년 미만(결정 B 기본안)은 A·B·C 를 보기 전에 EXCLUDE — 52주 고저가 상장 직후 값에 묶여 있다."""
    if listed_under_1y(h):
        return "EXCLUDE"
    hi, lo, close, ma20, ma60 = h.get("hi52"), h.get("lo52"), h["close"], h["ma20"], h.get("ma60")
    if hi and close >= hi*0.80 and ma60 and ma20 > ma60 and close >= ma20*0.97:
        return "A"
    dd = (hi-close)/hi*100 if hi else 0.0
    pos = (close-lo)/(hi-lo)*100 if (hi and lo is not None and hi != lo) else 50.0
    disp = (close-ma20)/ma20*100 if ma20 else 0.0
    if dd >= 20 and pos <= 60:
        return "B"
    r20 = m.get("range20_pct"); rl = m.get("recent_low_20d"); ret5 = h.get("ret5"); msp = m.get("ma_spread_pct")
    if (30 <= pos <= 85 and 5 <= dd <= 30 and abs(disp) <= 8 and (ret5 is None or ret5 > -5)
            and rl is not None and close >= rl*1.02 and r20 is not None and r20 <= 20
            and msp is not None and msp <= 15 and (slp is None or slp <= 12)):
        return "C"
    return "EXCLUDE"

# C유형 점수 helper (합 100: 펀더15·가격안정20·박스20·수렴15·거래량15·시장10·손절5)
def c_fundamental(yoy, bonus=0):
    f = fundamental(yoy, bonus); return None if f is None else round(f/20*15)
def c_price_stability(disp):
    a = abs(disp); return 20 if a <= 3 else 16 if a <= 5 else 12 if a <= 8 else 6 if a <= 12 else 2
def c_box(close, rl, bp):
    if rl is None or close < rl: return 0
    if close >= rl*1.05 and bp is not None and 40 <= bp <= 85: return 20
    if close >= rl*1.03: return 15
    if close >= rl: return 8
    return 0
def c_contraction(r20, r60):
    if r20 is None: return 0
    s = 15 if r20 <= 10 else 12 if r20 <= 15 else 8 if r20 <= 20 else 4 if r20 <= 25 else 0
    if r60 is not None and r20 <= r60*0.75: s = min(15, s+2)
    return s
def c_volume_setup(m, up):
    vr = m.get("vol_ratio"); v5 = m.get("vol5_ratio")
    if (not up) and vr is not None and vr >= 1.5: return 0   # 하락일 거래량 급증
    if m.get("breakout_signal") and vr is not None and vr >= 1.2: return 15
    if m.get("near_box_top") and vr is not None and vr >= 0.9: return 12
    if v5 is not None and v5 <= 0.8: return 10               # 거래량 압축
    return 6
def c_market_stability(mkt):
    return 5 if not mkt else round(mkt["score"]/15*10)
def c_stop_risk(slp):
    if slp is None: return 1
    return 5 if slp <= 5 else 4 if slp <= 8 else 2 if slp <= 10 else 1 if slp <= 12 else 0

GATE_LABEL_V3 = {"ok":"기준충족","below":"대기","watch":"회복초기","hot":"과열주의","pending":"데이터대기",
                 "risk":"위험주의","exclude":"검토제외","setup":"수렴대기","breakout_watch":"돌파대기"}
LEGACY_GATE_V3 = {"ok":"ok","hot":"hot","pending":"pending","below":"below","watch":"below",
                  "risk":"below","exclude":"below","setup":"below","breakout_watch":"below"}
# v2.9 필드(gate_v2_9)용: v3.0 신규 코드를 v2.9 어휘로 매핑
V29_GATE = {"ok":"ok","below":"below","watch":"watch","hot":"hot","pending":"pending","risk":"risk",
            "exclude":"none","setup":"none","breakout_watch":"none"}
EXCLUDE_TEXT = {"NO_STRATEGY_MATCH":"A/B/C 조건 모두 불충족","WEAK_TREND":"추세·회복·수렴 조건 모두 약함",
                "BROKEN_LOW":"최근 20일 저점 이탈","STOP_LOSS_TOO_WIDE":"손절폭 과대로 검토제외",
                "VOLATILITY_TOO_HIGH":"변동성 과대로 검토제외","DATA_INSUFFICIENT":"핵심 데이터 부족",
                "MARKET_WEAK_AND_NO_SETUP":"시장 약세 및 종목 조건 미달",
                "SHORT_HISTORY":"상장 1년 미만"}       # 화면 요약 줄 '검토제외 · {문구}'가 360px 에서 잘리지 않게 짧게
def exclude_reason(h, m, slp, mkt_weak):
    # 상장 1년 미만이 가장 먼저: 21~59봉(60일선 없음)이 '핵심 데이터 부족', 이탈일이 '최근 20일 저점 이탈'로 나오지 않게
    if listed_under_1y(h): return "SHORT_HISTORY", EXCLUDE_TEXT["SHORT_HISTORY"]
    if m.get("recent_low_20d") is None or m.get("range20_pct") is None or h.get("ma60") is None:
        return "DATA_INSUFFICIENT", EXCLUDE_TEXT["DATA_INSUFFICIENT"]
    if m.get("broke_low"): return "BROKEN_LOW", EXCLUDE_TEXT["BROKEN_LOW"]
    if slp is not None and slp > 15: return "STOP_LOSS_TOO_WIDE", EXCLUDE_TEXT["STOP_LOSS_TOO_WIDE"]
    if m.get("range20_pct") is not None and m["range20_pct"] > 30: return "VOLATILITY_TOO_HIGH", EXCLUDE_TEXT["VOLATILITY_TOO_HIGH"]
    if mkt_weak: return "MARKET_WEAK_AND_NO_SETUP", EXCLUDE_TEXT["MARKET_WEAK_AND_NO_SETUP"]
    return "NO_STRATEGY_MATCH", EXCLUDE_TEXT["NO_STRATEGY_MATCH"]

# v3.1: A·B 게이트 기준 시장별 분리 (상단 changelog의 2026-07~08 백테스트 근거 참조)
#   us A 60→70: 미국 A가 지수·유니버스 대비 유의 열위 → 상위 구간만 통과.
#   us B slp 10→15%·총점 70→65: 미국 B(최상위 성과)가 손절폭 컷에 막혀 추천 경로에서 배제되던 것 완화.
#     총점 65는 넓은 손절폭이 손절거리 점수(최대 10점)를 깎는 것을 상쇄하는 수준.
GATE_PARAMS = {
    "kr": {"a_ok_cut": 60, "b_ok_cut": 70, "b_slp_max": 10},
    "us": {"a_ok_cut": 70, "b_ok_cut": 65, "b_slp_max": 15},
}

def final_gate_v3(typ3, total, h, m, rec, slp, mkt_weak, up, disp, market="kr"):
    """v3.1 게이트 — (code, 표시명, 사유). EXCLUDE는 build_row에서 별도 처리. A·B 기준은 시장별."""
    p = GATE_PARAMS.get(market, GATE_PARAMS["kr"])
    if total is None:
        return "pending", GATE_LABEL_V3["pending"], "영업이익 YoY 데이터 없음"
    if typ3 == "B":
        # 판정은 옛 회복 개수(rec, 0~3) 그대로. 회복 1개 = 종가>5일선만, 2개 이상 = 5일 등락률>0(recovery_conditions 참고).
        # 사유에는 개수·분수를 쓰지 않는다: 사유는 다음 실행부터 배포된 앱(옛 화면 '회복 n/3')과 발굴 탭에도 그대로 보인다.
        if rec == 0: return "below", GATE_LABEL_V3["below"], "회복 조건 미충족 — 아직 하락 중"
        if rec == 1: return "watch", GATE_LABEL_V3["watch"], "회복 조건 중 종가>5일선만 충족 — 회복초기, 기준충족 보류"
        if slp is not None and slp > p["b_slp_max"]:
            return "risk", "손절폭과대", f"회복은 확인됐으나 손절폭 {slp}%가 {p['b_slp_max']}% 초과"
        if total >= p["b_ok_cut"] and rec >= 2 and (slp is not None and slp <= p["b_slp_max"]):
            return "ok", GATE_LABEL_V3["ok"], f"B유형 회복확인(5일 등락률>0)·점수({total})·손절폭 조건 충족"
        if slp is None: return "below", GATE_LABEL_V3["below"], "손절폭 데이터 부족 — 기준충족 보류"
        return "below", GATE_LABEL_V3["below"], f"B유형 기준점수({p['b_ok_cut']}) 미달 (현재 {total})"
    if typ3 == "A":
        if disp is not None and disp > 18: return "hot", GATE_LABEL_V3["hot"], "20일선 대비 +18% 초과 — 고점 추격 위험"
        if mkt_weak: return "watch", "시장약세", "시장지수 약세 — 기준충족 보류"
        if total >= p["a_ok_cut"]: return "ok", GATE_LABEL_V3["ok"], f"A유형 추세·점수({total}) 기준 충족"
        return "below", GATE_LABEL_V3["below"], f"A유형 기준점수({p['a_ok_cut']}) 미달 (현재 {total})"
    if typ3 == "C":
        close = h["close"]; ma20 = h["ma20"]; ret5 = h.get("ret5"); vr = m.get("vol_ratio")
        rl = m.get("recent_low_20d"); r20 = m.get("range20_pct")
        if m.get("broke_low"): return "risk", GATE_LABEL_V3["risk"], "C유형 후보였으나 최근 20일 저점 이탈"
        if slp is not None and slp > 12: return "risk", GATE_LABEL_V3["risk"], "C유형 후보였으나 손절폭 12% 초과"
        if ret5 is not None and ret5 <= -5: return "risk", GATE_LABEL_V3["risk"], "C유형 후보였으나 최근 5일 급락"
        if (not up) and vr is not None and vr >= 1.5: return "risk", GATE_LABEL_V3["risk"], "C유형 후보였으나 하락일 거래량 급증"
        if total >= 75 and m.get("breakout_signal") and vr is not None and vr >= 1.2 and close > ma20 and (slp is not None and slp <= 10) and not mkt_weak:
            return "ok", GATE_LABEL_V3["ok"], "C유형 박스권 돌파·거래량 조건 충족"
        if total >= 70 and m.get("near_box_top") and (slp is None or slp <= 12) and not mkt_weak:
            return "breakout_watch", GATE_LABEL_V3["breakout_watch"], "C유형 박스권 상단 접근 — 돌파 확인 대기"
        if total >= 65 and r20 is not None and r20 <= 20 and rl is not None and close >= rl*1.03 and (slp is None or slp <= 12):
            return "setup", GATE_LABEL_V3["setup"], "C유형 박스권 수렴 중 — 방향 확인 대기"
        return "below", GATE_LABEL_V3["below"], "C유형 조건은 충족했으나 수렴·돌파 기준 미달"
    return "below", GATE_LABEL_V3["below"], "기준 미달"

# ── 한 종목 ─────────────────────────────────────────────────
def build_row(stock, market, fx, inp, candles=None, mkt=None, universe=False, h=None, now=None):
    if h is None:                                  # build_market 은 1단계에서 받은 히스토리를 넘긴다
        h = fetch_history(stock["ticker"], market)
    if not h: return None
    if candles is not None and h.get("ohlc"):
        candles[stock["ticker"]] = h["ohlc"]
    c = inp.get(stock["ticker"], {})
    yoy = float(c["op_profit_yoy"]) if c.get("op_profit_yoy") not in (None, "", "NA") else None
    # 실적 기간·다음 보고서 기한·낡음(4번): 유니버스(main)이면서 상장 1년 이상만 유니버스 기한, 그 밖은 늦은 쪽. 점수와 상관없다.
    fpe, ffy, fstale, fdue = (fund_period_facts(c, market, (not universe) or listed_under_1y(h)) if yoy is not None
                              else (None, None, False, None))
    flow = c.get("foreign_flow", "neutral") or "neutral"
    flag = lambda k: str(c.get(k, "0")).strip() in ("1","true","True")
    bonus = int(c.get("bonus", 0) or 0)
    up = h["chg_pct"] >= 0
    disp = (h["close"]-h["ma20"])/h["ma20"]*100
    dsc = disparity_score(disp)
    f = fundamental(yoy, bonus)
    rl20, slp = stop_loss_calc(h["close"], h.get("ohlc"))
    rec_n = recovery_signal(h)
    rec_items = recovery_items(h)
    rec_conds = recovery_conditions(h)
    mkt_weak = bool(mkt and mkt.get("weak"))
    m = box_vol_metrics(h)
    broke = m["broke_low"]                             # 20일 저점 이탈일(종가 < 오늘을 뺀 직전 20봉 저가의 최저)
    # 이탈일에는 손절폭(최근 20일 저점, 정의는 그대로)에 오늘의 새 저가가 들어가 아주 작게 나온다 → B 공식의 손절거리 점수는 0점.
    # EXCLUDE 의 raw_total_before_exclude(B 공식)도 같다. stop_loss_gate·stop_loss_reason 은 손절폭 값 그대로 둔다.
    sl_b = 0 if broke else stop_loss_score_B(slp)
    typ3 = classify_v3(h, m, slp)                      # A / B / C / EXCLUDE

    # 레거시 B 표시 필드(기존 프론트가 읽던 키) — B·C·EXCLUDE 행에 부착. 수급위험 가감 목록(risk_adj)은 그 행의
    # market_risk 를 만든 계산 그대로 행에 싣는다(A 는 아래 A 공식의 것으로 바꾼다).
    legacy_risk, risk_adj = market_risk_parts(flow, flag("high_vol"), flag("defensive"), False, fx, False)
    legacy_b = {"pos_52w": pos_52w(h["close"], h["lo52"], h["hi52"]),
                "drawdown": drawdown_score(h["close"], h["hi52"]),
                "momentum": momentum_B(h["chg_pct"]),
                "market_risk": legacy_risk}
    cf = {"c_score_total": None, "c_price_stability_score": None, "c_box_score": None,
          "c_contraction_score": None, "c_volume_setup_score": None,
          "c_market_stability_score": None, "c_stop_risk_score": None}
    raw_before = None; exc_code = None; exc_text = None; c_reason = None

    if typ3 == "A":
        # 거래량 15점은 오른 날(등락 ≥ 0)·거래량비 1.5 이상, 모멘텀 10점은 -4~-1% 눌림일(-4% ≤ 등락 < -1%)에만 받는다.
        # 같은 날 둘 다 만점일 수 없어 둘의 합은 최대 23이다(25가 아님). 결정 E 기본안: 규칙은 그대로 두고 문서화만 한다.
        # 그래서 A 이론상 최대는 98(한국 방어주)·96(한국 일반, 외국인 매수일)·93(미국, 환율 1,490원 미만·수급 중립 5점)이다.
        # 미국 환율 페널티와 시장약세 상한 69는 이와 따로 붙는다.
        al = alignment_score(h["close"], h["ma20"], h["ma60"]); v = volume_score(h["vol"], h["avg_vol20"], up)
        mt = mkt["score"] if mkt else 8; mom = momentum_A(h["chg_pct"])
        r, risk_adj = market_risk_parts(flow, flag("high_vol"), flag("defensive"), flag("import_heavy"), fx, True)
        comp = {"fundamental": f, "market_trend": mt, "disparity_score": dsc, "alignment": al,
                "volume": v, "trend_health": dsc+al+v, "momentum": mom, "market_risk": r, "recovery": rec_n}
        total = (f + mt + dsc + al + v + mom + r) if f is not None else None
    elif typ3 == "B":
        pa = price_attraction_B(h["close"], h["lo52"], h["hi52"]); rs = recovery_score_B(rec_n)
        vf = volume_flow_B(h["vol"], h["avg_vol20"], up, flow); ms = market_stability_B(mkt); sl = sl_b
        comp = {"fundamental": f, "price_attraction": pa, "recovery_score": rs, "volume_flow": vf,
                "market_stability": ms, "stop_loss_score": sl, "recovery": rec_n, "disparity_score": dsc, **legacy_b}
        total = (f + pa + rs + vf + ms + sl) if f is not None else None
    elif typ3 == "C":
        cfd = c_fundamental(yoy, bonus); cps = c_price_stability(disp)
        cbx = c_box(h["close"], m["recent_low_20d"], m["box_position_pct"])
        ccon = c_contraction(m["range20_pct"], m["range60_pct"]); cvol = c_volume_setup(m, up)
        cms = c_market_stability(mkt); csr = c_stop_risk(slp)
        ctot = (cfd + cps + cbx + ccon + cvol + csr + cms) if cfd is not None else None
        cf = {"c_score_total": ctot, "c_price_stability_score": cps, "c_box_score": cbx,
              "c_contraction_score": ccon, "c_volume_setup_score": cvol,
              "c_market_stability_score": cms, "c_stop_risk_score": csr}
        comp = {"fundamental": cfd, "disparity_score": dsc, "recovery": rec_n, **legacy_b}
        total = ctot
    else:  # EXCLUDE — C 점수표로 억지 평가하지 않고, v2.9식 점수만 raw로 보존
        if f is not None:
            _raw = (f + price_attraction_B(h["close"], h["lo52"], h["hi52"]) + recovery_score_B(rec_n)
                    + volume_flow_B(h["vol"], h["avg_vol20"], up, flow) + market_stability_B(mkt) + sl_b)
            _raw += (fx_penalty(fx) if market == "us" else 0)
            raw_before = round(_raw)
        exc_code, exc_text = exclude_reason(h, m, slp, mkt_weak)
        comp = {"fundamental": f, "disparity_score": dsc, "recovery": rec_n, **legacy_b}
        # YoY 없으면 None→pending. 단 상장 1년 미만은 실적 유무와 관계없이 검토제외 0점(데이터대기로 두지 않는다)
        total = 0 if (f is not None or exc_code == "SHORT_HISTORY") else None

    fxp = fx_penalty(fx) if market == "us" else 0
    if typ3 in ("A","B","C") and total is not None: total += fxp
    pre_cap = total                                    # 상한 전 합계(환율 페널티 포함) → 행의 total_before_cap
    cap = (("B_RECOVERY_1_59", 59) if typ3 == "B" and rec_n == 1 else   # 보수적 상한: B 회복 1개(종가>5일선만) → 회복초기
           ("A_MARKET_WEAK_69", 69) if typ3 == "A" and mkt_weak else None)   # A 시장지수 약세
    if total is not None and cap: total = min(total, cap[1])
    # 상한이 실제로 점수를 깎았을 때만 cap_applied — 저장하는 정수끼리(total_before_cap > 상한) 비교한다.
    # 조건만 보고 넣으면 합이 상한 이하인 행에도 붙어 화면에 '항목 합 53점 → 회복초기 상한 59점 적용' 같은 틀린 줄이 뜬다.
    # total_before_cap 은 total 과 같은 반올림. total 이 null 이면 null, 검토제외는 total 과 같은 0(아래에서 0으로 덮는 조건과 같다).
    total_before_cap = round(pre_cap) if pre_cap is not None else None
    cap_applied = cap[0] if cap and total_before_cap is not None and total_before_cap > cap[1] else None

    if typ3 == "EXCLUDE" and (f is not None or exc_code == "SHORT_HISTORY"):
        code, label, reason = "exclude", GATE_LABEL_V3["exclude"], exc_text
        total = 0                                       # EXCLUDE 최종 0점 덮어쓰기
    else:
        code, label, reason = final_gate_v3(typ3, total, h, m, rec_n, slp, mkt_weak, up, disp, market)
        if typ3 == "B" and broke and code != "pending":
            # 배포된 앱(v3.6)에서도 손절 0점의 이유가 보이게 사유 끝에 붙인다. 이탈일 B 는 수식상 늘 회복 0개·대기다
            # (종가 < 직전 20봉 최저 ≤ 그 봉들의 종가 → 종가 < 5일선, 5일 등락 < 0). 데이터대기는 보일 점수가 없어 그대로.
            reason = reason + " · " + EXCLUDE_TEXT["BROKEN_LOW"]
    if typ3 == "C": c_reason = reason

    slg, slr = stop_loss_gate(slp, market)
    mtg = "weak" if mkt_weak else ("strong" if (mkt and mkt.get("score", 0) >= 12) else "neutral")
    type_v29 = {"A":"A","B":"B","C":"NONE","EXCLUDE":"NONE"}[typ3]

    name = stock["name"]
    if market == "kr" and not _has_korean(name):
        yn = h.get("yahoo_name", "")
        if _has_korean(yn): name = yn

    # 6번(점수와 상관없는 표시, 한국 행에만): 외국인 수급의 최신 날짜 · 그 안에 마지막 확정 세션이 들었나 · 아직 바뀔 수 있나
    flow_fields = {}
    if market == "kr":
        flow_asof = c.get("flow_as_of") or None
        flow_fields = {"flow_as_of": flow_asof,
                       "flow_includes_td": flow_asof is not None and c.get("flow_includes_td") is True,
                       "vol_provisional": vol_provisional(_row_date(h, market), h.get("last_bar_vol", h.get("vol")),
                                                          c.get("naver_volume"), now or _now_kst())}

    row = {
        "rank": stock["rank"], "name": name, "ticker": stock["ticker"],
        "last_ts": h.get("last_ts"),             # 마지막 캔들 유닉스 시각(역행 방지 가드 비교용)
        "type": ("A" if typ3 == "A" else "B"),   # 레거시 호환(A/B). 4분류는 type_v3_0
        "close": round(h["close"], 2), "chg_pct": round(h["chg_pct"], 2),
        "ma5": round(h["ma5"], 1) if h.get("ma5") else None,
        "ma20": round(h["ma20"], 1), "ma60": round(h["ma60"], 1) if h["ma60"] else None,
        "hi52": round(h["hi52"], 2), "lo52": round(h["lo52"], 2),
        "bars_52w": h.get("bars_52w"),           # 52주 고저를 잰 창의 확정 봉 수(정수, 신규 상장 판단 감사용)
        "disparity": round(disp, 1), "fx_penalty": fxp,
        # 입력 출처(감사·재현용): 펀더 원값·출처(dart/yahoo/carry/csv/lock)·수집일·보고 기간, 수급 판정
        "op_profit_yoy": yoy,
        # 값의 갈래(9번 보완, 점수는 그대로): rate·turnaround·loss_widened·loss_narrowed·capped_high·capped_low.
        # 자동 수집값(dart·yahoo·carry)만 — 값 없음·수동 입력·고정·갈래를 남기기 전 이월값은 null(모름). 화면 표기용.
        "op_profit_yoy_basis": c.get("op_profit_yoy_basis") if yoy is not None and c.get("fund_source") in FUND_AUTO else None,
        "fund_source": c.get("fund_source") if yoy is not None else None,
        "fund_origin": (c.get("fund_origin") or (c.get("fund_source") if c.get("fund_source") in ("dart", "yahoo") else None))
                       if yoy is not None else None,
        "fund_as_of": c.get("fund_as_of") if yoy is not None else None,
        "fund_period": c.get("fund_period") if yoy is not None else None,
        # 실적 기간(4번, 점수는 그대로): 기간 종료일 · 결산월(한국 12, 미국은 야후 연간 시계열, 모르면 null) · 낡음(늘 bool —
        # 확정 세션 > 다음 보고서 기한 + 7일) · 다음 보고서 기한. 수동 입력·고정·값 없음은 null·false
        "fund_period_end": fpe, "fund_fy_month": ffy, "fund_stale": fstale, "fund_due": fdue,
        "foreign_flow": flow if market == "kr" else None,
        **flow_fields,                               # flow_as_of · flow_includes_td · vol_provisional(6번, 한국만)
        # 수급위험의 근거와 실제 가감(8번, 점수는 그대로): 이번 실행의 외국인 수급 신호가 있었나('foreign_flow' | 'no_flow_data' —
        # 미국은 늘 no_flow_data) · 가감 목록(고정 순서 high_vol -3 · defensive +2 · import_heavy -2, 없으면 [])
        "market_risk_basis": market_risk_basis(market, c),
        "market_risk_adj": risk_adj,
        **comp,
        "total": round(total) if total is not None else None,
        "total_before_cap": total_before_cap,        # 상한 전 합계(환율 페널티 포함, total 과 같은 반올림) — 화면 설명 줄용
        "cap_applied": cap_applied,                  # 상한이 실제로 깎았을 때만 "B_RECOVERY_1_59" | "A_MARKET_WEAK_69", 아니면 null
        "gate": LEGACY_GATE_V3.get(code, "below"),   # 기존 프론트 호환(ok/below/hot/pending)
        # ── v2.9 호환 필드 (유지) ──
        "type_v2_9": type_v29,
        "gate_v2_9": V29_GATE.get(code, "none"),
        "display_label": label,
        "gate_reason": reason,
        "recovery_signal_count": rec_n,
        "recovery_signal_items": rec_items,
        "recovery_conditions": rec_conds,            # 실제 회복 조건 이름(종가>5일선 · 5일 등락률>0) — 화면 표시용
        "recovery_condition_count": len(rec_conds),  # 0~2
        "stop_loss_pct": slp,
        "recent_low_20d": rl20,
        "prior_low_20d": round(m["prior_low_20d"], 2) if m["prior_low_20d"] is not None else None,   # 오늘을 뺀 직전 20봉 저가 최저(표시용)
        "broke_low_20d": broke,                      # 20일 저점 이탈일(종가 < 직전 20봉 저가 최저, 반올림 전 값끼리)
        "stop_loss_gate": slg,
        "stop_loss_reason": slr,
        "market_trend_gate": mtg,
        # ── v3.0 신규 필드 (v3.1도 동일 키 유지 — 프론트 호환) ──
        "type_v3_0": typ3,
        "gate_v3_0": code,
        "score_version": "v3.2",
        **cf,
        "recent_high_20d": m["recent_high_20d"], "previous_high_20d": m["previous_high_20d"],
        "range20_pct": m["range20_pct"], "range60_pct": m["range60_pct"],
        "box_position_pct": m["box_position_pct"], "ma_spread_pct": m["ma_spread_pct"],
        "vol_ratio": m["vol_ratio"], "vol5_ratio": m["vol5_ratio"],
        "avg_vol5": round(h["avg_vol5"]) if h.get("avg_vol5") else None,
        "avg_vol20": round(h["avg_vol20"]) if h.get("avg_vol20") else None,
        "volume_compression": m["volume_compression"], "near_box_top": m["near_box_top"],
        "breakout_signal": m["breakout_signal"],
        "c_gate_reason": c_reason,
        "raw_total_before_exclude": raw_before,
        "exclude_reason_code": exc_code, "exclude_reason": exc_text,
    }
    return row

def _row_date(h, market):
    """히스토리의 마지막 확정 봉 날짜 'YYYY-MM-DD'(거래소 현지). 시각이 없으면 None."""
    ts = h.get("last_ts")
    return _epoch_date(ts, market) if ts else None

def _majority_dates(hists):
    """종목 절반 넘게 봉을 가진 날짜(날짜순). 'dates' 가 있는 히스토리가 없으면(발굴 시험의 가짜 등) None → 거래소 달력."""
    lists = [set(h["dates"]) for h in hists if h.get("dates")]
    if not lists:
        return None
    count = collections.Counter(d for days in lists for d in days)
    return sorted(d for d, n in count.items() if n * 2 > len(lists))

def _trends_by_date(market, hists, mkt, strict):
    """build_market 2단계: 종목 마지막 봉 날짜별 지수 추세. returns (날짜 → 추세, report 에 넣을 값).
    · 받은 mkt 를 그대로 쓰는 경우: trade_date 가 없거나(발굴 시험의 가짜 값), 날짜가 같고 missing 이 비었을 때.
    · 그 밖은 index_trend(upto=그 날짜, sessions=종목 다수의 날짜)로 다시 계산한다.
    · 다시 계산하지 못하면: strict 가 아니면 mkt. strict 면 기준일(종목이 가장 많은 날짜, 동률이면 늦은 날짜)은 시장 전체가
      None(검증이 직전 데이터 유지), 소수 날짜는 기준일 추세를 쓴다(fallback)."""
    dates = collections.Counter(d for d in (_row_date(h, market) for h in hists) if d)
    base = max(dates, key=lambda d: (dates[d], d)) if dates else None
    sessions = _majority_dates(hists)
    info = {"base_date": base, "dates": dict(dates), "fallback": [], "diag": {}}
    trends = {}
    for d in sorted(dates, key=lambda d: (d != base, d)):          # 기준일 먼저
        if mkt is not None and ("trade_date" not in mkt or (mkt["trade_date"] == d and not mkt.get("missing"))):
            trends[d] = mkt
            continue
        try:
            t = index_trend(INDEX_SYMBOL[market], market, upto=d, sessions=sessions, strict=strict)
        except Exception as e:
            print(f"  ! 지수 추세 재계산 실패({market} {d}): {e}")
            t = None
        if t is None:
            if not strict or (mkt is not None and mkt.get("trade_date") == d):
                t = mkt
            elif d != base:
                t = trends[base]
                info["fallback"].append(d)
            else:
                info["diag"] = dict(INDEX_DIAG.get(market) or {})
                return {x: None for x in dates}, info
        trends[d] = t
    return trends, info

def _trend_note(t):
    """report['trends'] 한 칸(날짜별 추세의 요약)."""
    if not t:
        return None
    return {"trade_date": t.get("trade_date"), "score": t.get("score"), "weak": t.get("weak"),
            "filled": t.get("filled") or [], "missing": t.get("missing") or []}

def build_market(market, top, fx, inp, stocks=None, candles=None, mkt=None, report=None, universe=False, strict=False,
                 now=None):
    """두 단계: 시세를 먼저 모두 받고, 행마다 자기 마지막 봉 날짜의 지수 추세로 만든다(_trends_by_date).
    report(dict)를 주면 행이 만들어지지 않은 종목을 report['skipped'] 에 모은다(main → scores.json skipped):
    {ticker, name, rank, bars, reason}. 확정 봉이 모자라면 HISTORY_SHORT 의 사유, 응답 오류·예외는 '시세 수집 실패'.
    화면에는 순위 결번(06 → 08)으로만 보이던 종목이다. 같이 넣는 지수 값: mkt(market_trend 에 쓸 기준일 추세) · base_date ·
    dates(날짜별 종목 수) · trends · fallback · raw_last · index_reason(추세를 못 만든 사유).
    universe=True(main 만)는 실적 기간 낡음에 유니버스 기한을 쓴다. strict=True(main)는 지수 기준일을 못 맞추면 추세 없이 만든다.
    now 는 거래량·수급 잠정(vol_provisional) 판정 시각 — 주지 않으면 시세를 받기 전 지금(늦게 재면 확정 쪽으로 틀린다)."""
    now = now or _now_kst()
    # mkt 없이 시작하면 부른 쪽 index_trend 가 None 을 준 사유가 남아 있을 수 있다 — 아래 재계산이 지우기 전에 옮겨 둔다.
    first_diag = dict(INDEX_DIAG.get(market) or {}) if mkt is None else {}
    rows, skipped, fetched = [], [], []
    for s in (stocks or fetch_ranking(market, top)):              # 1단계: 시세
        HISTORY_SHORT.pop(s["ticker"], None)
        h, rec = None, {}
        try:
            h = fetch_history(s["ticker"], market)
            if not h: rec = HISTORY_SHORT.get(s["ticker"]) or {}
        except Exception as e:
            print(f"  ! {s['ticker']}: {e}")                     # 예외는 봉 수 사유와 상관없이 시세 수집 실패
        fetched.append((s, h, rec))
        time.sleep(0.4)
    hists = [h for _, h, _ in fetched if h]
    trends, info = _trends_by_date(market, hists, mkt, strict) if hists else ({}, {})   # 2단계: 날짜별 지수
    base = info.get("base_date")
    base_mkt = trends[base] if base in trends else mkt
    for s, h, rec in fetched:
        r = None
        if h:
            try:
                trend = trends.get(_row_date(h, market), base_mkt)
                r = build_row(s, market, fx, inp, candles, trend, universe=universe, h=h, now=now)
            except Exception as e:
                print(f"  ! {s['ticker']}: {e}")
        if r:
            rows.append(r)
        else:
            skipped.append({"ticker": s["ticker"], "name": s.get("name"), "rank": s.get("rank"),
                            "bars": int(rec.get("bars") or 0), "reason": rec.get("reason") or SKIP_FETCH_FAIL})
            print(f"  · 행 없음 {s['ticker']}(시총 {s.get('rank')}): {skipped[-1]['reason']}")
    if report is not None:
        diag = info.get("diag") or first_diag
        report.update(skipped=skipped, mkt=base_mkt, base_date=base, dates=info.get("dates", {}),
                      trends={d: _trend_note(t) for d, t in trends.items()}, fallback=info.get("fallback", []),
                      raw_last=(base_mkt or {}).get("raw_last") or diag.get("raw_last"),
                      index_reason=None if base_mkt else diag.get("reason"))
    return rows

INDICES = {
    "kr": [("코스피", "^KS11"), ("코스닥", "^KQ11")],
    "us": [("S&P 500", "^GSPC"), ("나스닥", "^IXIC")],
}

def fetch_index(sym, market, candle_days=120, upto=None):
    """시황 카드와 지수 차트. index_trend 와 같은 계열(저장값 보충)을 같은 기준일(upto, 기본 확정 세션)까지 쓴다."""
    store = _index_store()
    cut = CONFIRMED.get(market)
    if upto is None and cut is not None:
        upto = cut.isoformat()
    try:
        pts, _ = _index_series(_index_chart(sym), market, store.get(sym), upto)
        if len(pts) < 2: return None
        ohlc = []
        for i, (_d, o, h, l, c, src) in enumerate(pts):
            if None not in (o, h, l):
                ohlc.append([round(o, 2), round(h, 2), round(l, 2), round(c, 2)])
            elif src != "bar" and i:     # 저장값·meta 로 메운 날: 일봉 고·저가 없어 전일 종가 → 종가로 캔들 합성
                prevc = pts[i-1][4]
                ohlc.append([round(prevc, 2), round(max(prevc, c), 2), round(min(prevc, c), 2), round(c, 2)])
        last, prev = pts[-1][4], pts[-2][4]
        return {"val": round(last, 2), "chg": round((last-prev)/prev*100, 2), "ohlc": ohlc[-candle_days:],
                "trade_date": pts[-1][0]}
    except Exception:
        return None

def market_brief(rows, market, idx_candles=None, upto=None):
    idx = []
    for name, sym in INDICES.get(market, []):
        d = fetch_index(sym, market, upto=upto)
        if d:
            idx.append({"name": name, "val": d["val"], "chg": d["chg"], "trade_date": d["trade_date"]})
            if idx_candles is not None and d.get("ohlc"):
                idx_candles[name] = d["ohlc"]
        time.sleep(0.3)
    chgs = [r["chg_pct"] for r in rows if r.get("chg_pct") is not None]
    up = sum(1 for c in chgs if c > 0); down = sum(1 for c in chgs if c < 0)
    avg = round(sum(chgs)/len(chgs), 2) if chgs else 0.0
    return {"indices": idx, "up": up, "down": down, "avg": avg, "n": len(chgs)}

def merge_index_closes(store, charts):
    """직전 index_closes 에 이번 실행의 지수 응답(charts {기호: chart result})을 합친다(main → scores.json index_closes).
    확정 세션까지만 넣고, CONFIRMED 를 모르는 시장은 쓰지 않는다(장중 값이 남지 않게). 실제 일봉 종가가 저장값과 meta
    보정값보다 앞서고, meta 보정값은 저장값이 없는 날에만 넣는다. 야후가 빼먹은 날은 남긴다. 최근 INDEX_KEEP 세션."""
    out = _clean_store(store)
    for market, pairs in INDICES.items():
        cut = CONFIRMED.get(market)
        for _name, sym in pairs:
            res = (charts or {}).get(sym)
            if cut is None or res is None:
                continue
            try:
                pts, _ = _index_series(res, market, upto=cut.isoformat())
            except Exception as e:
                print(f"  ! 지수 종가 저장 건너뜀({sym}): {e}")
                continue
            days = dict(out.get(sym, {}))
            for d, _o, _h, _l, c, src in pts:
                if src == "bar" or d not in days:
                    days[d] = round(c, 2)
            if days:
                out[sym] = {d: days[d] for d in sorted(days)[-INDEX_KEEP:]}
    return out

# ── 데이터 역행 방지 가드 ────────────────────────────────────
# 야후 chart API가 간헐적으로(특히 미국장 마감 직후 20:4x UTC = KST 새벽 첫 실행 시간대)
# '가장 최근 거래일이 통째로 빠진' 하루 지난 데이터를 반환하는 일이 있음.
# 실제 사례: 2026-08-01 05:57 KST 실행이 7/31(금) 코스피 사상최대 폭등장을 지우고
#            목요일 데이터로 커밋 → 06:52 실행이 우연히 복구.
# 그대로 커밋하면 앱 데이터가 하루 전으로 '역행'하므로, 시장(kr/us)별로 새 데이터의
# 마지막 거래일이 기존 scores.json보다 과거면 그 시장만 기존 데이터를 유지한다.
# 비교는 타임스탬프가 아니라 거래소 현지 '거래일'로 한다 — 같은 거래일인데 봉 시각만 다른
# 경우(00:00 UTC vs 15:30 KST)를 역행으로 오판해 오염 데이터를 16시간 유지한 사례(2026-09-28).
_GUARD = {
    "kr": {"is_mine": lambda t: t.endswith((".KS", ".KQ")), "indices": ("코스피", "코스닥"), "label": "한국"},
    "us": {"is_mine": lambda t: not t.endswith((".KS", ".KQ")), "indices": ("S&P 500", "나스닥"), "label": "미국"},
}

def _last_ts(rows):
    ts = [r.get("last_ts") for r in (rows or []) if isinstance(r, dict) and r.get("last_ts")]
    return max(ts) if ts else None

def _trade_date(ts, mk):
    return datetime.datetime.fromtimestamp(ts, _tz(mk)).date() if ts else None

def _load_json(path):
    try:
        return json.load(open(path, encoding="utf-8"))
    except Exception:
        return None

def _restore_market(data, candles_data, old, old_candles, mk):
    """한 시장(kr/us)의 행·시황·지수추세·캔들을 직전 파일 값으로 되돌린다."""
    g = _GUARD[mk]
    data[mk] = (old or {}).get(mk) or []
    for sect in ("market", "market_trend"):
        if isinstance((old or {}).get(sect), dict) and old[sect].get(mk) is not None:
            data.setdefault(sect, {})[mk] = old[sect][mk]
    # 행이 만들어지지 않은 종목 목록도 직전 파일 값으로 — 복원된 행 위에 이번 실행의 '시세 수집 실패' 목록이 남지 않게.
    # 위 반복과 달리 직전 파일에 값이 없으면(skipped 가 생기기 전 파일) 이번 실행 목록을 두지 않고 빈 목록으로 둔다.
    prev = (old or {}).get("skipped")
    prev = prev.get(mk) if isinstance(prev, dict) else None
    if not isinstance(data.get("skipped"), dict):
        data["skipped"] = {}
    data["skipped"][mk] = prev if isinstance(prev, list) else []
    stocks = candles_data.setdefault("stocks", {})
    for t in [t for t in stocks if g["is_mine"](t)]:
        del stocks[t]
    for t, arr in ((old_candles or {}).get("stocks") or {}).items():
        if g["is_mine"](t):
            stocks[t] = arr
    for nm in g["indices"]:
        if ((old_candles or {}).get("indices") or {}).get(nm):
            candles_data.setdefault("indices", {})[nm] = old_candles["indices"][nm]

def apply_regression_guard(data, candles_data, old, old_candles):
    if not old:
        return data, candles_data              # 기존 파일 없음/손상 → 그대로 진행
    fmt = lambda d: d.isoformat() if d else "없음"
    for mk, g in _GUARD.items():
        old_d = _trade_date(_last_ts(old.get(mk)), mk)
        new_d = _trade_date(_last_ts(data.get(mk)), mk)
        if not old_d or (new_d and new_d >= old_d):
            continue                           # 비교 불가(구버전 파일 등)거나 정상 → 통과
        print(f"⚠️ 역행 감지({g['label']}): 새 데이터 마지막 거래일 {fmt(new_d)} < 기존 {fmt(old_d)}"
              f" — 기존 {g['label']} 데이터 유지")
        _restore_market(data, candles_data, old, old_candles, mk)
        data.setdefault("stale_guard", {})[mk] = f"{fmt(old_d)} 데이터 유지(새 수집은 {fmt(new_d)}까지만 반환)"
    return data, candles_data

# ── 커밋 전 출력 검증 + 헬스 ──────────────────────────────────
# 하드 이상(그대로 내보내면 사용자에게 틀린 라벨이 나가는 상태) → 그 시장을 직전 데이터로 복원.
# 치명 이상(하드 + 수집 실패 + 데이터 지연)은 health.streak로 실행마다 누적 → healthcheck.py가
# 2회 연속이면 워크플로를 실패시켜 GitHub 실패 메일로 알린다. (예전엔 수급 0종목·0값 봉·US 49행이 모두 무음)
# 수집 상태는 역행 가드·복원 '이전'의 새 수집 결과(fresh)로 판정한다 — 그렇지 않으면 시세가 전부
# 실패해 가드가 직전 행을 되살린 경우가 오히려 정상으로 보인다.
def fresh_summary(data, top):
    out = {}
    for mk in ("kr", "us"):
        rows = data.get(mk) or []
        out[mk] = {"n": len(rows),
                   "auto": sum(1 for r in rows if r.get("fund_source") in ("dart", "yahoo")),
                   "trade_date": _trade_date(_last_ts(rows), mk)}
    return out

def _sessions_behind(mk, d_out, d_conf):
    """출력 데이터 거래일이 마지막 확정 세션보다 몇 세션 뒤처졌나. 판정 불가면 None."""
    if not d_out or not d_conf or d_out >= d_conf:
        return 0 if (d_out and d_conf) else None
    try:
        import exchange_calendars as xc, pandas as pd
        cal = xc.get_calendar(MARKET_CAL[mk])
        return len(cal.sessions_in_range(pd.Timestamp(d_out), pd.Timestamp(d_conf))) - 1
    except Exception:
        return None

def _repair_indices(data, candles_data, old, old_candles, mk):
    """표시용 지수 카드가 일부 빠졌으면 빠진 지수만 직전 값으로 채운다(점수는 건드리지 않음)."""
    want = _GUARD[mk]["indices"]
    mb = (data.setdefault("market", {}).get(mk)) or {}
    have = {i.get("name"): i for i in (mb.get("indices") or [])}
    olds = {i.get("name"): i for i in ((((old or {}).get("market") or {}).get(mk) or {}).get("indices") or [])}
    missing = [nm for nm in want if nm not in have]
    if not missing:
        return []
    for nm in missing:
        if nm in olds:
            have[nm] = olds[nm]
            oc = ((old_candles or {}).get("indices") or {}).get(nm)
            if oc:
                candles_data.setdefault("indices", {})[nm] = oc
    mb["indices"] = [have[nm] for nm in want if nm in have]
    data["market"][mk] = mb
    return missing

def _hours_since_close(mk, session, now=None):
    """session(확정 세션 날짜) 장 마감에서 now(기본 지금)까지 지난 시간. 판정할 수 없으면 None."""
    try:
        import exchange_calendars as xc, pandas as pd
        close = xc.get_calendar(MARKET_CAL[mk]).session_close(pd.Timestamp(session))
        return ((now if now is not None else pd.Timestamp.now(tz="UTC")) - close).total_seconds() / 3600
    except Exception:
        return None

def _index_date_notes(mk, rep, guarded, now=None):
    """지수·종목 기준일 사유 [(메시지, 치명 여부)]. rep = build_market(report=) 의 report, guarded = 역행 가드가 되돌린 시장."""
    notes = []
    used = [t for t in (rep.get("trends") or {}).values() if t]
    filled = sorted({d for t in used for d in t["filled"]})
    missing = sorted({d for t in used for d in t["missing"]})
    if filled:
        notes.append((f"지수 빈 봉 {'·'.join(filled)} 저장값으로 보충", False))
    if missing:
        notes.append((f"지수 중간 빈 날 {'·'.join(missing)} — 있는 종가로 계산", False))
    for d in rep.get("fallback") or []:
        notes.append((f"지수 {d} 추세 계산 실패 — {rep.get('base_date')} 추세로 계산", False))
    dates = rep.get("dates") or {}
    if len(dates) > 1:
        parts = ", ".join(f"{d[5:7]}/{d[8:]} {n}종목" for d, n in sorted(dates.items(), reverse=True))
        notes.append((f"종목 시세 날짜 {len(dates)}개({parts}) — 날짜별 지수로 계산", False))
    # 종목 시세 지연: 지수 원본에 더 늦은 봉이 있을 때만(달력이 휴장을 거래일로 알아 생기는 가짜 지연 제외).
    # 역행 가드가 되돌린 시장은 직전 행을 그대로 내므로 지연이 화면에 나가지 않는다 — 건너뛴다.
    conf, base, raw = CONFIRMED.get(mk), rep.get("base_date"), rep.get("raw_last")
    if conf and base and raw and not guarded and base < conf.isoformat() and raw > base:
        n = _sessions_behind(mk, datetime.date.fromisoformat(base), conf) or 1
        since = _hours_since_close(mk, conf, now)
        notes.append((f"종목 시세 {n}세션 지연(확정 {conf:%m/%d}, 시세 {base[5:7]}/{base[8:]})",
                      since is not None and since >= LAG_CRITICAL_HOURS))
    return notes

def validate_output(data, candles_data, old, old_candles, top, extra, fresh):
    quality, critical, warnings = {}, [], []
    for mk, g in _GUARD.items():
        rows = data.get(mk) or []
        n = len(rows)
        fr = fresh.get(mk) or {}
        rep = (extra.get("market_report") or {}).get(mk) or {}     # build_market(report=) 의 지수 기준일 정보
        hard, soft = [], []                     # soft: (메시지, 치명 여부)
        # ① 출력 자체 검사(가드 반영 후) — 하드면 직전 데이터로 복원
        if n < 0.8 * top:
            hard.append(f"출력 행 수 {n}/{top}")
        if not (data.get("market_trend") or {}).get(mk):
            hard.append(rep.get("index_reason") or "시장지수 추세 없음(점수 입력)")
        if n:
            bad = sum(1 for r in rows if (r.get("stop_loss_pct") or 0) >= 50)
            if bad > 0.2 * n:
                hard.append(f"손절폭 50% 이상 {bad}행(가격 데이터 오염 의심)")
            pend = sum(1 for r in rows if r.get("total") is None)
            if pend > 0.3 * n:
                hard.append(f"데이터대기 {pend}행")
        if hard:
            if old and old.get(mk):
                print(f"::error::{g['label']} 출력 검증 실패 → 직전 데이터로 복원: {', '.join(hard)}")
                _restore_market(data, candles_data, old, old_candles, mk)
        # ② 표시용 지수 카드 일부 누락 → 빠진 것만 직전 값으로(비치명)
        miss = _repair_indices(data, candles_data, old, old_candles, mk)
        if miss:
            soft.append((f"지수 {', '.join(miss)} 수집 실패 — 직전 값 표시", False))
        # ③ 새 수집 상태(가드 이전) — 치명
        if fr.get("n", 0) < 0.8 * top:
            soft.append((f"시세 수집 {fr.get('n', 0)}/{top}종목", True))
        elif fr.get("auto", 0) < 0.8 * fr.get("n", 0):
            soft.append((f"펀더 자동수집 {fr.get('auto', 0)}/{fr.get('n', 0)}", True))
        if mk == "kr" and extra.get("dart_expected") and extra.get("dart_filled", 0) < 0.5 * max(fr.get("n", 0), 1):
            soft.append((f"DART 수집 {extra.get('dart_filled', 0)}종목 — 직전 DART 값 이월·Yahoo 폴백", True))
        if (extra.get("ranking_source") or {}).get(mk) == "carry":
            soft.append(("랭킹 수집 실패 — 직전 유니버스 이월", True))
        if mk == "kr" and extra.get("foreign_flow_status") == "failed":
            soft.append(("외국인 수급 수집 실패 — 전 종목 중립", True))
        if CONFIRMED.get(mk) is None:
            soft.append(("거래소 세션 판정 실패 — 장중 봉 차단이 꺼진 상태", True))
        # ④ 신선도: 출력 데이터가 마지막 확정 세션보다 2세션 이상 밀리면 원인과 무관하게 치명
        behind = _sessions_behind(mk, _trade_date(_last_ts(data.get(mk)), mk), CONFIRMED.get(mk))
        if behind and behind >= 2:
            soft.append((f"데이터 {behind}세션 지연(확정 {CONFIRMED.get(mk)})", True))
        if (data.get("stale_guard") or {}).get(mk):
            soft.append(("역행 가드 발동 — 직전 데이터 유지", False))
        soft += _index_date_notes(mk, rep, bool((data.get("stale_guard") or {}).get(mk)), extra.get("now"))
        # ⑤ 실적 기간 낡음(4번) — 비치명 경고만(실패 메일·critical 에 넣지 않는다). 최종 행(복원 반영)으로 센다.
        stale = [str(r.get("ticker")) for r in (data.get(mk) or []) if isinstance(r, dict) and r.get("fund_stale") is True]
        if stale:
            w = f"{g['label']} {FUND_STALE_TEXT} {len(stale)}종목: {'·'.join(stale)}"
            soft.append((w, False))
            warnings.append(w)
        # ⑥ 거래량·수급 잠정(6번, 한국 행에만 있는 표시) — 비치명. 알림은 DEGRADED 만 보류하므로 보류하지 않는다. 최종 행으로 센다.
        prov = sum(1 for r in (data.get(mk) or []) if isinstance(r, dict) and r.get("vol_provisional") is True)
        if prov:
            soft.append((f"당일 거래량·수급 잠정 {prov}종목(장 마감 후 거래 진행 중)", False))
        if _confirmed_ref(mk) is None:
            soft.append((FUND_SKIP_TEXT, False))
        status = "DEGRADED" if hard else ("WARN" if soft else "OK")
        quality[mk] = {"status": status, "reasons": hard + [m for m, _ in soft]}
        critical += [f"{g['label']}: {m}" for m in hard] + [f"{g['label']}: {m}" for m, c in soft if c]
    if extra.get("fx_source") != "live":
        critical.append(f"환율 조회 실패({extra.get('fx_source')})")
    critical += INPUT_ISSUES
    for mk, q in quality.items():
        if q["status"] != "OK":
            print(f"::warning::데이터 품질 {_GUARD[mk]['label']} {q['status']}: {', '.join(q['reasons'])}")
    data["data_quality"] = quality
    prev = ((old or {}).get("health") or {}).get("streak", 0) or 0
    data["health"] = {"status": "CRITICAL" if critical else "OK", "critical": critical,
                      "streak": (prev + 1) if critical else 0,
                      "warnings": warnings}   # 비치명 경고(시장마다 한 줄, 티커만) — healthcheck.py 가 출력만 한다
    return data, candles_data

def _carry_universe(old, mk, top):
    rows = sorted((old or {}).get(mk) or [], key=lambda r: r.get("rank") or 999)
    return [{"rank": i + 1, "name": r.get("name"), "ticker": r.get("ticker")}
            for i, r in enumerate(rows[:top]) if r.get("ticker")]

def main():
    global INDEX_STORE, INDEX_CHARTS
    top = int(os.environ.get("SCORE_TOP", "50"))
    old = _load_json("scores.json") or {}          # 이월·가드·헬스 누적의 기준
    old_candles = _load_json("candles.json") or {}
    today = _today_kst()
    INDEX_STORE = _clean_store(old.get("index_closes"))   # 지수 날짜별 종가(직전 파일) — 야후의 빈 봉을 메운다
    INDEX_CHARTS = {}                                     # 지수 응답은 기호마다 한 번만(추세·시황 카드·저장이 같은 계열)

    # 시장별 마지막 확정 세션 — 이보다 뒤 날짜의 봉(장중 미확정)은 종목·지수·수급 모두에서 제외
    session = {}
    for mk in ("kr", "us"):
        d, intraday = confirmed_session(mk)
        CONFIRMED[mk] = d
        session[mk] = {"confirmed": d.isoformat() if d else None, "intraday": intraday}
        if intraday:
            print(f"ℹ️ {_GUARD[mk]['label']}장 진행 중(또는 마감 직후) — 당일 미확정 봉 제외, {d} 확정 종가 기준")

    fx, fx_source = fetch_fx(old)
    inp = load_inputs(today=today)
    ranking_source = {"kr": "live", "us": "live"}

    # 한국 랭킹: 여유분까지 받아 정규화(ADR→KRX, 우선주→보통주, 비KRX 제외, 중복 제거) 후 상위 top
    kr_stocks = normalize_kr(fetch_ranking("kr", top + 10), top)
    if len(kr_stocks) < 0.8 * top:
        carried = normalize_kr(_carry_universe(old, "kr", top), top)   # 구버전 행의 우선주 등도 정규화
        if carried:
            print(f"::warning::한국 랭킹 {len(kr_stocks)}종목 — 직전 유니버스 {len(carried)}종목으로 대체")
            kr_stocks, ranking_source["kr"] = carried, "carry"
    # 한국 종목 이름을 한글로 (표에 없는 코드는 영문 그대로)
    for s in kr_stocks:
        kn = KR_NAMES.get(s["ticker"].split(".")[0])
        if kn:
            s["name"] = kn

    # 펀더(영업이익 YoY) 출처 우선순위(한국): DART → 직전 DART 값 이월 → Yahoo → 직전 Yahoo 값 이월 → inputs.csv
    dart_filled = 0
    if os.environ.get("DART_API_KEY"):
        try:
            import dart
            dart_filled = dart.enrich(kr_stocks, os.environ["DART_API_KEY"], inp)
            print(f"DART: 한국 {dart_filled}종목 영업이익 자동 반영")
        except Exception as e:
            print(f"::warning::DART 건너뜀(Yahoo·이월·CSV로 폴백): {e}")

    # DART가 일시 실패한 종목은 정의가 다른 Yahoo로 갈아타지 말고 직전 DART 값을 먼저 이월
    kr_carry = carry_fundamentals(kr_stocks, inp, old.get("kr"), today, origins=("dart",), universe=True)
    # DART 이력도 없는 한국 종목(ADR·우선주·보험사 등)은 야후로 폴백(DART·이월 값은 덮어쓰지 않음 — 다시 받기 표시가 있는
    # 낡은 값·금융사 DART 세전이익 값만 야후로 다시 받아, 야후 기간이 더 늦을 때 바꾼다).
    kr_yahoo = 0
    try:
        import us_earnings
        kr_yahoo = us_earnings.enrich(kr_stocks, inp)
        if kr_yahoo:
            print(f"Yahoo 폴백: 한국 {kr_yahoo}종목 추가 반영")
    except Exception as e:
        print(f"  ! 한국 Yahoo 폴백 건너뜀: {e}")
    kr_carry += carry_fundamentals(kr_stocks, inp, old.get("kr"), today, universe=True)
    if kr_carry:
        print(f"펀더 이월: 한국 {kr_carry}종목 직전값 사용")

    # 외국인 수급(네이버 모바일 JSON) → foreign_flow. 절반 미만 성공이면 전 종목 중립(foreign_flow_fallback).
    kr_flow = 0
    try:
        import foreign_flow
        kr_flow = foreign_flow.enrich(kr_stocks, inp, CONFIRMED.get("kr"))
    except Exception as e:
        print(f"  ! 외국인 수급 모듈 오류: {e}")
    print(f"외국인 수급: 한국 {kr_flow}/{len(kr_stocks)}종목 자동 반영")
    flow_status = foreign_flow_fallback(kr_stocks, inp, kr_flow)

    candles = {}  # 캔들차트용 종목 OHLC 모음 (candles.json)
    kr_mkt = index_trend(INDEX_SYMBOL["kr"], "kr", strict=True)   # v2.9: 시장지수 추세(코스피) — A 시장약세 게이트·B 시장안정 입력
    kr_rep, us_rep = {}, {}               # 행이 만들어지지 않은 종목(scores.json skipped)·지수 기준일(행마다 자기 날짜)
    kr_rows = build_market("kr", top, fx, inp, stocks=kr_stocks, candles=candles, mkt=kr_mkt, report=kr_rep, universe=True,
                           strict=True)

    # 미국 종목: 랭킹 → 영업이익 YoY(야후, CSV 수동값은 덮어씀) → 이월
    us_stocks = fetch_ranking("us", top)
    if len(us_stocks) < 0.8 * top:
        carried = _carry_universe(old, "us", top)
        if carried:
            print(f"::warning::미국 랭킹 {len(us_stocks)}종목 — 직전 유니버스 {len(carried)}종목으로 대체")
            us_stocks, ranking_source["us"] = carried, "carry"
    us_filled = 0
    try:
        import us_earnings
        us_filled = us_earnings.enrich(us_stocks, inp)
        print(f"US earnings: 미국 {us_filled}종목 영업이익 자동 반영")
    except Exception as e:
        print(f"::warning::US earnings 건너뜀(이월·CSV로 폴백): {e}")
    us_carry = carry_fundamentals(us_stocks, inp, old.get("us"), today, universe=True)
    if us_carry:
        print(f"펀더 이월: 미국 {us_carry}종목 직전값 사용")

    us_mkt = index_trend(INDEX_SYMBOL["us"], "us", strict=True)   # v2.9: 시장지수 추세(S&P500)
    us_rows = build_market("us", top, fx, inp, stocks=us_stocks, candles=candles, mkt=us_mkt, report=us_rep, universe=True,
                           strict=True)
    print("시황 지수 수집 중…")
    idx_candles = {}  # 캔들차트용 지수 OHLC 모음
    market = {"kr": market_brief(kr_rows, "kr", idx_candles, upto=kr_rep.get("base_date")),
              "us": market_brief(us_rows, "us", idx_candles, upto=us_rep.get("base_date"))}

    # 휴장일 감지 → 갱신 시각 옆 안내 + 구조화 필드
    kr_closed, kr_hol, us_closed, us_hol = holiday_status()
    suffix, holiday_notice = notices(kr_closed, kr_hol, us_closed, us_hol)
    if holiday_notice:
        print(holiday_notice)
    stamp = datetime.datetime.now(KST).strftime("%Y-%m-%d %H:%M")

    data = {
        "as_of": stamp + (("   " + suffix) if suffix else ""),
        "fx_usdkrw": fx, "fx_penalty": fx_penalty(fx), "fx_source": fx_source,
        "dart_filled_kr": dart_filled,
        "yahoo_filled_kr": kr_yahoo,
        "fund_carry_kr": kr_carry,
        "foreign_flow_kr": kr_flow,
        "foreign_flow_status": flow_status,
        "us_filled": us_filled,
        "fund_carry_us": us_carry,
        "ranking_source": ranking_source,
        "session": session,
        "holiday_notice": holiday_notice,
        "kr_closed": kr_closed, "kr_holiday": kr_hol,
        "us_closed": us_closed, "us_holiday": us_hol,
        "score_version": "v3.2",
        "market_trend": {"kr": kr_rep.get("mkt"), "us": us_rep.get("mkt")},   # 종목 기준일의 추세(trade_date)
        "market": market,
        "kr": kr_rows,
        "us": us_rows,
        # 순위에 있었지만 행이 만들어지지 않은 종목 [{ticker, name, rank, bars, reason}] — 화면 '순위에서 빠진 종목' 줄
        "skipped": {"kr": kr_rep.get("skipped", []), "us": us_rep.get("skipped", [])},
        # 지수 날짜별 종가(지수 4개, 최근 60세션) — 다음 실행이 야후의 빈 봉을 메운다. 시장이 복원된 실행에서도 남는다.
        "index_closes": merge_index_closes(old.get("index_closes"), INDEX_CHARTS),
    }
    # 캔들차트용 데이터 — 지연 로드용 별도 파일(용량 절약 위해 압축 저장)
    candles_data = {"as_of": stamp, "stocks": candles, "indices": idx_candles}

    fresh = fresh_summary(data, top)            # 가드·복원 이전의 새 수집 상태(헬스 판정용)
    # 야후 지연 응답(최근 거래일 누락)이 하루 전 데이터로 역행 커밋되는 것을 차단
    data, candles_data = apply_regression_guard(data, candles_data, old, old_candles)
    # 커밋 전 출력 검증(하드 이상 시 그 시장 복원) + 헬스 누적
    data, candles_data = validate_output(data, candles_data, old, old_candles, top,
                                         {"ranking_source": ranking_source, "fx_source": fx_source,
                                          "foreign_flow_status": flow_status,
                                          "dart_expected": bool(os.environ.get("DART_API_KEY")),
                                          "dart_filled": dart_filled,
                                          "market_report": {"kr": kr_rep, "us": us_rep}}, fresh)
    # 각 시장 데이터가 실제로 가리키는 거래일(가드·복원 반영 후)
    data["trade_date"] = {mk: (lambda d: d.isoformat() if d else None)(_trade_date(_last_ts(data.get(mk)), mk))
                          for mk in ("kr", "us")}

    json.dump(data, open("scores.json", "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print(f"\n저장: scores.json (KR {len(data['kr'])} · US {len(data['us'])} · 환율 {fx}({fx_source}) · 페널티 {data['fx_penalty']})")
    print(f"거래일: {data['trade_date']} · 헬스: {data['health']['status']} streak={data['health']['streak']}"
          + (f" — {'; '.join(data['health']['critical'])}" if data['health']['critical'] else ""))

    json.dump(candles_data, open("candles.json", "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    print(f"저장: candles.json (종목 {len(candles_data['stocks'])} · 지수 {len(candles_data['indices'])})")

if __name__ == "__main__":
    main()
# (engine v3.2)
