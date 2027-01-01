"""목록 페이지를 올려도 되는지 보는 핵심 검사 5개. 하나라도 실패하면(오류로 멈춰도) 종료 코드가 0이 아니고, 올리면 안 된다.

    python report/publish_check.py            # 올리기 직전 (일요일 10:00 예약). 오늘 주간 작업이 끝까지 돈 것도 확인
    python report/publish_check.py --in-run   # weekly.py 안에서, 페이지를 만든 직후

1 실행   이번 주간 작업에서 만든 페이지이고 그 뒤 바뀌지 않음
2 탭     한국 분기·한국 연간·미국 탭이 있고 비어 있지 않음 (일본은 없어도 경고만)
3 계산식 탭마다 원본 CSV의 순유동자산·비율을 다시 계산
4 일치   페이지의 종목·종가·시가총액·순유동자산·비율이 원본 CSV와 같음. 미국은 주가 파일의 최신 월
5 확인 전 의심 종목이 빠짐없이 '확인 전'으로 표시됨 (report/hold.py를 쓰지 않고 따로 계산해 비교)
API 호출 없음. checks.py(회귀 검사)의 실패는 올리기를 막지 않는다.
"""
import csv
import json
import re
import sys
import traceback
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
A = ROOT / "data/analysis"
PAGE = A / "netnet_candidates.html"
LOG = ROOT / "data/logs/weekly.log"
RATIO_ONLY = "_no-buyback_no-profit"
KR_PAGE = RATIO_ONLY + "_treasury"  # 한국 목록 페이지는 자기주식 뺀 시가총액


def load(path):
    with open(path, encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def close(a, b, rel=0.005, abs_=0.0015):
    return a is not None and b is not None and abs(a - b) <= max(abs_, rel * abs(b))


def page_part(name: str, page: Path = PAGE) -> dict:
    head = f"const {name} = "
    line = next(x for x in page.read_text(encoding="utf-8").splitlines() if x.startswith(head))
    return json.loads(line[len(head):].rstrip(";"))


def source_of(tab: dict) -> Path:
    """탭의 asof 글 → 원본 CSV."""
    if tab["cur"] == "KRW":  # '재무 2026Q2 · 주가 2026-10-08' → screen_2026Q2_20261008_…
        m = re.match(r"재무 (\w+?)년? · 주가 (\d{4})-(\d\d)-(\d\d)", tab["asof"])
        return A / f"dart/screen_{m[1]}_{m[2]}{m[3]}{m[4]}{KR_PAGE}.csv"
    if tab["cur"] == "JPY":  # '재무 회사별 최신 연간·반기 · 주가 2026-08-10' → edinet/screen_2026-08-10.csv
        return A / f"edinet/screen_{re.search(r'\d{4}-\d\d-\d\d', tab['asof'])[0]}.csv"
    return A / f"edgar/screen_{re.search(r'\d{4}-\d\d', tab['asof'])[0]}{RATIO_ONLY}.csv"


def formula_errors(path: Path) -> list[str]:
    bad = []
    for r in load(path):
        code = r.get("티커") or r["종목코드"]
        ca, tl, ncav, mcap = (num(r[k]) for k in ("유동자산", "총부채", "순유동자산", "시가총액"))
        if None in (ca, tl, mcap) or not ncav:
            bad.append(f"{code} 빈칸")
            continue
        senior = (num(r.get("우선주")) or 0) + max(num(r.get("비지배지분")) or 0, 0)
        if not close(ca - tl - senior, ncav, rel=1e-6, abs_=1):
            bad.append(f"{code} 순유동자산")
        elif not close(mcap / ncav, num(r["시총÷순유동자산"])):
            bad.append(f"{code} 비율")
        elif num(r["시총÷순유동자산"]) > 2 / 3 + 0.001:
            bad.append(f"{code} 2/3 초과")
    return bad


def run_errors(in_run: bool, log: Path = LOG, page: Path = PAGE, today: date | None = None) -> list[str]:
    """이번 주간 작업의 기록과 페이지 파일 시각이 맞는지."""
    lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
    first = max((i for i, x in enumerate(lines) if "===== 주간 갱신 시작" in x), default=None)
    if first is None:
        return ["주간 작업 기록 없음"]
    when = lambda x: datetime.strptime(x[1:20], "%Y-%m-%d %H:%M:%S")  # noqa: E731
    mine = lines[first:]
    bad = []
    built = next((x for x in mine if "] 끝 build_page (종료 코드 0)" in x), None)
    if not built:
        bad.append("페이지 만들기 성공 기록 없음")
    elif not when(mine[0]).timestamp() <= page.stat().st_mtime <= when(built).timestamp() + 1:
        bad.append("페이지 파일이 이번 작업에서 만든 것이 아니거나 그 뒤 바뀜")
    if not in_run:
        end = next((x for x in mine if "] ===== 끝" in x), "")
        if when(mine[0]).date() != (today or date.today()):
            bad.append(f"오늘 작업이 아님 (마지막 시작 {mine[0][1:20]})")
        if "페이지 ok" not in end or "게시 검사 ok" not in end:
            bad.append("작업이 안 끝났거나 페이지·게시 검사가 ok가 아님")
    return bad


def tab_errors(data: dict) -> list[str]:
    return [f"{k} 없음" for k in ("krq", "kry", "us") if not data.get(k, {}).get("rows")]


def match_errors(data: dict) -> list[str]:
    bad = []
    newest = max(r["월"] for r in load(A / "edgar/주가_월별.csv"))
    if newest not in data["us"]["asof"]:
        bad.append(f"미국 탭이 최신 월({newest})이 아님")
    for tab in data.values():
        rows = load(source_of(tab))
        if [r["code"] for r in tab["rows"]] != [r.get("티커") or r["종목코드"] for r in rows]:
            bad.append(f"{tab['label']} 종목이 다름 (페이지 {len(tab['rows'])}, 파일 {len(rows)})")
            continue
        for p, r in zip(tab["rows"], rows):
            for key, col in (("price", "종가"), ("mcap", "시가총액"), ("ncav", "순유동자산"), ("ratio", "시총÷순유동자산")):
                if p[key] != num(r[col]):
                    bad.append(f"{p['code']} {col}")
            if p.get("nci") is not None and p["ratioAdj"] is not None \
                    and not close(p["mcap"] / (p["ncav"] - p["nci"]), p["ratioAdj"]):
                bad.append(f"{p['code']} 비지배지분 뺀 비율")
    return bad


def hold_errors(data: dict, manual_path: Path = ROOT / "manual_hold.csv") -> list[str]:
    """hold.py와 같은 기준을 원본에서 따로 계산."""
    src = source_of(data["us"])
    month = src.name.split("_")[1]
    rows = {r["티커"]: r for r in load(src)}
    px = {}
    for p in load(A / "edgar/주가_월별.csv"):
        if p["티커"] in rows and p["월"] <= month:
            px.setdefault(p["티커"], []).append((p["월"], num(p["종가(분할반영)"]), num(p["거래량"])))
    known = {m["티커"]: m["확인일"] for m in load(manual_path)}
    unsure = {(m["티커"], m["종료일"]) for m in load(ROOT / "manual_preferred.csv") if m["확인전"]}  # 우선주 금액을 못 찾은 종목
    want = set()
    for t, r in rows.items():
        base, hist = r["발행주식수_기준일"] or r["종료일"], sorted(px.get(t, []))
        close_at = {m: c for m, c, _ in hist}
        merged = "병합" in r["분할보정"]
        fell = merged and close_at.get(month) and close_at.get(base[:7]) and close_at[month] * 3 < close_at[base[:7]]
        frozen = hist and all(not v for _, _, v in hist[-3:])
        if num(r["시총÷순유동자산"]) < 0.01 or num(r["시가총액"]) < 1_000_000 or fell or frozen or known.get(t, "") > base \
                or (t, r["종료일"]) in unsure or "금액 미확인" in r["우선주_메모"]:
            want.add(t)
    got = {r["code"] for r in data["us"]["rows"] if r.get("hold")}
    return [f"{t} {'표시 빠짐' if t in want else '잘못 표시'}" for t in sorted(want ^ got)]


def main(args: list[str]) -> int:
    failed = []

    def step(name, fn):
        try:
            bad = fn()
        except Exception as e:  # noqa: BLE001 — 검사가 못 돌면 실패로 본다
            traceback.print_exc()
            bad = [f"{type(e).__name__}: {str(e)[:150]}"]
        print(f"{'FAIL' if bad else 'ok  '} {name}{' — ' + ', '.join(bad[:5]) if bad else ''}"
              f"{f' 외 {len(bad) - 5}건' if len(bad) > 5 else ''}", flush=True)
        if bad:
            failed.append(name)

    try:
        data, meta = page_part("DATA"), page_part("META")
    except Exception as e:  # noqa: BLE001
        print(f"페이지를 못 읽음: {type(e).__name__}: {str(e)[:150]}\n올리기 막음")
        return 1
    step("1 실행", lambda: run_errors("--in-run" in args))
    step("2 탭", lambda: tab_errors(data))
    step("3 계산식", lambda: [x for t in data.values() for x in formula_errors(source_of(t))])
    step("4 일치", lambda: match_errors(data))
    step("5 확인 전", lambda: hold_errors(data))
    for note in meta.get("notes", []):
        print(f"경고 {note}")
    print(f"확인 전 {sum(bool(r.get('hold')) for r in data.get('us', {}).get('rows', []))}종목")
    print(f"올리기 막음 (실패: {', '.join(failed)})" if failed else "올려도 됨")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
