"""내재가치 시험 계산 (미국 28곳): 지난 10년 오너이익의 성장률로 앞으로 10년을 예측한다.

    python owner_earnings.py     # 먼저 (시가총액)
    python intrinsic_value.py    # → data/analysis/edgar/내재가치_시험_미국.csv

성장률 = 이어진 10개 회계연도의 앞 3년 평균 → 뒤 3년 평균, 연 단위 (가운데 해 사이가 7년). 상한 없음.
예측 = 최근 해 오너이익 × (1 + 성장률)^n, n = 1~10.
내재가치 = 예측한 10년 치를 원하는 수익률로 깎아 더한 값 + 10년 뒤 회사의 값(같은 수익률로 깎음).
REQUIRED_RETURN이 정해지지 않아(None) 내재가치와 '시가총액 < 내재가치'는 빈칸이다. 숫자(예: 0.1)를 넣으면 계산된다.
10년 뒤 회사의 값 = 10년째 오너이익 ÷ 수익률 (그 뒤로는 이익이 더 늘지 않고 이어진다고 봄. 2027-01-02에 정함).
10년 자료가 모자라거나, 앞·뒤 3년 평균이나 최근 해가 0 이하면 빈칸으로 두고 까닭을 적는다.
"""
import csv
import sys

from owner_earnings import FOLDER, TICKERS, last_in_a_row

REQUIRED_RETURN = None  # 원하는 수익률. 사용자가 정하면 넣는다
YEARS = 10
COLUMNS = ["티커", "결산일", "오너이익_십억달러", "10년성장률(%)", "10년뒤_배수", *(f"예측_{n}년뒤_십억달러" for n in range(1, YEARS + 1)),
           "시가총액_십억달러", "원하는수익률(%)", "내재가치_십억달러", "시가총액<내재가치", "비운 이유"]


def growth(values: list[float | None]) -> float | None:
    """10개 연도의 앞 3년 평균 → 뒤 3년 평균, 연 성장률."""
    if len(values) != YEARS or None in values or sum(values[:3]) <= 0 or sum(values[-3:]) <= 0:
        return None
    return (sum(values[-3:]) / sum(values[:3])) ** (1 / (YEARS - 3)) - 1


def project(last: float | None, rate: float | None) -> list[float] | None:
    if last is None or rate is None or last <= 0:
        return None
    return [last * (1 + rate) ** n for n in range(1, YEARS + 1)]


def value(flows: list[float] | None, required: float | None) -> float | None:
    if not flows or required is None or required <= 0:
        return None
    return sum(f / (1 + required) ** n for n, f in enumerate(flows, 1)) + flows[-1] / required / (1 + required) ** len(flows)


def company(ticker: str, rows: list[dict], cap: float | None, required: float | None = None) -> dict:
    rows, why = last_in_a_row(rows, YEARS), []
    earnings = []
    for r in rows:
        v = [float(r[k]) if r[k] else None for k in ("순이익", "감가상각비", "주식보상비용", "자본지출")]
        earnings.append(None if None in v else v[0] + v[1] + v[2] - v[3])
    for k in ("순이익", "감가상각비", "주식보상비용", "자본지출"):
        gone = [r["결산일"][:4] for r in rows if not r[k]]
        if gone:
            why.append(f"{k} 없음({gone[0]}~{gone[-1]} 중 {len(gone)}년)" if len(gone) > 1 else f"{gone[0]} {k} 없음")
    if len(rows) < YEARS:
        why.append(f"이어진 회계연도 {len(rows)}개뿐")
    if {r["통화"] for r in rows} != {"USD"}:
        why.append("달러 공시가 아님")
        earnings = [None] * len(rows)
    rate = growth(earnings)
    if rate is None and len(earnings) == YEARS and None not in earnings:
        why.append("앞 또는 뒤 3년 평균이 0 이하")
    if earnings[-1] is not None and earnings[-1] <= 0:
        why.append("최근 해 오너이익이 0 이하")
    flows = project(earnings[-1], rate)
    worth = value(flows, required)
    if flows and required is None:
        why.append("원하는 수익률이 아직 정해지지 않음")
    if worth is not None and cap is None:
        why.append("시가총액 없음")
    billion = lambda v: "" if v is None else round(v / 1e9, 1)  # noqa: E731
    return {
        "티커": ticker, "결산일": rows[-1]["결산일"], "오너이익_십억달러": billion(earnings[-1]),
        "10년성장률(%)": "" if rate is None else round(rate * 100, 1),
        "10년뒤_배수": "" if not flows else round(flows[-1] / earnings[-1], 1),
        **{f"예측_{n}년뒤_십억달러": billion(flows[n - 1]) if flows else "" for n in range(1, YEARS + 1)},
        "시가총액_십억달러": billion(cap), "원하는수익률(%)": "" if required is None else round(required * 100, 1),
        "내재가치_십억달러": billion(worth),
        "시가총액<내재가치": "" if worth is None or cap is None else "예" if cap < worth else "아니요",
        "비운 이유": ", ".join(why),
    }


def main() -> None:
    table = {t: [] for t in TICKERS}
    with open(FOLDER / "현금흐름_연간_비운버전.csv", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            if r["티커"] in table:
                table[r["티커"]].append(r)
    with open(FOLDER / "오너이익_시험_미국.csv", encoding="utf-8-sig") as f:
        caps = {r["티커"]: float(r["시가총액_십억달러"]) * 1e9 for r in csv.DictReader(f) if r["시가총액_십억달러"]}
    missing = [t for t in TICKERS if not table[t]]
    if missing:
        sys.exit(f"현금흐름 표에 없는 회사: {missing}")
    out = [company(t, table[t], caps.get(t), REQUIRED_RETURN) for t in TICKERS]
    path = FOLDER / "내재가치_시험_미국.csv"
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, COLUMNS)
        w.writeheader()
        w.writerows(out)
    for o in out:
        print(f"{o['티커']:5} 최근 {o['오너이익_십억달러']!s:>6} | 성장 {o['10년성장률(%)']!s:>5}% | 10년 뒤 {o['예측_10년뒤_십억달러']!s:>8} "
              f"({o['10년뒤_배수']!s}배)  {o['비운 이유']}")
    print(f"성장률과 예측 {sum(o['10년뒤_배수'] != '' for o in out)}/{len(out)}곳 → {path}")


if __name__ == "__main__":
    main()
