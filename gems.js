/* ============================================================
   gems.js — '발굴' 탭: 숨은 우량주 발굴 목록 (2026-12-15)
   웹 정본은 저장소 루트의 이 파일이다. 앱(www/gems.js)은 capacitor-app/scripts/make-app-html.js 가 복사한다.
   데이터: gems.json — screener/ 가 주 1회 만들어 main 에 커밋한다(.github/workflows/gems-weekly.yml).
   보여 주는 원칙(screener/README.md):
   - 순위·점수 없이, 조건을 모두 통과한 종목 전체를 이름순으로 보여 준다(정렬은 시총 같은 사실 항목만).
   - 성과(수익률·적중률)는 싣지 않는다. 문구는 screener/copy_guard.py 의 금칙어를 피한다.
   - '투자 권유 아님 · 원금 손실 가능'을 함께 보여 준다.
   매수 타이밍 점수(2026-12-16): gems_timing.json — 점수 탭과 같은 엔진으로 발굴 종목을 계산한다. 점수 갱신(하루 약 4회)과
   주간 발굴이 끝날 때마다 돈다(gems_timing.py, .github/workflows/gems-timing.yml). 카드마다 붙여 보여 줄 뿐 목록의 순서는 바꾸지 않고,
   파일이 없거나 받지 못해도 목록은 그대로 보여 준다.
   차트(2026-12-16): 카드를 펼치면 점수 탭과 같은 차트(index.html 의 CandleChart → window.MSChart)를 gems_candles.json
   (같은 워크플로가 점수를 매기며 받은 일봉)으로 그린다. 앱 밖의 다른 사이트로 내보내는 링크는 두지 않는다.
   index.html 은 window.MSGems.Tab(탭 내용)과 window.MSGems.Icon(탭 아이콘)만 쓴다.
   ============================================================ */
(function () {
  "use strict";
  if (!window.React) return;
  var h = React.createElement, useState = React.useState, useEffect = React.useEffect;

  // 같은 폴더의 gems.json 은 로컬 미리보기(http://localhost:8765 처럼 포트가 붙은 개발 서버)에서만 읽는다.
  // 안드로이드 앱(Capacitor)도 https://localhost(포트 없음)로 열리지만 gems.json 을 담지 않으므로 항상 원격 주소를 쓴다
  // (2026-12-15 에뮬레이터에서 '준비 중'만 뜨던 문제).
  function gemsUrl(loc, isNative) {
    var dev = !isNative && /^(localhost|127\.0\.0\.1)$/.test(loc.hostname) && !!loc.port;
    return dev ? "gems.json" : "https://raw.githubusercontent.com/qpt815-afk/stock-scores/main/gems.json";
  }
  var NATIVE = !!(window.Capacitor && typeof window.Capacitor.isNativePlatform === "function" && window.Capacitor.isNativePlatform());
  var GEMS_URL = gemsUrl(location, NATIVE);
  var TIMING_URL = GEMS_URL.replace(/gems\.json$/, "gems_timing.json");
  var CANDLES_URL = GEMS_URL.replace(/gems\.json$/, "gems_candles.json");
  var TTL = 10 * 60 * 1000;          // 탭을 오갈 때는 10분 동안 다시 받지 않는다(새로고침 버튼은 바로 받음)
  var store = { data: null, timing: null, candles: null, candlesP: null, at: 0, nonce: 0, track: "A", sort: "name" };

  function getJson(url) {
    return fetch(url + "?t=" + Date.now()).then(function (r) {
      if (r.status === 404) return null;
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    });
  }
  function fetchGems(force) {
    if (!force && store.data && Date.now() - store.at < TTL) return Promise.resolve(store.data);
    var timing = getJson(TIMING_URL).catch(function () { return null; });   // 타이밍 점수는 없어도 목록은 보여 준다
    return Promise.all([getJson(GEMS_URL), timing]).then(function (r) {
      var d = r[0];
      if (d) { store.data = d; store.timing = r[1]; store.at = Date.now(); store.candles = null; store.candlesP = null; }
      return d;
    });
  }
  function fetchCandles() {          // 차트(일봉)는 카드를 처음 펼칠 때 한 번 받는다. 실패하면 다음에 펼칠 때 다시 받는다
    if (!store.candlesP) {
      var gen = store.at;              // 받는 사이 새로고침으로 목록이 바뀌면, 늦게 온 이전 차트는 버린다
      store.candlesP = getJson(CANDLES_URL).then(function (d) {
        var cs = (d && d.stocks) || {};
        if (store.at === gen) store.candles = cs;
        return cs;
      }, function () { if (store.at === gen) store.candlesP = null; return {}; });
    }
    return store.candlesP;
  }

  /* ── 표기 ─────────────────────────────────────────────── */
  function isNum(v) { return typeof v === "number" && isFinite(v); }
  function pct(v, signed) {
    if (!isNum(v)) return "-";
    var s = Math.round(v * 100);
    return (signed && s > 0 ? "+" : "") + s + "%";
  }
  function times(v) { return isNum(v) ? v.toFixed(1) + "배" : "-"; }
  function money(v, cur) {
    if (!isNum(v)) return "-";
    if (cur === "KRW") return v >= 1e12 ? (v / 1e12).toFixed(1) + "조원" : Math.round(v / 1e8).toLocaleString() + "억원";
    return v >= 1e9 ? "$" + (v / 1e9).toFixed(1) + "B" : "$" + Math.round(v / 1e6) + "M";
  }
  function price(v, cur) {
    if (!isNum(v)) return "-";
    return cur === "KRW" ? Math.round(v).toLocaleString() + "원" : "$" + v.toFixed(2);
  }
  function kst(iso) {                // "12/15 21:01" (한국 시각)
    var t = Date.parse(iso);
    if (!isFinite(t)) return iso || "-";
    var k = new Date(t + 9 * 3600 * 1000);
    var p = function (n) { return (n < 10 ? "0" : "") + n; };
    return (k.getUTCMonth() + 1) + "/" + k.getUTCDate() + " " + p(k.getUTCHours()) + ":" + p(k.getUTCMinutes());
  }

  function md(iso) {                 // "2026-12-16" → "12/16"
    var m = /^\d{4}-(\d{2})-(\d{2})/.exec(iso || "");
    return m ? (+m[1]) + "/" + (+m[2]) : "";
  }

  var TRACK = {
    A: { chip: "숨은 성장주", desc: "매출과 이익이 빠르게 늘고 있는데 아직 비싸지 않은 회사예요." },
    B: { chip: "일시적 저평가", desc: "몇 년 동안 돈을 잘 벌어 온 회사인데 최근 주가가 크게 내려간 경우예요." }
  };

  /* ── 매수 타이밍(점수 탭과 같은 엔진·같은 게이트 이름) ─────── */
  var GATE_COLOR = { ok: "#3ecf8e", hot: "#e3924e", below: "#6b7280", pending: "#5d626b", setup: "#5b8def",
    breakout_watch: "#d2a64e", watch: "#6b7280", risk: "#e2694e", exclude: "#5a606b" };   // index.html STATUS 와 같은 색
  var TYPE_NAME = { A: "추세추종형", B: "바닥회복형", C: "박스권형" };
  function timingTag(tm) {
    if (!tm) return null;
    if (tm.gate === "exclude") return { text: "타이밍 검토제외", gate: "exclude" };
    if (typeof tm.total !== "number") return { text: "타이밍 데이터대기", gate: "pending" };
    return { text: "타이밍 " + tm.total + "점 · " + (tm.label || "대기"), gate: tm.gate || "below" };
  }

  function crit(d) {
    var c = (d && d.criteria) || {};
    function v(k, def) { return c[k] !== undefined && c[k] !== null ? c[k] : def; }
    var chg = v("A_MAX_1Y_PRICE_CHG", v("A_MAX_1Y_RETURN", 2.0));
    return [
      ["재무 관문 7개(하나라도 못 넘으면 제외)",
        "부채비율 " + v("MAX_DEBT_RATIO_PCT", 100) + "% 이하 · 당좌비율 100% 이상 또는 유동비율 " + v("MIN_CURRENT_RATIO_ALT", 1.5) + "배 이상 · " +
        "영업이익 흑자(3년 중 적자 " + v("MAX_LOSS_YEARS_IN_3", 1) + "년 이하) · 영업현금흐름 흑자 · 순현금 또는 이자보상배율 " + v("MIN_INTEREST_COVERAGE", 5) + "배 이상 · " +
        "1년 주식 수 증가 " + Math.round(v("MAX_SHARE_GROWTH", 0.1) * 100) + "% 이하 · F-점수 " + v("MIN_FSCORE", 3) + "/9 이상"],
      ["숨은 성장주",
        "매출·영업이익 각각 " + Math.round(v("A_MIN_REV_GROWTH", 0.15) * 100) + "% 이상 증가 · 시총이 영업이익의 " + v("A_MAX_MCAP_TO_OP", 30) + "배 이하 · " +
        "PEG " + v("A_MAX_PEG", 1.5) + " 이하 · 1년 주가 변동 +" + Math.round(chg * 100) + "% 이하 · 시총 한국 " + Math.round(v("A_MAX_MCAP_KRW", 5e12) / 1e12) + "조원 · 미국 $" +
        Math.round(v("A_MAX_MCAP_USD", 1e10) / 1e9) + "B 이하 · 경기순환 업종 제외"],
      ["일시적 저평가",
        "3년 연속 영업흑자 · 3년 평균 ROE " + Math.round(v("B_MIN_AVG_ROE", 0.08) * 100) + "% 이상 · 3년 고점 대비 " + Math.round(v("B_MIN_DRAWDOWN", 0.35) * 100) + "% 이상 하락 · " +
        "최근 영업이익이 3년 평균의 " + Math.round(v("B_MIN_OP_KEEP", 0.5) * 100) + "% 이상 · 시총이 영업이익의 " + v("B_MAX_MCAP_TO_OP", 15) + "배 이하"],
      ["공통",
        "앱 점수 탭의 종목과 시총 상위 50 제외 · 시총 한국 " + v("KR_MIN_MCAP_EOK", 1000).toLocaleString() + "억원 · 미국 $" + Math.round(v("US_MIN_MCAP_USD", 3e8) / 1e6) + "M 이상 · " +
        "거래대금 하한 · 금융업 제외"],
      ["카드의 타이밍 점수",
        "점수 탭과 같은 계산이고, 점수 탭이 갱신될 때 함께 갱신돼요. 위 기준은 어떤 회사를 살펴볼지 고르는 것이고, " +
        "타이밍 점수는 지금 주가 흐름이 어떤지 보여 줘요. 목록 순서에는 쓰지 않아요."]
    ];
  }

  /* ── 스타일(앱의 색·글꼴 변수를 그대로 쓴다) ───────────── */
  var CSS =
    ".gm-intro{margin:2px 16px 12px;background:var(--card);border:1px solid var(--line-soft);border-radius:14px;padding:14px 16px;font-size:13px;line-height:1.65;color:var(--muted)}" +
    ".gm-intro b{color:var(--text);font-weight:600}" +
    ".gm-more{margin-top:8px;padding:0;border:0;background:transparent;color:var(--gold);font-family:inherit;font-size:12.5px;font-weight:600;cursor:pointer}" +
    ".gm-crit{margin-top:8px}.gm-crit div{margin-top:7px;font-size:12px;line-height:1.6}.gm-crit b{display:block;color:var(--text);font-size:12px}" +
    ".gm-chips{display:flex;gap:7px;padding:0 16px 8px}" +
    ".gm-chips .chip{flex:1}.gm-chips .chip span{font-family:var(--mono);font-weight:500;margin-left:5px;color:var(--faint)}" +
    ".gm-bar{display:flex;align-items:center;justify-content:space-between;margin:2px 20px 4px;font-size:12px;color:var(--faint)}" +
    ".gm-sort{display:flex;gap:2px}.gm-sort button{padding:4px 8px;border:0;border-radius:7px;background:transparent;color:var(--faint);font-family:inherit;font-size:12px;font-weight:600;cursor:pointer}" +
    ".gm-sort button.on{background:var(--card-2);color:var(--text)}" +
    ".gm-list{margin:0 16px}" +
    ".gm-row{padding:14px 4px;border-bottom:1px solid var(--line-soft);cursor:pointer;transition:background .12s}" +
    ".gm-row:active{background:var(--card-2)}" +
    ".gm-top{display:flex;align-items:baseline;gap:7px}" +
    ".gm-nm{font-size:15.5px;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;min-width:0}" +
    ".gm-tk{font-family:var(--mono);font-size:11px;color:var(--faint);flex-shrink:0}" +
    ".gm-cap{margin-left:auto;padding-left:8px;font-size:12.5px;color:var(--muted);flex-shrink:0}" +
    ".gm-sec{font-size:12px;color:var(--faint);margin-top:2px}" +
    ".gm-line{font-size:13px;color:#c4c9d2;margin-top:7px;line-height:1.5}" +
    ".gm-line small{color:var(--faint);font-size:11.5px}" +
    ".gm-tags{display:flex;flex-wrap:wrap;gap:6px;margin-top:8px}" +
    ".gm-tag{font-size:11px;font-weight:600;padding:3px 8px;border-radius:6px;border:1px solid var(--line);color:var(--muted)}" +
    ".gm-tag.ok{color:var(--ok);border-color:rgba(62,207,142,.3);background:rgba(62,207,142,.07)}" +
    ".gm-tag.warn{color:var(--hot);border-color:rgba(227,173,68,.3);background:rgba(227,173,68,.07)}" +
    ".gm-det{margin:10px 0 2px;padding:13px 15px;background:var(--card);border:1px solid var(--line-soft);border-radius:12px;font-size:13px;line-height:1.6;color:#c4c9d2;cursor:default}" +
    ".gm-h{font-family:var(--mono);font-size:10.5px;letter-spacing:.12em;color:var(--faint);margin:12px 0 4px}" +
    ".gm-h:first-child{margin-top:0}" +
    ".gm-det ul{margin:0;padding-left:18px}.gm-det li{margin:2px 0}" +
    ".gm-gate{display:flex;gap:8px;font-size:12.5px;padding:2px 0}" +
    ".gm-gate .mk{width:14px;flex-shrink:0;text-align:center}.gm-gate .mk.y{color:var(--ok)}.gm-gate .mk.q{color:var(--hot)}.gm-gate .mk.n{color:var(--blocked)}" +
    ".gm-gate .gn{color:var(--text);flex-shrink:0;min-width:86px}.gm-gate .gd{color:var(--muted)}" +
    ".gm-tm{font-size:13px;color:#c4c9d2}.gm-tm b{font-weight:600}" +
    ".gm-tmr{margin-top:2px;font-size:12.5px;color:var(--muted)}" +
    ".gm-tmm{margin-top:2px;font-size:11.5px;color:var(--faint)}" +
    ".gm-meta{margin-top:10px;font-size:11.5px;line-height:1.6;color:var(--faint)}" +
    ".gm-empty{margin:28px 20px;font-size:13px;line-height:1.65;color:var(--muted);text-align:center}";
  function ensureCss() {
    if (document.getElementById("gems-css")) return;
    var s = document.createElement("style");
    s.id = "gems-css";
    s.textContent = CSS;
    document.head.appendChild(s);
  }

  /* ── 탭 아이콘(앱의 Svg 아이콘과 같은 선 굵기) ─────────── */
  function Icon(p) {
    var size = (p && p.size) || 18;
    return h("svg", { width: size, height: size, viewBox: "0 0 24 24", fill: "none", stroke: "currentColor", strokeWidth: "2",
      strokeLinecap: "round", strokeLinejoin: "round", style: { display: "block" } },
      h("path", { d: "M6 3h12l4 6-10 12L2 9z" }),
      h("path", { d: "M11 3 8 9l4 12 4-12-3-6" }),
      h("path", { d: "M2 9h20" }));
  }

  /* ── 종목 한 줄 ───────────────────────────────────────── */
  function Row(p) {
    var c = p.c, m = c.metrics || {}, cur = c.currency, open = p.open;
    var line = c.track === "A"
      ? h("div", { className: "gm-line" },
          "매출 " + pct(m.rev_g, true) + " · 영업이익 " + (m.op_turnaround ? "흑자 전환" : pct(m.op_g, true)),
          m.recent_label ? h("small", null, " (" + m.recent_label + ", 전년 대비)") : null,
          h("br"), "시총이 영업이익의 " + times(m.mcap_to_op) + (isNum(m.peg) ? " · PEG " + m.peg.toFixed(2) : ""))
      : h("div", { className: "gm-line" },
          "3년 고점 대비 " + (isNum(m.drawdown_3y) ? "-" + pct(m.drawdown_3y) : "-") + " · 3년 평균 ROE " + pct(m.roe_avg3),
          h("br"), "시총이 영업이익의 " + times(m.mcap_to_op));
    var tags = [c.health_status === "pass" ? ["ok", "재무 관문 7개 통과"] : ["warn", "재무 일부 확인 중"]];
    if (c.cyclical) tags.push(["warn", "경기순환 업종"]);
    if (c.uncovered) tags.push(["", "증권사 분석 적음"]);
    var tm = p.tm, tt = timingTag(tm), col = tt ? (GATE_COLOR[tt.gate] || GATE_COLOR.below) : null;
    // 점수 탭의 차트(index.html). gems.js 가 먼저 실렸으므로 그릴 때 찾는다. 배포 직후 캐시된 옛 index.html(내보내기 줄 없음)이면
    // 그 파일의 전역 함수 CandleChart 를 쓴다 — 둘 다 없으면 차트 없이 나머지만 보여 준다.
    var Chart = (window.MSChart && window.MSChart.CandleChart) || (typeof window.CandleChart === "function" ? window.CandleChart : null);
    var mark = function (ok) { return ok === true ? ["y", "✓"] : ok === false ? ["n", "✕"] : ["q", "?"]; };
    return h("div", { className: "gm-row", onClick: p.toggle },
      h("div", { className: "gm-top" },
        h("span", { className: "gm-nm" }, c.name),
        h("span", { className: "gm-tk" }, c.market === "kr" ? (c.code || c.ticker) : c.ticker),
        h("span", { className: "gm-cap" }, money(c.mcap, cur))),
      c.sector ? h("div", { className: "gm-sec" }, c.sector) : null,
      line,
      h("div", { className: "gm-tags" }, tags.map(function (t) { return h("span", { key: t[1], className: "gm-tag " + t[0] }, t[1]); }),
        tt ? h("span", { className: "gm-tag", style: { color: col, borderColor: col + "59", background: col + "14" } }, tt.text) : null),
      open && h("div", { className: "gm-det", onClick: function (e) { e.stopPropagation(); } },
        Chart ? (p.chartWait ? h("div", { className: "muted", style: { padding: "12px 2px", fontSize: "12px" } }, "차트 불러오는 중…")
          : h(Chart, { ohlc: p.ohlc })) : null,
        (c.reasons || []).length ? h("div", { className: "gm-h" }, "고른 이유") : null,
        (c.reasons || []).length ? h("ul", null, c.reasons.map(function (s, i) { return h("li", { key: i }, s); })) : null,
        (c.risks || []).length ? h("div", { className: "gm-h" }, "주의할 점") : null,
        (c.risks || []).length ? h("ul", null, c.risks.map(function (s, i) { return h("li", { key: i }, s); })) : null,
        tt ? h("div", { className: "gm-h" }, "매수 타이밍") : null,
        tt ? h("div", { className: "gm-tm" },
          h("b", { style: { color: col } }, tt.text.replace(/^타이밍 /, "")),
          TYPE_NAME[tm.type] ? " · " + TYPE_NAME[tm.type] : null,
          tm.reason ? h("div", { className: "gm-tmr" }, tm.reason) : null,
          h("div", { className: "gm-tmm" }, "점수 탭과 같은 계산 · " + (p.tdate ? p.tdate + " 종가 기준" : "최근 종가 기준"))) : null,
        (c.gates || []).length ? h("div", { className: "gm-h" }, "재무 관문") : null,
        (c.gates || []).map(function (g) {
          var mk = mark(g.ok);
          return h("div", { key: g.name, className: "gm-gate" },
            h("span", { className: "mk " + mk[0] }, mk[1]), h("span", { className: "gn" }, g.name), h("span", { className: "gd" }, g.desc || ""));
        }),
        h("div", { className: "gm-meta" },
          "현재가 " + price(c.price, cur) + " · 시총 " + money(c.mcap, cur),
          h("br"), "재무 " + (c.fin_period || "-") + " · 최근 실적 " + (c.recent_period || "-") + " · 주가 " + (c.price_date || "-") + " 기준")));
  }

  /* ── 탭 내용 ──────────────────────────────────────────── */
  function Tab(p) {
    ensureCss();
    var market = p.market === "us" ? "us" : "kr";
    var nonce = p.nonce || 0;
    var fresh = store.data && Date.now() - store.at < TTL && nonce === store.nonce;
    var s1 = useState(fresh ? { st: "ok", d: store.data } : { st: "loading" }), res = s1[0], setRes = s1[1];
    var s2 = useState(store.track), track = s2[0], setTrack = s2[1];
    var s3 = useState(store.sort), sort = s3[0], setSort = s3[1];
    var s4 = useState(null), open = s4[0], setOpen = s4[1];
    var s5 = useState(false), more = s5[0], setMore = s5[1];
    var s6 = useState(store.candles), cand = s6[0], setCand = s6[1];
    function toggleRow(id) {
      var opening = open !== id;
      setOpen(opening ? id : null);
      if (opening && !store.candles) fetchCandles().then(function (cs) { setCand(cs); });
    }

    function go(force) {
      setRes({ st: "loading" });
      fetchGems(force).then(function (d) { setRes(d ? { st: "ok", d: d } : { st: "none" }); },
        function (e) { setRes({ st: "err", err: (e && e.message) || "불러오기 실패" }); });
    }
    useEffect(function () {
      var force = nonce !== store.nonce;
      store.nonce = nonce;
      if (force || res.st !== "ok") go(force);
    }, [nonce]);
    useEffect(function () { setOpen(null); }, [market, track]);

    if (res.st === "loading") {
      return h("div", { className: "center" }, h("div", { className: "spinner" }), h("div", { className: "muted" }, "발굴 목록 불러오는 중…"));
    }
    if (res.st === "none") {
      return h("div", { className: "center" }, h("div", { className: "muted" }, "발굴 목록을 준비하고 있어요.", h("br"), "매주 일요일 아침에 새로 만들어져요."));
    }
    if (res.st === "err") {
      return h("div", { className: "center" },
        h("div", { className: "muted" }, "발굴 목록을 불러오지 못했어요.", h("br"), h("b", { style: { color: "#a8adb6" } }, res.err)),
        h("button", { className: "retry", onClick: function () { go(true); } }, "다시 시도"));
    }

    var d = res.d, mk = d[market];
    var counts = { A: mk && mk.A ? mk.A.length : 0, B: mk && mk.B ? mk.B.length : 0 };
    var lst = mk && mk[track] ? mk[track].slice() : [];
    if (sort === "mcap") lst.sort(function (a, b) { return (b.mcap || 0) - (a.mcap || 0); });
    var gen = (d.generated_at_by_market && d.generated_at_by_market[market]) || d.generated_at;
    var notes = d.notes && d.notes.length ? d.notes : ["규칙 기반 선별 결과이며 투자 권유가 아닙니다. 원금 손실이 날 수 있습니다."];
    var timing = store.timing, tmap = (timing && timing[market]) || {};
    var tdate = timing && timing.trade_date ? md(timing.trade_date[market]) : "";

    return h("div", { className: "scroll", key: "g" + market },
      h("div", { className: "gm-intro" },
        "시총 상위 50 밖에서 ", h("b", null, "재무가 튼튼한 회사"), "만 규칙으로 골랐어요. 순위가 아니라 조건을 모두 통과한 종목 전체를 이름순으로 보여 줘요. ",
        h("b", null, "투자 권유가 아닌 조사 후보"), "예요.",
        h("div", null, h("button", { className: "gm-more", onClick: function () { setMore(!more); } }, more ? "기준 접기" : "고르는 기준 보기")),
        more && h("div", { className: "gm-crit" }, crit(d).map(function (x) { return h("div", { key: x[0] }, h("b", null, x[0]), x[1]); }))),
      h("div", { className: "gm-chips" }, ["A", "B"].map(function (t) {
        return h("button", { key: t, className: "chip" + (track === t ? " on" : ""), onClick: function () { store.track = t; setTrack(t); } },
          TRACK[t].chip, h("span", null, counts[t]));
      })),
      h("div", { className: "ctx" }, TRACK[track].desc),
      h("div", { className: "gm-bar" },
        h("span", null, "조건 충족 " + lst.length + "종목 · 순위 아님"),
        h("span", { className: "gm-sort" }, [["name", "이름순"], ["mcap", "시총순"]].map(function (o) {
          return h("button", { key: o[0], className: sort === o[0] ? "on" : "", onClick: function () { store.sort = o[0]; setSort(o[0]); } }, o[1]);
        }))),
      !mk ? h("div", { className: "gm-empty" }, "이 시장의 발굴 목록은 아직 없어요.")
        : lst.length === 0 ? h("div", { className: "gm-empty" }, "이번 주에는 이 조건을 모두 통과한 종목이 없어요.")
        : h("div", { className: "gm-list" }, lst.map(function (c) {
            var id = c.ticker + "-" + c.track;
            return h(Row, { key: id, c: c, tm: tmap[c.ticker], tdate: tdate, open: open === id,
              ohlc: cand ? cand[c.ticker] : null, chartWait: !cand, toggle: function () { toggleRow(id); } });
          })),
      h("div", { className: "foot" }, notes.map(function (n, i) { return h("div", { key: i }, n); }),
        h("div", null, "갱신 " + kst(gen) + " · 매주 일요일 아침 자동 갱신 · 실험 기능"),
        timing && timing.generated_at ? h("div", null, "타이밍 점수 갱신 " + kst(timing.generated_at) + " · 점수 탭과 같은 주기") : null));
  }

  window.MSGems = { Tab: Tab, Icon: Icon };
})();
