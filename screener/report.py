# -*- coding: utf-8 -*-
"""gems.json → 사람이 읽는 HTML 리포트(단일 파일, 외부 자원 없음)."""
import html
import json
import sys
from pathlib import Path

MK_NAME = {"kr": "🇰🇷 한국", "us": "🇺🇸 미국"}


def kst(iso):
    """UTC ISO 시각 → '2026-12-13 01:53 (한국 시간)'."""
    import datetime as dt
    try:
        t = dt.datetime.fromisoformat(iso).astimezone(dt.timezone(dt.timedelta(hours=9)))
    except (TypeError, ValueError):
        return iso or ""
    return t.strftime("%Y-%m-%d %H:%M") + " (한국 시간)"
TRACK = {
    "A": ("A. 숨은 성장주", "매출과 이익이 빠르게 커지는데 아직 비싸지 않은 회사 (시총 상위 50 밖, 한국 5조원·미국 $10B 이하)"),
    "B": ("B. 일시적 저평가 우량주", "3년 연속 흑자에 수익성이 좋던 회사가 3년 고점 대비 35% 이상 빠졌지만 이익은 유지되는 경우"),
}
FUNNEL_LABEL = [("listed", "상장 종목"), ("common_stock", "보통주(우선주·스팩·리츠 등 제외)"),
                ("mcap_ok", "시총 하한 통과"), ("not_in_app", "앱 기존 50종목 제외"),
                ("sec_stage1_cik", "SEC 1차 재무 통과(CIK)"), ("joined", "목록·공시 연결(금융업 제외)"),
                ("health_prelim_ok", "재무 관문 1차 통과"), ("financial_excluded", "금융업 제외(한국 업종 분류)"),
                ("liquidity_fail", "거래대금 부족 탈락"),
                ("dart_ok", "DART 재무제표 보강(네이버 매출과 대조 일치)"),
                ("health_pass", "재무 관문 전부 확인 통과"), ("health_provisional", "재무 통과(일부 항목 미확인)"),
                ("track_a", "A 조건 충족"), ("track_b", "B 조건 충족")]

CSS = """
:root{--bg:#f6f7f9;--card:#fff;--ink:#1d2433;--sub:#5b6577;--line:#e3e7ee;--accent:#2563eb;--good:#15803d;--warn:#b45309;--bad:#b91c1c}
@media (prefers-color-scheme:dark){:root{--bg:#0f1420;--card:#171e2d;--ink:#e7ebf3;--sub:#9aa5b8;--line:#2a3347;--accent:#7aa2ff;--good:#4ade80;--warn:#fbbf24;--bad:#f87171}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.55 -apple-system,BlinkMacSystemFont,"Apple SD Gothic Neo","Malgun Gothic",sans-serif}
.wrap{max-width:1180px;margin:0 auto;padding:24px 16px 64px}
h1{font-size:24px;margin:0 0 4px}h2{font-size:20px;margin:32px 0 8px}h3{font-size:16px;margin:22px 0 6px}
.sub{color:var(--sub);font-size:13px}.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px 16px;margin:10px 0}
.notice{border-left:4px solid var(--warn)}
table{width:100%;border-collapse:collapse;font-size:13.5px}th,td{padding:7px 8px;border-bottom:1px solid var(--line);text-align:right;white-space:nowrap}
th{color:var(--sub);font-weight:600;background:transparent;position:sticky;top:0}td.l,th.l{text-align:left}
.tbl{overflow-x:auto;background:var(--card);border:1px solid var(--line);border-radius:12px}
.pill{display:inline-block;padding:1px 8px;border-radius:999px;font-size:12px;border:1px solid var(--line)}
.ok{color:var(--good)}.pv{color:var(--warn)}.no{color:var(--bad)}.pos{color:var(--bad)}.neg{color:var(--accent)}
details{background:var(--card);border:1px solid var(--line);border-radius:10px;margin:6px 0;padding:8px 12px}
summary{cursor:pointer;font-weight:600}ul{margin:6px 0 6px 18px;padding:0}li{margin:2px 0}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:10px}
.funnel td{text-align:right}.funnel td:first-child{text-align:left}
.gates td{font-size:12.5px;white-space:normal}
"""


def esc(s):
    return html.escape("" if s is None else str(s))


def pct(v, signed=True):
    if v is None:
        return "-"
    if v >= 3:
        return "+300%↑"
    return f"{v * 100:+.0f}%" if signed else f"{v * 100:.0f}%"


def money(v, cur):
    if v is None:
        return "-"
    if cur == "KRW":
        eok = v / 1e8
        return f"{eok / 10000:,.1f}조" if abs(eok) >= 10000 else f"{eok:,.0f}억"
    return f"${v / 1e9:,.1f}B" if abs(v) >= 1e9 else f"${v / 1e6:,.0f}M"


def num(v, fmt="{:.1f}"):
    return "-" if v is None else fmt.format(v)


def status_pill(s):
    return {"pass": '<span class="pill ok">확인 통과</span>',
            "provisional": '<span class="pill pv">잠정</span>'}.get(s, esc(s))


def table(cands, track):
    if not cands:
        return '<div class="card sub">조건을 모두 만족한 종목이 없습니다.</div>'
    head = ("<tr><th class=l>#</th><th class=l>종목</th><th>점수</th><th>재무</th><th>시총</th>"
            "<th>매출↑</th><th>영업이익↑</th><th>시총/영업이익</th><th>PEG</th><th>ROE</th>"
            "<th>부채비율</th><th>3년고점比</th><th>1년 수익률</th></tr>")
    rows = []
    for i, c in enumerate(cands, 1):
        m, cur = c["metrics"], c.get("currency")
        rg = m.get("rev_g") if m.get("rev_g") is not None else m.get("rev_g_fy")
        og = "흑자전환" if m.get("op_turnaround") else pct(m.get("op_g"))
        rows.append(
            f"<tr><td class=l>{i}</td><td class=l><b>{esc(c['name'])}</b> <span class=sub>{esc(c['ticker'])}</span></td>"
            f"<td><b>{c['score']:.0f}</b></td><td>{status_pill(c['health_status'])}</td><td>{money(c.get('mcap'), cur)}</td>"
            f"<td>{pct(rg)}</td><td>{og}</td><td>{num(m.get('mcap_to_op'))}배</td><td>{num(m.get('peg'), '{:.2f}')}</td>"
            f"<td>{pct(m.get('roe_last'), False)}</td><td>{num(m.get('debt_ratio_pct'), '{:.0f}')}%</td>"
            f"<td>{'-' if m.get('drawdown_3y') is None else f'-{m['drawdown_3y'] * 100:.0f}%'}</td><td>{pct(m.get('ret_1y'))}</td></tr>")
    return f'<div class="tbl"><table>{head}{"".join(rows)}</table></div>'


def details(cands):
    out = []
    for c in cands:
        gates = "".join(
            f"<tr><td class=l>{esc(g['name'])}</td><td class=l>{'<span class=ok>통과</span>' if g['ok'] is True else ('<span class=no>미달</span>' if g['ok'] is False else '<span class=pv>미확인</span>')}</td><td class=l>{esc(g['desc'])}</td></tr>"
            for g in c["gates"])
        out.append(
            f"<details><summary>{esc(c['name'])} <span class=sub>{esc(c['ticker'])} · {esc(c.get('sector') or '')} · 점수 {c['score']:.0f}"
            f"{' · 관심 밖(분석 적음)' if c.get('uncovered') else ''}{' · 경기순환 업종' if c.get('cyclical') else ''}</span></summary>"
            f"<div class=grid><div><b>선정 이유</b><ul>{''.join(f'<li>{esc(r)}</li>' for r in c['reasons'])}</ul></div>"
            f"<div><b>주의할 점</b><ul>{''.join(f'<li>{esc(r)}</li>' for r in c['risks']) or '<li>특이사항 없음</li>'}</ul></div></div>"
            f"<b>재무 관문</b><table class=gates>{gates}</table>"
            f"<div class=sub>재무 기준: 최근 연간 {esc(c.get('fin_period'))} · 최근 분기 {esc(c.get('recent_period'))} · 주가 {esc(c.get('price_date'))}</div>"
            f"</details>")
    return "".join(out)


def funnel(result):
    mks = [mk for mk in ("kr", "us") if result.get("funnel", {}).get(mk)]
    if not mks:
        return ""
    head = "<tr><th class=l>단계</th>" + "".join(f"<th>{MK_NAME[mk]}</th>" for mk in mks) + "</tr>"
    body = []
    for key, label in FUNNEL_LABEL:
        if not any(key in result["funnel"][mk] for mk in mks):
            continue
        body.append(f"<tr><td class=l>{label}</td>" + "".join(
            f"<td>{result['funnel'][mk].get(key, '-'):,}</td>" if isinstance(result['funnel'][mk].get(key), int)
            else f"<td>{esc(result['funnel'][mk].get(key, '-'))}</td>" for mk in mks) + "</tr>")
    return f'<div class="tbl"><table class=funnel>{head}{"".join(body)}</table></div>'


def criteria_box(cr):
    return f"""<div class="card"><b>재무 건전성 관문(하나라도 미달이면 제외)</b>
<ul><li>부채비율 ≤ {cr['MAX_DEBT_RATIO_PCT']}%</li>
<li>단기 지급능력: 당좌비율 ≥ {cr['KR_MIN_QUICK_RATIO_PCT']}% 또는 유동비율 ≥ {cr['MIN_CURRENT_RATIO_ALT']}배(미국 유동비율 ≥ {cr['US_MIN_CURRENT_RATIO']}배)</li>
<li>최근 연간·최근 4분기 영업흑자, 최근 3년 중 영업적자 ≤ {cr['MAX_LOSS_YEARS_IN_3']}년</li>
<li>최근 연간 영업현금흐름 흑자</li><li>이자 부담: 순현금 또는 이자보상배율 ≥ {cr['MIN_INTEREST_COVERAGE']:.0f}배</li>
<li>1년 주식수 증가 ≤ {cr['MAX_SHARE_GROWTH'] * 100:.0f}% (희석 차단)</li><li>피오트로스키 F-점수 ≥ {cr['MIN_FSCORE']}/9</li></ul>
<span class=sub>'잠정'은 미달 항목은 없지만 일부 항목(주로 한국의 현금흐름·이자비용)을 데이터로 확인하지 못한 경우입니다.</span>
<p style="margin:10px 0 0"><b>그 밖의 규칙</b></p>
<ul><li>금융업(은행·증권·보험·카드·창투 등)은 부채비율·영업이익 잣대가 맞지 않아 제외{', 한국의 외국기업(코드 9로 시작)도 제외' if cr.get('KR_EXCLUDE_FOREIGN') else ''}</li>
<li>{'경기순환 업종(광업·석유가스·정유·철강/비철·해운)은 A에서 제외 — 업황 정점에서 이익이 가장 크고 PER이 가장 낮아 보이는 함정 방지. B에는 남기되 주의 문구를 붙임' if cr.get('A_EXCLUDE_CYCLICAL') else '경기순환 업종도 포함'}</li>
<li>각 목록은 점수순 상위 {cr.get('TOP_N_PER_TRACK', 15)}개{f", 한 업종은 최대 {cr['MAX_PER_SECTOR']}개" if cr.get('MAX_PER_SECTOR') else ''} (전체 순위는 evaluated CSV)</li></ul></div>"""


def write(result, path):
    cr = result.get("criteria") or {}
    parts = [f"<!DOCTYPE html><html lang=ko><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
             f"<title>숨은 우량주 발굴 리포트</title><style>{CSS}</style></head><body><div class=wrap>",
             "<h1>숨은 우량주 발굴 리포트</h1>",
             f"<div class=sub>생성 {esc(kst(result.get('generated_at')))} · 매수스카우터 확장 실험 {esc(result.get('version'))}</div>",
             "<div class='card notice'>규칙 기반으로 걸러낸 <b>조사 후보</b>이며 투자 권유가 아닙니다. 재무 데이터는 공시·제공처 기준이라 지연·오류가 있을 수 있고, "
             "주식 투자는 원금 손실이 날 수 있습니다. 매수 전 사업보고서와 최근 공시를 직접 확인하세요.</div>",
             "<h2>걸러진 과정</h2>", funnel(result), criteria_box(cr) if cr else ""]
    for mk in ("kr", "us"):
        res = result.get(mk)
        if not res:
            continue
        parts.append(f"<h2>{MK_NAME[mk]}</h2>")
        for t in ("A", "B"):
            title, desc = TRACK[t]
            n_all = (result.get(mk + "_all_counts") or {}).get(t)
            parts.append(f"<h3>{title}</h3><div class=sub>{desc}" + (f" · 조건 충족 {n_all}종목 중 상위 {len(res[t])}" if n_all is not None else "") + "</div>")
            parts.append(table(res[t], t))
            parts.append(details(res[t]))
    parts.append("</div></body></html>")
    Path(path).write_text("".join(parts), encoding="utf-8")


if __name__ == "__main__":
    src = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).parent / "out" / "gems.json")
    write(json.loads(src.read_text(encoding="utf-8")), src.with_name("report.html"))
    print("ok")
