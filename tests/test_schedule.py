import plistlib
import subprocess
from collections.abc import Sequence
from pathlib import Path

import pytest

from social_links import schedule


class FakeLaunchctl:
    """launchctl 대신 명령을 기록하고 정해 둔 결과를 돌려준다."""

    def __init__(self, *, returncode: int = 0, stdout: str = "", stderr: str = "") -> None:
        self.commands: list[list[str]] = []
        self.result = (returncode, stdout, stderr)

    def __call__(self, command: Sequence[str]) -> subprocess.CompletedProcess[str]:
        self.commands.append(list(command))
        returncode, stdout, stderr = self.result
        return subprocess.CompletedProcess(list(command), returncode, stdout, stderr)


def agent(tmp_path: Path) -> dict:
    return schedule.build_agent(
        "collect",
        {"StartCalendarInterval": {"Hour": 7, "Minute": 0}},
        uv="/opt/homebrew/bin/uv",
        project_root=tmp_path / "project",
        log_path=tmp_path / "project" / "output" / "logs" / "collect.log",
        home=tmp_path,
    )


@pytest.mark.parametrize(("text", "expected"), [("07:00", (7, 0)), ("7:30", (7, 30))])
def test_parse_time(text: str, expected: tuple[int, int]) -> None:
    assert schedule.parse_time(text) == expected


@pytest.mark.parametrize("text", ["25:00", "07:60", "7시", ""])
def test_parse_time_rejects_bad_input(text: str) -> None:
    with pytest.raises(ValueError):
        schedule.parse_time(text)


def test_agent_runs_collect_daily_with_uv(tmp_path: Path) -> None:
    config = agent(tmp_path)

    assert config["ProgramArguments"] == [
        "/opt/homebrew/bin/uv",
        "run",
        "--project",
        str(tmp_path / "project"),
        "social-links",
        "collect",
    ]
    assert config["StartCalendarInterval"] == {"Hour": 7, "Minute": 0}
    assert config["EnvironmentVariables"]["PATH"].startswith("/opt/homebrew/bin:")
    assert config["StandardOutPath"] == config["StandardErrorPath"]


def test_install_writes_agent_and_reloads_it(tmp_path: Path) -> None:
    launchctl = FakeLaunchctl()
    path = schedule.agent_path("collect", tmp_path)
    config = agent(tmp_path)

    schedule.install(config, path=path, run=launchctl, uid=501)

    assert plistlib.loads(path.read_bytes()) == config
    assert launchctl.commands == [
        ["launchctl", "bootout", "gui/501/com.social-links.collect"],
        ["launchctl", "bootstrap", "gui/501", str(path)],
    ]
    assert (tmp_path / "project" / "output" / "logs").is_dir()


def test_install_reports_launchctl_failure(tmp_path: Path) -> None:
    launchctl = FakeLaunchctl(returncode=5, stderr="Bootstrap failed: 5")
    with pytest.raises(schedule.ScheduleError, match="Bootstrap failed"):
        schedule.install(agent(tmp_path), path=tmp_path / "a.plist", run=launchctl, uid=501)


def test_uninstall_removes_agent(tmp_path: Path) -> None:
    path = tmp_path / "a.plist"
    path.write_bytes(plistlib.dumps(agent(tmp_path)))

    assert schedule.uninstall(path=path, run=FakeLaunchctl(), uid=501) is True
    assert not path.exists()
    assert schedule.uninstall(path=path, run=FakeLaunchctl(), uid=501) is False


def test_status_reads_time_and_last_exit(tmp_path: Path) -> None:
    path = tmp_path / "a.plist"
    path.write_bytes(plistlib.dumps(agent(tmp_path)))
    launchctl = FakeLaunchctl(stdout="state = not running\n\tlast exit code = 0\n")

    state = schedule.status(path=path, run=launchctl, uid=501)

    assert (state.installed, state.loaded, state.when) == (True, True, "매일 07:00")
    assert state.last_exit == "0"


def test_poll_agent_runs_every_few_minutes(tmp_path: Path) -> None:
    path = schedule.agent_path("poll", tmp_path)
    launchctl = FakeLaunchctl()
    common = {"uv": "/usr/bin/uv", "project_root": tmp_path, "home": tmp_path}
    config = schedule.build_agent(
        "poll", {"StartInterval": 600}, log_path=tmp_path / "poll.log", **common
    )
    schedule.install(config, path=path, run=launchctl, uid=501)

    assert config["ProgramArguments"][-1] == "poll"
    assert schedule.status(path=path, run=launchctl, uid=501).when == "10분마다"
    # collect의 예약과 이름이 달라 서로 덮어쓰지 않는다
    assert launchctl.commands[-1] == ["launchctl", "print", "gui/501/com.social-links.poll"]


def test_status_before_first_run(tmp_path: Path) -> None:
    path = tmp_path / "a.plist"
    path.write_bytes(plistlib.dumps(agent(tmp_path)))
    launchctl = FakeLaunchctl(stdout="last exit code = (never exited)\n")

    assert schedule.status(path=path, run=launchctl, uid=501).last_exit is None


def test_find_uv_keeps_path_link(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    real = tmp_path / "Cellar" / "uv" / "0.13.12" / "bin" / "uv"
    real.parent.mkdir(parents=True)
    real.touch(mode=0o755)
    link_dir = tmp_path / "bin"
    link_dir.mkdir()
    (link_dir / "uv").symlink_to(real)
    monkeypatch.setenv("PATH", str(link_dir))
    monkeypatch.setenv("UV", str(real))

    assert schedule.find_uv() == str(link_dir / "uv")
