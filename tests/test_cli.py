from datetime import datetime, timedelta
from email.utils import format_datetime
from pathlib import Path

import anthropic
import httpx
import pytest
from fake_claude import fake_claude_client

from social_links import cli
from social_links.cli import main
from social_links.config import KST, Settings
from social_links.news.candidates import CandidateBatch, NewsCandidate
from social_links.news.keywords import CATEGORY_KEYWORDS
from social_links.news.naver import NaverNewsClient


def test_help_lists_commands(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        main(["--help"])
    assert exit_info.value.code == 0
    output = capsys.readouterr().out
    for command in ("collect", "poll", "news", "issues"):
        assert command in output


def test_command_is_required() -> None:
    with pytest.raises(SystemExit) as exit_info:
        main([])
    assert exit_info.value.code == 2


def use_settings(monkeypatch: pytest.MonkeyPatch, **env: str) -> None:
    """실제 .env 대신 주어진 환경 변수만으로 설정을 읽게 한다."""
    names = (
        "NAVER_CLIENT_ID",
        "NAVER_CLIENT_SECRET",
        "NEWS_LOOKBACK_HOURS",
        "DOMESTIC_VIDEO_COUNT",
        "US_STOCK_VIDEO_COUNT",
        "ANTHROPIC_API_KEY",
    )
    for name in names:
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


def saved_candidates(tmp_path: Path) -> Path:
    """국내 기사 1건과 미국 기사 1건이 든 뉴스 후보 파일."""
    now = datetime.now(KST)

    def candidate(number: int, title: str, category: str, keyword: str) -> NewsCandidate:
        return NewsCandidate(
            title=title,
            summary="",
            url=f"https://news.example/{number}",
            naver_url=f"https://n.news.naver.com/{number}",
            source="news.example",
            published_at=now - timedelta(hours=number),
            categories=[category],
            keywords=[keyword],
        )

    batch = CandidateBatch(
        window_start=now - timedelta(hours=24),
        window_end=now,
        lookback_hours=24,
        found=2,
        candidates=[
            candidate(1, "코스피 급락", "경제", "코스피"),
            candidate(2, "나스닥 급락", "미국주식", "나스닥"),
        ],
        stats=[],
    )
    path = tmp_path / "candidates.json"
    path.write_text(batch.model_dump_json(), encoding="utf-8")
    return path


def test_issues_selects_from_saved_candidates(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    use_settings(monkeypatch)
    monkeypatch.setattr(cli, "OUTPUT_DIR", tmp_path)
    picked = {
        "domestic": [
            {
                "topic": "코스피 급락",
                "category": "경제",
                "article_ids": [1],
                "key_numbers": [],
                "reason": "보도량이 가장 많다",
            }
        ],
        "us_stock": [
            {
                "topic": "나스닥 급락",
                "category": "미국주식",
                "article_ids": [2],
                "key_numbers": [],
                "reason": "투자자 영향이 크다",
            }
        ],
        "overlap_note": "",
    }
    client, _ = fake_claude_client(picked)
    monkeypatch.setattr(cli, "make_client", lambda settings: client)

    assert main(["issues", "--candidates", str(saved_candidates(tmp_path))]) == 0
    output = capsys.readouterr().out
    assert "1. [경제] 코스피 급락" in output
    assert "1. [미국주식] 나스닥 급락" in output
    assert len(list((tmp_path / "issues").glob("issues-*.json"))) == 1


def test_issues_without_claude_login_explains_setup(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    use_settings(monkeypatch)

    def no_login(settings: Settings) -> anthropic.Anthropic:
        raise anthropic.CredentialsError("no credentials")

    monkeypatch.setattr(cli, "make_client", no_login)

    assert main(["issues", "--candidates", str(saved_candidates(tmp_path))]) == 1
    assert "ant auth login" in capsys.readouterr().err


def test_issues_reports_unreadable_candidates_file(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    use_settings(monkeypatch)

    assert main(["issues", "--candidates", str(tmp_path / "missing.json")]) == 1
    assert "뉴스 후보 파일을 읽지 못했습니다" in capsys.readouterr().err
