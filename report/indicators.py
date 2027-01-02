"""이번 주 경제 지표 표 (한국·미국·일본의 금리·환율·물가). 발표 기관에서 직접 받고, 표는 코드가 만든다 (해석 없음).

    python report/indicators.py 2026-12-19 2026-12-25

매주 같은 지표를 모두 싣는다. 금리·환율은 기간 끝까지의 마지막 값과 기간 시작 전 마지막 값, 물가는 가장 최근 달과 그 전달의
전년 같은 달 대비 상승률(지수에서 계산).
한국은행 ECOS는 .env에 ECOS_API_KEY가 있으면 쓰고, 없으면 공개 시험 키 'sample'(한 번에 10행)로 받는다.
"""
import csv
import io
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta

import requests

ECOS = "https://ecos.bok.or.kr/"
NYFED = "https://www.newyorkfed.org/markets/reference-rates/effr"
TREASURY = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/TextView"
            "?type=daily_treasury_yield_curve")
BLS = "https://www.bls.gov/cpi/"
BOJ = "https://www.stat-search.boj.or.jp/index_en.html"
MOF = "https://www.mof.go.jp/english/policy/jgbs/reference/interest_rate/index.htm"


def fetch(url: str, **params) -> requests.Response:
    for attempt in range(3):
        try:
            r = requests.get(url, params=params or None, timeout=40)
            if r.status_code == 200:
                return r
            error = f"HTTP {r.status_code}"
        except (requests.ConnectionError, requests.Timeout) as e:
            error = type(e).__name__
        time.sleep(2 ** (attempt + 1))
    raise RuntimeError(error)  # 주소는 적지 않음 (ECOS 키가 들어 있음)


def ecos(stat: str, item: str, cycle: str, first: str, last: str) -> dict[str, float]:
    key = os.getenv("ECOS_API_KEY") or "sample"
    d = fetch(f"https://ecos.bok.or.kr/api/StatisticSearch/{key}/json/kr/1/10/{stat}/{cycle}/{first}/{last}/{item}").json()
    if "StatisticSearch" not in d:
        raise RuntimeError(f"ECOS {d.get('RESULT')}")
    found = d["StatisticSearch"]
    if found["list_total_count"] > 10:
        raise RuntimeError(f"ECOS {stat} {found['list_total_count']}행 (10행까지만 받음)")
    return {r["TIME"]: float(r["DATA_VALUE"]) for r in found["row"]}


def ecos_daily(stat, item, start, end):
    """기간과 그 앞을 10일 이하씩 나눠 받음 (시험 키가 한 번에 10행). 앞쪽은 명절 연휴를 넘게 20일."""
    out = {}
    for first, last in ((start - timedelta(20), start - timedelta(11)), (start - timedelta(10), start - timedelta(1)),
                        (start, end)):
        try:
            rows = ecos(stat, item, "D", f"{first:%Y%m%d}", f"{last:%Y%m%d}")
        except RuntimeError as e:
            if "INFO-200" not in str(e):  # 해당하는 데이터 없음 (연휴)
                raise
            rows = {}
        out |= {datetime.strptime(k, "%Y%m%d").date(): v for k, v in rows.items()}
    return out


def month_back(year: int, month: int, n: int) -> str:
    i = year * 12 + month - 1 - n
    return f"{i // 12}{i % 12 + 1:02d}"


def ecos_monthly(stat, item, end):
    out = {}
    for shift in (0, 12):
        out |= ecos(stat, item, "M", month_back(end.year, end.month, shift + 5), month_back(end.year, end.month, shift))
    return out


def fed(start, end):
    d = fetch("https://markets.newyorkfed.org/api/rates/unsecured/effr/search.json",
              startDate=(start - timedelta(20)).isoformat(), endDate=end.isoformat()).json()
    return {date.fromisoformat(r["effectiveDate"]): (r["targetRateFrom"], r["targetRateTo"]) for r in d["refRates"]}


def treasury(start, end):
    out = {}
    for year in sorted({(start - timedelta(20)).year, end.year}):
        try:
            text = fetch("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv/"
                         f"{year}/all", type="daily_treasury_yield_curve", field_tdr_date_value=year, _format="csv").text
        except RuntimeError as e:
            if out and "404" in str(e):  # 새해 첫 자료가 나오기 전에는 그해 파일이 없음
                continue
            raise
        for r in csv.DictReader(io.StringIO(text)):
            out[datetime.strptime(r["Date"], "%m/%d/%Y").date()] = {k: float(r[k]) for k in ("2 Yr", "10 Yr") if r[k]}
    return out


def bls(end):
    d = fetch("https://api.bls.gov/publicAPI/v1/timeseries/data/CUUR0000SA0").json()
    if d["status"] != "REQUEST_SUCCEEDED":
        raise RuntimeError(f"BLS {d['message']}")
    rows = {f"{r['year']}{r['period'][1:]}": r["value"] for r in d["Results"]["series"][0]["data"] if r["period"] != "M13"}
    return {k: float(v) for k, v in rows.items() if k <= f"{end:%Y%m}" and v not in ("-", "")}


def boj(db, code, start, end):
    d = fetch("https://www.stat-search.boj.or.jp/api/v1/getDataCode", format="json", lang="en", db=db, code=code,
              startDate=f"{start - timedelta(20):%Y%m}", endDate=f"{end:%Y%m}").json()
    v = d["RESULTSET"][0]["VALUES"]
    return {datetime.strptime(str(k), "%Y%m%d").date(): x for k, x in zip(v["SURVEY_DATES"], v["VALUES"]) if x is not None}


def mof(start, end):
    base = "https://www.mof.go.jp/english/policy/jgbs/reference/interest_rate/"
    out = {}
    for path in ("historical/jgbcme_all.csv", "jgbcme.csv"):  # 지난달까지 + 이번 달
        lines = fetch(base + path).text.splitlines()
        for r in csv.DictReader(lines[1:]):
            try:
                day = datetime.strptime(r["Date"], "%Y/%m/%d").date()
                out[day] = {k: float(r[k]) for k in ("2Y", "10Y")}
            except (ValueError, TypeError):  # 빈 줄·각주·'-'
                continue
    return {k: v for k, v in out.items() if k <= end}


def pick(series: dict, start: date, end: date):
    """(기간 전 마지막 날, 기간 끝까지 마지막 날). 기간 안에 새 값이 없으면 오류로 본다."""
    before, now = [d for d in series if d < start], [d for d in series if start <= d <= end]
    if not before or not now:
        raise RuntimeError(f"값 없음 (받은 날짜 {min(series, default='-')} ~ {max(series, default='-')})")
    return max(before), max(now)


def signed(x: float, digits: int, unit: str) -> str:
    return "변동 없음" if round(x, digits) == 0 else f"{x:+,.{digits}f}{unit}"


def day_text(d: date) -> str:
    return f"{d.month}/{d.day}"


def market_row(country, name, url, start, end, get, unit, digits, change_unit):
    series = get()
    a, b = pick(series, start, end)
    x, y = series[a], series[b]
    if isinstance(x, tuple):  # 목표 범위
        show = lambda v: f"{v[0]:.2f}~{v[1]:.2f}{unit}"  # noqa: E731
        change = signed(y[1] - x[1], digits, change_unit)
    else:
        show = lambda v: f"{v:,.{digits}f}{unit}"  # noqa: E731
        change = signed(y - x, digits, change_unit)
    return [country, f"[{name}]({url})", f"{show(x)} ({day_text(a)})", f"{show(y)} ({day_text(b)})", change]


def cpi_row(country, url, get):
    s = get()

    def yoy(ym):
        base = s.get(f"{int(ym[:4]) - 1}{ym[4:]}")
        return None if ym not in s or base is None else round((s[ym] / base - 1) * 100, 1)

    last = max(s)
    prev = month_back(int(last[:4]), int(last[4:]), 1)
    a, b = yoy(prev), yoy(last)
    if b is None:
        raise RuntimeError(f"{last} 전년 값 없음")
    show = lambda v, ym: "계산 못 함" if v is None else f"{v:.1f}%"  # noqa: E731
    return [country, f"[소비자물가 전년 같은 달 대비]({url})", f"{show(a, prev)} ({int(prev[4:])}월)",
            f"{show(b, last)} ({int(last[4:])}월)", "-" if a is None else signed(b - a, 1, "%p")]


def table(start: date, end: date) -> tuple[str, list[str]]:
    """(마크다운 표, 오류 목록). 못 받은 지표는 표에 '확인 못 함'으로 남긴다."""
    shared = {}
    with ThreadPoolExecutor(6) as pool:
        for name, func in (("treasury", treasury), ("mof", mof)):  # 표 두 줄이 같은 자료를 씀
            shared[name] = pool.submit(func, start, end)

        def part(name, col):
            return lambda: {d: v[col] for d, v in shared[name].result().items() if col in v}

        def m(*args):
            return args[:2], lambda: market_row(*args[:3], start, end, *args[3:])

        def c(country, url, get):
            return (country, "소비자물가 전년 같은 달 대비"), lambda: cpi_row(country, url, get)

        jobs = [
            m("한국", "기준금리", ECOS, lambda: ecos_daily("722Y001", "0101000", start, end), "%", 2, "%p"),
            m("한국", "국고채 3년", ECOS, lambda: ecos_daily("817Y002", "010200000", start, end), "%", 3, "%p"),
            m("한국", "국고채 10년", ECOS, lambda: ecos_daily("817Y002", "010210000", start, end), "%", 3, "%p"),
            m("한국", "원/달러 매매기준율", ECOS, lambda: ecos_daily("731Y001", "0000001", start, end), "원", 1, "원"),
            c("한국", ECOS, lambda: ecos_monthly("901Y009", "0", end)),
            m("미국", "연방기금금리 목표 범위", NYFED, lambda: fed(start, end), "%", 2, "%p"),
            m("미국", "국채 2년", TREASURY, part("treasury", "2 Yr"), "%", 2, "%p"),
            m("미국", "국채 10년", TREASURY, part("treasury", "10 Yr"), "%", 2, "%p"),
            c("미국", BLS, lambda: bls(end)),
            m("일본", "무담보 콜금리(익일물)", BOJ, lambda: boj("FM01", "STRDCLUCON", start, end), "%", 3, "%p"),
            m("일본", "국채 2년", MOF, part("mof", "2Y"), "%", 3, "%p"),
            m("일본", "국채 10년", MOF, part("mof", "10Y"), "%", 3, "%p"),
            m("일본", "엔/달러 (도쿄 17시)", BOJ, lambda: boj("FM08", "FXERD04", start, end), "엔", 2, "엔"),
            c("일본", ECOS, lambda: ecos_monthly("902Y008", "JP", end)),
        ]
        futures = [(label, pool.submit(job)) for label, job in jobs]
        rows, errors = [], []
        for (country, name), future in futures:
            try:
                rows.append(future.result())
            except Exception as e:  # noqa: BLE001
                errors.append(f"경제지표 {country} {name}: {type(e).__name__} {str(e)[:120]}")
                rows.append([country, name, "확인 못 함", "확인 못 함", "-"])
    lines = ["| 나라 | 지표 | 이전 값 | 최근 값 | 변화 |", "| --- | --- | --- | --- | --- |"]
    return "\n".join(lines + ["| " + " | ".join(r) + " |" for r in rows]), errors


if __name__ == "__main__":
    from pathlib import Path

    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
    text, problems = table(date.fromisoformat(sys.argv[1]), date.fromisoformat(sys.argv[2]))
    print(text, *problems, sep="\n")
