"""계산 시험: 손으로 답을 아는 작은 예제와, 공시로 확인한 실제 사례(CISS·HAO 등). API 호출과 data 폴더 없이 돈다.

    python test_calc.py   # 실패가 있으면 종료 코드 1

오너이익·감가상각비·주식수 감소율(owner_earnings.py·cashflow.py), 10년 예측과 내재가치(intrinsic_value.py),
미국 '확인 전' 고르기(report/hold.py), 한국 변화표(report/history.py), manual_shares.csv에 기준일보다 늦은 공시가 섞였는지.
"""
import csv
import re
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "report"))
import cashflow  # noqa: E402
import history  # noqa: E402
import intrinsic_value as iv  # noqa: E402
import owner_earnings as oe  # noqa: E402
from backup_jquants import backup  # noqa: E402
from hold import us_hold  # noqa: E402

failures = []


def check(name, got, want):
    ok = abs(got - want) < 1e-6 if isinstance(got, float) and isinstance(want, (int, float)) else got == want
    print(f"{'ok  ' if ok else 'FAIL'} {name}{'' if ok else f' — 나온 값 {got!r}, 맞는 값 {want!r}'}")
    if not ok:
        failures.append(name)


# ---------------------------------------------------------------- 오너이익

def year(y, income=100e9, dep=20e9, capex=30e9, stock=0.0, unit="USD"):
    text = lambda v: "" if v is None else str(v)  # noqa: E731
    return {"결산일": f"{y}-12-31", "통화": unit, "순이익": text(income), "감가상각비": text(dep), "자본지출": text(capex), "주식보상비용": text(stock)}


def shares(y, n, filed=None):
    return {"start": f"{y}-01-01", "end": f"{y}-12-31", "val": n, "filed": filed or f"{y + 1}-02-15", "form": "10-K"}


def bars(split_day=None, factor=1.0):
    """2020~2026 매일 종가 10달러. split_day 전 값은 분할 반영 종가만 factor로 나눔."""
    days = [(date(2020, 1, 2) + timedelta(days=k)).isoformat() for k in range(2540)]
    return ([{"t": d, "c": 10.0} for d in days],
            [{"t": d, "c": 10.0 / (factor if split_day and d < split_day else 1)} for d in days])


raw, same = bars()
six, count = [year(y) for y in range(2020, 2026)], [shares(y, 1e9) for y in range(2020, 2026)]
r = oe.company("X", six, count, raw, same)
check("오너이익 100 + 20 + 0 − 30 = 90", r["오너이익_십억달러"], 90.0)
check("수익률 90 ÷ (10달러 × 10억 주) = 900%", r["오너이익수익률(%)"], 900.0)
r = oe.company("X", [*six[:5], year(2025, stock=None)], count, raw, same)
check("주식보상비용이 없으면 0으로 치지 않고 빈칸", (r["오너이익_십억달러"], r["위대한기업(%)"], r["평범한기업(%)"]), ("", "", ""))
r = oe.company("X", six[1:], count[1:], raw, same)
check("5년뿐이면 평범한 기업만 계산", (r["위대한기업(%)"], r["평범한기업(%)"]), ("", 900.0))
# 10주 → 1주 병합 (2024-06-01): 병합 전 공시 100억 주 = 지금 10억 주 → 감소율 0
merged_raw, merged_split = bars("2024-06-01", 0.1)
r = oe.company("X", six, [shares(y, 1e10 if y < 2024 else 1e9) for y in range(2020, 2026)], merged_raw, merged_split)
check("10:1 병합은 주식수 감소로 치지 않음", r["주식수감소율(%)"], 0.0)
r = oe.company("X", six, [shares(y, 1e9 * 0.9 ** (y - 2020)) for y in range(2020, 2026)], raw, same)
check("해마다 10%씩 줄면 감소율 10%", r["주식수감소율(%)"], 10.0)
check("성장률: 앞 3년 평균 100 → 뒤 3년 평균 800, 3년이면 연 100%", oe.growth([100, 100, 100, 800, 800, 800]), 1.0)


def depreciation(have, years=(2024,)):
    entries = {"us-gaap|USD": {f"{y}-12-31": {t: [v, "a"] for t, v in {"NetIncomeLoss": 50, **have}.items()} for y in years}}
    return cashflow.us_rows(entries)[-1].get("감가상각비")


check("감가상각비 합계 30, 유형 20, 무형 10 → 30 (두 번 더하지 않음)",
      depreciation({"DepreciationDepletionAndAmortization": 30, "Depreciation": 20, "AmortizationOfIntangibleAssets": 10}), 30)
check("합계가 없으면 유형 20 + 무형 10", depreciation({"Depreciation": 20, "AmortizationOfIntangibleAssets": 10}), 30)
check("합계 5가 무형자산 상각 10보다 작으면 빈칸",
      depreciation({"DepreciationAndAmortization": 5, "AmortizationOfIntangibleAssets": 10}), None)

# ---------------------------------------------------------------- 10년 예측·내재가치

check("10년 성장률: 앞 3년 평균 100 → 뒤 3년 평균 12,800, 7년이면 연 100%", iv.growth([100] * 3 + [1] * 4 + [12800] * 3), 1.0)
check("10년에서 하나라도 비면 계산 안 함", iv.growth([100] * 9 + [None]), None)
check("9년뿐이면 계산 안 함", iv.growth([100] * 9), None)
check("앞 3년 평균이 0 이하면 계산 안 함", iv.growth([-100, 50, 50] + [100] * 7), None)
check("최근 해가 적자면 예측하지 않음 (100·100·100·200·200·−10)", iv.project(-10, 0.09), None)
check("예측: 100이 연 10%씩 → 1년 뒤 110, 10년 뒤 259", [round(v) for v in iv.project(100, 0.1)][::9], [110, 259])
check("수익률을 정하지 않으면 내재가치 없음", iv.value([100.0] * 10, None), None)
check("성장 0%, 수익률 10%면 100 ÷ 0.1 = 1,000", round(iv.value([100.0] * 10, 0.1), 6), 1000.0)
ten = [year(y) for y in range(2016, 2026)]
r = iv.company("X", ten, 800e9)
check("수익률이 없으면 예측만 채우고 판정은 빈칸", (r["예측_10년뒤_십억달러"], r["내재가치_십억달러"], r["시가총액<내재가치"]), (90.0, "", ""))
r = iv.company("X", ten, 800e9, 0.1)
check("수익률만 넣으면 계산됨: 90 ÷ 0.1 = 900 > 시가총액 800", (r["내재가치_십억달러"], r["시가총액<내재가치"]), (900.0, "예"))
check("한 해가 빠지면 이어진 해만", iv.company("X", ten[:4] + ten[5:], 1e9)["10년성장률(%)"], "")

# ---------------------------------------------------------------- 미국 '확인 전' (공시로 확인한 실제 사례)

with open(ROOT / "manual_hold.csv", encoding="utf-8-sig") as f:
    manual = {m["티커"]: m for m in csv.DictReader(f)}


def held(t, base, ratio, mcap, split="", prices=None, known=None):
    row = {"티커": t, "종료일": base, "발행주식수_기준일": base, "시총÷순유동자산": ratio, "시가총액": mcap, "분할보정": split}
    return us_hold(row, "2026-11", prices or {}, manual if known is None else known)


check("CISS: 24주로 계산된 값(공시 115만 주)은 확인 전", bool(held("CISS", "2025-12-31", "0.0", "33")), True)
check("HAO: 5,556주로 계산된 값(공시 64만 주)은 확인 전", bool(held("HAO", "2026-06-30", "0.001", "80000")), True)
check("CISS·HAO는 직접 적은 목록이 없어도 걸림",
      (bool(held("CISS", "2025-12-31", "0.0", "33", known={})), bool(held("HAO", "2026-06-30", "0.001", "80000", known={}))), (True, True))
check("EJH: 조건에는 안 걸리지만 직접 적은 목록으로 확인 전",
      (held("EJH", "2026-06-30", "0.011", "1200000", known={}), bool(held("EJH", "2026-06-30", "0.011", "1200000"))), ([], True))
check("확인일 뒤의 주식수를 쓰면 풀림", held("EJH", "2026-11-30", "0.26", "30000000"), [])
month = lambda c, v=100: {"종가(분할반영)": str(c), "거래량": str(v)}  # noqa: E731
fell = {"2026-06": month(10), "2026-11": month(3)}
check("병합 뒤 주가가 1/3 아래면 확인 전, 병합이 없으면 아님",
      (bool(held("X", "2026-06-30", "0.3", "5e6", "2026-06-30 이후 병합 반영: 주식수 ×0.05", fell)), held("X", "2026-06-30", "0.3", "5e6", "", fell)),
      (True, []))
still = {m: month(1, 0) for m in ("2026-09", "2026-10", "2026-11")}
check("석 달 거래량 0이면 확인 전", bool(held("X", "2026-06-30", "0.3", "5e6", "", still)), True)

# ---------------------------------------------------------------- manual_shares.csv: 기준일 뒤에 나온 공시

LATE = {"FTFT"}  # 이미 아는 것: 10/8 공시를 기준일 9/30으로 적어 2026-09 목록에 미래 자료가 들어감
late = set()
with open(ROOT / "manual_shares.csv", encoding="utf-8-sig") as f:
    for m in csv.DictReader(f):
        filed = re.search(r"\d{4}-\d\d-\d\d", m["출처"])
        if filed and filed[0][:7] > m["기준일"][:7] and m["발행주식수"]:
            late.add(m["티커"])
check("수동 주식수의 공시 월이 기준일 월보다 늦은 곳은 이미 아는 FTFT뿐", sorted(late - LATE), [])

# ---------------------------------------------------------------- 미국 주식수: 수동 값 고르기, 섞인 주가 캐시

import main  # noqa: E402


def manual_used(source, base, as_of="2026-11-30"):
    """SIDU: 공시 8/12 현재 101,225,326주. 자동 값의 출처·기준일에 따라 어느 쪽을 쓰는지."""
    latest = {"SIDU": {"종료일": "2026-06-30", "발행주식수_기준일": base, "발행주식수_출처": source}}
    market = {"SIDU": {"close": 1.0, "shares": 85267410.0, "mktcap": 85267410.0}}
    main._manual_shares(latest, market, {"SIDU": 1.0}, date.fromisoformat(as_of))
    return round(market["SIDU"]["shares"])


check("수동 주식수: 가중평균보다 먼저, 더 늦은 표지 값보다는 나중, 기준월 뒤 값은 안 씀",
      (manual_used("가중평균", "2026-08-13"), manual_used("표지", "2026-08-13"), manual_used("가중평균", "2026-08-13", "2026-07-31")),
      (101225326, 85267410, 85267410))


class OldBars:
    """12월 1:5 병합 전에 받아 둔 11월 일봉 (11/10에 1:10 병합)."""
    def __init__(self, *a, **k): pass

    def bars(self, symbols, start, end, timeframe, adjustment):
        close = {"2026-11-05": (1, 10), "2026-11-30": (10, 10)}
        return {symbols[0]: [{"t": d, "c": v[adjustment == "split"]} for d, v in close.items()]}


kept, main.AlpacaClient = main.AlpacaClient, OldBars
market = {"X": {"close": 10, "shares": 1000.0, "mktcap": 10000.0}}
main._split_adjust({"X": {"발행주식수_기준일": "2026-11-05"}}, market, {("X", "2026-10"): 0.02, ("X", "2026-11"): 0.2}, "2026-11")
main.AlpacaClient = kept
check("병합 전에 받은 일봉과 병합 뒤 월봉이 섞여도 기준일 뒤 병합(1:10)만 반영", round(market["X"]["shares"], 6), 100.0)

# ---------------------------------------------------------------- 미국 우선주: 종류별로만 적은 금액, 보통주처럼 나눠 받는 우선주

import analysis  # noqa: E402


def xbrl(*facts):
    """(항목, 종류 또는 None, 값, 단위) → XBRL 인스턴스. 기간 말 2026-09-30."""
    body = ""
    for i, (tag, member, value, unit) in enumerate(facts):
        seg = (f'<entity><segment><xbrldi:explicitMember dimension="us-gaap:StatementClassOfStockAxis">x:{member}'
               "</xbrldi:explicitMember></segment></entity>") if member else ""
        body += (f'<context id="c{i}">{seg}<period><instant>2026-09-30</instant></period></context>'
                 f'<g:{tag} contextRef="c{i}" unitRef="{unit}">{value}</g:{tag}>')
    return ('<xbrl xmlns="http://www.xbrl.org/2003/instance" xmlns:xbrldi="http://xbrl.org/2006/xbrldi" xmlns:g="g">'
            '<unit id="usd"><measure>iso4217:USD</measure></unit><unit id="sh"><measure>shares</measure></unit>' + body + "</xbrl>").encode()


taox = xbrl(("TemporaryEquityCarryingAmountAttributableToParent", "SeriesDPreferredStockMember", 686026, "usd"),
            ("TemporaryEquityLiquidationPreference", "SeriesDPreferredStockMember", 678562, "usd"),
            ("TemporaryEquityCarryingAmountAttributableToParent", "SeriesEPreferredStockMember", 4187535, "usd"),
            ("TemporaryEquityLiquidationPreference", "SeriesEConvertiblePreferredStockMember", 9050000, "usd"))
check("우선주: 종류마다 청산가치·장부가 중 큰 값의 합 (TAOX)", analysis.xbrl_preferred(taox, "2026-09-30")["amount"], 686026 + 9050000)
check("우선주: 액면가만 적은 종류는 주식수를 알림 (KIDZ)", analysis.xbrl_preferred(xbrl(
    ("PreferredStockValue", "SeriesAPreferredStockMember", 52, "usd"),
    ("PreferredStockSharesOutstanding", "SeriesAPreferredStockMember", 522801, "sh")), "2026-09-30"), {"amount": 52, "unit": "USD", "shares": 522801})
check("우선주: 가진 남의 우선주는 안 셈 (GXAI), 없으면 None",
      (analysis.xbrl_preferred(xbrl(("PreferredStockValue", "SeriesEPreferredStockMember", 25000, "usd")), "2026-09-30")["amount"],
       analysis.xbrl_preferred(xbrl(), "2026-09-30")), (0, None))
check("ADS 비율: 글자가 붙은 명칭도 48 (FENG)", analysis.ads_ratio_from_title(
    "American Depositary Shares, each representing forty-eightClass A ordinary shares"), 48)
pref_rows = {"JSPR": {"CIK": "0", "종료일": "2026-09-30", "우선주": ""}}
pref_market = {"JSPR": {"close": 10.0, "shares": 1109133.0, "mktcap": 11091330.0}}
main._apply_preferred(None, pref_rows, pref_market, ["JSPR"], {}, "2026-11", date(2026, 11, 30))
check("우선주: 보통주와 같은 순위면 금액을 안 빼고 주식수에 더함 (JSPR)",
      (pref_market["JSPR"]["shares"], pref_rows["JSPR"]["우선주"]), (1109133.0 + 19397442, "0"))
real_xbrl = main._xbrl_preferred
main._xbrl_preferred = lambda *a: {"amount": 4, "unit": "USD", "shares": 420}
unknown = main._apply_preferred(None, {"KPRX": {"CIK": "0", "종료일": "1999-09-30", "우선주": "4"}}, {}, ["KPRX"], {}, "2026-11", date(2026, 11, 30))
main._xbrl_preferred = real_xbrl
check("우선주: 액면가만 있으면 '확인 전' (KPRX)", unknown, {"KPRX": "확인 전: 우선주 420주의 먼저 받는 금액 미확인"})

# ---------------------------------------------------------------- 한국 재무: 통화, 단위, 결산월, 자기주식

import analysis  # noqa: E402


def dart_rows(year, code):
    """가짜 다중회사 응답. A: 위안화 회사, B: 2025 사업보고서만 단위가 1,000배(신영스팩11호), C: 6월 결산."""
    def acct(corp, ca, tl, ni, day, unit="KRW"):
        return [{"corp_code": corp, "fs_div": "CFS", "sj_div": s, "account_nm": n, "thstrm_amount": f"{v:,}", "thstrm_add_amount": "",
                 "currency": unit, "thstrm_dt": f"{day} 현재"}
                for s, n, v in (("BS", "유동자산", ca), ("BS", "부채총계", tl), ("IS", "당기순이익", ni))]
    month = {"11013": "03.31", "11012": "06.30", "11014": "09.30", "11011": "12.31"}[code]
    june = {"11013": f"{year}.09.30", "11012": f"{year}.12.31", "11014": f"{year}.03.31", "11011": f"{year}.06.30"}[code]
    k = 1000 if (year, code) == ("2025", "11011") else 1
    return [*acct("A", 300, 100, 10, f"{year}.{month}", "CNY"), *acct("B", 2229226648 * k, 1956836648 * k, 5 * k, f"{year}.{month}"),
            *acct("C", 50, 20, 1, june)]


class Dart:
    def multi_major_accounts(self, corps, year, code):
        return dart_rows(year, code)


kr_all = analysis.dart_multi_records(Dart(), ["A", "B", "C"], 2025, 2026, progress=lambda m: None, to_krw=lambda c, d: 200)
check("위안화 재무를 원화로 (300위안 × 200원)", kr_all["A"][1][2025]["current_assets"], 60000)
check("환율을 모르면 비움", analysis.dart_multi_records(Dart(), ["A"], 2025, 2025, progress=lambda m: None)["A"][1][2025]["current_assets"], None)
check("신영스팩11호: 한 기간만 1,000배인 유동자산·부채를 고침",
      (kr_all["B"][1][2025]["current_assets"], kr_all["B"][1][2025]["total_liabilities"]), (2229226648, 1956836648))
june = analysis.dart_calendar_quarters(kr_all["C"][0])
check("6월 결산: 2026년 3분기 칸에 2026-09-30 재무 (2026 사업연도 1분기 보고서)",
      (june[(2026, 3)]["bs_end"], june[(2026, 3)]["report"]), ("2026-09-30", "2026-11013"))
march = {(y, q): {"bs_end": e, "ni_ytd": v} for y, q, e, v in (
    (2025, 2, "2025-09-30", 20), (2025, 3, "2025-12-31", 30), (2026, 4, "2026-03-31", 40), (2026, 3, "2026-12-31", 99))}
check("3월 결산: 사업보고서(2026-03)의 직전 분기는 2025-12 (2026-12가 아님)", analysis._dart_prev(march, 2026, 4)["ni_ytd"], 30)
shares = lambda *s: [{"shares": n, "close": c} for n, c in s]  # noqa: E731
check("자기주식: 1:5 병합이면 1/5로", main.kr_share_changes(shares((1000, 100), (200, 500)), 100)[0], 20.0)
check("자기주식: 소각이면 준 만큼 뺌", main.kr_share_changes(shares((1000, 100), (950, 102)), 100)[0], 50)
check("자기주식: 주가가 올라도 준 수가 자기주식 안이면 소각 (삼천리), 넘으면 감자·인적분할 (한화)",
      (main.kr_share_changes(shares((1000, 100), (890, 115)), 150)[0], main.kr_share_changes(shares((1000, 100), (750, 133)), 80)[0]), (40, 60.0))
check("자기주식: 병합 뒤 소각", main.kr_share_changes(shares((1000, 100), (200, 500), (190, 510)), 100)[0], 10.0)
check("자기주식: 1:2 분할이면 2배, 증자면 그대로",
      (main.kr_share_changes(shares((1000, 100), (2000, 50)), 100)[0], main.kr_share_changes(shares((1000, 100), (1300, 90)), 100)[0]), (200, 100))
check("보통주 이름", [analysis.dart_is_common(k) for k in
                ("보통주", "보통주식", "의결권 있는 주식\n(보통주)", "의결권 있는 주식", "우선주", "종류주식", "의결권 없는 주식", "기타주식")],
      [True] * 4 + [False] * 4)
check("자기주식 총계가 '-'뿐이면 모름", analysis.dart_treasury_end([], [{"acqs_mth1": "총계", "stock_knd": "보통주", "trmend_qy": "-"}]), None)

# ---------------------------------------------------------------- 일본 상장주식수: 시가총액이 없는 날

bar = lambda cap, close, factor=1: {"Code": "1", "MktCap": cap, "C": close, "AdjFactor": factor}  # noqa: E731
day_bars = [("2026-10-09", [bar(None, 100)]), ("2026-10-07", [bar(None, 100, 0.5)]), ("2026-10-02", [bar(1000, 200)]),
            ("2026-03-30", [bar(1000, 1000, 0.2)])]
known, cuts = main.jp_listed_shares(day_bars)
check("일본 주식수: 마지막으로 시가총액이 있던 날 500만 주 × 그 뒤 1:2 분할", known["1"], (1e7, "2026-10-02"))
week = ["2026-03-27", "2026-03-30", "2026-03-31", "2026-04-01"]
check("일본 분할: 3/30 권리락(4/1 분할)은 3/31 공시에 없으므로 곱함, 3/27 권리락은 이미 들어 있음, 뒤의 권리락은 곱함",
      [main.jp_split_since("2026-03-31", [(d, 5.0)], week) for d in ("2026-03-30", "2026-03-27", "2026-04-01")], [5.0, 1, 5.0])


class JQ:
    """한 종목. 10/2까지만 시가총액이 있고 10/7에 1:2 분할. 결산(6/30) 발행 100만·자기주식 10만 → 증자로 120만 → 분할 240만."""
    def __init__(self, *a, **k): pass
    def stored(self, kind): return [date(2026, 10, 1)]
    def last_trading_day(self, want): return date(2026, 10, 9), self.daily(date(2026, 10, 9))
    def daily(self, d): return [{"Code": "11110", "C": 1.0, "AdjFactor": 0.5 if d == date(2026, 10, 7) else 1, "MktCap": 1.2 if d <= date(2026, 10, 2) else None}]


def jp_screen(manual_rows):
    base = {"종목코드": "1111", "회사명": "x", "결산일": "2026-06-30", "제출일": "2026-09-01", "회계기준": "", "재무기준": "", "발행주식수": "1000000", "자기주식": "100000",
            "유동자산": "1e9", "총부채": "0", "비지배지분": "0", "우선주": "0", "순유동자산": "1e9", "순이익": "1"}
    kept, out = (main.JQuantsClient, main._load_csv, main.save_csv, main.DATA_DIR), []
    with tempfile.TemporaryDirectory() as tmp:
        main.DATA_DIR = Path(tmp) / "data"
        (main.DATA_DIR / "analysis/edinet").mkdir(parents=True)
        for f in (main.DATA_DIR / "analysis/edinet/연간.csv", Path(tmp) / "manual_shares_jp.csv"):
            f.touch()
        main.JQuantsClient, main.save_csv = JQ, lambda name, rows, cols: out.extend(rows)
        main._load_csv = lambda p: manual_rows if Path(p).name.startswith("manual") else [base]
        try:
            main.screen_edinet(["--price-date", "2026-10-09"])
        finally:
            main.JQuantsClient, main._load_csv, main.save_csv, main.DATA_DIR = kept
    return out[0]["상장주식수"], out[0]["자기주식"]


check("일본: 저장 안 된 날의 분할도 반영, 자기주식은 분할만 곱하고 증자는 안 곱함", jp_screen([]), (2400000, 200000))
row = {"종목코드": "1111", "기준일": "2026-10-01", "발행주식수": "1200000", "자기주식": "20000", "출처": ""}
check("일본 수동: 시가총액이 더 늦어도 확인한 자기주식은 씀", jp_screen([row]), (2400000, 40000))
check("일본 수동: 같은 날이면 시가총액보다 수동", jp_screen([{**row, "기준일": "2026-10-02", "발행주식수": "1300000"}]), (2600000, 40000))

# ---------------------------------------------------------------- 공시로 확인한 재무 (manual_balance_*.csv, manual_cashflow_us.csv)

old = {"티커": "X", "종료일": "2025-06-30", "유동자산": "10", "총부채": "5", "비지배지분": "", "발행주식수": "7", "발행주식수_기준일": "2025-06-30"}
typed = {"티커": "X", "종료일": "2026-06-30", "제출일": "2026-10-23", "통화": "AUD", "유동자산": "100", "총부채": "40", "비지배지분": "", "순이익_최근4분기": "-10", "출처": "20-F"}
rows = main.add_foreign_manual([old], [typed], lambda currency, day: 0.5)
check("해외 수동 재무: 달러로 바꿔 더하고 주식수는 그대로", [(r["종료일"], r["유동자산"], r["총부채"], r["발행주식수"]) for r in rows],
      [("2025-06-30", "10", "5", "7"), ("2026-06-30", 50.0, 20.0, "7")])
check("해외 수동 재무: 표에 같은 기간이 들어오면 안 씀", len(main.add_foreign_manual([{**old, "종료일": "2026-06-30"}], [typed], lambda c, d: 0.5)), 1)

import cashflow  # noqa: E402

typed = cashflow.us_manual()
check("수동 감가상각비: CRM 2026 = 1,200 + 692 + 995, AVGO 2021 = 539 + 3,427 + 1,976 (백만 달러)",
      (typed["CRM", "2026-01-31"]["감가상각비"], typed["AVGO", "2021-10-31"]["감가상각비"]), (2887 * 10 ** 6, 5942 * 10 ** 6))

# ---------------------------------------------------------------- 한국 변화표·백업


def kr(code, mcap, ncav, nci=0):
    return {"code": code, "name": code, "mcap": mcap, "ncav": ncav, "nci": nci, "ncavAdj": ncav - nci}


def tab(*rows, label="한국 2026년 3분기"):
    return {"label": label, "rows": list(rows)}


krx = lambda **k: {c: {"mktcap": m, "shares": s} for c, (m, s) in k.items()}  # noqa: E731
move = history.changes(tab(kr("A", 60, 100), kr("B", 60, 100), kr("C", 60, 100), kr("D", 60, 100), kr("N", 60, 100, 50)),
                       tab(kr("A", 61, 100), kr("E", 60, 100), kr("F", 60, 100), kr("N", 60, 100)),
                       krx(A=(60, 1), B=(60, 1), C=(60, 1), D=(60, 1), E=(80, 1), F=(60, 1), N=(60, 1)),
                       krx(A=(61, 1), B=(90, 2), C=(60, 1), E=(60, 1), F=(60, 1), N=(60, 1)))
why = {r["code"]: r["why"] for r in move["in"] + move["out"]}
check("변화표: 새로 E·F·N, 빠짐 B·C·D (비지배지분을 빼면 2/3을 넘던 N은 지난번 목록에 없던 것)",
      (sorted(r["code"] for r in move["in"]), sorted(r["code"] for r in move["out"])), (["E", "F", "N"], ["B", "C", "D"]))
check("까닭: 시가총액 / 재무 / 거래소에 없음",
      (why["E"], why["B"], why["F"][:2], why["C"][:2], why["D"][:3]),
      ("시가총액 -25%", "시가총액 +50% (상장주식수 +100%)", "재무", "재무", "거래소"))
with tempfile.TemporaryDirectory() as t:
    t = Path(t)
    for day in ("2026-12-27", "2027-01-03"):
        history.save({"day": day}, day, t)
    check("보관본: 오늘보다 앞선 가장 최근 것과 비교", history.previous("2027-01-03", t), ("2026-12-27", {"day": "2026-12-27"}))
    check("첫 주에는 비교할 것이 없음", history.previous("2026-12-27", t), None)
    source, drive = t / "pc", t / "drive"
    (source / "daily").mkdir(parents=True)
    drive.mkdir()
    (source / "daily/a.json").write_text("12345")
    first, second = backup(source, drive)[:2], backup(source, drive)[:2]
    (source / "daily/a.json").write_text("1")
    third = backup(source, drive)
    check("백업: 처음 1개, 다시 하면 0개, PC 파일이 작아지면 Drive 것을 지킴",
          (first, second, third, (drive / "data/cache/jquants/daily/a.json").read_text()),
          ((1, 5), (0, 0), (0, 0, [str(Path("daily/a.json"))]), "12345"))

print(f"\n{'실패 ' + str(len(failures)) + '개' if failures else '모두 통과'}")
sys.exit(1 if failures else 0)
