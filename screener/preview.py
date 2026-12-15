# -*- coding: utf-8 -*-
"""앱 '발굴' 탭 미리보기 — gems.json 을 앱과 같은 어두운 테마·모바일 폭으로 보여 준다(단일 HTML, 데이터 내장).

문구 원칙(활성화 계획의 규제 경계를 따른다): '추천·매수' 대신 '조건 충족', 성과(수익률·적중률·백테스트) 표시 없음,
  종목의 사실 지표에도 '수익률'이라는 말을 쓰지 않음, 원금 손실 고지. 검사: screener/copy_guard.py
  python -m screener.preview  → screener/out/app_preview.html
"""
import json
import sys
from pathlib import Path

TEMPLATE = r"""<!DOCTYPE html><html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>발굴 탭 미리보기</title>
<style>
:root{--bg:#0b0d11;--bg-deep:#070809;--card:#13161c;--card-2:#191d24;--line:#262c36;--line-soft:#1b2028;
--text:#e9ebee;--muted:#8a909b;--faint:#5a606b;--gold:#d2a64e;--ok:#3ecf8e;--hot:#e3ad44;--blocked:#e2694e;
--up:#ec4d4d;--down:#4d82e6;--sans:"Pretendard Variable",Pretendard,-apple-system,BlinkMacSystemFont,"Apple SD Gothic Neo","Malgun Gothic",system-ui,sans-serif;
--mono:"SF Mono","JetBrains Mono",ui-monospace,Menlo,Consolas,monospace}
*{box-sizing:border-box}body{margin:0;background:var(--bg-deep);color:var(--text);font-family:var(--sans)}
.app{max-width:440px;margin:0 auto;min-height:100vh;background:var(--bg);border-left:1px solid var(--line-soft);border-right:1px solid var(--line-soft)}
.hd{padding:22px 20px 10px}.kicker{font-family:var(--mono);font-size:10.5px;letter-spacing:.16em;text-transform:uppercase;color:var(--gold);margin-bottom:9px}
h1{font-size:21px;margin:0;line-height:1.35}.date{font-family:var(--mono);font-size:11px;color:var(--faint);margin-top:8px}
.seg{display:flex;gap:4px;margin:14px 20px 0;padding:4px;background:var(--card);border:1px solid var(--line-soft);border-radius:12px}
.seg button{flex:1;padding:10px 0;border:0;border-radius:9px;background:transparent;color:var(--muted);font:600 14px var(--sans);cursor:pointer}
.seg button.on{background:var(--card-2);color:var(--text)}
.chips{display:flex;gap:8px;padding:12px 20px 4px}.chip{padding:8px 14px;border:1px solid var(--line);border-radius:9px;background:transparent;color:var(--muted);font:600 13px var(--sans);cursor:pointer}
.chip.on{border-color:rgba(210,166,78,.55);color:var(--gold)}
.desc{margin:6px 20px 8px;font-size:12.5px;color:var(--muted);line-height:1.5}
.card{margin:8px 14px;background:var(--card);border:1px solid var(--line-soft);border-radius:14px;padding:13px 14px;cursor:pointer}
.row{display:flex;align-items:center;gap:10px}
.nm{flex:1;min-width:0}.nm b{font-size:15.5px}.tk{font-family:var(--mono);font-size:11px;color:var(--faint);margin-left:6px}
.cnt{margin:0 20px 4px;font-family:var(--mono);font-size:11px;color:var(--faint)}
.line{margin:7px 0 0;font-size:13px;color:var(--muted)}.line .u{color:var(--up)}.line .d{color:var(--down)}
.tags{margin:7px 0 0;display:flex;gap:6px;flex-wrap:wrap}.tag{font-size:11px;padding:2px 7px;border-radius:6px;border:1px solid var(--line);color:var(--muted)}
.tag.ok{color:var(--ok);border-color:rgba(62,207,142,.35)}.tag.pv{color:var(--hot);border-color:rgba(227,173,68,.35)}
.tag.hid{color:var(--gold);border-color:rgba(210,166,78,.45)}
.more{display:none;margin:10px 0 2px;font-size:12.5px;line-height:1.55}.card.open .more{display:block}
.more h4{margin:8px 0 3px;font-size:11px;color:var(--faint);font-family:var(--mono);letter-spacing:.08em}
.more ul{margin:0;padding-left:16px}.gt{display:flex;gap:6px}.gt span:first-child{width:86px;color:var(--faint)}
.empty{margin:30px 20px;color:var(--faint);font-size:13px;text-align:center}
.foot{margin:18px 20px 40px;font-size:11.5px;color:var(--faint);line-height:1.6;border-top:1px solid var(--line-soft);padding-top:12px}
</style></head><body><div class="app">
<div class="hd"><div class="kicker">발굴 · 실험</div><h1>시총 상위 50 밖에서<br>재무가 튼튼한 회사</h1><div class="date" id="date"></div></div>
<div class="seg"><button data-m="kr" class="on">🇰🇷 한국</button><button data-m="us">🇺🇸 미국</button></div>
<div class="chips"><button class="chip on" data-t="A">성장 중인데 덜 알려짐</button><button class="chip" data-t="B">우량한데 많이 빠짐</button></div>
<div class="desc" id="desc"></div><div class="cnt" id="cnt"></div><div id="list"></div>
<div class="foot">재무 관문 7개(부채비율·지급능력·영업흑자·현금흐름·이자부담·희석·F-점수)를 통과한 종목 중 정해진 규칙의 조건을 충족한 목록입니다. 순위가 아니라 이름순입니다. '관심 밖'은 증권사 분석이 없거나(한국) 애널리스트가 2명 이하인(미국) 종목입니다. 투자 권유가 아니며, 주식 투자는 원금 손실이 날 수 있습니다. 재무 수치는 공시·제공처 기준이라 지연될 수 있습니다.</div>
</div>
<script>
const D = __DATA__;
const DESC = {A:"매출·영업이익이 빠르게 늘고 있는데 이익 대비 주가가 아직 높지 않은 중소형 회사",
              B:"3년 연속 흑자에 수익성이 좋던 회사가 3년 고점보다 35% 넘게 빠졌지만 이익은 유지되는 경우"};
let M="kr", T="A";
const pct=v=>v==null?"-":(v>=3?"+300%↑":(v>=0?"+":"")+(v*100).toFixed(0)+"%");
const cls=v=>v==null?"":(v>=0?"u":"d");
const money=(v,c)=>v==null?"-":(c==="KRW"?(v>=1e12?(v/1e12).toFixed(1)+"조":Math.round(v/1e8).toLocaleString()+"억"):(v>=1e9?"$"+(v/1e9).toFixed(1)+"B":"$"+Math.round(v/1e6)+"M"));
function esc(s){return String(s??"").replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]))}
function card(c){
  const m=c.metrics, cur=c.currency;
  let line;
  if(T==="A"){const rg=m.rev_g??m.rev_g_fy;line=`매출 <span class="${cls(rg)}">${pct(rg)}</span> · 영업이익 <span class="${cls(m.op_g)}">${m.op_turnaround?"흑자전환":pct(m.op_g)}</span> · 시총/영업이익 ${m.mcap_to_op?m.mcap_to_op.toFixed(1):"-"}배`;}
  else{line=`3년 고점 대비 <span class="d">-${(m.drawdown_3y*100).toFixed(0)}%</span> · 평균 ROE ${(m.roe_avg3*100).toFixed(0)}% · 시총/영업이익 ${m.mcap_to_op?m.mcap_to_op.toFixed(1):"-"}배`;}
  const okN=c.gates.filter(g=>g.ok===true).length, n=c.gates.length;
  const hl=c.health_status==="pass"?`<span class="tag ok">재무 ${okN}/${n} 확인</span>`:`<span class="tag pv">재무 ${okN}/${n} 확인 · 일부 미확인</span>`;
  const gates=c.gates.map(g=>`<div class="gt"><span>${esc(g.name)}</span><span>${g.ok===true?"✓":g.ok===false?"✗":"?"} ${esc(g.desc)}</span></div>`).join("");
  return `<div class="card" onclick="this.classList.toggle('open')"><div class="row">
  <span class="nm"><b>${esc(c.name)}</b><span class="tk">${esc(c.code||c.ticker)}</span></span></div>
  <div class="line">${line}</div><div class="tags">${hl}${c.uncovered?'<span class="tag hid">관심 밖</span>':''}<span class="tag">시총 ${money(c.mcap,cur)}</span>${c.sector?`<span class="tag">${esc(c.sector).slice(0,22)}</span>`:""}</div>
  <div class="more"><h4>조건 충족 근거</h4><ul>${c.reasons.map(r=>`<li>${esc(r)}</li>`).join("")}</ul>
  <h4>확인할 점</h4><ul>${(c.risks.length?c.risks:["특이사항 없음"]).map(r=>`<li>${esc(r)}</li>`).join("")}</ul>
  <h4>재무 관문</h4>${gates}</div></div>`;
}
function render(){
  document.querySelectorAll(".seg button").forEach(b=>b.classList.toggle("on",b.dataset.m===M));
  document.querySelectorAll(".chip").forEach(b=>b.classList.toggle("on",b.dataset.t===T));
  document.getElementById("desc").textContent=DESC[T];
  const lst=((D[M]||{})[T])||[];
  document.getElementById("cnt").textContent=lst.length?`조건 충족 ${lst.length}개 · 이름순(순위 아님)`:"";
  document.getElementById("list").innerHTML=lst.length?lst.map(c=>card(c)).join(""):'<div class="empty">지금은 조건을 모두 충족한 종목이 없습니다.</div>';
}
const kst = D.generated_at ? new Date(D.generated_at).toLocaleDateString("ko-KR", {timeZone: "Asia/Seoul", year: "numeric", month: "long", day: "numeric"}) : "";
document.getElementById("date").textContent = "기준 " + kst + " · 주 1회 갱신";
document.querySelectorAll(".seg button").forEach(b=>b.onclick=()=>{M=b.dataset.m;render();});
document.querySelectorAll(".chip").forEach(b=>b.onclick=()=>{T=b.dataset.t;render();});
render();
</script></body></html>"""


def write(result, path):
    slim = {"generated_at": result.get("generated_at"), "kr": result.get("kr"), "us": result.get("us")}
    data = json.dumps(slim, ensure_ascii=False).replace("</", "<\\/")
    Path(path).write_text(TEMPLATE.replace("__DATA__", data), encoding="utf-8")


if __name__ == "__main__":
    src = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).parent / "out" / "gems.json")
    write(json.loads(src.read_text(encoding="utf-8")), src.with_name("app_preview.html"))
    print("ok")
