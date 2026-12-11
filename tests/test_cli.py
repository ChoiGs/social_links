from datetime import datetime, timedelta
from email.utils import format_datetime
from pathlib import Path

import httpx
import pytest

from social_links import cli
from social_links.cli import main
from social_links.config import KST, Settings
from social_links.news.keywords import CATEGORY_KEYWORDS
from social_links.news.naver import NaverNewsClient


def test_help_lists_commands(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        main(["--help"])
    assert exit_info.value.code == 0
    output = capsys.readouterr().out
    for command in ("collect", "poll", "news"):
        assert command in output


def test_command_is_required() -> None:
    with pytest.raises(SystemExit) as exit_info:
        main([])
    assert exit_info.value.code == 2


def use_settings(monkeypatch: pytest.MonkeyPatch, **env: str) -> None:
    """실제 .env 대신 주어진 환경 변수만으로 설정을 읽게 한다."""
    for name in ("NAVER_CLIENT_ID", "NAVER_CLIENT_SECRET", "NEWS_LOOKBACK_HOURS"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(cli, "get_settings", lambda: Settings(_env_file=None))


def test_news_without_keys_explains_setup(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    use_settings(monkeypatch)

    assert main(["news"]) == 1
    assert "NAVER_CLIENT_ID" in capsys.readouterr().err


def test_news_saves_candidates(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    use_settings(monkeypatch, NAVER_CLIENT_ID="my-id", NAVER_CLIENT_SECRET="my-secret")
    monkeypatch.setattr(cli, "OUTPUT_DIR", tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        query = request.url.params["query"]
        item = {
            "title": f"{query} 기사",
            "originallink": f"https://news.example/{query}",
            "link": f"https://news.example/{query}",
            "description": "",
            "pubDate": format_datetime(datetime.now(KST) - timedelta(hours=1)),
        }
        return httpx.Response(200, json={"items": [item]})

    def client_factory(client_id: str, client_secret: str) -> NaverNewsClient:
        http = httpx.Client(transport=httpx.MockTransport(handler))
        return NaverNewsClient(client_id, client_secret, http=http, min_interval=0)

    monkeypatch.setattr(cli, "NaverNewsClient", client_factory)

    assert main(["news"]) == 0
    saved = list((tmp_path / "news").glob("candidates-*.json"))
    assert len(saved) == 1
    keyword_count = sum(len(words) for words in CATEGORY_KEYWORDS.values())
    assert f"후보 {keyword_count}건" in capsys.readouterr().out
