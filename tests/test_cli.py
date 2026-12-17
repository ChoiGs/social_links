import json
from datetime import datetime, timedelta
from email.utils import format_datetime
from pathlib import Path
from typing import Any

import anthropic
import httpx
import pytest
from fake_claude import (
    fake_claude_client,
    fake_claude_responses,
    fetch_blocks,
    response,
    text_block,
    tool_use_block,
)
from samples import (
    HANKYUNG_URL,
    NOW,
    WINDOW_END,
    WINDOW_START,
    YNA_URL,
    draft_dict,
    make_fact_check,
    make_issue,
    make_script_result,
    make_selection,
    report_dict,
)

from social_links import cli
from social_links.cli import main
from social_links.config import KST, Settings
from social_links.factcheck import SUBMIT_TOOL
from social_links.instagram import InstagramError
from social_links.items import ShortsItem, save_item
from social_links.news.candidates import CandidateBatch, NewsCandidate
from social_links.news.keywords import CATEGORY_KEYWORDS
from social_links.news.naver import NaverNewsClient
from social_links.notion import NotionClient, NotionPage
from social_links.schedule import ScheduleStatus
from social_links.video import VideoError
from social_links.youtube import YouTubeError


def test_help_lists_commands(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        main(["--help"])
    assert exit_info.value.code == 0
    output = capsys.readouterr().out
    for command in (
        "collect",
        "poll",
        "upload",
        "youtube-login",
        "news",
        "issues",
        "register",
        "schedule",
    ):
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
        "NOTION_TOKEN",
        "NOTION_DATA_SOURCE_ID",
        "ELEVENLABS_API_KEY",
        "ELEVENLABS_VOICE_ID",
        "YOUTUBE_CLIENT_ID",
        "YOUTUBE_CLIENT_SECRET",
        "YOUTUBE_REFRESH_TOKEN",
        "YOUTUBE_PRIVACY",
        "INSTAGRAM_ACCESS_TOKEN",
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


def fake_notion(
    monkeypatch: pytest.MonkeyPatch, *, status: int = 200, create_status: int = 200
) -> list[httpx.Request]:
    """Notion API 대신 정해 둔 답을 주는 클라이언트를 쓰게 하고, 받은 요청 목록을 돌려준다."""
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if status != 200:
            return httpx.Response(status, json={"code": "unauthorized", "message": "invalid"})
        if request.url.path == "/v1/pages" and create_status != 200:
            return httpx.Response(create_status, json={"code": "conflict", "message": "busy"})
        page = {
            "id": "page-new",
            "url": "https://www.notion.so/page-new",
            "created_time": "2026-12-14T22:00:00.000Z",
            "properties": {"제목": {"type": "title", "title": [{"plain_text": "지난 주제"}]}},
        }
        if request.url.path.endswith("/query"):
            return httpx.Response(200, json={"results": [page], "has_more": False})
        return httpx.Response(200, json=page)

    def client_factory(token: str, data_source_id: str) -> NotionClient:
        http = httpx.Client(transport=httpx.MockTransport(handler))
        return NotionClient(token, data_source_id, http=http, sleep=lambda seconds: None)

    monkeypatch.setattr(cli, "NotionClient", client_factory)
    return requests


def saved_selection(tmp_path: Path) -> Path:
    """국내 이슈 1건과 미국 이슈 1건이 든 이슈 선정 파일."""
    path = tmp_path / "issues.json"
    selection = make_selection(make_issue("domestic"), make_issue("us_stock"))
    path.write_text(selection.model_dump_json(), encoding="utf-8")
    return path


def fact_check_response(urls: tuple[str, ...] = (YNA_URL, HANKYUNG_URL)) -> dict:
    reads = [block for n, url in enumerate(urls) for block in fetch_blocks(url, id=f"srv_{n}")]
    submit = tool_use_block(SUBMIT_TOOL, report_dict())
    return response([*reads, submit], stop_reason="tool_use", fetches=len(urls))


def script_response() -> dict:
    return response([text_block(json.dumps(draft_dict(), ensure_ascii=False))])


def no_claude(settings: Settings) -> anthropic.Anthropic:
    raise AssertionError("Claude API를 부르면 안 됩니다.")


def test_collect_registers_item_from_saved_selection(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    use_settings(monkeypatch, NOTION_TOKEN="notion-secret")
    monkeypatch.setattr(cli, "OUTPUT_DIR", tmp_path)
    notion_requests = fake_notion(monkeypatch)
    client, claude_requests = fake_claude_responses([fact_check_response(), script_response()])
    monkeypatch.setattr(cli, "make_client", lambda settings: client)

    args = ["collect", "--issues", str(saved_selection(tmp_path)), "--lineup", "us_stock"]
    assert main(args) == 0

    output = capsys.readouterr().out
    assert "Notion 등록(검수대기): https://www.notion.so/page-new" in output
    assert "Notion 등록 1건" in output
    assert len(claude_requests) == 2
    created = [r for r in notion_requests if r.url.path == "/v1/pages"]
    assert len(created) == 1
    body = json.loads(created[0].content)
    assert body["properties"]["진행상태"] == {"status": {"name": "검수대기"}}
    saved = list((tmp_path / "items").glob("item-*-us_stock-1.json"))
    assert len(saved) == 1
    item = ShortsItem.model_validate_json(saved[0].read_text(encoding="utf-8"))
    assert item.notion_url == "https://www.notion.so/page-new"


def test_collect_without_notion_token_stops_before_claude(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    use_settings(monkeypatch)
    monkeypatch.setattr(cli, "make_client", no_claude)

    assert main(["collect", "--issues", str(saved_selection(tmp_path))]) == 1
    assert "NOTION_TOKEN" in capsys.readouterr().err


def test_collect_stops_when_notion_is_unreachable(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    use_settings(monkeypatch, NOTION_TOKEN="wrong-token")
    fake_notion(monkeypatch, status=401)
    monkeypatch.setattr(cli, "make_client", no_claude)

    assert main(["collect", "--issues", str(saved_selection(tmp_path))]) == 1
    assert "NOTION_TOKEN이 맞는지" in capsys.readouterr().err


def test_collect_does_not_register_when_fact_check_fails(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    use_settings(monkeypatch, NOTION_TOKEN="notion-secret")
    monkeypatch.setattr(cli, "OUTPUT_DIR", tmp_path)
    notion_requests = fake_notion(monkeypatch)
    client, claude_requests = fake_claude_responses([fact_check_response(urls=(YNA_URL,))])
    monkeypatch.setattr(cli, "make_client", lambda settings: client)

    args = ["collect", "--issues", str(saved_selection(tmp_path)), "--lineup", "us_stock"]
    assert main(args) == 1

    output = capsys.readouterr().out
    assert "등록 안 함: 실제로 읽은 출처가 언론사·기관 1곳뿐입니다" in output
    assert len(claude_requests) == 1  # 대본은 쓰지 않는다
    assert not [r for r in notion_requests if r.url.path == "/v1/pages"]
    assert len(list((tmp_path / "items").glob("item-*.json"))) == 1


def test_collect_without_notion_saves_items_only(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    use_settings(monkeypatch)
    monkeypatch.setattr(cli, "OUTPUT_DIR", tmp_path)
    responses = [fact_check_response(), script_response()] * 2
    client, claude_requests = fake_claude_responses(responses)
    monkeypatch.setattr(cli, "make_client", lambda settings: client)

    assert main(["collect", "--issues", str(saved_selection(tmp_path)), "--no-notion"]) == 0

    output = capsys.readouterr().out
    assert "이슈 2건 중 대본 2건, Notion 없이 결과만 저장" in output
    assert len(claude_requests) == 4
    assert len(list((tmp_path / "items").glob("item-*.json"))) == 2


def test_schedule_rejects_bad_time(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["schedule", "--at", "25:00"]) == 1
    assert "HH:MM" in capsys.readouterr().err


def test_schedule_registers_poll_interval(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    agents: list[dict] = []
    monkeypatch.setattr(cli.schedule, "install", lambda agent, path: agents.append(agent))
    monkeypatch.setattr(cli.schedule, "status", lambda path: ScheduleStatus(False, False, "", None))

    assert main(["schedule", "--poll", "10"]) == 0
    assert (agents[0]["StartInterval"], agents[0]["ProgramArguments"][-1]) == (600, "poll")
    assert "poll: 등록 안 됨" in capsys.readouterr().out


def test_collect_keeps_item_when_notion_registration_fails(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    use_settings(monkeypatch, NOTION_TOKEN="notion-secret")
    monkeypatch.setattr(cli, "OUTPUT_DIR", tmp_path)
    fake_notion(monkeypatch, create_status=409)
    client, _ = fake_claude_responses([fact_check_response(), script_response()])
    monkeypatch.setattr(cli, "make_client", lambda settings: client)

    args = ["collect", "--issues", str(saved_selection(tmp_path)), "--lineup", "us_stock"]
    assert main(args) == 1

    assert "social-links register" in capsys.readouterr().out
    (saved,) = (tmp_path / "items").glob("item-*.json")
    item = ShortsItem.model_validate_json(saved.read_text(encoding="utf-8"))
    assert item.ready and item.notion_url is None and item.notion_error


def saved_item(tmp_path: Path, **fields: object) -> Path:
    values: dict[str, object] = {
        "created_at": NOW,
        "window_start": WINDOW_START,
        "window_end": WINDOW_END,
        "issue": make_issue(),
        "fact_check": make_fact_check(),
        "script": make_script_result(),
    }
    values.update(fields)
    return save_item(ShortsItem.model_validate(values), tmp_path / "items")


def test_register_saved_item_once(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    use_settings(monkeypatch, NOTION_TOKEN="notion-secret")
    requests = fake_notion(monkeypatch)
    monkeypatch.setattr(cli, "make_client", no_claude)
    path = saved_item(tmp_path, notion_error="이전 실패")

    assert main(["register", str(path)]) == 0
    assert "Notion 등록(검수대기): https://www.notion.so/page-new" in capsys.readouterr().out
    item = ShortsItem.model_validate_json(path.read_text(encoding="utf-8"))
    assert (item.notion_url, item.notion_error) == ("https://www.notion.so/page-new", None)

    assert main(["register", str(path)]) == 0  # 두 번 등록하지 않는다
    assert "이미 등록한 항목" in capsys.readouterr().out
    assert len([r for r in requests if r.url.path == "/v1/pages"]) == 1


def test_register_refuses_item_without_script(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    use_settings(monkeypatch, NOTION_TOKEN="notion-secret")
    requests = fake_notion(monkeypatch)
    path = saved_item(tmp_path, script=None, errors=["출처가 1곳뿐입니다."])

    assert main(["register", str(path)]) == 1
    assert "등록할 수 없는 항목" in capsys.readouterr().out
    assert requests == []


def test_poll_needs_voice_key_before_touching_notion(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    use_settings(monkeypatch, NOTION_TOKEN="notion-secret")
    requests = fake_notion(monkeypatch)

    assert main(["poll"]) == 1
    assert "ELEVENLABS_API_KEY" in capsys.readouterr().err
    assert requests == []


def test_poll_continues_after_failed_item(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    use_settings(monkeypatch, NOTION_TOKEN="notion-secret", ELEVENLABS_API_KEY="voice-secret")
    pages = [
        NotionPage(id=name, url="", title=name, created_at=NOW) for name in ("실패", "취소", "성공")
    ]
    monkeypatch.setattr(NotionClient, "pages_with_status", lambda self, status: pages)

    def fake_produce(notion: NotionClient, page_id: str, make_video: object) -> Path | None:
        if page_id == "실패":
            raise VideoError("배경 이미지가 없습니다.")
        return None if page_id == "취소" else Path("a.mp4")

    monkeypatch.setattr(cli, "produce", fake_produce)
    monkeypatch.setattr(cli, "stop_stuck", lambda notion: [])

    assert main(["poll"]) == 1
    output = capsys.readouterr()
    assert output.err == "[poll] 실패: 실패: 배경 이미지가 없습니다.\n"
    assert "취소: 승인이 취소됐습니다" in output.out
    assert "성공: 영상을 준비했습니다: a.mp4" in output.out
    assert "YouTube에 연결하지 않아 올리지 않습니다" in output.out


def test_poll_stops_stuck_items_after_trying_to_upload(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    keys = YOUTUBE_KEYS | {"NOTION_TOKEN": "n", "ELEVENLABS_API_KEY": "v"}
    use_settings(monkeypatch, **keys)
    monkeypatch.setattr(NotionClient, "pages_with_status", lambda self, status: [])
    steps: list[str] = []
    monkeypatch.setattr(cli, "_upload", lambda *args: steps.append("올리기") or True)
    monkeypatch.setattr(cli, "stop_stuck", lambda notion: steps.append("확인") or ["멈춘 항목"])

    assert main(["poll"]) == 1
    assert steps == ["올리기", "확인"]  # 이어서 올릴 수 있는 항목을 먼저 올린다
    assert "`오류`로 바꿨습니다: 멈춘 항목" in capsys.readouterr().err


YOUTUBE_KEYS = {
    "YOUTUBE_CLIENT_ID": "client",
    "YOUTUBE_CLIENT_SECRET": "client-secret",
    "YOUTUBE_REFRESH_TOKEN": "refresh-secret",
}


def test_upload_without_login_explains_setup(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    use_settings(monkeypatch, NOTION_TOKEN="notion-secret", YOUTUBE_CLIENT_ID="client")
    requests = fake_notion(monkeypatch)

    assert main(["upload"]) == 1
    assert "youtube-login" in capsys.readouterr().err
    assert requests == []


def test_poll_renders_then_uploads(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    keys = YOUTUBE_KEYS | {"INSTAGRAM_ACCESS_TOKEN": "ig"}
    use_settings(monkeypatch, NOTION_TOKEN="n", ELEVENLABS_API_KEY="v", **keys)
    monkeypatch.setattr(cli, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(
        NotionClient,
        "pages_with_status",
        lambda self, status: [NotionPage(id=status, url="", title=status, created_at=NOW)],
    )
    monkeypatch.setattr(cli, "produce", lambda notion, page_id, make: Path("a.mp4"))
    monkeypatch.setattr(cli.youtube, "access_token", lambda http, *keys: "token")
    privacy: list[str] = []

    def fake_publish(notion: NotionClient, page_id: str, uploads: list[Any]) -> str:
        privacy.extend(upload.keywords["privacy"] for upload in uploads)
        return "YouTube(비공개) https://www.youtube.com/shorts/v"

    monkeypatch.setattr(cli, "publish", fake_publish)
    monkeypatch.setattr(cli, "stop_stuck", lambda notion: [])

    assert main(["poll"]) == 0
    output = capsys.readouterr().out
    assert "[poll] 제작승인: 영상을 준비했습니다" in output
    assert "[upload] 업로드중: 올렸습니다: YouTube(비공개)" in output
    assert "public이 아니라서 YouTube에만" in output
    # .env에서 바꾸기 전에는 공개하지 않는다. 비공개가 없는 Instagram에는 아예 올리지 않는다.
    assert privacy == ["private"]


def test_public_upload_goes_to_youtube_and_instagram(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    public = YOUTUBE_KEYS | {"YOUTUBE_PRIVACY": "public"}
    monkeypatch.setattr(cli, "OUTPUT_DIR", tmp_path)
    page = NotionPage(id="p", url="", title="항목", created_at=NOW)
    monkeypatch.setattr(NotionClient, "pages_with_status", lambda self, status: [page])
    monkeypatch.setattr(cli.youtube, "access_token", lambda http, *keys: "yt")
    monkeypatch.setattr(cli.instagram, "account_id", lambda http, token: f"{token}-account")
    sent: list[list[tuple[str, dict]]] = []

    def fake_publish(notion: NotionClient, page_id: str, uploads: list[Any]) -> str:
        sent.append([(u.func.__name__, u.keywords | {"http": None}) for u in uploads])
        return "올림"

    monkeypatch.setattr(cli, "publish", fake_publish)

    use_settings(monkeypatch, NOTION_TOKEN="n", **public)
    assert main(["upload"]) == 0
    assert "INSTAGRAM_ACCESS_TOKEN이 없어 YouTube에만" in capsys.readouterr().out
    use_settings(monkeypatch, NOTION_TOKEN="n", INSTAGRAM_ACCESS_TOKEN="ig", **public)
    assert main(["upload"]) == 0

    youtube = ("publish_short", {"http": None, "token": "yt", "privacy": "public"})
    reel = ("publish_reel", {"http": None, "token": "ig", "account": "ig-account"})
    assert sent == [[youtube], [youtube, reel]]


def test_upload_leaves_items_alone_when_instagram_token_expired(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    keys = YOUTUBE_KEYS | {"YOUTUBE_PRIVACY": "public", "INSTAGRAM_ACCESS_TOKEN": "ig"}
    use_settings(monkeypatch, NOTION_TOKEN="n", **keys)
    monkeypatch.setattr(cli, "OUTPUT_DIR", tmp_path)
    requests = fake_notion(monkeypatch)
    monkeypatch.setattr(cli.youtube, "access_token", lambda http, *keys: "yt")

    def expired(http: httpx.Client, token: str) -> str:
        raise InstagramError("토큰이 만료되거나 취소됐습니다.")

    monkeypatch.setattr(cli.instagram, "account_id", expired)

    assert main(["upload"]) == 1
    assert "토큰이 만료" in capsys.readouterr().err
    assert requests == []  # 한쪽에만 올라가지 않게, YouTube에도 올리지 않고 기다린다


def test_upload_leaves_items_alone_when_login_expired(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    use_settings(monkeypatch, NOTION_TOKEN="notion-secret", **YOUTUBE_KEYS)
    monkeypatch.setattr(cli, "OUTPUT_DIR", tmp_path)
    requests = fake_notion(monkeypatch)

    def expired(http: httpx.Client, *keys: str) -> str:
        raise YouTubeError("로그인이 만료되거나 취소됐습니다.")

    monkeypatch.setattr(cli.youtube, "access_token", expired)

    assert main(["upload"]) == 1
    assert "로그인이 만료" in capsys.readouterr().err
    assert requests == []


def test_youtube_login_saves_token_without_printing_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    use_settings(monkeypatch, YOUTUBE_CLIENT_ID="client", YOUTUBE_CLIENT_SECRET="client-secret")
    monkeypatch.setattr(cli, "PROJECT_ROOT", tmp_path)
    env_file = tmp_path / ".env"
    env_file.write_text("# 설명\nNOTION_TOKEN=keep\nYOUTUBE_REFRESH_TOKEN=\n", encoding="utf-8")
    tokens = {"access_token": "access", "refresh_token": "1//refresh-secret"}
    monkeypatch.setattr(cli.youtube, "login", lambda http, *args: tokens)
    monkeypatch.setattr(cli.youtube, "channel_name", lambda http, token: "경제 채널")

    assert main(["youtube-login"]) == 0
    output = capsys.readouterr()
    assert "'경제 채널' 채널에 연결했습니다" in output.out
    assert "refresh-secret" not in output.out + output.err
    assert env_file.read_text(encoding="utf-8").startswith("# 설명\nNOTION_TOKEN=keep\n")
    saved = Settings(_env_file=env_file).youtube_refresh_token
    assert saved is not None and saved.get_secret_value() == "1//refresh-secret"
