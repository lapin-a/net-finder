"""주주 오너이익 시험 계산 (미국). cashflow.py us 가 만든 표 + SEC 평균주식수 + Alpaca 주가.

    python owner_earnings.py              # 기본 28곳 → data/analysis/edgar/오너이익_시험_미국.csv
    python owner_earnings.py AAPL MSFT    # 고른 곳만 화면에 (파일은 저장하지 않음)

오너이익 = 순이익 + 감가상각비 + 주식보상비용 − 자본지출
위대한 기업 = 오너이익 수익률 + 연 성장률 + 연 주식수 감소율 / 평범한 기업 = 최근 5년 평균 오너이익 수익률 + 주식수 감소율
겹침 없는 합 = 주식보상비용을 더하지 않은 수익률 + 그 성장률 (주식수 감소율을 더하지 않음)
빠진 자료가 있으면 그 값이 필요한 칸은 비우고 '비운 이유' 열에 적는다 (성장률은 이어진 6년, 평범한 기업은 이어진 5년이 모두 있어야 함).
성장률 = 최근 6개 회계연도의 앞 3년 평균 → 뒤 3년 평균, 연 단위. 상한 없이 그대로 더하므로 최근에 급성장한 회사는 결과가 아주 크게 나온다.
'현재 시가총액 < 내재가치' 조건은 아직 넣지 않음 (내재가치 계산 방법이 정해지지 않음).
"""
import csv
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests
from dotenv import load_dotenv

from cashflow import US_OLD_CIK
from collectors import AlpacaClient, EdgarClient

FOLDER = Path(__file__).resolve().parent / "data/analysis/edgar"
TICKERS = ("AAPL MSFT GOOGL AMZN NVDA META AVGO TSLA LLY WMT COST ORCL NFLX JNJ LIN CVX PG KO PEP HD MRK ABBV ADBE CRM CAT "
           "XOM CSCO MCD").split()


def growth(values: list[float | None]) -> float | None:
    """6개 연도의 앞 3년 평균 → 뒤 3년 평균, 연 성장률. 어느 쪽이 0 이하면 계산 불가."""
    if len(values) != 6 or None in values or sum(values[:3]) <= 0 or sum(values[3:]) <= 0:
        return None
    return (sum(values[3:]) / sum(values[:3])) ** (1 / 3) - 1


def last_in_a_row(rows: list[dict]) -> list[dict]:
    """최근 결산일부터 거꾸로, 1년씩 빠짐없이 이어진 행 (최대 6개)."""
    rows = sorted(rows, key=lambda r: r["결산일"])
    start = len(rows) - 1
    while start > 0 and len(rows) - start < 6:
        days = (date.fromisoformat(rows[start]["결산일"]) - date.fromisoformat(rows[start - 1]["결산일"])).days
        if not 350 <= days <= 380:
            break
        start -= 1
    return rows[start:]


def average_shares(edgar: EdgarClient, cik: str) -> list[dict]:
    """희석 평균주식수 공시 값 (요즘 희석 값을 내지 않는 회사는 기본 평균주식수). 회사 번호가 바뀐 곳은 예전 번호 것도."""
    found, outstanding = {"Diluted": [], "Basic": []}, []
    for number in [x for x in (US_OLD_CIK.get(cik), cik) if x]:
        facts = edgar.company_facts(number)["facts"]
        get = lambda group, tag: facts.get(group, {}).get(tag, {}).get("units", {}).get("shares", [])  # noqa: E731
        found["Diluted"] += get("us-gaap", "WeightedAverageNumberOfDilutedSharesOutstanding")
        found["Basic"] += get("us-gaap", "WeightedAverageNumberOfSharesOutstandingBasic")
        outstanding += get("dei", "EntityCommonStockSharesOutstanding")
    last = {k: max((x["end"] for x in v), default="") for k, v in found.items()}
    out = found["Diluted" if last["Diluted"][:4] >= last["Basic"][:4] else "Basic"]
    real = max(outstanding, key=lambda x: x["end"])["val"] if outstanding else 0
    # 주식수를 천·백만 주 단위로 잘못 적은 공시 (맥도날드 등): 표지의 발행주식수와 견줘 맞춤. 500배 안쪽 차이는 주식분할일 수 있어 둠
    return [{**x, "val": x["val"] * next((m for m in (1000, 10 ** 6) if real / 50 <= x["val"] * m <= real * 50), 1)}
            if 0 < x["val"] * 500 < real else x for x in out]


def share_counts(shares: list[dict], raw: list[dict], split: list[dict]) -> tuple[dict, float | None]:
    """({결산일: 그해 평균주식수}, 가장 최근 분기·연간 평균주식수). 둘 다 지금의 주식분할 기준."""
    close, adjusted = ({b["t"][:10]: b["c"] for b in bars} for bars in (raw, split))
    days = sorted(close.keys() & adjusted.keys())
    annual, quarter = {}, {}
    for x in shares if days else ():
        if x["filed"] < days[0] or x["form"] not in ("10-K", "10-K/A", "10-Q"):
            continue
        length = (date.fromisoformat(x["end"]) - date.fromisoformat(x["start"])).days
        kept = annual if 350 <= length <= 380 else quarter if 80 <= length <= 100 else None
        if kept is not None and x["filed"] >= kept.get(x["end"], (0, ""))[1]:
            day = next((d for d in days if d >= x["filed"]), days[-1])
            kept[x["end"]] = (x["val"] * close[day] / adjusted[day], x["filed"])  # 공시일 이후의 주식분할을 반영
    latest = max([*quarter, *annual], default=None)
    return {k: v[0] for k, v in annual.items()}, latest and (quarter.get(latest) or annual[latest])[0]


def company(ticker: str, rows: list[dict], shares: list[dict], raw: list[dict], split: list[dict]) -> dict:
    rows, why = last_in_a_row(rows), []
    annual, now = share_counts(shares, raw, split)
    price = raw[-1]["c"] if raw else None
    if not raw or not split:
        why.append("주가 없음")
    elif not now:
        why.append("주식수 없음")
    units = {r["통화"] for r in rows}
    dollar = units == {"USD"}
    if not dollar:  # 환율과 ADR 비율을 모르므로 달러로 견주는 값은 비움
        why.append(f"달러 공시가 아님({', '.join(sorted(units))})")
    cap = price * now if price and now and dollar else None
    if len(rows) < 6:
        why.append(f"이어진 회계연도 {len(rows)}개뿐")

    full, plain = [], []  # 주식보상비용을 더한 것, 더하지 않은 것
    for r in rows:
        income, depreciation, capex, stock = (float(r[k]) if r[k] else None for k in ("순이익", "감가상각비", "자본지출", "주식보상비용"))
        base = None if None in (income, depreciation, capex) else income + depreciation - capex
        plain.append(base)
        full.append(None if None in (base, stock) else base + stock)
        why += [f"{r['결산일'][:4]} {k} 없음" for k in ("순이익", "감가상각비", "자본지출", "주식보상비용") if not r[k]]
    count = [annual.get(r["결산일"]) for r in rows]
    start = next((i for i, c in enumerate(count) if c), len(rows) - 1)
    shrink = 1 - (count[-1] / count[start]) ** (1 / (len(rows) - 1 - start)) if count[-1] and start < len(rows) - 1 else None
    if now and shrink is None:
        why.append("주식수 감소율을 잴 연간 주식수 없음")
    elif now and start:
        why.append(f"주식수 감소율은 {rows[start]['결산일'][:4]}년부터")
    five = full[-5:] if len(full) >= 5 and None not in full[-5:] else None
    rate, rate_plain = (v[-1] / cap if cap and v[-1] is not None else None for v in (full, plain))
    up, up_plain = (growth(v) if len(units) == 1 else None for v in (full, plain))
    for name, v, g in (("성장률", full, up), ("성장률(주식보상 안 더함)", plain, up_plain)):
        if g is None and len(v) == 6 and None not in v:
            why.append(f"{name}: 3년 평균이 0 이하")
    add = lambda *v: None if None in v else sum(v)  # noqa: E731
    percent = lambda v: "" if v is None else round(v * 100, 1)  # noqa: E731
    billion = lambda v: "" if v is None or not dollar else round(v / 1e9, 1)  # noqa: E731
    return {
        "티커": ticker, "결산일": rows[-1]["결산일"], "주가": price or "", "주가일": raw[-1]["t"][:10] if raw else "",
        "시가총액_십억달러": billion(cap),
        "오너이익_십억달러": billion(full[-1]), "오너이익_주식보상안더함_십억달러": billion(plain[-1]),
        "오너이익수익률(%)": percent(rate), "연성장률(%)": percent(up), "주식수감소율(%)": percent(shrink),
        "위대한기업(%)": percent(add(rate, up, shrink)),
        "평범한기업(%)": percent(add(sum(five) / 5 / cap if five and cap else None, shrink)),
        "수익률_주식보상안더함(%)": percent(rate_plain), "연성장률_주식보상안더함(%)": percent(up_plain),
        "겹침없는합(%)": percent(add(rate_plain, up_plain)),
        "비운 이유": ", ".join(why),
    }


def main(tickers: list[str]) -> None:
    load_dotenv(Path(__file__).resolve().parent / ".env")
    chosen = tickers or TICKERS
    table = {t: [] for t in chosen}
    with open(FOLDER / "현금흐름_연간.csv", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            if r["티커"] in table:
                table[r["티커"]].append(r)
    for t in [t for t in chosen if not table[t]]:
        print(f"{t}: 현금흐름_연간.csv에 없음")
    chosen = [t for t in chosen if table[t]]
    if not chosen:
        sys.exit("계산할 회사가 없음 (결과 파일은 그대로 둠)")
    edgar = EdgarClient(os.environ["EDGAR_USER_AGENT"])
    alpaca = AlpacaClient(os.environ["ALPACA_KEY_ID"], os.environ["ALPACA_SECRET_KEY"])
    today = datetime.now(timezone.utc).date()  # 한국 날짜로 어제는 미국에서 아직 장중일 수 있음
    period = (str(today - timedelta(days=6 * 366)), str(today - timedelta(days=1)), "1Day")
    raw, split = alpaca.bars(chosen, *period, "raw"), alpaca.bars(chosen, *period, "split")

    def shares(ticker):
        try:
            return average_shares(edgar, table[ticker][0]["CIK"])
        except requests.RequestException as e:
            print(f"{ticker}: 주식수를 못 받음 ({type(e).__name__})")
            return []

    with ThreadPoolExecutor(5) as pool:
        found = dict(zip(chosen, pool.map(shares, chosen)))
    out = [company(t, table[t], found[t], raw.get(t, []), split.get(t, [])) for t in chosen]
    print("티커   수익률  성장률  감소율 | 위대 | 평범 | 겹침 없음")
    for o in out:
        print(f"{o['티커']:5} {o['오너이익수익률(%)']!s:>6} {o['연성장률(%)']!s:>6} {o['주식수감소율(%)']!s:>6} | "
              f"{o['위대한기업(%)']!s:>5} | {o['평범한기업(%)']!s:>5} | {o['겹침없는합(%)']!s:>5}  {o['비운 이유']}")
    if not tickers:
        path = FOLDER / "오너이익_시험_미국.csv"
        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, list(out[0]))
            w.writeheader()
            w.writerows(out)
        print(path)


if __name__ == "__main__":
    main([t.upper() for t in sys.argv[1:]])
