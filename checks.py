"""결과 파일 확인 (회귀 검사). 규칙을 고친 뒤 다시 계산하고 돌려서, 이미 공시 본문으로 확인한 값이 그대로인지 본다.

    python checks.py

API 호출 없이 data/analysis의 결과 파일만 읽는다. 실패가 하나라도 있으면 종료 코드 1.
- 계산식: 스크리너 결과의 순유동자산·비율을 열 값으로 다시 계산
- 확인한 종목: TODO.md에 기록한 본문 확인 결과 (CREG 수동 주식수, SMTK 전환 후 비율, LHSW 탈락 등)
- 분할·우선주·총부채 열: AAPL·NVDA·삼성전자 분할 배율, EHTH 상환우선주 등
- 목록 페이지: 탭별 종목 수가 원본 CSV와 같은지, manual_notes.csv 열 수
"""
import csv
import json
import re
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
A = ROOT / "data/analysis"
US_MONTH = "2026-09"  # 아래 확인한 종목 값의 기준 월
RATIO_ONLY = "_no-buyback_no-profit"
KR_PAGE = RATIO_ONLY + "_treasury"  # 한국 목록 페이지는 자기주식 뺀 시가총액
failures = []


def load(path):
    with open(path, encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def check(name, ok, detail=""):
    print(f"{'ok  ' if ok else 'FAIL'} {name}{'' if ok else f' — {detail}'}")
    if not ok:
        failures.append(name)


def close(a, b, rel=0.005, abs_=0.0015):
    return a is not None and b is not None and abs(a - b) <= max(abs_, rel * abs(b))


def latest(pattern):
    paths = sorted(A.glob(pattern))
    return paths[-1] if paths else None


# ---------------------------------------------------------------- 계산식

def formula(path):
    bad = []
    for r in load(path):
        ca, tl, ncav = num(r["유동자산"]), num(r["총부채"]), num(r["순유동자산"])
        senior = (num(r.get("우선주")) or 0) + max(num(r.get("비지배지분")) or 0, 0)
        if not close(ca - tl - senior, ncav, rel=1e-6, abs_=1):
            bad.append(f"{r.get('티커') or r['종목코드']} 순유동자산")
        elif not close(num(r["시가총액"]) / ncav, num(r["시총÷순유동자산"])):
            bad.append(f"{r.get('티커') or r['종목코드']} 비율")
        elif num(r["시총÷순유동자산"]) > 2 / 3 + 0.001:
            bad.append(f"{r.get('티커') or r['종목코드']} 2/3 초과")
    check(f"계산식 {path.name}", not bad, ", ".join(bad[:5]))


us_path = A / f"edgar/screen_{US_MONTH}{RATIO_ONLY}.csv"
kr_paths = [p for p in (latest(f"dart/screen_20??Q?_*{KR_PAGE}.csv"), latest(f"dart/screen_20??_*{KR_PAGE}.csv")) if p]
jp_paths = [p for p in [latest("edinet/screen_20??-??-??.csv")] if p]  # 일본 (비지배지분은 순유동자산에서 뺌)
for p in [us_path, *kr_paths, *jp_paths]:
    if p.exists():
        formula(p)
    else:
        check(f"파일 {p.name}", False, "없음")
for p in kr_paths:  # 자기주식 뺀 시가총액: 0 < 시가총액 < 자기주식 포함 값, 자기주식 < 발행주식의 절반
    bad = [r["종목코드"] for r in load(p) if r["자기주식"] and not (
        0 < num(r["시가총액"]) < num(r["시가총액(자기주식포함)"])
        and num(r["자기주식"]) < num(r["시가총액"]) / num(r["종가"]))]
    check(f"자기주식 차감 {p.name}", not bad, ", ".join(bad[:5]))

# ---------------------------------------------------------------- 확인한 종목 (미국 2026-09, 비율만)

if us_path.exists():
    us = {r["티커"]: r for r in load(us_path)}

    def field(t, key):
        return us.get(t, {}).get(key)

    check("CREG 수동 주식수 274.6만 주 (5/20 증자 후 1:10 병합)", close(num(field("CREG", "발행주식수")), 2_745_912.8, abs_=1))
    check("CTNT 수동 주식수 1,333,445주 (9/30 8-K)", close(num(field("CTNT", "발행주식수")), 1_333_445, abs_=1))
    check("MI 6/30 주식수 231,129주 (문장 함정 수동 수정)", close(num(field("MI", "발행주식수")), 231_129, abs_=1))
    check("SMTK 전환 후 비율 3.48 (9/18 S-1)", close(num(field("SMTK", "전환후_시총÷순유동자산")), 3.48, abs_=0.01))
    check("PPCB·OGEN·SHFS 전환 후 2/3 초과",
          all((num(field(t, "전환후_시총÷순유동자산")) or 0) > 2 / 3 for t in ("PPCB", "OGEN", "SHFS")))
    check("UPC 단위 오류 의심 표시", bool(field("UPC", "단위_의심")))
    check("TC ADS 1주 = 원주 4,800주", num(field("TC", "ADS비율")) == 4800)
    gone = [t for t in ("FTFT", "LHSW", "WCT", "EHTH", "FBIO") if t in us]
    check("탈락 확인 종목 (FTFT 위임장 주식수, LHSW·WCT 병합 중복, EHTH 상환우선주, FBIO 비지배지분)", not gone,
          f"결과에 있음: {gone}")
    check("CREG·NXTT 분할·병합 보정", all(field(t, "분할보정") for t in ("CREG", "NXTT")))

# ---------------------------------------------------------------- 분기·연간표 열

def find(path, keys, key_cols):
    want = {tuple(k): None for k in keys}
    with open(path, encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            k = tuple(r[c] for c in key_cols)
            if k in want:
                want[k] = r
    return want


us_q = find(A / "edgar/분기.csv", [("AAPL", "2014Q2"), ("NVDA", "2021Q1"), ("EHTH", "2026Q2"), ("FBIO", "2026Q2"),
                                    ("ACMR", "2026Q2"), ("AMZN", "2026Q2")], ("티커", "기간"))
check("AAPL 2014Q2 분할 배율 28 (7:1 × 4:1)", close(num((us_q[("AAPL", "2014Q2")] or {}).get("분할반영_배율")), 28, rel=0.01))
check("NVDA 2021Q1 분할 배율 40 (4:1 × 10:1)", close(num((us_q[("NVDA", "2021Q1")] or {}).get("분할반영_배율")), 40, rel=0.01))
ehth = us_q[("EHTH", "2026Q2")] or {}
check("EHTH 상환우선주 $4.06억 (임시자본)", close(num(ehth.get("우선주")), 406_283_000, abs_=1) and ehth.get("우선주_출처") == "임시자본")
check("FBIO 우선주 = 주당 청산가치 × 주식수", (us_q[("FBIO", "2026Q2")] or {}).get("우선주_출처") == "주당청산가치×주식수")
check("ACMR 옛 표지 값(1,418만 주) 대신 가중평균", (num((us_q[("ACMR", "2026Q2")] or {}).get("발행주식수")) or 0) > 50_000_000)
check("AMZN 총부채 = 부채와자본총계 − 자본총계", (us_q[("AMZN", "2026Q2")] or {}).get("총부채_출처") == "부채와자본총계−자본총계")

samsung = find(A / "dart/batch_상장사_연간.csv", [("005930", "2017"), ("005930", "2018")], ("종목코드", "연도"))
sys.path.insert(0, str(ROOT))
import analysis  # noqa: E402

check("비지배지분 계정 읽기 (연결 없음 0, 음수 0)",
      analysis.dart_minority_interest([]) == 0
      and analysis.dart_minority_interest([{"sj_div": "BS", "account_id": "ifrs-full_NoncontrollingInterests",
                                            "account_nm": "비지배지분", "thstrm_amount": "1,234"}]) == 1234
      and analysis.dart_minority_interest([{"sj_div": "BS", "account_id": "x", "account_nm": "비지배지분",
                                            "thstrm_amount": "-5"}]) == 0)
dash = [{"acqs_mth1": "-", "stock_knd": "-", "trmend_qy": "-"}]  # CJ대한통운 2026 반기 취득·처분 현황 ('-'만)
cj = [{"se": "보통주", "istc_totqy": "22,812,344", "tesstk_co": "2,867,215"},
      {"se": "우선주", "istc_totqy": "-", "tesstk_co": "-"}, {"se": "합계", "istc_totqy": "22,812,344", "tesstk_co": "2,867,215"}]
check("자기주식 수: 총수 현황 우선 (CJ대한통운 2026 반기 287만 주), 없으면 취득·처분 총계",
      analysis.dart_treasury_end(cj, dash) == {"보통주": 2_867_215, "우선주": 0}
      and analysis.dart_treasury_end([], [{"acqs_mth1": "총계", "stock_knd": "우선주", "trmend_qy": "1,000"}])
      == {"보통주": 0, "우선주": 1000}
      and analysis.dart_treasury_end([], dash) is None)
check("삼성전자 2017 분할 배율 50 (2018년 50:1)", num((samsung[("005930", "2017")] or {}).get("분할반영_배율")) == 50)

# 한국: 네 분기 순이익 합 = 연간 (4분기 = 연간 − 3분기 누적). 정정·재작성 때문에 어긋나는 회사는 README 기준 약 4%
annual = {(r["종목코드"], r["연도"]): num(r["순이익"]) for r in load(A / "dart/batch_상장사_연간.csv")}
quarters = {}
for r in load(A / "dart/batch_상장사_분기.csv"):
    quarters.setdefault((r["종목코드"], r["기간"][:4]), []).append(num(r["순이익(분기)"]))
pairs = [(sum(qs), annual[k]) for k, qs in quarters.items()
         if len(qs) == 4 and None not in qs and annual.get(k) and k[1] >= "2016" and k[1] <= "2025"]
off = sum(abs(s - a) > 0.01 * abs(a) for s, a in pairs) / len(pairs) if pairs else 1
check(f"한국 네 분기 순이익 합 ≈ 연간 (1% 넘게 어긋남 {off:.1%}, 기준 10% 미만)", off < 0.10,
      "" if pairs else "비교할 회사·연도 없음")

# 일본: 자기주식 표가 기준일 컨텍스트인 회사(ディップ), 표가 숫자로 없는 2016~2018년 결산은 대주주 지분율·1주당 순자산으로 추정
jp_path = A / "edinet/연간.csv"
if jp_path.exists():
    jp_rows = load(jp_path)
    dip = next((r for r in jp_rows if (r["종목코드"], r["결산일"]) == ("2379", "2020-02-29")), {})
    check("ディップ 2020-02 자기주식 771.09만 주 (기준일 컨텍스트 표)", num(dip.get("자기주식")) == 7_710_900)
    jp_at = {(r["종목코드"], r["결산일"]): r for r in jp_rows}
    old = [r for r in jp_rows if "2016" <= r["결산일"][:4] <= "2018" and r["출처"] == "당기"]
    none = sum(r["자기주식_출처"] == "없음" for r in old) / len(old)
    check(f"일본 2016~2018년 결산 자기주식 '없음' {none:.1%} (기준 5% 미만)", none < 0.05)
    text = sum(r["자기주식_출처"] == "본문 표" for r in old) / len(old)
    check(f"일본 2016~2018년 결산 자기주식 '본문 표' {text:.1%} (기준 80% 이상, 나머지는 추정)", text >= 0.8)
    check("ワールド 2018-03 자기주식 1.49억 주는 본문 표 값", jp_at.get(("3612", "2018-03-31"), {}).get("자기주식_출처") == "본문 표"
          and num(jp_at.get(("3612", "2018-03-31"), {}).get("자기주식")) == 148_937_513)

    def jp(code, end, key):
        return num(jp_at.get((code, end), {}).get(key))

    check("토요타 2026-03 자기주식 27.61억 주", jp("7203", "2026-03-31", "자기주식") == 2_761_055_400)
    check("닌텐도 2026-03 발행주식 12.87억 주 (보통주)", jp("7974", "2026-03-31", "발행주식수") == 1_287_260_000)
    check("ロート製薬 2018-03 유동자산은 그해 보고서 값 1,144억 엔 (다음 해 소급 수정 1,100억 아님)",
          jp("4527", "2018-03-31", "유동자산") == 114_428_000_000 and jp_at[("4527", "2018-03-31")]["출처"] == "당기")
    check("우선주 몫 (1주당 순자산 역산): ヴィレッジヴァンガード A종 ≈ 17.4억, 東京電力 ≈ 9,986억, 토요타 0",
          close(jp("2769", "2026-05-31", "우선주"), 1.74e9, rel=0.02)
          and close(jp("9501", "2026-03-31", "우선주"), 998.6e9, rel=0.01) and jp("7203", "2026-03-31", "우선주") == 0)
    jp_half = load(A / "edinet/반기.csv")
    unknown = [r for r in jp_rows + jp_half if r["우선주"] == ""]
    check(f"일본 우선주 몫을 모르는 행({len(unknown)}개)은 순유동자산·주당순유동자산도 빈칸",
          all(r["순유동자산"] == "" and r["주당순유동자산"] == "" for r in unknown))
    # 분기보고서는 2024-04 이후 시작하는 기간부터 폐지 → 반기말 2024-06-20까지는 2분기 보고서, 2024-06-30부터 반기보고서
    by_source = {s: [r["결산일"] for r in jp_half if r["출처"] == s] for s in {r["출처"] for r in jp_half}}
    check("일본 반기 출처는 서류 종류 (반기보고서·2분기 보고서만, DEI 'Q2' 값 아님), 2분기 보고서가 반기말이 앞섬",
          set(by_source) == {"반기보고서", "2분기 보고서"} and max(by_source["2분기 보고서"]) < min(by_source["반기보고서"]),
          f"{ {s: (min(d), max(d)) for s, d in by_source.items()} }")


def dei_period(kind):  # DEI 기간 종류만 다른 최소 서류
    facts = [{"要素ID": f"jpdei_cor:{k}", "コンテキストID": "FilingDateInstant", "値": v} for k, v in
             (("TypeOfCurrentPeriodDEI", kind), ("CurrentPeriodEndDateDEI", "2025-03-31"), ("FilerNameInJapaneseDEI", "x"))]
    return analysis.edinet_record(facts)["period"]


check("EDINET DEI 기간 종류: 'FY40' → FY, 'HY' → HY, 'Q2' → Q2",
      (dei_period("FY40"), dei_period("HY"), dei_period("Q2")) == ("FY", "HY", "Q2"))


def preferred(issued, treasury_source="자기 명의 행"):  # 순자산 1,000 · 1주당 순자산 8 · 자기주식 0
    value = {("jpcrp_cor:NetAssetsPerShareSummaryOfBusinessResults", "C"): "8", ("jppfs_cor:NetAssets", "C"): "1000"}
    value |= {(analysis.EDINET_ISSUED, f"FilingDateInstant_{m}"): str(n) for m, n in issued.items()}
    return analysis._edinet_preferred(value, ["C"], 0, treasury_source)


check("우선주 몫: 보통 100주 → 1000 − 8×100 = 200, 우선주 없음 0, 보통주 행 없음·자기주식 1주당 순자산 추정이면 모름(None)",
      (preferred({"OrdinaryShareMember": 100, "ClassAPreferredSharesMember": 5}), preferred({"OrdinaryShareMember": 100}),
       preferred({"ClassAPreferredSharesMember": 5}),
       preferred({"OrdinaryShareMember": 100, "ClassAPreferredSharesMember": 5}, "추정(1주당 순자산)"))
      == (200, 0, None, None))

def held(text):  # 「取得自己株式の処理状況及び保有状況」 본문만 있는 최소 서류
    return analysis.edinet_treasury_from_text({analysis.EDINET_HELD_TEXT + "|C": text})


check("본문 표 保有自己株式数: 그냥·전각·'－'·각주 번호 붙음 (注)1557,958·(注)2、31,462,769·(注)782,151·표 없음",
      (held("保有自己株式数425,510－425,510－"), held("保有自己株式数４２５，５１０－４２５，５１０－"), held("保有自己株式数－－－－"),
       held("保有自己株式数(注)1557,958－557,958－"), held("保有自己株式数(注)2、31,462,769－1,462,769－"),
       held("保有自己株式数(注)782,151－－"), held("該当事項はありません。"))
      == (425_510, 425_510, 0, 557_958, 1_462_769, 782_151, None))


# ---------------------------------------------------------------- 목록 페이지

page = A / "netnet_candidates.html"
if page.exists():
    line = next(l for l in page.read_text(encoding="utf-8").splitlines() if l.startswith("const DATA = "))
    data = json.loads(line[len("const DATA = "):].rstrip(";"))
    for key, tab in data.items():
        if tab["cur"] == "KRW":  # asof: '재무 2026Q2 · 주가 2026-10-08' → screen_2026Q2_20261008_…
            m = re.match(r"재무 (\w+?)년? · 주가 (\d{4})-(\d\d)-(\d\d)", tab["asof"])
            src = A / f"dart/screen_{m[1]}_{m[2]}{m[3]}{m[4]}{KR_PAGE}.csv"
        elif tab["cur"] == "JPY":  # asof: '재무 회사별 최신 연간·반기 · 주가 2026-08-10' → edinet/screen_2026-08-10.csv
            src = A / f"edinet/screen_{re.search(r'\d{4}-\d\d-\d\d', tab['asof'])[0]}.csv"
        else:
            src = A / f"edgar/screen_{re.search(r'\d{4}-\d\d', tab['asof'])[0]}{RATIO_ONLY}.csv"
        if tab["cur"] == "KRW":  # 비지배지분 뺀 비율 = 시가총액 ÷ (순유동자산 − 비지배지분)
            bad = [r["name"] for r in tab["rows"] if r.get("nci") is not None and r["ratioAdj"] is not None
                   and not close(r["mcap"] / (r["ncav"] - r["nci"]), r["ratioAdj"])]
            check(f"페이지 {tab['label']} 비지배지분 뺀 비율", not bad, ", ".join(bad[:5]))
        check(f"페이지 {tab['label']} 종목 수 = {src.name}", src.exists() and len(load(src)) == len(tab["rows"]),
              f"페이지 {len(tab['rows'])}, 파일 {len(load(src)) if src.exists() else '없음'}")

notes = ROOT / "manual_notes.csv"
if notes.exists():
    with open(notes, encoding="utf-8-sig") as f:
        bad = [r[0] for r in list(csv.reader(f))[1:] if len(r) != 3]
    check("manual_notes.csv 열 3개 (쉼표가 든 메모는 따옴표)", not bad, f"{bad}")

from main import screen_tag  # noqa: E402

check("screen_tag", screen_tag([]) == "" and screen_tag(["2026Q2", "--no-profit", "--no-buyback"]) == RATIO_ONLY
      and screen_tag(["--quarterly", "--price-date", "20261008", "--ratio", "1"]) == "_ratio1")

print(f"\n{'실패 ' + str(len(failures)) + '개' if failures else '모두 통과'}")
sys.exit(1 if failures else 0)
