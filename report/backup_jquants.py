"""일본 주가·재무 자료(J-Quants)를 Google Drive에 복사. 무료 플랜은 2년 치만 열려 있어 지난 자료는 다시 받을 수 없다.

    python report/backup_jquants.py

data/cache/jquants → I:/내 드라이브/codyssey/net-finder/data/cache/jquants. 새 파일과 바뀐 파일만 복사하고 Drive 쪽 파일은 지우지 않는다.
PC 파일이 Drive 것보다 작으면(깨졌을 수 있음) 덮어쓰지 않고 알린다.
"""
import shutil
import sys
from pathlib import Path

SOURCE = Path(__file__).resolve().parent.parent / "data/cache/jquants"
DRIVE = Path("I:/내 드라이브/codyssey/net-finder")


def backup(source: Path = SOURCE, drive: Path = DRIVE) -> tuple[int, int, list[str]]:
    """(복사한 파일 수, 바이트, 덮어쓰지 않은 파일)"""
    if not source.is_dir():
        raise FileNotFoundError(f"{source} 없음")
    if not drive.is_dir():
        raise FileNotFoundError(f"{drive} 없음 (Drive가 연결돼 있는지 확인)")
    count, size, kept = 0, 0, []
    for p in sorted(x for x in source.rglob("*") if x.is_file() and x.suffix != ".tmp"):
        to, a = drive / "data/cache/jquants" / p.relative_to(source), p.stat()
        if to.exists():
            b = to.stat()
            if a.st_size == b.st_size and abs(a.st_mtime - b.st_mtime) <= 2:
                continue
            if a.st_size < b.st_size:
                kept.append(str(p.relative_to(source)))
                continue
        to.parent.mkdir(parents=True, exist_ok=True)
        part = to.with_name(to.name + ".part")
        shutil.copy2(p, part)
        part.replace(to)
        count, size = count + 1, size + a.st_size
    return count, size, kept


if __name__ == "__main__":
    n, b, kept = backup()
    print(f"J-Quants Drive 복사 {n}개 ({b / 1e6:,.0f}MB)" + (f" / PC 쪽이 더 작아 그대로 둔 파일 {len(kept)}개: {kept[:3]}" if kept else ""))
    sys.exit(1 if kept else 0)
