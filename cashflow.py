"""주주 오너이익에 쓰는 연간 현금흐름 자료 모으기: 감가상각비, 주식보상비용, 자본지출, 배당 (+ 같은 표의 순이익·영업현금흐름·자사주 취득).

    python cashflow.py jp        # 일본: 받아 둔 유가증권보고서(data/cache/edinet/docs)에서 → data/analysis/edinet/현금흐름_연간.csv
    python cashflow.py us        # 미국·해외: SEC companyfacts → data/analysis/edgar/현금흐름_연간_비운버전.csv, 현금흐름_연간_합계버전.csv
                                 # 둘은 감가상각비의 무형자산 상각이 합계에 들었는지 모르는 해만 다름: 비운버전은 빈칸(오너이익 계산에 씀),
                                 # 합계버전은 공시 합계를 그대로 넣고 출처 끝에 '(주의: …)'를 붙임
    python cashflow.py kr        # 한국: DART 재무제표 + 사업보고서 주석 → data/analysis/dart/현금흐름_연간.csv
                                 # 하루 한도 때문에 KR_BUDGET건까지만 받고 멈춤. 다음 날 다시 실행하면 이어서 받음
    python cashflow.py kr --no-fetch   # 받아 둔 것으로 표만 다시 만듦 (us도 됨)

빈칸 = 그 항목을 찾지 못함 (0과 다름. 0은 회사가 0이나 '－'로 적은 것). 지출은 양수. 금액은 보고 통화 그대로 ('통화' 열).
'…_출처' 열에 값을 읽은 항목 이름을 남긴다. 자본지출은 유형자산 취득이고 무형자산 취득은 따로 (한 줄로 묶어 적은 회사는 자본지출에 합쳐 있음).
출처가 'A + B'면 공시에 적힌 두 항목을 더한 값, '비움…'이면 일부만 잡혔거나 그럴 수 있어 일부러 비운 칸.
"""
import csv
import gzip
import hashlib
import html
import io
import json
import msvcrt
import os
import re
import sys
import threading
import time
import zipfile
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from datetime import date
from itertools import combinations
from pathlib import Path
from xml.etree import ElementTree

import requests
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
ITEMS = ["순이익", "영업현금흐름", "감가상각비", "영업권상각", "주식보상비용", "자본지출", "무형자산취득", "배당금지급", "자사주취득"]
SOURCED = ["감가상각비", "주식보상비용", "자본지출", "배당금지급"]
FIELDS = ["결산일", "통화", "회계기준", "재무기준", *ITEMS, "순이익_비지배포함", *[f"{k}_출처" for k in SOURCED], "값_출처", "문서"]


def save(path: Path, head: list[str], rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, head + FIELDS)
        w.writeheader()
        w.writerows(rows)
    tmp.replace(path)
    filled = {k: f"{sum(r.get(k) is not None for r in rows) / max(len(rows), 1):.0%}" for k in ITEMS}
    print(f"{path.relative_to(ROOT)}: {len(rows)}행 / 채워진 비율 {filled}", flush=True)


# ---------------------------------------------------------------- 일본
# 앞에 있는 이름부터. 표준 이름이 없으면 회사 자체 이름을 정규식으로 찾아 더한다.
JP_TAGS = {
    "순이익": ["jppfs_cor:ProfitLossAttributableToOwnersOfParent", "jpigp_cor:ProfitLossAttributableToOwnersOfParentIFRS",
            "jppfs_cor:ProfitLoss", "jpigp_cor:ProfitLossIFRS"],
    "영업현금흐름": ["jppfs_cor:NetCashProvidedByUsedInOperatingActivities",
               "jpigp_cor:NetCashProvidedByUsedInOperatingActivitiesIFRS",
               "jpcrp_cor:NetCashProvidedByUsedInOperatingActivitiesSummaryOfBusinessResults",
               "jpcrp_cor:CashFlowsFromUsedInOperatingActivitiesIFRSSummaryOfBusinessResults",
               "jpcrp_cor:CashFlowsFromUsedInOperatingActivitiesUSGAAPSummaryOfBusinessResults"],
    "감가상각비": ["jppfs_cor:DepreciationAndAmortizationOpeCF", "jpigp_cor:DepreciationAndAmortizationOpeCFIFRS"],
    "영업권상각": ["jppfs_cor:AmortizationOfGoodwillOpeCF"],
    "주식보상비용": ["jppfs_cor:ShareBasedCompensationExpensesOpeCF", "jpigp_cor:ShareBasedPaymentExpensesOpeCFIFRS"],
    "자본지출": ["jppfs_cor:PurchaseOfPropertyPlantAndEquipmentInvCF", "jpigp_cor:PurchaseOfPropertyPlantAndEquipmentInvCFIFRS",
             "jppfs_cor:PurchaseOfPropertyPlantAndEquipmentAndIntangibleAssetsInvCF",
             "jpigp_cor:PurchaseOfPropertyPlantAndEquipmentAndIntangibleAssetsInvCFIFRS",
             "jppfs_cor:PurchaseOfNoncurrentAssetsInvCF", "jpigp_cor:PurchaseOfNonCurrentAssetsInvCFIFRS",
             "jpigp_cor:PurchaseOfPropertyPlantAndEquipmentAndInvestmentPropertyInvCFIFRS"],
    "무형자산취득": ["jppfs_cor:PurchaseOfIntangibleAssetsInvCF", "jpigp_cor:PurchaseOfIntangibleAssetsInvCFIFRS"],
    "배당금지급": ["jppfs_cor:CashDividendsPaidFinCF", "jpigp_cor:DividendsPaidToOwnersOfParentFinCFIFRS",
              "jpigp_cor:DividendsPaidFinCFIFRS"],
    "자사주취득": ["jppfs_cor:PurchaseOfTreasuryStockFinCF", "jpigp_cor:PaymentsForPurchaseOfTreasurySharesFinCFIFRS",
              ],
}
JP_TOTAL_PROFIT = ("jppfs_cor:ProfitLoss", "jpigp_cor:ProfitLossIFRS")
JP_CUSTOM = {
    "감가상각비": (r"(Depreciation|Amorti[sz]ation).*OpeCF", r"Goodwill|Bond|Negative|LongTermPrepaid|Deposit|Actuarial|Deferred|Discount|Premium"),
    "주식보상비용": (r"(Share|Stock)-?(Based|Remuneration|Compensation).*OpeCF|RestrictedStock.*OpeCF",
              r"IncreaseDecrease|Provision|Reversal|Payable|Paid|Payment[s]?For"),
    "자본지출": (r"(PurchaseOf|PaymentsFor(Purchase|Acquisition)Of|AcquisitionOf).*(PropertyPlant|TangibleAssets|TangibleFixedAssets|Noncurrent"
             r"|NonCurrent|FixedAssets).*InvCF", r"Proceeds|Government|Subsid|Securit|Financial|Retirement|PurchaseOfIntangible|OfIntangible"),
    "배당금지급": (r"Dividends?.*Paid.*FinCF|(Payment|PaymentsOf|PaymentsFor).*Dividend.*FinCF", r"NonControlling|Noncontrolling|Minority"),
}
OUTFLOW = {"자본지출", "무형자산취득", "배당금지급", "자사주취득"}


def jp_number(text):
    text = (text or "").strip()
    if text in ("－", "-", "―", "—"):
        return 0
    try:
        return int(float(text.replace(",", "")))
    except ValueError:
        return None


def jp_values(value: dict, consolidated: bool, context: str) -> dict:
    """한 기간(당기 또는 전기)의 값. 연결이 있으면 연결, 없으면 별도 (항목마다 섞지 않음)."""
    order = [context, f"{context}_NonConsolidatedMember"]
    for ctx in order if consolidated else order[::-1]:
        here = {e: v for e, v in value.get(ctx, {}).items() if v is not None}
        out = {}
        for item, tags in JP_TAGS.items():
            hit = next((t for t in tags if t in here), None)
            if hit:
                names, total = [hit], here[hit]
            elif item in JP_CUSTOM:
                want, skip = JP_CUSTOM[item]
                names = [e for e in here if re.search(want, e) and not re.search(skip, e)]
                total = sum(here[e] for e in names)
            else:
                names = []
            if names:
                out[item] = -total if item in OUTFLOW else total
                if item in SOURCED:
                    out[f"{item}_출처"] = " + ".join(e.split(":")[-1] for e in names)
        if "영업현금흐름" in out:
            out["순이익_비지배포함"] = next((here[t] for t in JP_TOTAL_PROFIT if t in here), None)
            return {**out, "재무기준": "연결" if ctx == context else "별도"}
    return {}


def japan() -> None:
    with (DATA / "analysis/edinet/연간.csv").open(encoding="utf-8-sig", newline="") as f:
        docs = [r for r in csv.DictReader(f) if r["docID"] and r["출처"] == "당기"]

    def one(r):
        path = DATA / f"cache/edinet/docs/{r['docID']}.tsv.gz"
        if not path.exists():
            return r, None, None
        value, consolidated = {}, False
        with gzip.open(path, "rt", encoding="utf-8", newline="") as f:
            for x in csv.DictReader(f, delimiter="\t"):
                e, c = x["要素ID"], x["コンテキストID"]
                if e == "jpdei_cor:WhetherConsolidatedFinancialStatementsArePreparedDEI":
                    consolidated = x["値"] == "true"
                elif c.removesuffix("_NonConsolidatedMember") in ("CurrentYearDuration", "Prior1YearDuration"):
                    value.setdefault(c, {})[e] = jp_number(x["値"])
                elif e == "jpdei_cor:PreviousFiscalYearEndDateDEI":
                    value["prior_end"] = x["値"]
        prior = {"결산일": value.get("prior_end"), **jp_values(value, consolidated, "Prior1YearDuration")}
        return r, jp_values(value, consolidated, "CurrentYearDuration"), prior

    rows, priors, missing, none = {}, {}, 0, 0
    with ThreadPoolExecutor(8) as pool:
        for i, (r, now, prior) in enumerate(pool.map(one, docs), 1):
            if i % 5000 == 0:
                print(f"  {i}/{len(docs)}", flush=True)
            if now is None:
                missing += 1
                continue
            head = {"종목코드": r["종목코드"], "회사명": r["회사명"], "통화": "JPY", "회계기준": r["회계기준"], "문서": r["docID"]}
            none += not now
            rows[(r["종목코드"], r["결산일"])] = {**head, "결산일": r["결산일"], **now, "값_출처": "당기"}
            if "영업현금흐름" in prior and prior["결산일"]:
                priors[(r["종목코드"], prior["결산일"])] = {**head, **prior, "값_출처": "전기(다음 연도 보고서)"}
    both = [(rows[k], priors[k]) for k in priors if k in rows and "영업현금흐름" in rows[k]]
    for item in ("영업현금흐름", "감가상각비", "자본지출", "배당금지급"):
        pairs = [(a.get(item), b.get(item)) for a, b in both if a.get(item) is not None and b.get(item) is not None]
        print(f"  확인 {item}: 다음 해 보고서의 전기 값과 1% 안에서 같음 "
              f"{sum(abs(a - b) <= 0.01 * max(abs(a), abs(b)) for a, b in pairs) / len(pairs):.1%} ({len(pairs)}건)")
    for k, v in priors.items():
        rows.setdefault(k, v)
    print(f"보고서 {len(docs)}건 (캐시 없음 {missing}, 현금흐름표 숫자 없음 {none}) + 전기 값으로 채움")
    save(DATA / "analysis/edinet/현금흐름_연간.csv", ["종목코드", "회사명"], [rows[k] for k in sorted(rows)])


# ---------------------------------------------------------------- 미국·해외 (SEC)
US_TAGS = {
    "us-gaap": {
        "순이익": ["NetIncomeLoss", "NetIncomeLossAvailableToCommonStockholdersBasic", "ProfitLoss"],
        "영업현금흐름": ["NetCashProvidedByUsedInOperatingActivities",
                   "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"],
        "감가상각비": ["CustomDepreciationAndAmortization", "DepreciationDepletionAndAmortization", "DepreciationAmortizationAndAccretionNet", "DepreciationAndAmortization",
                  ("OtherDepreciationAndAmortization", "AmortizationOfIntangibleAssets"), ("Depreciation", "AmortizationOfIntangibleAssets")],
        "영업권상각": [],
        "주식보상비용": ["ShareBasedCompensation", "AllocatedShareBasedCompensationExpense",
                   "ShareBasedCompensationIncludingDiscontinuedOperations"],
        "자본지출": ["PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets",
                 ("PaymentsToAcquireOilAndGasPropertyAndEquipment", "PaymentsToAcquireOtherPropertyPlantAndEquipment"),
                 "PaymentsToExploreAndDevelopOilAndGasProperties", "PaymentsToAcquireOtherProductiveAssets",
                 "PaymentsForCapitalImprovements", "PaymentsToAcquireMachineryAndEquipment"],
        "무형자산취득": ["PaymentsToAcquireIntangibleAssets", ("PaymentsToDevelopSoftware", "PaymentsForSoftware")],
        "배당금지급": ["PaymentsOfDividends", ("PaymentsOfDividendsCommonStock", "PaymentsOfDividendsPreferredStockAndPreferenceStock"),
                  "PaymentsOfOrdinaryDividends"],
        "자사주취득": ["PaymentsForRepurchaseOfCommonStock", "PaymentsForRepurchaseOfEquity"],
    },
    "ifrs-full": {
        "순이익": ["ProfitLossAttributableToOwnersOfParent", "ProfitLoss"],
        "영업현금흐름": ["CashFlowsFromUsedInOperatingActivities", "CashFlowsFromUsedInOperatingActivitiesContinuingOperations"],
        "감가상각비": ["AdjustmentsForDepreciationAndAmortisationExpense", ("AdjustmentsForDepreciationExpense", "AdjustmentsForAmortisationExpense"),
                  ("DepreciationExpense", "AmortisationExpense"),
                  "DepreciationAndAmortisationExpense",
                  ("DepreciationPropertyPlantAndEquipment", "AmortisationIntangibleAssetsOtherThanGoodwill")],
        "영업권상각": [],
        "주식보상비용": ["AdjustmentsForSharebasedPayments", "ExpenseFromSharebasedPaymentTransactionsWithEmployees",
                   "ExpenseFromEquitysettledSharebasedPaymentTransactions"],
        "자본지출": ["PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities",
                 "PurchaseOfPropertyPlantAndEquipmentIntangibleAssetsOtherThanGoodwillInvestmentPropertyAndOtherNoncurrentAssets"],
        "무형자산취득": ["PurchaseOfIntangibleAssetsClassifiedAsInvestingActivities"],
        "배당금지급": ["DividendsPaidToEquityHoldersOfParentClassifiedAsFinancingActivities", "DividendsPaidClassifiedAsFinancingActivities",
                  "DividendsPaidOrdinaryShares"],
        "자사주취득": ["PaymentsToAcquireOrRedeemEntitysShares"],
    },
}
ANNUAL_FORMS = {"10-K", "10-K/A", "10-KT", "20-F", "20-F/A", "40-F", "40-F/A"}


def us_entries(facts: dict) -> dict:
    """companyfacts에서 쓰는 항목의 12개월 값만. {"기준|통화": {결산일: {항목: [값, 문서]}}}. 같은 기간은 나중에 제출한 값."""
    found, filed = {}, {}
    for taxonomy, items in US_TAGS.items():
        have = facts.get("facts", {}).get(taxonomy, {})
        tags = {t for group in items.values() for x in group for t in (x if isinstance(x, tuple) else (x,))}
        for tag in tags & have.keys():
            for unit, entries in have[tag].get("units", {}).items():
                for e in entries:
                    if e.get("form") not in ANNUAL_FORMS or "start" not in e:
                        continue
                    if not 350 <= (date.fromisoformat(e["end"]) - date.fromisoformat(e["start"])).days <= 380:
                        continue
                    key = (f"{taxonomy}|{unit}", e["end"], tag)
                    if e["filed"] >= filed.get(key, ""):
                        filed[key] = e["filed"]
                        found.setdefault(key[0], {}).setdefault(e["end"], {})[tag] = [e["val"], e["accn"]]
    return found


# 지주회사 전환·본사 이전으로 SEC 회사 번호(CIK)가 바뀐 회사: {지금 번호: 예전 번호}. 예전 번호의 연간 값을 이어 붙인다.
# 승계 공시(8-K12B)에 적힌 전 회사이거나, 겹치는 기간의 숫자가 같은 것을 확인한 곳만 적음 (2026-12 기준).
US_OLD_CIK = {
    "0002115436": "0000034088",  # XOM
    "0002134688": "0000096021",  # SYY
    "0002161815": "0001001085",  # BN
    "0002154631": "0001533232",  # BEP
    "0002155396": "0001406234",  # BIP
    "0002058897": "0001071371",  # CIB (Bancolombia)
    "0002152623": "0001593538",  # JSM (Navient)
    "0002126198": "0001575828",  # XPRO
    "0002115119": "0001723596",  # CLBK
    "0002119322": "0001438231",  # DMRC
    "0002086841": "0001117171",  # CBAT
    "0002152859": "0001581804",  # NVGS
    "0002063345": "0001978867",  # CDLR
    "0002012383": "0001364742",  # BLK
    "0002011641": "0001832433",  # FERG
    "0001996862": "0001144519",  # BG
    "0001915657": "0000048039",  # DINO (HollyFrontier)
    "0002013745": "0001340122",  # CLMT
    "0002024218": "0001549922",  # SMC
    "0002082866": "0001115055",  # PNFP
    "0002064307": "0001822250",  # LOGC
    "0001953021": "0001036848",  # MPU
    "0001958086": "0001000229",  # CLB
    "0001895262": "0001458891",  # NE
    "0001993727": "0000896494",  # SNT
    "0001992243": "0001844224",  # TE (FREYR)
    "0001937653": "0001403752",  # ZYME
    "0001883685": "0001772757",  # DKNG
}
# 감가상각비 합계를 회사 자체 항목으로만 적어 companyfacts에 없는 회사: 연차보고서 원본에서 읽는다.
US_CUSTOM = {"0000858877": "DepreciationAmortizationAndOther"}  # CSCO


def us_custom(edgar, cik: str, name: str) -> dict:
    """연차보고서 원본에서 회사 자체 항목의 12개월 값. {결산일: [값, 문서]}. 보고서마다 3년치라 하나를 못 읽어도 대개 옆 보고서로 채워진다."""
    ns, found = "{http://www.xbrl.org/2003/instance}", {}
    reports = [f for f in edgar.filings(cik, ("10-K",), include_older=True) if f["filingDate"] >= "2019-07"]  # 그 전은 원본 형식이 달라 건너뜀
    for f in sorted(reports, key=lambda f: f["filingDate"]):
        values = {}
        try:
            root = ElementTree.fromstring(edgar.filing_instance(cik, f["accessionNumber"]))
            ends = {}
            for c in root.iter(ns + "context"):
                start, end = c.find(f".//{ns}startDate"), c.find(f".//{ns}endDate")
                if start is None or c.find(f".//{ns}segment") is not None:
                    continue
                if 350 <= (date.fromisoformat(end.text.strip()) - date.fromisoformat(start.text.strip())).days <= 380:
                    ends[c.get("id")] = end.text.strip()
            for x in root:
                if x.tag.split("}")[-1] == name and x.get("contextRef") in ends and x.text:
                    values[ends[x.get("contextRef")]] = [float(x.text), f["accessionNumber"]]
        except (requests.RequestException, ElementTree.ParseError, LookupError, ValueError, AttributeError) as e:
            print(f"  원본을 못 읽음 {cik} {f['accessionNumber']}: {type(e).__name__}", flush=True)
            continue
        found.update(values)
    return found


def us_company(edgar, cik: str) -> dict:
    """한 회사의 us_entries. 번호가 바뀐 회사는 예전 번호의 값을 이어 붙인다.
    겹치는 해는 항목마다 지금 번호의 값을 쓰고, 지금 번호에 없는 항목만 예전 번호에서 채운다."""
    found = {}
    for number in [x for x in (US_OLD_CIK.get(cik), cik) if x]:
        try:
            entries = us_entries(edgar.company_facts(number))
        except requests.HTTPError as e:
            if e.response.status_code != 404 or cik not in US_OLD_CIK:
                raise
            continue  # 갓 바뀐 회사는 새 번호에 아직 재무 자료가 없음
        for key, ends in entries.items():
            for end, have in ends.items():
                kept = found.setdefault(key, {}).setdefault(end, {})
                for choices in US_TAGS[key.split("|")[0]].values():
                    tags = {t for x in choices for t in (x if isinstance(x, tuple) else (x,))}
                    if tags & have.keys():
                        for t in tags & kept.keys() - {"ProfitLoss"}:  # 비지배 포함 순이익은 따로 쓰는 값이라 둠
                            del kept[t]
                kept.update(have)
    if cik in US_CUSTOM:
        try:
            custom = us_custom(edgar, cik, US_CUSTOM[cik])
        except requests.RequestException as e:
            print(f"  공시 목록을 못 받음 {cik}: {type(e).__name__}", flush=True)
            custom = {}
        tags = {t for x in US_TAGS["us-gaap"]["감가상각비"] for t in (x if isinstance(x, tuple) else (x,))}
        for end, have in found.get("us-gaap|USD", {}).items():
            if end in custom:
                have["CustomDepreciationAndAmortization"] = custom[end]
            elif end >= "2017":  # 원본을 못 읽은 해: 일부만 담긴 표준 항목이 들어가지 않게 비움
                for t in tags & have.keys():
                    del have[t]
    return found


US_SPLIT = ("Depreciation", "AmortizationOfIntangibleAssets")
US_PAIRS = [x for tags in US_TAGS.values() for x in tags["감가상각비"] if isinstance(x, tuple)]  # (감가상각비, 무형자산 상각)
US_TOTALS = [t for tags in US_TAGS.values() for t in tags["감가상각비"] if isinstance(t, str)]  # 합계 항목


def us_depreciation(ends: dict, end: str, row: dict) -> None:
    """감가상각비 보정. 합계 항목에 일부만 담겼거나, 유형·무형 중 한쪽만 잡힌 해를 가려낸다."""
    have, source = ends[end], row.get("감가상각비_출처", "")
    now, size = row.get("감가상각비", 0), {t: abs(v[0]) for t, v in have.items()}
    dep, amort = (size.get(t, 0) for t in US_SPLIT)
    parts = max((have[t][0] for p in US_PAIRS for t in p if t in have), default=0)
    if source in US_TOTALS:
        # 이 합계가 세부보다 작거나, 무형자산 상각을 더해야 다른 합계와 맞거나, 유형자산 감가상각비와 같으면 → 세부를 다 담은 다른 합계를 씀
        others = [t for t in US_TOTALS if size.get(t, 0) > 1.03 * now and 0.95 * max(parts, dep + amort) <= size[t] <= 10 * max(now, parts, dep + amort)]  # 10배 넘게 크면 단위 오류 등으로 보고 쓰지 않음
        fits = [t for t in others if amort and abs(size[t] - now - amort) <= 0.02 * size[t]]
        if others and (now < 0.95 * parts or fits or (dep and abs(now - dep) <= 0.01 * dep)):
            row["감가상각비_출처"] = (fits or others)[0]
            row["감가상각비"] = size[row["감가상각비_출처"]]
            return
    if all(t in have for t in US_SPLIT) and dep + amort > 1.2 * now:  # 합계 항목이 실은 일부만 담은 해
        row["감가상각비"], row["감가상각비_출처"] = dep + amort, " + ".join(US_SPLIT)
        return
    if source in US_TOTALS and not dep and 0 < now < 0.95 * amort <= 100 * now:  # 무형자산 상각보다 작은 합계 = 그 몫이 빠짐 (100배 넘으면 단위 오류)
        del row["감가상각비"]
        row["감가상각비_출처"] = f"비움: {source}{US_SHORT}"
        return
    if parts > 1.2 * now and "감가상각비" in row:
        del row["감가상각비"]
        row["감가상각비_출처"] = f"비움: {source}가 세부 항목보다 작음"
        return
    pairs = [p for p in US_PAIRS if source in p]
    if not pairs:
        return
    day = date.fromisoformat(end)
    near = [v for k, v in ends.items() if k != end and abs((date.fromisoformat(k) - day).days) <= 380]
    # 무형자산 상각만 있음, 또는 옆 해에는 다른 쪽도 있음 → 이 해 값은 일부뿐이라 비움
    if any(source == p[1] for p in pairs) or any(p[1] in v for p in pairs for v in near):
        del row["감가상각비"]
        row["감가상각비_출처"] = f"비움: {source}만 있음"


US_SHORT = "가 무형자산 상각보다 작음"


def us_same_basis(rows: list[dict], entries: dict, keep_total: bool = False) -> None:
    """합계가 무형자산 상각보다 작아 비운 해의 옆 해 처리. 무형자산 상각이 빠진 합계가 옆 해에 그대로 남지 않게 한다.

    같은 합계 항목에서 두 해 이상 확인됐을 때만 본다 (한 해뿐이면 그해만의 일일 수 있음). 이어진 옆 해도 같은 합계 항목이고
    무형자산 상각이 따로 적혀 있거나 크기가 확인된 해들의 1.5배 범위를 벗어났으면, 상각이 들었는지 알 수 없어 비운다 (keep_total이면 공시 합계를 두고 출처에 표시만 함).
    한 해 사이 1.5배 넘게 뛰었거나 합계가 유형 + 무형과 맞는 해는 적는 기준이 바뀐 것으로 보고 거기서 멈춘다."""
    groups = {}
    for i, r in enumerate(rows):
        source = r.get("감가상각비_출처", "")
        if source.endswith(US_SHORT):
            groups.setdefault((r["통화"], source[len("비움: "):-len(US_SHORT)]), []).append(i)
    days = [date.fromisoformat(r["결산일"]) for r in rows]
    for (unit, total), proven in groups.items():
        ends = entries[f"us-gaap|{unit}"]
        value = lambda i, tag: abs(ends.get(rows[i]["결산일"], {}).get(tag, [0])[0])  # noqa: E731
        if (days[proven[-1]] - days[proven[0]]).days < 350:  # 한 해뿐 (결산일을 바꿔 기간이 겹치는 두 행도 한 해로 봄)
            continue
        low, high = min(value(i, total) for i in proven) / 1.5, max(value(i, total) for i in proven) * 1.5
        unsure = set()  # 모든 방향을 다 본 뒤 한꺼번에 반영
        for first in proven:
            for step in (1, -1):
                i, known = first + step, True
                while 0 <= i < len(rows) and i not in proven and 350 <= abs((days[i] - days[i - step]).days) <= 380:
                    now, beside = value(i, total), value(i - step, total)
                    dep, amort = value(i, US_SPLIT[0]), value(i, US_SPLIT[1])
                    if rows[i]["통화"] != unit or rows[i].get("감가상각비_출처") != total or not beside / 1.5 <= now <= beside * 1.5 \
                            or (dep and amort and abs(dep + amort - now) <= 0.02 * now):
                        break
                    known = known and low <= now <= high
                    if not known or (amort and abs(now - amort) > 0.05 * now):  # 둘이 같으면 상각이 전부 무형자산 몫인 회사
                        unsure.add(i)
                    i += step
        for i in unsure:
            if keep_total:
                rows[i]["감가상각비_출처"] = f"{total} (주의: 무형자산 상각이 빠진 합계일 수 있음)"
                continue
            del rows[i]["감가상각비"]
            rows[i]["감가상각비_출처"] = f"비움: {total}에 무형자산 상각이 들었는지 모름"


def us_rows(entries: dict, keep_total: bool = False) -> list[dict]:
    """us_entries 한 회사 → 회계연도마다 한 행."""
    rows, years = {}, Counter()
    for key, ends in entries.items():
        years[key.split("|")[1]] += len(ends)
    for key, ends in entries.items():
        taxonomy, unit = key.split("|")
        for end, have in ends.items():
            row = {"결산일": end, "통화": unit, "회계기준": "US GAAP" if taxonomy == "us-gaap" else "IFRS", "재무기준": "연결",
                   "값_출처": "companyfacts"}
            for item, choices in US_TAGS[taxonomy].items():
                groups = [x if isinstance(x, tuple) else (x,) for x in choices]
                # 다 갖춘 이름을 먼저, 없으면 묶음 중 있는 것만
                for group in [g for g in groups if all(t in have for t in g)] + groups:
                    used = [t for t in group if t in have]
                    if used:
                        total = sum(have[t][0] for t in used)
                        row[item] = abs(total) if item in {"감가상각비", *OUTFLOW} else total  # 지출을 음수로 잘못 적은 공시가 있음
                        if item in SOURCED:
                            row[f"{item}_출처"] = " + ".join(used)
                        row["문서"] = have[used[0]][1]
                        break
            if "영업현금흐름" not in row and "순이익" not in row:
                continue
            if "ProfitLoss" in have:
                row["순이익_비지배포함"] = have["ProfitLoss"][0]
            us_depreciation(ends, end, row)
            # 같은 결산일이 두 통화·두 기준으로 있으면 항목이 많은 쪽, 비슷하면 그 회사가 더 여러 해 쓴 통화 (참고용 달러 환산을 피함)
            # (무형자산 상각보다 작아 비운 감가상각비도 있는 것으로 셈. 비웠다고 다른 통화 행으로 바뀌지 않게)
            count = lambda r: sum(k in r for k in ITEMS) + r.get("감가상각비_출처", "").endswith(US_SHORT)  # noqa: E731
            score = lambda r: (count(r) // 4, years[r["통화"]], count(r))  # noqa: E731
            if end not in rows or score(row) > score(rows[end]):
                rows[end] = row
    out = [rows[k] for k in sorted(rows)]
    us_same_basis(out, entries, keep_total)
    return out


def us_manual() -> dict:
    """manual_cashflow_us.csv: SEC 표 자료가 일부뿐이라 연차보고서로 확인한 값. {(티커, 결산일): {항목: 값}}"""
    path, out = DATA.parent / "manual_cashflow_us.csv", {}
    if path.exists():
        with open(path, encoding="utf-8-sig", newline="") as f:
            for m in csv.DictReader(f):
                row = out.setdefault((m["티커"], m["결산일"]), {})
                row[m["항목"]] = int(m["값"])
                if m["항목"] in SOURCED:
                    row[f"{m['항목']}_출처"] = f"수동 {m['출처']}"
    return out


US_CACHE = DATA / "cache/edgar_cashflow.json.gz"  # 뽑아 둔 항목 (--no-fetch로 규칙만 다시 적용할 때)


def us(fetch: bool = True, workers: int = 6) -> None:
    if not fetch:
        with gzip.open(US_CACHE, "rt", encoding="utf-8") as f:
            kept = json.load(f)
        manual = us_manual()
        for version, keep_total in (("비운버전", False), ("합계버전", True)):
            save(DATA / f"analysis/edgar/현금흐름_연간_{version}.csv", ["CIK", "티커", "회사명"],
                 [{**c["head"], **r, **manual.get((c["head"]["티커"], r["결산일"]), {})}
                  for c in kept for r in us_rows(c["entries"], keep_total)])
        return
    from collectors import EdgarClient
    edgar = EdgarClient(os.environ["EDGAR_USER_AGENT"])
    companies = {}
    for c in edgar.tickers():
        companies.setdefault(c["cik"], c)
    print(f"SEC 티커 목록 회사 {len(companies)}곳", flush=True)

    def one(cik):
        try:
            return us_company(edgar, cik), ""
        except requests.HTTPError as e:
            return {}, f"HTTP {e.response.status_code}"
        except (requests.RequestException, ValueError, KeyError) as e:
            return {}, type(e).__name__

    kept, errors, start = [], Counter(), time.time()
    failed = []
    with ThreadPoolExecutor(workers) as pool:
        for i, (cik, (found, error)) in enumerate(zip(companies, pool.map(one, companies)), 1):
            if error:
                errors[error] += 1
                if error != "HTTP 404":  # 404 = 재무 자료가 없는 회사 (펀드 등)
                    failed.append(cik)
            if found:
                kept.append({"head": {"CIK": cik, "티커": companies[cik]["ticker"], "회사명": companies[cik]["name"]}, "entries": found})
            if i % 500 == 0:
                print(f"  {i}/{len(companies)} ({time.time() - start:.0f}초) 회사 {len(kept)} 오류 {dict(errors)}", flush=True)
    if failed:
        print(f"못 받은 회사 {len(failed)}곳: {failed[:10]}", flush=True)
    if len(failed) > len(companies) * 0.02:
        sys.exit("못 받은 회사가 2%를 넘어 저장하지 않음")
    with gzip.open(US_CACHE, "wt", encoding="utf-8") as f:
        json.dump(kept, f, ensure_ascii=False)
    us(fetch=False)


# ---------------------------------------------------------------- 한국 (DART)
# 재무제표 API 한 번에 3년(당기·전기·전전기), 사업보고서 주석에는 2년(당기·전기)이 들어 있어 건너뛰며 받는다.
KR_FS_YEARS = [2025, 2022, 2019, 2016]
KR_DOC_YEARS = [2025, 2023, 2021, 2019, 2017, 2015]
KR_BUDGET = 18000  # DART 하루 한도 20,000건 중 이 프로그램이 쓰는 몫
KR_CACHE = DATA / "cache/dart_cashflow"
KR_ASSETS = "토지|건물|구축물|기계장치|차량운반구|공구|기구|비품|집기|시설장치|건설중인(유형)?자산|금형|기타의?유형자산|선박|항공기|임차자산개량권?|시설물|차량"
KR_DEP = re.compile("감가상각|상각비")
KR_DEP_SKIP = re.compile("손실상각|대손|상각후|사채|할인|손상각|판관비|판매비|제조|매출원가|누계|법인세|효과|이연|보험|계약|환입|한도|부인|선급|보증금|손실충당")
KR_SBC = re.compile("주식보상|주식기준보상|주식선택권|주식매수선택권|주식결제")
KR_SBC_SKIP = re.compile("행사|부채|지급|자본|재고|취소|소멸|효과|미인식|잔여|총|현금결제|처분|발행|납입|환입$|감소|증가|대체|이연|유입|유출|세효과")


class Pace:
    """여러 스레드를 합쳐 초당 요청 수와 하루 몫을 지킨다."""

    def __init__(self, per_second: float, budget: int):
        self.gap, self.left, self.next, self.lock = 1 / per_second, budget, 0.0, threading.Lock()

    def take(self) -> bool:
        with self.lock:
            if self.left <= 0:
                return False
            self.left -= 1
            start = max(time.monotonic(), self.next)
            self.next = start + self.gap
        time.sleep(max(0, start - time.monotonic()))
        return True


def kr_number(text):
    text = re.sub(r"[\s,]", "", str(text or "")).replace("△", "-").replace("(-)", "-")
    if text in ("-", "－", "–"):
        return 0
    m = re.fullmatch(r"\(?(-?\d+(?:\.\d+)?)\)?", text)
    return None if not m else int(float(m[1])) * (-1 if text.startswith("(") else 1)


def kr_tables(zipped: bytes) -> list[dict]:
    """사업보고서 원본 → 상각비·주식보상이 나오는 표만 [{구역, 앞글, 행}]. 구역: 연결 / 별도 (주석이 속한 재무제표)."""
    out = []
    with zipfile.ZipFile(io.BytesIO(zipped)) as z:
        for name in z.namelist():
            raw = z.read(name)
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                text = raw.decode("cp949", "replace")
            fixed = "연결" if name.endswith("_00761.xml") else "별도" if name.endswith("_00760.xml") else None
            titles = [(m.start(), re.sub(r"<[^>]+>|\s", "", m[1])) for m in re.finditer(r"(?s)<TITLE[^>]*>(.*?)</TITLE>", text)]
            for m in re.finditer(r"(?is)<TABLE[^>]*>(.*?)</TABLE>", text):
                if not re.search("상각비|주식보상|주식기준보상|선택권|주식결제", m[1]):
                    continue
                zone = fixed
                if not zone:
                    title = next((t for p, t in reversed(titles) if p < m.start() and "재무제표" in t), "")
                    if "주석" not in title:
                        continue
                    zone = "연결" if "연결" in title else "별도"
                rows = [[re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", c)).replace("&cr;", " ")).strip()
                         for c in re.findall(r"(?is)<T[DHUE]\b[^>]*>(.*?)</T[DHUE]>", tr)]
                        for tr in re.findall(r"(?is)<TR[^>]*>(.*?)</TR>", m[1])]
                rows = [r for r in rows if r]
                if not 2 <= len(rows) <= 300:
                    continue
                before = html.unescape(re.sub(r"<[^>]*>?", " ", text[max(0, m.start() - 3000):m.start()].partition(">")[2]))
                out.append({"구역": zone, "본문": fixed is None, "앞글": re.sub(r"\s+", " ", before.replace("&cr;", " "))[-500:], "행": rows})
    return out


def kr_kind(rows: list[list], before: str) -> str | None:
    """표 종류. 행 이름의 구성으로 가른다 (리스·유형자산·부문 표에도 감가상각비가 나오므로)."""
    names = [re.sub(r"\s", "", c) for r in rows for c in r[:3] if kr_number(c) is None]
    count = lambda pattern: sum(bool(re.search(pattern, n)) for n in names)  # noqa: E731
    selling = count("^(복리후생비|접대비|여비교통비|광고선전비|지급수수료|세금과공과|임차료|통신비|소모품비|보험료|차량유지비|도서인쇄비|교육훈련비)|판관비")
    nature = count("재고자산|원재료|상품.*(매입|변동)|제품.*(변동|증감|감소)|종업원|외주|사용된|매입액")
    adjust = count("법인세비용|이자비용|이자수익|퇴직급여|외화환산|처분(이익|손실)|평가(이익|손실)|손상차손|배당금수익|순이익|조정")
    title = before[-160:]
    if adjust >= 3 and adjust > selling and count("매출채권|재고자산|순이익|법인세비용|이자수익") >= 2:
        return "현금흐름 주석"
    if nature >= 1 and (re.search("성격별", title) or nature >= 2) and not re.search("판매비와 ?관리비", before[-60:]):
        return "성격별 분류"
    if re.search("성격별", before[-60:]) and not re.search("판매비와 ?관리비", before[-60:]):
        return "성격별 분류"
    return "판관비" if selling >= 2 else None


KR_KINDS = ["현금흐름 주석", "성격별 분류", "판관비"]  # 앞의 것부터. 판관비는 주식보상비용에만 (감가상각비는 원가 몫이 빠짐)


def kr_note(tables: list[dict], zone: str) -> dict:
    """주석 표에서 {(항목, '당기'|'전기'): (금액, 출처)}. 현금흐름표 주석을 먼저, 없으면 비용의 성격별 분류."""
    found = {}
    last = {}  # 표 종류 → 당기 표를 이미 봤는지 (2023년부터 당기 표와 전기 표를 따로 적음)
    for t in tables:
        rows, before = t["행"], t["앞글"]
        kind = kr_kind(rows, before) if t["구역"] == zone else None
        if not kind:
            continue
        unit = re.findall(r"단위\s*[:：]?\s*\(?\s*(백만원|천원|억원|원)", before + " " + " ".join(rows[0]))
        if not unit:
            continue
        scale = {"원": 1, "천원": 1000, "백만원": 10 ** 6, "억원": 10 ** 8}[unit[-1]]
        width = Counter(len([1 for c in r if kr_number(c) is not None]) for r in rows[1:])
        width.pop(0, None)
        columns = width.most_common(1)[0][0] if width else 0  # 숫자 칸 수
        if columns == 1:
            tail = re.findall("당기|전기", before[-60:] + " " + rows[0][-1])
            when = tail[-1] if tail else ("전기" if last.get(kind) == "당기" else "당기")
            last[kind] = when
            periods = [when]
        elif columns == 2 and not re.search("3 ?개월|누적|공시금액|제조|원가", " ".join(rows[0])):
            periods = ["당기", "전기"]
            if len(rows[0]) > 1 and re.search("전기|전 기", rows[0][-2]) and re.search("당기|당 기", rows[0][-1]):
                periods.reverse()
        elif columns == 3 and re.search("합 ?계|계$", rows[0][-1]) and kind == "성격별 분류":
            tail = re.findall("당기|전기", before[-60:])  # 재고변동 | 판관비 | 매출원가 | 합계 꼴: 마지막 칸이 합계
            periods = [None, None, tail[-1] if tail else ("전기" if last.get(kind) == "당기" else "당기")]
            last[kind] = periods[-1]
        else:
            continue
        sums = {}
        for r in rows[1:]:
            values = [kr_number(c) for c in r]
            split = next((i for i, v in enumerate(values) if v is not None and i > 0), None)
            if split is None:
                continue
            label = re.sub(r"\s|\(\*.*?\)|\(주\d*\)", "", r[split - 1])
            if KR_DEP.search(label) and not KR_DEP_SKIP.search(label) and kind != "판관비":
                item = "감가상각비"
            elif KR_SBC.search(label) and not KR_SBC_SKIP.search(label):
                item = "주식보상비용"
            else:
                continue
            numbers = [v for v in values[split:] if v is not None]
            if len(numbers) != len(periods):
                continue
            for when, v in zip(periods, numbers):
                if when:
                    sums.setdefault((item, when), []).append((label, v))
        for key, parts in sums.items():
            parts = list(dict.fromkeys(parts))
            parents = [n for n, _ in parts]
            parts = [p for p in parts if not any(p[0] != q and p[0].startswith(q + ",") for q in parents)]  # '사용권자산, 건물' 같은 세부
            whole = [p for p in parts if re.search("감가상각비?(와|및|,|/|·)+(무형|기타|상각)|^총|합계|소계", p[0])]
            use = whole[:1] if whole else parts
            amount = sum(v for _, v in use) * scale
            if key[0] == "감가상각비":
                amount = abs(amount)
            elif amount < 0 and "환입" not in use[0][0]:  # 환입인지, 표 전체가 부호를 거꾸로 적은 것인지는 같은 표의 감가상각비 부호로 가름
                depreciation = sum(v for _, v in sums.get(("감가상각비", key[1]), []))
                if not depreciation:
                    continue
                amount = amount if depreciation > 0 else -amount
            if key[0] == "감가상각비" and not whole and not any(
                    re.search("감가상각", n) and not re.search("사용권|리스|투자부동산|투자자산|영업외|기타|운휴", n) for n, _ in use):
                continue  # 사용권자산·무형자산·기타 상각만 있는 표 = 유형자산 감가상각비가 빠진 표
            rank = (KR_KINDS.index(kind), not t["본문"])
            # 같은 종류의 표가 여럿이면 큰 쪽 (부문·영업외 몫만 적은 표를 피함)
            if amount and (key not in found or rank < found[key][2] or (rank == found[key][2] and abs(amount) > abs(found[key][0]))):
                found[key] = (amount, f"{kind}: " + " + ".join(n for n, _ in use), rank)
    return found


def kr_no_double(hits: list[tuple]) -> list[tuple]:
    """합계와 그 세부가 함께 있으면 세부를 뺀다 (다른 줄 몇 개의 합과 딱 맞는 줄 = 합계)."""
    for top in sorted(hits, key=lambda h: -abs(h[2])):
        rest = [h for h in hits if h is not top and h[2]]
        for size in range(2, len(rest) + 1) if top[2] and len(rest) <= 10 else ():
            for parts in combinations(rest, size):
                if abs(sum(h[2] for h in parts) - top[2]) <= 3:
                    return kr_no_double([h for h in hits if not any(h is p for p in parts)])
    return hits


def kr_statement(rows: list[dict], column: str) -> dict:
    """재무제표 API 행 → 항목 값. column: thstrm_amount(당기) · frmtrm_amount · bfefrmtrm_amount."""
    cf, out = [], {}
    for x in rows:
        v = kr_number(x.get(column))
        if v is None:
            continue
        code, name = x["account_id"].split("_", 1)[-1], re.sub(r"\s", "", x["account_nm"])
        if x["sj_div"] == "CF":
            cf.append((code, name, v))
        elif x["sj_div"] in ("IS", "CIS") and code in ("ProfitLossAttributableToOwnersOfParent", "ProfitLoss"):
            if code != "ProfitLoss" or "순이익" not in out:
                out["순이익"] = v
            if code == "ProfitLoss":
                out["순이익_비지배포함"] = v

    def put(item, hits, positive=True):
        hits = kr_no_double(hits)
        if hits:
            total = sum(v for _, _, v in hits)
            out[item] = abs(total) if positive else total
            if item in SOURCED:
                out[f"{item}_출처"] = "현금흐름표: " + " + ".join(n for _, n, _ in hits)

    def first(codes, pattern=None, skip="$^"):
        hits = [h for h in cf if h[0] in codes][:1]
        return hits or [h for h in cf if pattern and re.search(pattern, h[1]) and not re.search(skip, h[1])]

    put("영업현금흐름", (first(["CashFlowsFromUsedInOperatingActivities"])
                   or first([], "^[^가-힣]*영업활동(으로인한|으로부터의?|에서의?|에의한|의)?(순)?현금(의)?(순)?(흐름|유입|유출|유출입)", "창출|조정|변동"))[:1],
        positive=False)
    # 부호를 잘못 적은 줄이 있어 양수로 맞춤. 국고보조금 상계만 뺌
    put("감가상각비", [(c, n, -abs(v) if re.search("보조금|상계", n) else abs(v)) for c, n, v in cf
                  if KR_DEP.search(n) and not KR_DEP_SKIP.search(n)])
    put("주식보상비용", [h for h in cf if KR_SBC.search(h[1]) and not KR_SBC_SKIP.search(h[1])],
        positive=False)  # 음수 = 비용 환입
    whole = first(["PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities"], "유형자산.*(취득|증가)|유형자산.*지출",
                  "처분|감소|미지급|보조금|무형|사용권|선급")
    kinds = [h for h in cf if re.search(f"^({KR_ASSETS})(의)?(취득|증가)", h[1])]
    if all(h in kinds for h in whole):  # '유형자산의 취득' 없이 자산 종류별로만 적은 회사 (기타유형자산 하나만 잡히지 않게)
        whole = list(dict.fromkeys(kinds))
    put("자본지출", whole)
    put("무형자산취득", first(["PurchaseOfIntangibleAssetsClassifiedAsInvestingActivities"], "무형자산.*(취득|증가)|개발비.*(증가|지출|취득)",
                        "처분|감소|미지급|보조금|유형"))
    put("배당금지급", first(["DividendsPaidToEquityHoldersOfParentClassifiedAsFinancingActivities", "DividendsPaidClassifiedAsFinancingActivities",
                         "DividendsPaidClassifiedAsOperatingActivities"], "배당금.*(지급|지불)|배당.*지급", "비지배|수취|수입|종속|이자"))
    put("자사주취득", first(["AcquisitionOfTreasuryShares", "PurchaseOfTreasuryShares", "PaymentsToAcquireOrRedeemEntitysShares"],
                       "자기주식.*취득", "처분|종속|비지배"))
    return out


def kr_load(path: Path) -> dict:
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return json.load(f)


def kr_company(c: dict) -> tuple[dict, Counter, list[str]]:
    """받아 둔 자료 → 한 회사의 연도별 행, 현금흐름표와 주석 비교 결과, 다른 값 목록."""
    rows, checks, lines = {}, Counter(), []
    columns = (("thstrm_amount", 0), ("frmtrm_amount", 1), ("bfefrmtrm_amount", 2))
    basis = {}
    for year in KR_FS_YEARS:
        path = KR_CACHE / f"fs/{year}/{c['corp_code']}.json.gz"
        data = kr_load(path) if path.exists() else {}
        for column, back in columns if data.get("div") else ():
            values = kr_statement(data["rows"], column)
            if "영업현금흐름" not in values and not ("순이익" in values and any(k in values for k in ITEMS[2:])):
                continue
            if data["currency"] == "KRW" and any(abs(values.get(k, 0)) > 2e14 for k in ITEMS):  # 200조원 초과 = 보고서의 단위가 틀림
                lines.append(f"  단위 {c['corp_name']} {year - back} 재무제표 전체를 뺌")
                continue
            basis[year - back] = "연결" if data["div"] == "CFS" else "별도"
            rows[(c["stock_code"], year - back)] = {
                "종목코드": c["stock_code"], "회사명": c["corp_name"], "연도": year - back, "통화": data["currency"], "회계기준": "K-IFRS",
                "재무기준": basis[year - back], **values, "값_출처": f"{year} 사업보고서", "문서": data["no"]}
    for year in KR_DOC_YEARS:
        path = KR_CACHE / f"note/{year}/{c['corp_code']}.json.gz"
        tables = kr_load(path)["tables"] if path.exists() else []
        for when, y in (("당기", year), ("전기", year - 1)):
            row = rows.get((c["stock_code"], y))
            if not row or not tables or row["통화"] != "KRW":  # 외화로 보고하는 회사의 주석은 단위를 확인할 수 없어 쓰지 않음
                continue
            notes = kr_note(tables, row["재무기준"])
            for item in ("감가상각비", "주식보상비용"):
                hit = notes.get((item, when))
                if hit and item in row:  # 현금흐름표에도 있으면 두 값을 견줘 봄
                    same = abs(hit[0] - row[item]) <= 0.02 * max(abs(hit[0]), abs(row[item]))
                    checks[f"{item} {hit[1].split(':')[0]} {'같음' if same else '다름'}"] += 1
                    if not same:
                        lines.append(" ".join(map(str, ("  다름", row["회사명"], y, item, row[item], row[f"{item}_출처"], "/", hit[:2]))))
                elif hit:
                    row[item], row[f"{item}_출처"] = hit[0], hit[1]
    for item in ("감가상각비", "주식보상비용"):  # 단위를 틀리게 적은 공시: 그 회사 다른 해의 100배가 넘고 현금흐름·이익 규모와도 안 맞는 값은 비움
        have = [r for r in rows.values() if r.get(item)]
        for r in have:
            others = sorted(abs(x[item]) for x in have if x is not r and x["통화"] == r["통화"])
            flow = max(abs(r.get(k) or 0) for k in ("영업현금흐름", "순이익", "자본지출"))
            if len(others) >= 3 and abs(r[item]) > 100 * others[len(others) // 2] and abs(r[item]) > 20 * flow:
                lines.append(" ".join(map(str, ("  단위", r["회사명"], r["연도"], item, r[item], "다른 해 중간값", others[len(others) // 2]))))
                r[f"{item}_비움"] = True
        for r in have:
            if r.pop(f"{item}_비움", False):
                del r[item]
                r[f"{item}_출처"] = "비움: 단위가 틀린 것으로 보임"
    return rows, checks, lines


def korea(fetch: bool = True, limit: int | None = None) -> None:
    from collectors import DartClient
    corps = json.loads((DATA / "dart/listed_corps.json").read_text(encoding="utf-8"))
    with (DATA / "analysis/dart/batch_상장사_연간.csv").open(encoding="utf-8-sig", newline="") as f:
        years = {}
        for r in csv.DictReader(f):
            years.setdefault(r["종목코드"], set()).add(int(r["연도"]))
    corps = [c for c in corps if c["stock_code"] in years
             and not re.search("스팩|기업인수목적", c["corp_name"])]
    corps = corps[:limit] if limit else corps
    client = DartClient(os.environ["DART_API_KEY"], delay=0)
    cached = DartClient(os.environ["DART_API_KEY"], delay=0, cache_dir=DATA / "cache/dart_single")
    pace, stop, errors = Pace(8, KR_BUDGET), threading.Event(), Counter()

    def store(path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")  # 다 쓴 뒤에 이름을 바꿈 (중간에 꺼져도 깨진 파일이 남지 않게)
        with gzip.open(tmp, "wt", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        tmp.replace(path)

    def call(func):
        """몫이 남아 있으면 요청. 하루 한도(020)에 걸리면 전부 멈춤."""
        if stop.is_set() or not pace.take():
            stop.set()
            return None
        try:
            return func()
        except (RuntimeError, requests.RequestException) as e:
            if "020" in str(e):
                stop.set()
            errors[str(e)[:60] if isinstance(e, RuntimeError) else type(e).__name__] += 1
            return None

    def separate(c, year):
        """별도 재무제표 (자사주 수집 때 받아 둔 것이 있으면 하루 몫을 쓰지 않음)."""
        query = {"corp_code": c["corp_code"], "bsns_year": str(year), "reprt_code": "11011", "fs_div": "OFS"}
        key = json.dumps(["fnlttSinglAcntAll.json", sorted(query.items())], ensure_ascii=False)
        if (cached.cache_dir / f"{hashlib.md5(key.encode()).hexdigest()}.json").exists():
            return cached.financial_statements(c["corp_code"], str(year), "11011", "OFS")
        return call(lambda: cached.financial_statements(c["corp_code"], str(year), "11011", "OFS"))

    def fs(c, year):
        """연결 재무제표(없으면 별도) 중 현금흐름표와 순이익 행만 저장. {div, no, rows}"""
        path = KR_CACHE / f"fs/{year}/{c['corp_code']}.json.gz"
        if path.exists() or not fetch:
            return
        for div in ("CFS", "OFS"):
            rows = (separate(c, year) if div == "OFS"
                    else call(lambda: client.financial_statements(c["corp_code"], str(year), "11011", "CFS")))
            if rows is None:
                return
            if rows:
                keep = ("sj_div", "account_id", "account_nm", "thstrm_amount", "frmtrm_amount", "bfefrmtrm_amount")
                store(path, {"div": div, "no": rows[0]["rcept_no"], "currency": rows[0].get("currency"), "rows": [
                    {k: x.get(k) for k in keep} for x in rows
                    if x["sj_div"] == "CF" or x["account_id"].endswith(("ProfitLoss", "ProfitLossAttributableToOwnersOfParent"))]})
                return
        store(path, {"div": None})

    def note(c, year):
        path = KR_CACHE / f"note/{year}/{c['corp_code']}.json.gz"
        if path.exists() or not fetch or year not in years[c["stock_code"]]:
            return
        near = KR_CACHE / f"fs/{year}/{c['corp_code']}.json.gz"
        number = kr_load(near).get("no") if near.exists() else None
        if not number:
            rows = separate(c, year)
            if rows == []:  # 연결만 있는 회사 (외국 회사 등)
                rows = call(lambda: client.financial_statements(c["corp_code"], str(year), "11011", "CFS"))
            if rows is None:
                return
            number = rows[0]["rcept_no"] if rows else None
        if not number:
            store(path, {"no": None, "tables": []})
            return
        blob = call(lambda: client._get("document.xml", rcept_no=number).content)
        if blob is None:
            return
        if not blob.startswith(b"PK"):
            if b"<status>020" in blob:
                stop.set()
            else:
                errors["원본 없음 " + re.sub(r"<[^>]+>|\s+", " ", blob[:200].decode("utf-8", "replace")).strip()[:40]] += 1
                if re.search(rb"<status>01[34]", blob):  # 자료 없음·파일 없음만 확정. 다른 오류는 다음 실행에서 다시 받음
                    store(path, {"no": number, "tables": []})
            return
        store(path, {"no": number, "tables": kr_tables(blob)})

    start = time.time()
    jobs = [(fs, y) for y in KR_FS_YEARS] + [(note, y) for y in KR_DOC_YEARS]
    if fetch:
        for func, year in jobs:
            with ThreadPoolExecutor(6) as pool:
                for f in [pool.submit(func, c, year) for c in corps]:
                    f.result()
            print(f"  {'재무제표' if func is fs else '주석'} {year} ({time.time() - start:.0f}초) 남은 몫 {pace.left} 오류 {dict(errors)}", flush=True)
            if stop.is_set():
                print("오늘 몫을 다 씀 → 내일 다시 실행하면 이어서 받음", flush=True)
                break

    rows, checks = {}, Counter()
    with ProcessPoolExecutor(6) as pool:
        for part, count, lines in pool.map(kr_company, corps, chunksize=50):
            rows.update(part)
            checks.update(count)
            if "--show" in sys.argv:
                print(*lines, sep="\n", end="\n" if lines else "")
    print("현금흐름표와 주석에 모두 있는 값 비교:", dict(checks))
    save(DATA / "analysis/dart/현금흐름_연간.csv", ["종목코드", "회사명", "연도"], [rows[k] for k in sorted(rows)])


if __name__ == "__main__":
    load_dotenv(ROOT / ".env")
    jobs = {"jp": japan, "us": lambda: us("--no-fetch" not in sys.argv), "kr": lambda: korea("--no-fetch" not in sys.argv)}
    if len(sys.argv) < 2 or sys.argv[1] not in jobs:
        sys.exit(__doc__)
    lock = DATA / f"cache/cashflow_{sys.argv[1]}.lock"  # 같은 나라를 동시에 두 번 돌리면 표와 저장 파일이 깨짐
    with lock.open("w") as f:
        try:
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            sys.exit(f"이미 실행 중이라 끝냄: {sys.argv[1]}")
        jobs[sys.argv[1]]()
