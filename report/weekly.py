"""매주 자동 갱신: 데이터 갱신 → 목록 페이지 만들기 → claude.ai 공개 페이지에 새 버전으로 올리기.

    python report/weekly.py              # 전부
    python report/weekly.py --no-data    # 데이터 갱신은 건너뛰고 페이지 만들기·올리기만
    python report/weekly.py --no-publish # 올리기는 건너뜀

윈도우 작업 스케줄러 'net-finder-weekly'가 매주 일요일 01:00에 `report/weekly.cmd --no-publish`로 실행. 로그 data/logs/weekly.log,
단계별 출력은 data/logs/weekly_<단계>.log.
올리기: 예약 작업이 띄운 claude -p에는 claude-artifacts 커넥터가 없어(이 PC CLI엔 Claude Docs만) 실패함 →
일요일 10:00에 Claude Code 세션 예약 작업이 report/publish_check.py가 통과할 때만 올림. CLI에 커넥터를 연결하면 --no-publish를 빼면 됨.

데이터 갱신 순서 (README의 일괄 분석 순서):
  한국  analyze-dart-batch 2015~올해 + 연간·분기 자사주매입 (캐시로 이어 받음, DART 일일 한도에 걸리면 받은 데까지)
  미국  analyze-edgar-batch A~Z → fill-edgar-buyback → fill-edgar-buyback-quarterly → fix-edgar-buyback → us-prices
        → estimate-edgar-buyback → check-edgar-buyback-price → estimate-edgar-buyback → merge-edgar → analyze-foreign-batch
  공통  detect-splits → adjust-splits (analyze-dart-batch가 분할 반영 열을 지움)
  미국  screen-edgar --no-buyback --no-profit (페이지가 읽는 최신 월 결과)
  일본  analyze-edinet-batch 최근 35일 (연간·반기)
        collect-jquants (J-Quants 일봉·결산단신 재무정보를 플랜 기간에서 없는 날만 받아 data/cache/jquants에 쌓음)
시작 전에 data/analysis를 data/backup_weekly로 복사하고, 데이터 단계가 하나라도 실패하면 거기서 멈추고 백업으로 되돌린 뒤
(예전 재무 + 새 주가로) 페이지를 만들어 올린다. 페이지에도 그렇게 적는다.
올리기 전에 report/publish_check.py(핵심 검사 5개)를 돌려 하나라도 실패하면 올리지 않는다. 일요일 10:00 예약도 올리기 직전에 같은 검사를 다시 한다.
checks.py(회귀 검사)와 test_calc.py(계산 시험) 결과는 로그에 남기기만 한다 (실패해도 올리기는 함).
게시 검사를 통과한 표는 data/history에 날짜별로 보관하고(다음 주 변화표의 비교 대상, --no-data로 돌릴 때는 보관 안 함),
J-Quants 자료는 Drive에 복사한다. 이 둘은 실패해도 로그만 남긴다.
"""
import os
import shutil
import subprocess
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import history
from publish_check import page_part

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
LOGS = DATA / "logs"
LOG = LOGS / "weekly.log"
PAGE = DATA / "analysis/netnet_candidates.html"
BACKUP = DATA / "backup_weekly"
ARTIFACT = "https://claude.ai/artifact/DjAg3uXrEL3fMpr5XQ6Hpg"
ARTIFACT_TITLE = "넷넷 후보 종목"
ENV = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}


def log(msg: str) -> None:
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    print(line, flush=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def run(name: str, cmd: list[str], timeout: int = 6 * 3600) -> tuple[bool, str]:
    """명령 하나를 실행해 출력은 weekly_<name>.log에. 반환: (성공, 출력 끝부분)."""
    out = LOGS / f"weekly_{name}.log"
    log(f"시작 {name}: {' '.join(cmd)}")
    try:
        with out.open("w", encoding="utf-8") as f:
            code = subprocess.run(cmd, cwd=ROOT, env=ENV, stdout=f, stderr=subprocess.STDOUT, timeout=timeout).returncode
    except subprocess.TimeoutExpired:
        code = "시간 초과"
    tail = out.read_text(encoding="utf-8", errors="replace").strip().splitlines()[-3:]
    ok = code == 0
    log(f"{'끝' if ok else '실패'} {name} (종료 코드 {code}): {' / '.join(tail)[:300]}")
    return ok, "\n".join(tail)


def py(*args: str) -> list[str]:
    return [sys.executable, *args]


def data_steps() -> list[tuple[str, list[str]]]:
    today, year = date.today(), date.today().year
    years = lambda a, b: [str(y) for y in range(a, b - 1, -1)]  # noqa: E731  a부터 b까지 내림차순
    steps = [("dart", py("main.py", "analyze-dart-batch", "2015", str(year), "--buyback", *years(year - 1, 2015),
                         "--buyback-quarterly", *years(year, 2016)))]
    steps += [(f"edgar_{c}", py("main.py", "analyze-edgar-batch", c)) for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"]
    steps += [(name, py("main.py", name)) for name in (
        "fill-edgar-buyback", "fill-edgar-buyback-quarterly", "fix-edgar-buyback", "us-prices", "estimate-edgar-buyback",
        "check-edgar-buyback-price")]
    steps += [("estimate-edgar-buyback-2", py("main.py", "estimate-edgar-buyback"))]
    steps += [(name, py("main.py", name)) for name in ("merge-edgar", "analyze-foreign-batch", "detect-splits",
                                                       "adjust-splits")]
    steps += [("screen-edgar", py("main.py", "screen-edgar", "--no-buyback", "--no-profit"))]
    start, end = (today - timedelta(days=35)).isoformat(), (today - timedelta(days=1)).isoformat()
    steps += [("edinet", py("main.py", "analyze-edinet-batch", start, end)),
              ("edinet_half", py("main.py", "analyze-edinet-batch", start, end, "--half"))]
    steps += [("jquants", py("main.py", "collect-jquants"))]  # 일본 일봉·결산단신을 쌓음 (Free 2년 치만 열려 있어 매주)
    return steps


def refresh_data() -> bool:
    if BACKUP.exists():
        shutil.rmtree(BACKUP)
    shutil.copytree(DATA / "analysis", BACKUP)
    log(f"백업 {DATA / 'analysis'} → {BACKUP}")
    for name, cmd in data_steps():
        ok, _ = run(name, cmd)
        if name == "dart" and ok and "일일 한도" in (LOGS / "weekly_dart.log").read_text(encoding="utf-8", errors="replace"):
            log("DART 일일 한도: 받은 데까지 쓰고 다음 주에 이어 받음")
        if not ok:
            shutil.rmtree(DATA / "analysis")
            shutil.copytree(BACKUP, DATA / "analysis")
            log(f"데이터 갱신 실패({name}) → {BACKUP}에서 되돌림. 예전 재무로 페이지를 만든다")
            return False
    return True


PUBLISH_PROMPT = f"""넷넷 후보 종목 페이지를 새 버전으로 올려 주세요. 다른 일은 하지 마세요.
1. mcp__claude-artifacts__get_artifact로 {ARTIFACT} 의 slug·version·read를 확인
2. mcp__claude-artifacts__list_files로 그 artifact의 파일 경로 확인
3. Read로 {PAGE} 를 끝까지 읽음 (넷넷 스크리너 결과 표, 이 PC의 report/build_page.py가 만든 파일)
4. mcp__claude-artifacts__publish_files: slug, base_version = 1의 version, shared_live = "public",
   artifact_title = "{ARTIFACT_TITLE}", files = [{{"as": "index.html", "path": "{PAGE.as_posix()}"}}], label = "주간 갱신 {date.today()}"
   (title·icon은 넘기지 않음)
마지막 줄에 성공하면 'PUBLISHED <새 version>', 실패하면 'FAILED: <이유>'만 출력."""


def publish() -> bool:
    claude = shutil.which("claude") or str(Path.home() / ".local/bin/claude.exe")
    tools = ",".join(["Read", "mcp__claude-artifacts__get_artifact", "mcp__claude-artifacts__list_files",
                      "mcp__claude-artifacts__publish_files"])
    ok, tail = run("publish", [claude, "-p", PUBLISH_PROMPT, "--allowedTools", tools], timeout=1800)
    published = ok and "PUBLISHED" in tail and "FAILED" not in tail
    log("페이지 올림" if published else "페이지 올리기 실패 (weekly_publish.log 확인)")
    return published


def main(args: list[str]) -> int:
    LOGS.mkdir(parents=True, exist_ok=True)
    log("===== 주간 갱신 시작")
    data_ok = True if "--no-data" in args else refresh_data()
    page_ok, _ = run("build_page", py("report/build_page.py", *([] if data_ok else ["--data-failed"])), timeout=3 * 3600)
    gate_ok = False
    if page_ok:
        gate_ok, _ = run("publish_check", py("report/publish_check.py", "--in-run"), timeout=1800)
        if not gate_ok:
            log("게시 검사 실패 (weekly_publish_check.log) → 올리지 않음")
        elif "--no-data" not in args:
            try:
                log(f"보관 {history.save(page_part('DATA'), date.today().isoformat())}")
            except Exception as e:  # noqa: BLE001 — 보관 실패가 올리기를 막지 않게
                log(f"보관 실패: {type(e).__name__}: {str(e)[:150]}")
        checks_ok, _ = run("checks", py("checks.py"), timeout=1800)
        if not checks_ok:
            log("checks.py 실패 항목 있음 (weekly_checks.log). 올리기는 이것 때문에 막지 않음")
        run("test_calc", py("test_calc.py"), timeout=600)
    if "--no-data" not in args:
        run("backup_jquants", py("report/backup_jquants.py"), timeout=3600)
    published = gate_ok and ("--no-publish" in args or publish())
    log(f"===== 끝: 데이터 {'ok' if data_ok else '실패(되돌림)'} / 페이지 {'ok' if page_ok else '실패'} / "
        f"게시 검사 {'ok' if gate_ok else '실패'} / 올리기 {'막음' if not gate_ok else '건너뜀' if '--no-publish' in args else 'ok' if published else '실패'}")
    return 0 if data_ok and page_ok and published else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
