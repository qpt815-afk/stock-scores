# -*- coding: utf-8 -*-
"""한·미 시점 백테스트 공통: 수익률 계산, 행 저장·재집계, 집단별 집계, 마크다운 보고서.

시장별 모듈(backtest_us, backtest_kr)은 '기준일마다 종목 행을 만드는 일'만 하고,
집계는 SPEC(비교 지수·문구·경기순환 판정)을 넘겨 여기서 한다.
"""
import csv
import datetime as dt
import json
import statistics
import time
from pathlib import Path

from . import config as C
from . import prices
from .run import log

OUT = Path(__file__).resolve().parent / "out"
DATES = [dt.date(y, m, d) for y, m, d in [
    (2019, 4, 30), (2019, 10, 31), (2020, 4, 30), (2020, 10, 30), (2021, 4, 30), (2021, 10, 29),
    (2022, 4, 29), (2022, 10, 31), (2023, 4, 28), (2023, 10, 31), (2024, 4, 30), (2024, 10, 31),
    (2025, 4, 30), (2025, 10, 31)]]
TOP_N = 15
TOP_EXCLUDED = 50          # 시총 상위 50 은 앱이 이미 보는 종목이라 제외
GROUPS = ("ALL", "HEALTH", "HEALTH_FAIL", "A", "A_TOP", "A_CYC", "B", "B_TOP")
FEATS = ("rev_g", "op_g", "op_turnaround", "mcap_to_op", "peg", "roe_avg3", "drawdown_3y", "op_keep",
         "ret_1y", "ret_6m", "above_ma200", "from_lo60", "ma20_rising", "q_op_g", "fcf_yield", "op_margin_ttm")


def fwd_return(hist, d, days):
    """d(이전 마지막 거래일, 7일 이내) → d+days(이후 첫 거래일, 7일 이내) 수정주가 수익률."""
    start = None
    for row in hist:
        if row[0] <= d:
            start = row
        else:
            break
    if not start or (d - start[0]).days > 7:
        return None
    end = prices.price_on_or_after(hist, d + dt.timedelta(days=days))
    if not end:
        return None
    return end[1] / start[1] - 1


def eval_row(ev, f, extra_fields):
    """evaluate() 결과 → 행(공통 칸). extra_fields 에는 시장별 칸(티커·시총·업종·경기순환·수익률)을 넣는다."""
    h, m = ev["health"], ev["metrics"]
    a_raw = bool(ev["A"] and ev["A"]["ok"])
    cyc = bool(extra_fields.get("cyc"))
    row = {**extra_fields,
           "health": h["status"], "fails": "|".join(n for n, ok, _ in h["gates"] if ok is False),
           "A_raw": a_raw, "A": a_raw and not (C.A_EXCLUDE_CYCLICAL and cyc),
           "A_score": ev["A"]["score"] if ev["A"] else None,
           "B": bool(ev["B"] and ev["B"]["ok"]), "B_score": ev["B"]["score"] if ev["B"] else None}
    for k in FEATS:
        v = m.get(k)
        row[k] = round(v, 4) if isinstance(v, float) else v
    bs = f.get("bs") or {}
    row["debt_ratio_pct"] = bs.get("debt_ratio_pct")
    row["current_ratio"] = bs.get("current_ratio")
    row["fscore"] = h.get("fscore")
    return row


def summarize(vals, bench):
    vals = [v for v in vals if v is not None]
    if not vals:
        return None
    s = {"n": len(vals), "mean": statistics.mean(vals), "median": statistics.median(vals),
         "p_double": sum(v >= 1.0 for v in vals) / len(vals),
         "p_up50": sum(v >= 0.5 for v in vals) / len(vals),
         "p_down30": sum(v <= -0.3 for v in vals) / len(vals)}
    if bench is not None:
        s["beat_spy"] = sum(v > bench for v in vals) / len(vals)
        s["excess_mean"] = s["mean"] - bench
    return s


def load_rows(prefix):
    """{prefix}_rows.csv → 행 목록(재집계용)."""
    out = []
    with open(OUT / f"{prefix}_rows.csv", encoding="utf-8-sig") as fh:
        for r in csv.DictReader(fh):
            for k in ("mcap", "A_score", "B_score", "r12", "r24"):
                r[k] = float(r[k]) if r.get(k) not in (None, "") else None
            for k in ("A_raw", "B"):
                r[k] = r.get(k) == "True"
            out.append(r)
    return out


def load_meta(prefix):
    p = OUT / f"{prefix}_meta.json"
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8"))
    p = OUT / f"{prefix}.json"
    return (json.loads(p.read_text(encoding="utf-8")).get("meta") or {}) if p.exists() else {}


def aggregate(rows, meta, spec):
    """spec: prefix, title, bench[(티커, 이름)](첫째가 초과수익 기준), bench_short, universe_label,
    cyclical(row)->bool, meta_lines(meta)->[str], limits[str]"""
    t0 = time.time()
    for r in rows:   # 경기순환 판정은 지금의 업종 목록·설정으로 다시 한다(재집계 때 규칙이 바뀌었을 수 있음)
        r["cyc"] = spec["cyclical"](r)
        r["A"] = bool(r["A_raw"]) and not (C.A_EXCLUDE_CYCLICAL and r["cyc"])
    bkeys = [b for b, _ in spec["bench"]]
    main_b = bkeys[0]
    bench = {}
    for b in bkeys:
        h, _ = prices.fetch_full(b)
        bench[b] = {d.isoformat(): {"r12": fwd_return(h, d, 365), "r24": fwd_return(h, d, 730)} for d in DATES}

    by_date = {}
    for r in rows:
        by_date.setdefault(r["date"], []).append(r)
    per_date, picks = [], {}
    pooled = {g: {"r12": [], "r24": []} for g in GROUPS}
    for d in sorted(by_date):
        lst = sorted(by_date[d], key=lambda r: -r["mcap"])[TOP_EXCLUDED:]
        groups = {
            "ALL": lst,
            "HEALTH": [r for r in lst if r["health"] in ("pass", "provisional")],
            "HEALTH_FAIL": [r for r in lst if r["health"] == "fail"],
            "A": [r for r in lst if r["A"]],
            "A_CYC": [r for r in lst if r["A_raw"] and r["cyc"]],
            "B": [r for r in lst if r["B"]],
        }
        groups["A_TOP"] = sorted(groups["A"], key=lambda r: -(r["A_score"] or 0))[:TOP_N]
        groups["B_TOP"] = sorted(groups["B"], key=lambda r: -(r["B_score"] or 0))[:TOP_N]
        rec = {"date": d, "bench": {b: bench[b][d] for b in bkeys}}
        for g, members in groups.items():
            for k in ("r12", "r24"):
                vals = [m[k] for m in members]
                rec[f"{g}_{k}"] = summarize(vals, bench[main_b][d][k])
                pooled[g][k].extend((v, bench[main_b][d][k]) for v in vals if v is not None)
        per_date.append(rec)
        picks[d] = {g: [{"ticker": m["ticker"], "name": m["name"], "score": m[f"{g[0]}_score"],
                         "mcap": round(m["mcap"]), "r12": m["r12"], "r24": m["r24"]} for m in groups[g]]
                    for g in ("A_TOP", "B_TOP")}

    overall = {}
    for g, d_ in pooled.items():
        overall[g] = {}
        for k, pairs in d_.items():
            if not pairs:
                continue
            vals = [v for v, _ in pairs]
            overall[g][k] = {"n": len(vals), "mean": statistics.mean(vals), "median": statistics.median(vals),
                             "beat_spy": sum(v > b for v, b in pairs if b is not None) / len(pairs),
                             "p_double": sum(v >= 1.0 for v in vals) / len(vals),
                             "p_down30": sum(v <= -0.3 for v in vals) / len(vals)}
        # 기준일별 평균의 평균(날짜 동일 가중) — 한 시점 쏠림 방지
        for k in ("r12", "r24"):
            means = [rec[f"{g}_{k}"]["mean"] for rec in per_date if rec.get(f"{g}_{k}")]
            ex = [rec[f"{g}_{k}"]["excess_mean"] for rec in per_date if rec.get(f"{g}_{k}") and rec[f"{g}_{k}"].get("excess_mean") is not None]
            if means:
                overall[g].setdefault(k, {})["date_avg_mean"] = statistics.mean(means)
                overall[g][k]["date_avg_excess"] = statistics.mean(ex) if ex else None
                overall[g][k]["dates"] = len(means)
                # 기준일별 초과수익의 일관성: 기준 지수를 이긴 기준일 수, t값(평균 ÷ 표준오차). 24개월은 기간이 겹쳐 t가 과대평가됨
                overall[g][k]["dates_beat"] = sum(1 for e in ex if e > 0)
                overall[g][k]["dates_with_excess"] = len(ex)
                if len(ex) >= 3 and statistics.stdev(ex) > 0:
                    overall[g][k]["t_excess"] = statistics.mean(ex) / (statistics.stdev(ex) / len(ex) ** 0.5)
                # 같은 기준일 전체 유니버스 평균 대비 — 같은 종목군·같은 생존 편향이라 가장 공정한 비교
                eu = [rec[f"{g}_{k}"]["mean"] - rec[f"ALL_{k}"]["mean"] for rec in per_date
                      if rec.get(f"{g}_{k}") and rec.get(f"ALL_{k}")]
                if eu and g != "ALL":
                    overall[g][k]["date_avg_excess_univ"] = statistics.mean(eu)
                    overall[g][k]["dates_beat_univ"] = sum(1 for e in eu if e > 0)
                    overall[g][k]["dates_with_univ"] = len(eu)
                    if len(eu) >= 3 and statistics.stdev(eu) > 0:
                        overall[g][k]["t_univ"] = statistics.mean(eu) / (statistics.stdev(eu) / len(eu) ** 0.5)
    for b in bkeys:
        overall[b] = {k: {"date_avg_mean": statistics.mean([bench[b][d.isoformat()][k] for d in DATES
                                                            if bench[b][d.isoformat()][k] is not None])}
                      for k in ("r12", "r24")}
    meta = {**meta, "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            "rows": len(rows), "dates": [d.isoformat() for d in DATES],
            "cyclical_excluded_from_A": C.A_EXCLUDE_CYCLICAL}
    result = {"meta": meta, "overall": overall, "per_date": per_date, "picks": picks}
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"{spec['prefix']}.json").write_text(json.dumps(result, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    (OUT / f"{spec['prefix']}.md").write_text(to_markdown(result, spec), encoding="utf-8")
    log(f"[BT] 집계 완료 {time.time() - t0:.0f}s → {OUT / (spec['prefix'] + '.md')}")
    return result


def _p(v):
    return "-" if v is None else f"{v * 100:+.1f}%"


def _share(v):
    """비율(종목 중 몇 %)은 부호 없이."""
    return "-" if v is None else f"{v * 100:.1f}%"


def to_markdown(res, spec):
    o, meta = res["overall"], res["meta"]
    bs = spec["bench_short"]
    bkeys = [b for b, _ in spec["bench"]]
    names = {"ALL": spec["universe_label"], "HEALTH": "재무 관문 통과",
             "HEALTH_FAIL": "재무 관문 탈락(비교용)", "A": "A 숨은 성장 전체",
             "A_TOP": f"A 상위 {TOP_N}", "A_CYC": "(참고) A 조건 충족한 경기순환주 — 제외됨",
             "B": "B 일시적 저평가 전체", "B_TOP": f"B 상위 {TOP_N}", **dict(spec["bench"])}
    lines = [f"# {spec['title']}", "",
             f"- 생성 {meta['generated_at']} · 기준일 {len(meta['dates'])}회({meta['dates'][0]} ~ {meta['dates'][-1]}, 6개월 간격)",
             *spec["meta_lines"](meta),
             "", "## 기준일 평균 수익률(각 기준일 평균을 다시 평균)", "",
             f"| 집단 | 12개월 | vs {bs} | {bs} 이긴 기준일 | t | vs 유니버스 | 유니버스 이긴 기준일 | t | 24개월 | vs {bs} | vs 유니버스 |",
             "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]

    def beat(x, key="dates_beat", n="dates_with_excess"):
        return f"{x[key]}/{x[n]}" if x.get(n) else "-"

    def tv(t):
        return "-" if t is None else f"{t:.1f}"

    for g in GROUPS + tuple(bkeys):
        x = o.get(g) or {}
        r12, r24 = x.get("r12") or {}, x.get("r24") or {}
        lines.append(f"| {names[g]} | {_p(r12.get('date_avg_mean'))} | {_p(r12.get('date_avg_excess'))} | {beat(r12)} | "
                     f"{tv(r12.get('t_excess'))} | {_p(r12.get('date_avg_excess_univ'))} | "
                     f"{beat(r12, 'dates_beat_univ', 'dates_with_univ')} | {tv(r12.get('t_univ'))} | "
                     f"{_p(r24.get('date_avg_mean'))} | {_p(r24.get('date_avg_excess'))} | {_p(r24.get('date_avg_excess_univ'))} |")
    lines += ["", "t: 기준일별 초과수익 평균 ÷ 표준오차. 대략 2 이상이면 우연으로 보기 어렵고, 1 안팎이면 우연과 구분이 안 된다. "
              "'vs 유니버스'는 같은 기준일 전체 유니버스 평균과의 차이(같은 종목군·같은 생존 편향이라 가장 공정한 비교). "
              "24개월은 기간이 겹쳐 기준일끼리 독립이 아니다."]
    lines += ["", "## 종목 단위(모든 기준일 합산)", "",
              f"| 집단 | 표본(12M) | 중앙값 12M | {bs} 이긴 비율 | 2배 이상 | -30% 이하 | 표본(24M) | 중앙값 24M | 2배 이상(24M) |",
              "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for g in GROUPS:
        r12, r24 = (o.get(g) or {}).get("r12") or {}, (o.get(g) or {}).get("r24") or {}
        lines.append(f"| {names[g]} | {r12.get('n', 0):,} | {_p(r12.get('median'))} | {_share(r12.get('beat_spy'))} | "
                     f"{_share(r12.get('p_double'))} | {_share(r12.get('p_down30'))} | {r24.get('n', 0):,} | {_p(r24.get('median'))} | {_share(r24.get('p_double'))} |")
    lines += ["", "## 기준일별(12개월)", "", f"| 기준일 | {bs} | 전체 | 재무통과 | A 상위 | B 상위 | A 수 | B 수 |",
              "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for rec in res["per_date"]:
        def mm(g):
            s = rec.get(f"{g}_r12")
            return _p(s["mean"]) if s else "-"

        def nn(g):
            s = rec.get(f"{g}_r12")
            return s["n"] if s else 0
        lines.append(f"| {rec['date']} | {_p(rec['bench'][bkeys[0]]['r12'])} | {mm('ALL')} | {mm('HEALTH')} | {mm('A_TOP')} | {mm('B_TOP')} | {nn('A')} | {nn('B')} |")
    lines += ["", "## 한계", "", *[f"- {x}" for x in spec["limits"]]]
    return "\n".join(lines) + "\n"
