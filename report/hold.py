"""미국 탭의 '확인 전' 종목 고르기: 주식수나 주가가 틀렸을 수 있어 본 목록과 따로 보여 줄 이유를 적는다 (목록에서 지우지 않음).

이유 (하나라도 있으면 확인 전. 경험적 기준이라, 걸리지 않은 종목의 주식수가 맞다고 확인된 것은 아님)
- manual_hold.csv: 공시에서 다른 주식수를 이미 찾은 종목. 계산에 쓴 주식수 기준일이 '확인일' 이후로 바뀌면 저절로 풀림
- 비율 0.01 미만 / 시가총액 $1M 미만
- 주식수 기준일 뒤 병합이 있었고, 분할·병합을 반영한 주가도 그 사이 1/3 아래로 떨어짐 (새 주식을 많이 찍었을 수 있음)
- 우선주가 먼저 받는 금액을 공시에서 확인하지 못함 (manual_preferred.csv의 '확인전', 또는 XBRL에 액면가만 있는 종류가 있음)
- 최근 3개월 거래량이 모두 0 (멈춘 가격으로 계산한 비율)
"""
LOW_RATIO, LOW_MCAP, PRICE_DROP = 0.01, 1e6, 1 / 3


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def us_hold(r: dict, month: str, prices: dict, manual: dict) -> list[str]:
    """r: screen-edgar 결과 한 행, prices: {월: 주가_월별.csv 행} (그 티커 것만), manual: {티커: manual_hold.csv 행}"""
    out = []
    used = r.get("발행주식수_기준일") or r["종료일"]
    m = manual.get(r["티커"])
    if m and used < m["확인일"]:
        out.append(f"공시에는 {float(m['공시_주식수']):,.0f}주 ({m['출처'].split(' (')[0]})")
    ratio, mcap = _num(r["시총÷순유동자산"]), _num(r["시가총액"])
    if ratio is None or ratio < LOW_RATIO:
        out.append("비율 0.01 미만")
    if mcap is None or mcap < LOW_MCAP:
        out.append("시가총액 $1M 미만")
    if r.get("분할보정") and float(r["분할보정"].split("×")[1]) < 1:
        was, now = (_num(prices.get(k, {}).get("종가(분할반영)")) for k in (used[:7], month))
        if was and now and now / was < PRICE_DROP:
            fall = f"{1 - now / was:.0%}" if now / was > 0.01 else "99% 넘게"
            out.append(f"병합 뒤에도 주가 {fall} 하락: 새 주식 발행 확인")
    if (r.get("우선주_메모") or "").startswith("확인 전: "):
        out.append(r["우선주_메모"].removeprefix("확인 전: "))
    recent = [_num(prices[k]["거래량"]) for k in sorted(prices) if k <= month][-3:]
    if recent and not any(recent):
        out.append("최근 3개월 거래 없음: 멈춘 가격")
    return out
