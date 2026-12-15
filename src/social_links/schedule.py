"""Mac 예약 실행: launchd 사용자 에이전트로 `social-links` 명령을 정해진 때에 실행한다.

collect는 매일 정해진 시각에, poll은 몇 분마다 실행한다. 에이전트 설정 파일은
~/Library/LaunchAgents/에 두고, 실행 기록은 output/logs/명령.log에 덧붙인다. 실행할 때 Mac이
잠자기 중이었으면 깨어날 때 한 번 실행하고, 꺼져 있었으면 건너뛴다. 설정 파일에는 이 Mac의
경로가 들어가므로 저장소에 넣지 않는다.
"""

import os
import plistlib
import re
import shutil
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

COMMANDS = ("collect", "poll")
# 예약 실행 환경의 PATH. launchd는 PATH를 최소로 주므로 Homebrew 경로를 넣는다 (FFmpeg 등).
BASE_PATH = ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin")

Runner = Callable[[Sequence[str]], subprocess.CompletedProcess[str]]


class ScheduleError(RuntimeError):
    """예약 실행을 등록하거나 해제하지 못했다."""


@dataclass(frozen=True)
class ScheduleStatus:
    installed: bool  # 설정 파일이 있다
    loaded: bool  # launchd에 올라가 있다
    when: str  # 예: 매일 07:00, 10분마다
    last_exit: str | None  # 마지막 실행의 종료 코드 (실행한 적이 없으면 None)


def parse_time(text: str) -> tuple[int, int]:
    """'07:00' 같은 HH:MM을 (시, 분)으로 바꾼다."""
    match = re.fullmatch(r"(\d{1,2}):(\d{2})", text.strip())
    if not match or int(match[1]) > 23 or int(match[2]) > 59:
        raise ValueError(f"시각은 HH:MM 형식이어야 합니다 (예: 07:00): {text}")
    return int(match[1]), int(match[2])


def agent_path(command: str, home: Path | None = None) -> Path:
    """설정 파일 경로. 파일 이름이 launchd에 올리는 이름(Label)과 같다."""
    folder = (home or Path.home()) / "Library" / "LaunchAgents"
    return folder / f"com.social-links.{command}.plist"


def find_uv() -> str:
    """uv 실행 파일 경로.

    PATH에서 찾은 경로(예: /opt/homebrew/bin/uv)를 그대로 쓴다. 링크를 따라간 실제 경로나
    `uv run`이 주는 UV 환경 변수는 버전이 든 Homebrew 폴더라서, uv를 업데이트하면 사라진다.
    """
    uv = shutil.which("uv") or os.environ.get("UV")
    if not uv:
        raise ScheduleError("uv를 찾지 못했습니다. `brew install uv`로 설치해 주세요.")
    return str(Path(uv).absolute())


def build_agent(
    command: str,
    timing: dict[str, Any],
    *,
    uv: str,
    project_root: Path,
    log_path: Path,
    home: Path,
) -> dict[str, Any]:
    """launchd 에이전트 설정. timing은 StartCalendarInterval(시각)이나 StartInterval(초)이다."""
    path = [str(Path(uv).parent), *(p for p in BASE_PATH if p != str(Path(uv).parent))]
    return {
        "Label": agent_path(command).stem,
        "ProgramArguments": [uv, "run", "--project", str(project_root), "social-links", command],
        "WorkingDirectory": str(project_root),
        **timing,
        "StandardOutPath": str(log_path),
        "StandardErrorPath": str(log_path),
        "EnvironmentVariables": {
            "PATH": ":".join(path),
            "HOME": str(home),
            "PYTHONUNBUFFERED": "1",  # 로그에 바로 쓰이게 한다
        },
    }


def install(
    agent: dict[str, Any], *, path: Path, run: Runner | None = None, uid: int | None = None
) -> None:
    """설정 파일을 쓰고 launchd에 다시 올린다 (이미 있으면 바꾼다)."""
    run = run or _run
    domain = f"gui/{uid if uid is not None else os.getuid()}"
    path.parent.mkdir(parents=True, exist_ok=True)
    Path(agent["StandardOutPath"]).parent.mkdir(parents=True, exist_ok=True)
    run(["launchctl", "bootout", f"{domain}/{agent['Label']}"])  # 안 올라가 있으면 실패해도 된다
    path.write_bytes(plistlib.dumps(agent))
    result = run(["launchctl", "bootstrap", domain, str(path)])
    if result.returncode != 0:
        raise ScheduleError(f"launchd에 등록하지 못했습니다: {result.stderr.strip()}")


def uninstall(*, path: Path, run: Runner | None = None, uid: int | None = None) -> bool:
    """launchd에서 내리고 설정 파일을 지운다. 등록된 적이 없으면 False."""
    run = run or _run
    domain = f"gui/{uid if uid is not None else os.getuid()}"
    run(["launchctl", "bootout", f"{domain}/{path.stem}"])
    if not path.exists():
        return False
    path.unlink()
    return True


def status(*, path: Path, run: Runner | None = None, uid: int | None = None) -> ScheduleStatus:
    run = run or _run
    when = _when(plistlib.loads(path.read_bytes())) if path.exists() else ""
    domain = f"gui/{uid if uid is not None else os.getuid()}"
    result = run(["launchctl", "print", f"{domain}/{path.stem}"])
    loaded = result.returncode == 0
    match = re.search(r"last exit code = (.+)", result.stdout) if loaded else None
    last_exit = match[1].strip() if match else None
    if last_exit and "never exited" in last_exit:
        last_exit = None
    return ScheduleStatus(path.exists(), loaded, when, last_exit)


def _when(agent: dict[str, Any]) -> str:
    if "StartInterval" in agent:
        return f"{agent['StartInterval'] // 60}분마다"
    at = agent["StartCalendarInterval"]
    return f"매일 {at['Hour']:02d}:{at['Minute']:02d}"


def _run(command: Sequence[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(list(command), capture_output=True, text=True, check=False)
