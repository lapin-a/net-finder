"""넷넷 스크리너 결과 CSV → 한 페이지 HTML (data/analysis/netnet_candidates.html).

    python report/build_page.py [--data-failed]   # --data-failed: 데이터 갱신에 실패해 되돌린 자료라고 페이지에 적음

한국: 최신 분기·최신 연도 재무에 최근 거래일(어제 이전) 주가로 screen-dart를 비율 조건만으로 돌린다 (KRX 캐시).
  시가총액은 자기주식을 뺀 값 (--treasury, DART 주식의 총수 현황 전체 종목 호출, 캐시).
미국: 주가 파일의 최신 월 screen-edgar 결과(--no-profit --no-buyback 파일)를 읽는다. 없으면 먼저 그 명령을 실행하라고 알린다.
일본: J-Quants로 받을 수 있는 최신 거래일(Free는 12주 전) 주가로 screen-edinet을 돌린다 (회사별 최신 연간·반기 재무상태표).
미국에서 주식수·주가가 의심되는 종목은 지우지 않고 '확인 전' 칸으로 따로 보여 준다 (report/hold.py, manual_hold.csv).
한국 탭에는 지난번 보관본과 견준 새로 들어온·빠진 종목 (report/history.py).
순유동자산 전년 대비(yoy): 같은 표의 1년 전 결산(±20일) 값과 견준 증감률. 1년 전이 0 이하면 yoyNeg. 한국은 비지배지분을 빼기 전 값,
  해외 기업은 환율 영향을 빼려고 보고 통화로 되돌려 비교.
결과를 report/template.html에 넣는다.
거래대금: 주가 기준일까지 최근 3개월 하루 평균 (한국 KRX 일별 거래대금, 미국 Alpaca 월봉 VWAP × 거래량 ÷ 거래일,
일본 J-Quants 일봉 거래대금).
"""
import csv
import json
import os
import re
import statistics
import sys
import traceback
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from dotenv import load_dotenv  # noqa: E402

from collectors import JQuantsClient, KrxClient  # noqa: E402
import history  # noqa: E402  (같은 폴더)
from hold import us_hold  # noqa: E402  (같은 폴더)
from main import kr_minority, screen_dart, screen_edinet, screen_tag, us_kinds  # noqa: E402

load_dotenv(ROOT / ".env")
A = ROOT / "data/analysis"
MONTHS = 3  # 거래대금 평균 기간


def load(p):
    with open(p, encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


NOTES = {r["티커"]: r["메모"] for r in load(ROOT / "manual_notes.csv")} \
    if (ROOT / "manual_notes.csv").exists() else {}  # 공시 본문으로 확인한 종목 메모 (확인 필요 칸에 표시)


def num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


# 종류: SPAC / ETF / 펀드 (투자회사·신탁·리츠·인프라·선박투자). 나머지는 일반 기업(""). 미국은 main.us_kinds (스크리너와 같이 씀)
KR_NAME_KIND = [(re.compile(r"스팩|기업인수목적"), "SPAC"), (re.compile(r"ETF|ETN"), "ETF"),
                (re.compile(r"리츠|인프라|선박투자|펀드|투자회사"), "펀드")]


def kr_kind(name: str) -> str:
    return next((k for pat, k in KR_NAME_KIND if pat.search(name)), "")


def kr_volume(price_date: str) -> dict:
    """종목코드 → 주가 기준일까지 최근 3개월 하루 평균 거래대금(원). 우선주 거래대금은 빼고 보통주만."""
    krx = KrxClient(os.getenv("KRX_API_KEY", ""), cache_dir=ROOT / "data/cache/krx")
    end = date(int(price_date[:4]), int(price_date[4:6]), int(price_date[6:]))
    total, days = {}, 0
    day = end
    while day > end - timedelta(days=MONTHS * 30):
        if day.weekday() < 5:
            rows = [r for m in ("KOSPI", "KOSDAQ", "KONEX") for r in krx.daily(m, day.strftime("%Y%m%d"))]
            if rows:
                days += 1
                for r in rows:
                    total[r["ISU_CD"]] = total.get(r["ISU_CD"], 0) + (num(r["ACC_TRDVAL"]) or 0)
        day -= timedelta(days=1)
    return {code: v / days for code, v in total.items()} if days else {}


def kr_halted(price_date: str) -> dict:
    """주가 기준일에 거래량이 0인 종목 → 마지막으로 거래된 날 (최근 3개월 안에 없으면 '3개월 넘은')."""
    krx = KrxClient(os.getenv("KRX_API_KEY", ""), cache_dir=ROOT / "data/cache/krx")
    day = end = date(int(price_date[:4]), int(price_date[4:6]), int(price_date[6:]))
    out, left = {}, None
    while day > end - timedelta(days=MONTHS * 30) and (left is None or left):
        rows = [r for m in ("KOSPI", "KOSDAQ", "KONEX") for r in krx.daily(m, day.strftime("%Y%m%d"))] if day.weekday() < 5 else []
        traded = {r["ISU_CD"] for r in rows if num(r["ACC_TRDVOL"])}
        if left is None:
            left = {r["ISU_CD"] for r in rows} - traded
        else:
            out |= {c: day.isoformat() for c in left & traded}
            left -= traded
        day -= timedelta(days=1)
    return {**out, **{c: "3개월 넘은" for c in left or ()}}


def us_volume(month: str) -> dict:
    """티커 → 그 달까지 최근 3개월 하루 평균 거래대금(달러). 월봉 VWAP × 거래량의 합 ÷ (달 수 × 21거래일)."""
    y, m = int(month[:4]), int(month[5:7])
    months = [f"{y - (m - k <= 0)}-{(m - k - 1) % 12 + 1:02d}" for k in range(MONTHS)]
    total = {}
    for r in load(A / "edgar/주가_월별.csv"):
        if r["월"] in months and r["VWAP"] and r["거래량"]:
            total[r["티커"]] = total.get(r["티커"], 0) + float(r["VWAP"]) * float(r["거래량"])
    return {t: v / (MONTHS * 21) for t, v in total.items()}


NCAV_JUMP = 2  # 순유동자산이 직전 기간 중앙값의 이 배수 넘게(또는 1/배수 미만) 바뀌면 표시


def kr_history(kind: str) -> dict:
    """종목코드 → {기간: 순유동자산}. kind: 분기(기간 '2026Q2') / 연간(연도)."""
    out = {}
    for r in load(A / f"dart/batch_상장사_{kind}.csv"):
        ca, tl = num(r["유동자산"]), num(r["총부채"])
        if ca is not None and tl is not None:
            out.setdefault(r["종목코드"], {})[r["기간" if kind == "분기" else "연도"]] = ca - tl
    return out


def yoy(now: float | None, before: float | None) -> dict:
    """순유동자산의 전년 대비 증감률. 1년 전이 0 이하면 비율이 뜻이 없어 yoyNeg만."""
    if now is None or before is None:
        return {"yoy": None}
    return {"yoy": None, "yoyNeg": True} if before <= 0 else {"yoy": round(now / before - 1, 3)}


def year_ago(rows: dict, end: str):
    """{결산일: 값}에서 end의 1년 전(±20일) 값."""
    target = date.fromisoformat(end) - timedelta(days=365)
    near = [(abs((date.fromisoformat(d) - target).days), d) for d in rows]
    return rows[min(near)[1]] if near and min(near)[0] <= 20 else None


def us_net(tickers: set) -> dict:
    """(티커, 해외인지) → {종료일: (통화, 순유동자산)}. 해외는 보고 통화 금액."""
    out = {}
    for name in ("분기", "해외_분기"):
        path = A / f"edgar/{name}.csv"
        for r in load(path) if path.exists() else []:
            ca, tl, fx = num(r["유동자산"]), num(r["총부채"]), num(r.get("환율")) or 1
            if r["티커"] in tickers and ca is not None and tl is not None and r["종료일"]:
                net = ca - tl - (num(r["우선주"]) or 0) - max(num(r["비지배지분"]) or 0, 0)
                out.setdefault((r["티커"], name == "해외_분기"), {})[r["종료일"]] = (r.get("통화") or "USD", net / fx)
    return out


def us_yoy(r: dict, nets: dict) -> dict:
    rows = nets.get((r["티커"], bool(r.get("해외"))), {})
    now, before = rows.get(r["종료일"]), year_ago(rows, r["종료일"])
    return yoy(now[1], before[1]) if now and before and now[0] == before[0] else {"yoy": None}


def jp_net(codes: set) -> dict:
    out = {}
    for kind in ("연간", "반기"):
        for r in load(A / f"edinet/{kind}.csv"):
            ca, tl = num(r["유동자산"]), num(r["총부채"])
            if r["종목코드"] in codes and ca is not None and tl is not None:  # 반기는 우선주를 몰라 세 탭 모두 같은 식으로: 우선주는 빼지 않음
                out.setdefault(r["종목코드"], {})[r["결산일"]] = ca - tl - max(num(r["비지배지분"]) or 0, 0)
    return out


def kr_flags(r, history: dict, period: str, back: list[str]) -> list[str]:
    flags = []  # 비지배지분 표시는 페이지에서 '비지배지분 빼기' 상태에 따라 붙임 (template.html)
    prev = [v for p, v in history.get(r["종목코드"], {}).items() if p in back]
    cur = num(r["순유동자산"])
    if len(prev) >= 2 and cur:
        med = statistics.median(prev)
        if med <= 0 or not 1 / NCAV_JUMP <= cur / med <= NCAV_JUMP:
            flags.append(f"순유동자산 급변: 직전 {len(back)}{'분기' if 'Q' in period else '년'} 중앙값 "
                         f"{med / 1e8:,.0f}억 → {cur / 1e8:,.0f}억 원")
    listed = num(r.get("시가총액(자기주식포함)"))
    if listed and listed / num(r["순유동자산"]) > 2 / 3:  # 자기주식을 빼서 2/3 안으로 들어온 종목
        flags.append(f"자기주식 {num(r['자기주식']) / (num(r['자기주식']) + num(r['시가총액']) / num(r['종가'])):.0%} 빼고 통과 "
                     f"(포함 시 비율 {listed / num(r['순유동자산']):.2f})")
    if (r.get("통화") or "KRW") != "KRW":
        flags.append(f"{r['통화']} 재무를 기준일 환율로 원화로 바꿈")
    day = r.get("재무기준일") or ""
    if day and day[5:] != ("12-31" if "Q" not in period else {"1": "03-31", "2": "06-30", "3": "09-30", "4": "12-31"}[period[-1]]):
        flags.append(f"재무 기준일 {day}")
    shares = num(r["시가총액"]) / num(r["종가"])
    if not r.get("자기주식_기준일"):
        flags.append("자기주식 미확인: 안 뺌")
    elif num(r["자기주식"]) and day and r["자기주식_기준일"] < day:
        flags.append(f"자기주식은 {r['자기주식_기준일']} 수 (그 뒤 처분·소각 확인)")
    if (num(r.get("상장안된우선주")) or 0) > 0.01 * shares:
        flags.append(f"상장 안 된 우선주 {num(r['상장안된우선주']):,.0f}주: 시가총액에 안 들어감")
    if r["종목코드"] in HALTED:
        flags.append(f"거래 멈춤: {HALTED[r['종목코드']]} 가격으로 계산")
    if r["종목코드"] in NOTES:  # manual_notes.csv (한국은 종목코드)
        flags.append(NOTES[r["종목코드"]])
    return flags


def kr(rows, volume, history, period):
    """비지배지분(nci)과 뺀 값(ncavAdj·ratioAdj·ncavpsAdj)을 같이 넣는다. 페이지의 '비지배지분 빼기'로 둘 중 하나를 보여 줌.
    nci가 None이면 DART에서 못 받은 것 (한도 초과 등)."""
    minority = kr_minority([r["종목코드"] for r in rows], period)
    out = []
    for r, row in zip(rows, _kr_rows(rows, volume, history, period)):
        n = minority[r["종목코드"]]
        adj = row["ncav"] - (n or 0)
        shares = row["mcap"] / row["price"]
        out.append({**row, "nci": n, "ncavAdj": adj,
                    "ratioAdj": round(row["mcap"] / adj, 3) if adj > 0 else None,
                    "ncavpsAdj": round(adj / shares, 2)})
    return out


def _kr_rows(rows, volume, history, period):
    if "Q" in period:  # 직전 4분기
        y, q = int(period[:4]), int(period[-1])
        back = [f"{(y * 4 + q - 1 - k) // 4}Q{(y * 4 + q - 1 - k) % 4 + 1}" for k in range(1, 5)]
    else:  # 직전 3년
        back = [str(int(period) - k) for k in range(1, 4)]
    last_year = f"{int(period[:4]) - 1}{period[4:]}"  # 2026Q3 → 2025Q3, 2025 → 2024
    return [{
        **yoy(history.get(r["종목코드"], {}).get(period), history.get(r["종목코드"], {}).get(last_year)),
        "code": r["종목코드"], "name": r["회사명"],
        "ratio": num(r["시총÷순유동자산"]), "price": num(r["종가"]),
        "ncavps": num(r["주당순유동자산"]), "mcap": num(r["시가총액"]), "ncav": num(r["순유동자산"]),
        "ni": num(r["순이익"]), "status": r.get("순이익상태_3년", ""), "flags": kr_flags(r, history, period, back),
        "vol": round(volume.get(r["종목코드"], 0)), "kind": kr_kind(r["회사명"]),
    } for r in rows]


def us(rows, volume, month):
    kinds = us_kinds(rows)
    tickers, prices = {r["티커"] for r in rows}, {}
    for p in load(A / "edgar/주가_월별.csv"):
        if p["티커"] in tickers:
            prices.setdefault(p["티커"], {})[p["월"]] = p
    nets = us_net(tickers)
    manual = {m["티커"]: m for m in load(ROOT / "manual_hold.csv")}
    out = []
    for r in rows:
        flags = []
        days = num(r.get("재무경과일"))
        if days and days > 180:
            flags.append(f"재무 {int(days)}일 전")
        if r.get("분할보정"):
            ratio = float(r["분할보정"].split("×")[1])
            kind = "병합" if ratio < 1 else "분할"
            flags.append(f"{r['분할보정'][:10]} 이후 {kind} 1:{1 / ratio:,.0f} 보정" if ratio < 1 else f"{kind} ×{ratio:g} 보정")
            if ratio < 0.01:
                flags.append("연속·대형 병합: 주식수 미확인")
        if r.get("우선주_출처") == "장부가":
            flags.append("우선주 장부가만")
        if r.get("우선주_메모") and not r["우선주_메모"].startswith("확인 전"):
            flags.append(r["우선주_메모"])
        if r.get("시가총액_계산", "").startswith("수동"):
            flags.append("공시 본문으로 확인한 주식수")
        elif r.get("시가총액_계산"):
            flags.append("주식 종류별 시총" if "+" in r["시가총액_계산"] and "티커 미표기" not in r["시가총액_계산"] else "표지 원문 주식수")
        diluted = num(r.get("전환후_시총÷순유동자산"))
        if diluted is not None and diluted > 2 / 3:
            flags.append(f"전환우선주 전환 시 비율 {diluted:.2f}")
        mcap = num(r["시가총액"])
        if (r.get("발행주식수_출처") or "").find("분기 전") >= 0:
            flags.append("주식수 " + r["발행주식수_출처"].split(", ")[1])
        foreign = ""
        if r.get("해외"):  # 20-F·40-F 회사: '통화 회계기준 제출 날짜' → 이름 옆 표시 (확인 필요 아님)
            currency, standard = r["해외"].split()[:2]
            foreign = f"해외 {currency}{' IFRS' if standard == 'ifrs-full' else ''}"
            if num(r.get("ADS비율")) not in (None, 1):
                foreign += f" · ADS 1주=원주 {num(r['ADS비율']):g}주"
            if (r.get("ADS_문구") or "").startswith("미확인") and "epositar" in r["ADS_문구"]:
                flags.append("ADS 비율 미확인")
            if (r.get("발행주식수_출처") or "").startswith("가중평균"):
                flags.append("주식수 가중평균 (단위 확인)")
        if r["티커"] in NOTES:  # manual_notes.csv: 공시 본문으로 확인한 내용
            flags.append(NOTES[r["티커"]])
        if r.get("단위_의심"):
            flags.append(f"단위 오류 의심 ({r['단위_의심']})")
        out.append({
            "code": r["티커"], "name": r["회사명"],
            "ratio": num(r["시총÷순유동자산"]), "price": num(r["종가"]),
            "ncavps": num(r["주당순유동자산"]), "mcap": mcap, "ncav": num(r["순유동자산"]),
            "ni": num(r["순이익"]), "status": r.get("순이익상태_3년", ""), "flags": flags,
            "vol": round(volume.get(r["티커"], 0)), "kind": kinds.get(r["CIK"], ""), "foreign": foreign,
            **us_yoy(r, nets),
            "hold": us_hold(r, month, prices.get(r["티커"], {}), manual),
            "shares": num(r["발행주식수"]), "sharesAsof": r["발행주식수_기준일"] or r["종료일"],
        })
    return out


JP_ASSET_HEAVY = {"銀行業", "証券、商品先物取引業", "保険業", "その他金融業", "不動産業"}  # 유동자산에 대출·판매용 부동산


def jp_volume(jq, price_day: date) -> dict:
    """종목코드(4자리) → 주가 기준일까지 최근 3개월 하루 평균 거래대금(엔). J-Quants 일봉 캐시 (처음엔 날짜마다 호출)."""
    total, days, day = {}, 0, price_day
    while day > price_day - timedelta(days=MONTHS * 30):
        if day.weekday() < 5:
            rows = jq.daily(day)
            if rows:
                days += 1
                for b in rows:
                    if b["Code"].endswith("0"):
                        total[b["Code"][:4]] = total.get(b["Code"][:4], 0) + (b.get("Va") or 0)
        day -= timedelta(days=1)
    return {code: v / days for code, v in total.items()} if days else {}


def jp(rows, volume, sectors, price_day: date):
    out, nets = [], jp_net({r["종목코드"] for r in rows})
    for r in rows:
        flags = []
        age = (price_day - date.fromisoformat(r["결산일"])).days
        if age > 180:
            flags.append(f"재무 {age}일 전")
        if r.get("보고서") == "반기":
            flags.append(f"반기 재무 ({r['결산일']})")
        if r["분할병합배율"]:
            flags.append(f"결산 뒤 주식수 ×{float(r['분할병합배율']):g} (분할·병합·증자 확인)")
        if num(r.get("우선주")):
            flags.append(f"우선주 몫 {num(r['우선주']) / 1e8:,.0f}억 엔 차감 (1주당 순자산 역산)")
        if r["종목코드"] in NOTES:
            flags.append(NOTES[r["종목코드"]])
        sector = sectors.get(r["종목코드"], "")
        if sector in JP_ASSET_HEAVY:
            flags.append(f"{sector}: 대출·판매용 부동산이 유동자산")
        out.append({
            "code": r["종목코드"], "name": r["회사명"],
            "ratio": num(r["시총÷순유동자산"]), "price": num(r["종가"]),
            "ncavps": num(r["주당순유동자산"]), "mcap": num(r["시가총액"]), "ncav": num(r["순유동자산"]),
            "ni": num(r["순이익"]), "status": r.get("순이익상태", ""), "flags": flags,
            "vol": round(volume.get(r["종목코드"], 0)), "kind": "",
            **yoy(nets.get(r["종목코드"], {}).get(r["결산일"]), year_ago(nets.get(r["종목코드"], {}), r["결산일"])),
        })
    return out


def fmt_day(s):
    return f"{s[:4]}-{s[4:6]}-{s[6:]}"


RATIO_ONLY = ["--no-profit", "--no-buyback"]  # 목록 페이지는 비율 조건만
krx = KrxClient(os.getenv("KRX_API_KEY", ""), cache_dir=ROOT / "data/cache/krx")
price_day, _ = krx.last_trading_day(date.today() - timedelta(days=1))  # 오늘 자료는 장 마감 뒤에야 나옴
kr_q_path = screen_dart(["--quarterly", *RATIO_ONLY, "--treasury", "--price-date", price_day])  # 한국은 자기주식 뺀 시가총액
kr_y_path = screen_dart([*RATIO_ONLY, "--treasury", "--price-date", price_day])
kr_q, kr_y = kr_q_path.stem.split("_")[1], kr_y_path.stem.split("_")[1]  # screen_<기간>_<기준일>_<조건>
us_month = max(r["월"] for r in load(A / "edgar/주가_월별.csv"))
us_path = A / f"edgar/screen_{us_month}{screen_tag(RATIO_ONLY)}.csv"
if not us_path.exists():
    sys.exit(f"{us_path} 가 없습니다 → 먼저 python main.py screen-edgar {us_month} {' '.join(RATIO_ONLY)}")
kr_volume_now, HALTED = kr_volume(price_day), kr_halted(price_day)
data = {
    "krq": {"label": f"한국 {kr_q[:4]}년 {kr_q[-1]}분기", "cur": "KRW", "asof": f"재무 {kr_q} · 주가 {fmt_day(price_day)}",
            "niLabel": "순이익(최근 4분기)", "rows": kr(load(kr_q_path), kr_volume_now, kr_history("분기"), kr_q)},
    "kry": {"label": f"한국 {kr_y}년 연간", "cur": "KRW", "asof": f"재무 {kr_y}년 · 주가 {fmt_day(price_day)}",
            "niLabel": f"순이익({kr_y})", "rows": kr(load(kr_y_path), kr_volume_now, kr_history("연간"), kr_y)},
    "us": {"label": f"미국 {us_month[:4]}년 {int(us_month[5:])}월", "cur": "USD",
           "asof": f"주가 {us_month} 말 · 회사별 최신 분기 재무 (해외 기업은 최신 20-F·40-F·6-K)",
           "niLabel": "순이익(최근 4분기)", "rows": us(load(us_path), us_volume(us_month), us_month)},
}
try:  # 변화표는 못 만들어도 목록은 만든다
    last = history.previous(date.today().isoformat())
    for key in ("krq", "kry") if last else ():
        day = re.search(r"주가 (\d{4}-\d\d-\d\d)", last[1][key]["asof"])[1]
        moved = history.changes(last[1][key], data[key], krx.market_data(date.fromisoformat(day))[1],
                                krx.market_data(date.fromisoformat(fmt_day(price_day)))[1])
        data[key]["changes"] = {"since": last[0], "priceFrom": day, "priceTo": fmt_day(price_day), **moved}
        print(f"{data[key]['label']} 변화 ({last[0]} 보관본과 비교): 새로 {len(moved['in'])} · 빠짐 {len(moved['out'])}", flush=True)
except Exception:  # noqa: BLE001 — 원인은 traceback으로 남김
    traceback.print_exc()
    print("한국 변화표 건너뜀", flush=True)
notes = ["이번 주 데이터 갱신에 실패해 지난 재무 자료로 만든 목록입니다."] if "--data-failed" in sys.argv[1:] else []
try:  # 일본은 어떤 오류든(J-Quants 키 없음·API 오류·CSV 열 누락 등) 건너뛰고 한국·미국 탭만 만든다
    jq = JQuantsClient(os.getenv("JQUANTS_API_KEY", ""), cache_dir=ROOT / "data/cache/jquants")
    jp_path = screen_edinet(["--price-date", date.today().isoformat()])  # 무료 플랜은 받을 수 있는 최신 거래일로 당겨짐
    jp_day = date.fromisoformat(jp_path.stem.split("_")[1])
    jp_sectors = {m["Code"][:4]: m.get("S33Nm", "") for m in jq.master() if m["Code"].endswith("0")}
    data["jp"] = {"label": "일본", "cur": "JPY", "asof": f"재무 회사별 최신 연간·반기 · 주가 {jp_day.isoformat()}",
                  "niLabel": "순이익(최근 연간)", "rows": jp(load(jp_path), jp_volume(jq, jp_day), jp_sectors, jp_day)}
except Exception as e:  # noqa: BLE001 — 원인은 아래 traceback으로 남김
    traceback.print_exc()
    notes.append("이번 주에는 일본 목록을 만들지 못했습니다.")
    print(f"일본 탭 건너뜀: {type(e).__name__}: {str(e)[:150]}", flush=True)
tpl = (ROOT / "report/template.html").read_text(encoding="utf-8")
out = A / "netnet_candidates.html"
out.write_text(tpl.replace("/*DATA*/null", json.dumps(data, ensure_ascii=False))
               .replace("/*META*/null", json.dumps({"notes": notes}, ensure_ascii=False)), encoding="utf-8")
print(f"미국 확인 전 {sum(bool(r['hold']) for r in data['us']['rows'])}종목", flush=True)
print(out, {k: len(v["rows"]) for k, v in data.items()})
