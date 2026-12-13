# -*- coding: utf-8 -*-
"""DART '재무정보 일괄다운로드' TXT → 회사별·기간별 재무 색인(한국 백테스트용).

- 사업보고서(4Q)·반기보고서(2Q)의 재무상태표(BS)·손익계산서(PL)·현금흐름표(CF) zip 을 읽는다.
- API 를 쓰지 않으므로 DART 일일 한도(운영 앱의 매일 갱신과 같은 키일 수 있음)를 쓰지 않는다.
- 표준 라이브러리만 쓴다. 내려받은 파일을 읽는 단계는 격리 모드로 돌린다. zip 은 디스크에 풀지 않는다.
- 계정 찾기는 dart_accounts(라이브 DART 보강과 같은 표·규칙)를 쓴다.

  python -I -c "import sys; sys.path.insert(0, r'<저장소>'); from screener import kr_dart_bulk as b; b.main(['--inspect'])"
  python -I -c "... b.main(['--build'])"     # → screener/.cache/dart_bulk_index.json.gz

색인 구조
  companies[종목코드] = {"name", "fye"(결산월), "market", "currency",
                        "R": {연도: {"fs": "CFS"|"OFS", "cur": {...}, "prev": {...}}},              # 사업보고서: 당기·전기
                        "H": {연도: {"fs", "cur": 반기 누적(재무상태표는 반기말), "prev": 전년 반기 누적,
                                     "cur3": 2분기 3개월, "prev3": 전년 2분기 3개월}}}
  각 열 = {revenue, op, gp, ni_total, ni_owner, eps, ocf, capex, assets, ca, cl, liabilities, equity,
           equity_owner, cash, sti, inventories, debt, interest, interest_src} 중 값이 있는 것만.
"""
import argparse
import codecs
import datetime as dt
import gzip
import io
import json
import re
import zipfile
from pathlib import Path

from .dart_accounts import IDS, NAMES, _debt, _eps, _interest, _pick, is_debt_name

ROOT = Path(__file__).resolve().parent
BULK_DIR = ROOT / ".cache" / "dart_bulk"
INDEX = ROOT / ".cache" / "dart_bulk_index.json.gz"
FILE_RE = re.compile(r"^(\d{4})_(4Q|2Q)_(BS|PL|CF)_\d+\.zip$")
FIELDS = ("revenue", "op", "gp", "ni_total", "ni_owner", "eps", "ocf", "capex", "assets", "ca", "cl",
          "liabilities", "equity", "equity_owner", "cash", "sti", "inventories", "capital")
WANT_IDS = {aid for ids in IDS.values() for aid in ids}
WANT_NAMES = {n.replace(" ", "") for ns in NAMES.values() for n in ns}
HEAD = {"재무제표종류": "kind", "종목코드": "code", "회사명": "name", "시장구분": "market", "업종": "ind",
        "업종명": "ind_name", "결산월": "fye", "결산기준일": "asof", "보고서종류": "report", "통화": "currency",
        "항목코드": "id", "항목명": "nm"}
MAX_MEMBER_BYTES = 3 * 1024 ** 3      # 비정상적으로 큰 압축 내용은 읽지 않는다


def value_col(h, half):
    """금액 열 머리글(공백 제거) → 내부 열 이름. 연간: cur=당기, prev=전기.
    반기: cur=당기 반기 누적(재무상태표는 반기말, 현금흐름표는 '당기 반기'), prev=전기 반기 누적,
    cur3/prev3=2분기 3개월. 반기보고서의 '전기'·'전기말'(전년 연간·전년말)과 '전전기'는 쓰지 않는다."""
    if h.startswith("전전"):
        return None
    if h.startswith("당기"):
        return "cur3" if "3개월" in h else "cur"
    if h.startswith("전기"):
        if not half:
            return "prev" if h in ("전기", "전기말") else None
        if "3개월" in h:
            return "prev3"
        if h in ("전기", "전기말"):
            return None
        return "prev"
    return None


def sj_of(kind, ftype):
    k = (kind or "").replace(" ", "")
    for pre, sj in (("포괄손익", "CIS"), ("손익", "IS"), ("재무상태", "BS"), ("현금흐름", "CF"), ("자본변동", None)):
        if k.startswith(pre):
            return sj
    return {"BS": "BS", "PL": "IS", "CF": "CF"}[ftype]


def _encoding(head):
    if head.startswith(codecs.BOM_UTF8):
        return "utf-8-sig"
    try:
        codecs.getincrementaldecoder("utf-8")().decode(head, final=False)
        return "utf-8"
    except UnicodeDecodeError:
        return "cp949"


def _members(z):
    for info in z.infolist():
        if info.is_dir() or not info.filename.lower().endswith(".txt") or info.file_size > MAX_MEMBER_BYTES:
            continue
        with z.open(info) as fh:
            enc = _encoding(fh.read(65536))
        yield info, enc


def iter_rows(path, ftype, half, stats=None):
    """zip 한 개 → (종목코드, 메타, 'CFS'|'OFS', 항목) — 필요한 계정만."""
    stats = stats if stats is not None else {}
    with zipfile.ZipFile(path) as z:
        for info, enc in _members(z):
            with io.TextIOWrapper(z.open(info), encoding=enc, errors="replace", newline="") as fh:
                cols, vcols = None, None
                for line in fh:
                    parts = line.rstrip("\r\n").split("\t")
                    if cols is None:
                        cols, vcols = {}, {}
                        for i, h in enumerate(p.replace(" ", "").strip().lstrip("﻿") for p in parts):
                            if h in HEAD:
                                cols.setdefault(HEAD[h], i)
                            else:
                                vc = value_col(h, half)
                                if vc and vc not in vcols:
                                    vcols[vc] = i
                        if "code" not in cols or "id" not in cols or "cur" not in vcols:
                            stats.setdefault("bad_header", []).append(f"{Path(path).name}:{info.filename}")
                            break
                        continue

                    def get(k, src=cols):
                        i = src.get(k)
                        return parts[i].strip() if (i is not None and i < len(parts)) else ""
                    stats["lines"] = stats.get("lines", 0) + 1
                    code = re.sub(r"\D", "", get("code"))
                    if len(code) != 6:
                        continue
                    aid, nm = get("id"), get("nm").replace(" ", "")
                    if aid.startswith("ifrs_"):          # 2017~2018년 무렵 파일은 옛 분류체계 접두어(ifrs_)를 쓴다
                        aid = "ifrs-full_" + aid[5:]
                    sj = sj_of(get("kind"), ftype)
                    if sj is None:
                        continue
                    if not (aid in WANT_IDS or nm in WANT_NAMES or (sj == "BS" and is_debt_name(nm))):
                        continue
                    item = {"sj_div": sj, "account_id": aid, "account_nm": nm}
                    for vc in vcols:
                        v = get(vc, vcols)
                        if v not in ("", "-"):
                            item[vc] = v
                    meta = {"name": get("name"), "fye": re.sub(r"\D", "", get("fye")).lstrip("0"),
                            "market": get("market"), "currency": get("currency") or "KRW", "asof": get("asof")}
                    stats["kept"] = stats.get("kept", 0) + 1
                    yield code, meta, ("CFS" if "연결" in get("kind") else "OFS"), item


def _records(items, cols):
    out = {}
    for col in cols:
        rec = {f: _pick(items, f, col) for f in FIELDS}
        rec["eps"] = _eps(items, col)
        rec["interest"], rec["interest_src"] = _interest(items, col)
        if rec.get("assets") is not None:          # 재무상태표가 있는 열만 차입금을 센다(없으면 0 으로 잘못 잡힘)
            rec["debt"] = _debt(items, col)
        if rec.get("capex") is not None:
            rec["capex"] = abs(rec["capex"])
        rec = {k: v for k, v in rec.items() if v is not None}
        if any(k in rec for k in FIELDS):
            out[col] = rec
    return out


def build_period(paths, half, stats=None):
    """같은 기간의 BS·PL·CF zip → {종목코드: (메타, {"fs", 열...})}. 연결이 있으면 연결, 없으면 별도."""
    groups = {}
    for ftype, path in paths.items():
        for code, meta, fs, item in iter_rows(path, ftype, half, stats):
            g = groups.setdefault(code, {"meta": meta, "CFS": [], "OFS": []})
            g[fs].append(item)
    cols = ("cur", "prev", "cur3", "prev3") if half else ("cur", "prev")
    out = {}
    for code, g in groups.items():
        for fs in ("CFS", "OFS"):
            if not g[fs]:
                continue
            recs = _records(g[fs], cols)
            cur = recs.get("cur") or {}
            if "assets" in cur or "revenue" in cur or "op" in cur:
                out[code] = (g["meta"], {"fs": fs, **recs})
                break
    return out


def find_files(folder=BULK_DIR):
    """{(연도, '4Q'|'2Q'): {'BS': 경로, 'PL': 경로, 'CF': 경로}} — 같은 칸에 여러 개면 생성시각이 늦은 것."""
    out = {}
    for p in sorted(Path(folder).glob("*.zip")):
        m = FILE_RE.match(p.name)
        if m:
            out.setdefault((int(m.group(1)), m.group(2)), {})[m.group(3)] = p
    return out


def build_index(folder=BULK_DIR, out_path=INDEX, log=print):
    files = find_files(folder)
    if not files:
        raise FileNotFoundError(f"일괄다운로드 zip 이 없음: {folder}")
    companies, stats = {}, {}
    for (year, q), paths in sorted(files.items()):
        missing = {"BS", "PL", "CF"} - set(paths)
        if missing:
            log(f"  {year}_{q}: {sorted(missing)} 파일 없음 — 있는 것만 읽음")
        per = build_period(paths, half=(q == "2Q"), stats=stats)
        key = "H" if q == "2Q" else "R"
        for code, (meta, rec) in per.items():
            c = companies.setdefault(code, {"name": meta["name"], "fye": meta["fye"], "market": meta["market"],
                                            "currency": meta["currency"], "R": {}, "H": {}})
            if q == "4Q" and year >= max([int(y) for y in c["R"]] or [0]):    # 메타는 최신 사업보고서 기준
                c.update({k: meta[k] for k in ("name", "fye", "market", "currency")})
            c[key][str(year)] = rec
        log(f"  {year}_{q}: 회사 {len(per):,} (누적 읽은 줄 {stats.get('lines', 0):,}, 남긴 항목 {stats.get('kept', 0):,})")
    idx = {"version": 1, "built_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
           "files": sorted(p.name for ps in files.values() for p in ps.values()),
           "stats": {k: v for k, v in stats.items()}, "companies": companies}
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(out_path, "wt", encoding="utf-8") as fh:
        json.dump(idx, fh, ensure_ascii=False, separators=(",", ":"))
    log(f"  색인 저장 {out_path} · 회사 {len(companies):,}")
    if stats.get("bad_header"):
        log(f"  머리글을 알아보지 못한 파일 {len(stats['bad_header'])}개: {stats['bad_header'][:5]}")
    return idx


def load_index(path=INDEX):
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        return json.load(fh)


def inspect(folder=BULK_DIR, log=print, max_files=None):
    """파일 형식 확인용: 압축 안 파일, 인코딩, 머리글, 첫 두 줄, 재무제표 종류."""
    n = 0
    for (year, q), paths in sorted(find_files(folder).items()):
        for ftype, p in sorted(paths.items()):
            n += 1
            if max_files and n > max_files:
                return
            log(f"== {p.name}")
            with zipfile.ZipFile(p) as z:
                for info, enc in _members(z):
                    log(f"  - 내용 {info.file_size / 1e6:.1f}MB · 인코딩 {enc}")
                    kinds = set()
                    with io.TextIOWrapper(z.open(info), encoding=enc, errors="replace", newline="") as fh:
                        for i, line in enumerate(fh):
                            parts = line.rstrip("\r\n").split("\t")
                            if i < 3:
                                log("    " + " | ".join(x.strip() for x in parts)[:400])
                            elif parts:
                                kinds.add(parts[0].strip())
                            if i > 20000:
                                break
                    log(f"    재무제표종류(앞부분): {sorted(kinds)[:6]}")


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--inspect", action="store_true")
    ap.add_argument("--build", action="store_true")
    ap.add_argument("--dir", default=str(BULK_DIR))
    ap.add_argument("--max-files", type=int, default=None)
    a = ap.parse_args(argv)
    if a.inspect:
        inspect(a.dir, max_files=a.max_files)
    if a.build:
        build_index(a.dir)


if __name__ == "__main__":
    main()
