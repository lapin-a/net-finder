"""목록 페이지의 날짜별 보관과 한국 주간 변화표.

보관: data/history/<날짜>.json.gz 에 그 주 페이지의 표(DATA) 그대로. weekly.py가 게시 검사를 통과한 뒤 저장한다.
변화표: 오늘보다 앞선 가장 최근 보관본과 견줘, 한국 탭에 새로 들어온·빠진 종목과 까닭을 적는다 (비지배지분을 뺀 기준).
까닭은 한 가지만 바꿔 보고 정한다: 시가총액만 지난번 값으로(또는 이번 값으로) 바꿔도 통과 여부가 뒤집히면 시가총액 때문, 아니면 재무 쪽.
미국·일본은 보관만 한다 (미국은 주식수를 고치는 중이라 정정과 시장 변화가 섞임).
"""
import gzip
import json
from pathlib import Path

FOLDER = Path(__file__).resolve().parent.parent / "data/history"
LIMIT = 2 / 3


def save(data: dict, day: str, folder: Path = FOLDER) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path, tmp = folder / f"{day}.json.gz", folder / f"{day}.tmp"
    tmp.write_bytes(gzip.compress(json.dumps(data, ensure_ascii=False).encode("utf-8"), mtime=0))
    tmp.replace(path)
    return path


def previous(day: str, folder: Path = FOLDER) -> tuple[str, dict] | None:
    """day보다 앞선 가장 최근 보관본."""
    days = sorted(p.name[:10] for p in folder.glob("????-??-??.json.gz") if p.name[:10] < day)
    return (days[-1], json.loads(gzip.decompress((folder / f"{days[-1]}.json.gz").read_bytes()))) if days else None


def _net(r: dict) -> float:
    return r["ncavAdj"] if r.get("nci") is not None else r["ncav"]


def _passes(mcap: float, net: float) -> bool:
    return net > 0 and mcap / net <= LIMIT


def _shown(tab: dict) -> dict:
    """페이지에서 '비지배지분 빼기'를 켰을 때 보이는 종목."""
    return {r["code"]: r for r in tab["rows"] if r.get("nci") is None or _passes(r["mcap"], _net(r))}


def _move(code: str, before: dict, after: dict) -> str:
    a, b = before[code], after[code]
    cap, shares = b["mktcap"] / a["mktcap"] - 1, b["shares"] / a["shares"] - 1
    return f"시가총액 {cap:+.0%}" + (f" (상장주식수 {shares:+.0%})" if abs(shares) >= 0.01 else "")


def changes(old: dict, new: dict, before: dict, after: dict) -> dict:
    """old·new: 같은 탭의 지난번·이번 표. before·after: 그때 KRX market_data (mktcap·shares)."""
    was, now = _shown(old), _shown(new)
    period = old["label"] != new["label"]
    money = f"재무 기간이 바뀜 ({old['label']} → {new['label']})" if period else "재무 자료가 바뀜 (정정·자기주식·비지배지분)"
    came, left = [], []
    for c in now.keys() - was.keys():
        r, known = now[c], before.get(c) and after.get(c)
        if not known:
            came.append({"code": c, "name": r["name"], "from": None, "to": r["mcap"] / _net(r), "why": "지난번 거래소 자료에 없음"})
            continue
        cap = r["mcap"] * before[c]["mktcap"] / after[c]["mktcap"]  # 지난번 시가총액 (자기주식 비중은 그대로로 봄)
        by_price = not _passes(cap, _net(r))
        came.append({"code": c, "name": r["name"], "from": cap / _net(r) if by_price else None, "to": r["mcap"] / _net(r),
                     "why": _move(c, before, after) if by_price else money})
    for c in was.keys() - now.keys():
        r = was[c]
        if c not in after or c not in before:
            left.append({"code": c, "name": r["name"], "from": r["mcap"] / _net(r), "to": None, "why": "거래소 자료에 없음 (상장폐지 등)"})
            continue
        cap = r["mcap"] * after[c]["mktcap"] / before[c]["mktcap"]
        by_price = not _passes(cap, _net(r))
        left.append({"code": c, "name": r["name"], "from": r["mcap"] / _net(r), "to": cap / _net(r) if by_price else None,
                     "why": _move(c, before, after) if by_price else money})
    tidy = lambda rows: [{k: round(v, 3) if isinstance(v, float) else v for k, v in r.items()}  # noqa: E731
                         for r in sorted(rows, key=lambda r: r["name"])]
    return {"in": tidy(came), "out": tidy(left)}
