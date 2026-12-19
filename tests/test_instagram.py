import json
from collections.abc import Callable
from pathlib import Path
from urllib.parse import parse_qsl

import httpx
import pytest
from samples import NOW

from social_links import instagram
from social_links.instagram import InstagramError, account_id, caption, publish_reel
from social_links.notion import NotionPage

PAGE = NotionPage(
    "page-1",
    "",
    "S&P 7000 붕괴",
    NOW,
    {
        "캡션요약": "S&P500 1.2% 하락\n엔비디아 19개월 최저\n금리 발표 주목",
        "출처표기": "출처: 연합뉴스, 연준",
        "해시태그": "#1 #2 #3 #4 #5 #6 #7",
    },
)
REEL = "https://www.instagram.com/reel/abc/"

type Publish = Callable[[FakeInstagram], tuple[str, str]]


class FakeInstagram:
    """컨테이너 만들기, 파일 받기, 상태 조회, 게시, 주소 조회에 정해 둔 답을 준다."""

    def __init__(
        self,
        *,
        files: list[int | Exception] | None = None,
        states: list[str | int] | None = None,
        publishes: list[int | Exception | None] | None = None,
    ) -> None:
        self.files = files or [200]
        self.states = states or ["FINISHED"]
        self.publishes = publishes or [200]
        self.calls: list[str] = []
        self.details: dict[str, str] = {}
        self.sent = b""
        self.http = httpx.Client(transport=httpx.MockTransport(self._answer))

    def _answer(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "OAuth token"
        assert "token" not in str(request.url)  # 주소는 기록에 남을 수 있다
        match request.method, request.url.host, request.url.path.removeprefix("/v27.0"):
            case "POST", "graph.facebook.com", "/ig-1/media":
                self.calls.append("컨테이너")
                self.details = dict(parse_qsl(request.content.decode()))
                return httpx.Response(200, json={"id": f"box-{self.calls.count('컨테이너')}"})
            case "POST", "rupload.facebook.com", path:
                self.calls.append(f"파일 {path.rsplit('/', 1)[1]}")
                self.sent = request.content
                size = str(len(self.sent))
                assert (request.headers["offset"], request.headers["file_size"]) == ("0", size)
                return self._result(self.files.pop(0), {"success": True})
            case "GET", "graph.facebook.com", path if path.startswith("/box-"):
                self.calls.append(f"상태 {path[1:]}")
                state = self.states.pop(0)
                if isinstance(state, int):
                    return self._result(state, {})
                return httpx.Response(200, json={"status_code": state, "status": f"{state}: 설명"})
            case "POST", "graph.facebook.com", "/ig-1/media_publish":
                box = dict(parse_qsl(request.content.decode()))["creation_id"]
                self.calls.append(f"게시 {box}")
                answer = self.publishes.pop(0)
                if answer is None:  # 성공이라고 답하면서 게시물 ID는 주지 않는 경우
                    return httpx.Response(200, json={})
                return self._result(answer, {"id": "post-1"})
            case "GET", "graph.facebook.com", "/post-1":
                self.calls.append("주소")
                return httpx.Response(200, json={"permalink": REEL})
            case "GET", "graph.facebook.com", "/ig-1/media":
                self.calls.append("최근 게시물")
                return httpx.Response(200, json={"data": [{"permalink": REEL}]})
        raise AssertionError(f"모르는 요청: {request.method} {request.url}")

    @staticmethod
    def _result(answer: int | Exception, body: dict) -> httpx.Response:
        if isinstance(answer, Exception):
            raise answer
        error = {"error": {"message": "Unsupported request", "code": 100}}
        return httpx.Response(answer, json=body if answer == 200 else error)


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(instagram.time, "sleep", lambda seconds: None)


@pytest.fixture
def record(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """PAGE의 업로드 기록이 남는 곳."""
    monkeypatch.setattr(instagram, "OUTPUT_DIR", tmp_path)
    (tmp_path / "uploads").mkdir()
    return tmp_path / "uploads" / "page-1-instagram.json"


@pytest.fixture
def publish(record: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Publish:
    """3바이트짜리 영상을 게시한다. 가벼운 사본은 test_video.py에서 확인한다."""
    video = tmp_path / "video.mp4"
    video.write_bytes(b"mp4")
    monkeypatch.setattr(instagram, "light_copy", lambda path: path)
    return lambda fake: publish_reel(PAGE, video, http=fake.http, token="token", account="ig-1")


def test_reel_is_published_only_once(publish: Publish) -> None:
    fake = FakeInstagram()
    assert publish(fake) == ("Instagram", REEL)
    assert publish(fake) == ("Instagram", REEL)
    assert fake.calls == ["컨테이너", "파일 box-1", "상태 box-1", "게시 box-1", "주소"]
    assert fake.sent == b"mp4"
    assert fake.details == {
        "media_type": "REELS",
        "upload_type": "resumable",
        "caption": caption(PAGE),
        "is_ai_generated": "true",
    }


def test_caption_has_summary_source_and_five_hashtags() -> None:
    assert caption(PAGE) == (
        "S&P500 1.2% 하락\n엔비디아 19개월 최저\n금리 발표 주목\n\n"
        "출처: 연합뉴스, 연준\n\n#1 #2 #3 #4 #5"
    )


def test_publish_waits_until_processed(publish: Publish) -> None:
    fake = FakeInstagram(states=["IN_PROGRESS", "IN_PROGRESS", "FINISHED"])
    assert publish(fake) == ("Instagram", REEL)
    assert fake.calls[2:] == ["상태 box-1", "상태 box-1", "상태 box-1", "게시 box-1", "주소"]


def test_interrupted_file_is_sent_to_a_new_container(publish: Publish) -> None:
    fake = FakeInstagram(files=[httpx.ReadError("끊김"), 503, 200])
    assert publish(fake) == ("Instagram", REEL)
    sent = ["컨테이너", "파일 box-1", "컨테이너", "파일 box-2", "컨테이너", "파일 box-3"]
    assert fake.calls == [*sent, "상태 box-3", "게시 box-3", "주소"]


@pytest.mark.parametrize("reply", [httpx.ReadTimeout("끊김"), 500, None])
def test_lost_reply_is_checked_before_publishing_again(
    publish: Publish, reply: int | Exception | None
) -> None:
    fake = FakeInstagram(publishes=[reply], states=["FINISHED", "PUBLISHED"])
    assert publish(fake) == ("Instagram", REEL)
    assert fake.calls[2:] == ["상태 box-1", "게시 box-1", "상태 box-1", "최근 게시물"]


def test_failed_publish_is_requested_again_with_the_same_container(publish: Publish) -> None:
    fake = FakeInstagram(publishes=[503, 200], states=["FINISHED", "FINISHED"])
    assert publish(fake) == ("Instagram", REEL)
    assert fake.calls.count("컨테이너") == 1
    assert fake.calls[2:] == ["상태 box-1", "게시 box-1"] * 2 + ["주소"]


def test_next_run_finishes_what_was_started(publish: Publish, record: Path) -> None:
    record.write_text(json.dumps({"container": "box-9"}), encoding="utf-8")
    fake = FakeInstagram(states=["PUBLISHED", "PUBLISHED"])
    assert publish(fake) == ("Instagram", REEL)
    assert fake.calls == ["상태 box-9", "상태 box-9", "최근 게시물"]


def test_container_that_ended_unpublished_is_replaced(publish: Publish, record: Path) -> None:
    record.write_text(json.dumps({"container": "box-9"}), encoding="utf-8")
    fake = FakeInstagram(states=["EXPIRED", "FINISHED"])
    assert publish(fake) == ("Instagram", REEL)
    assert fake.calls[:3] == ["상태 box-9", "컨테이너", "파일 box-1"]


def test_unknown_result_is_not_published_again(publish: Publish, record: Path) -> None:
    record.write_text(json.dumps({"container": "box-9"}), encoding="utf-8")
    fake = FakeInstagram(states=[400, 400])
    for _ in range(2):  # 다시 승인해도 사람이 확인할 때까지 올리지 않는다
        with pytest.raises(InstagramError, match="page-1-instagram.json 파일을 지우고"):
            publish(fake)
    assert fake.calls == ["상태 box-9", "상태 box-9"]


def test_rejected_video_is_reported_and_can_be_sent_again(publish: Publish) -> None:
    fake = FakeInstagram(files=[200, 200], states=["ERROR", "ERROR", "FINISHED"])
    with pytest.raises(InstagramError, match="받지 않았습니다: ERROR: 설명"):
        publish(fake)
    assert publish(fake) == ("Instagram", REEL)
    assert fake.calls.count("게시 box-2") == 1


def test_slow_item_continues_when_approved_again(publish: Publish) -> None:
    fake = FakeInstagram(states=["IN_PROGRESS"] * 6 + ["FINISHED"] * 2)
    with pytest.raises(InstagramError, match="이어서 게시합니다"):  # 5분까지만 기다린다
        publish(fake)
    assert publish(fake) == ("Instagram", REEL)
    assert fake.calls.count("컨테이너") == 1
    assert fake.calls[-2:] == ["게시 box-1", "주소"]


def test_edited_item_is_not_published_from_the_old_video(publish: Publish, tmp_path: Path) -> None:
    fake = FakeInstagram(files=[200, 200], states=["IN_PROGRESS"] * 6 + ["FINISHED"] * 2)
    with pytest.raises(InstagramError):
        publish(fake)
    (tmp_path / "video.mp4").write_bytes(b"edited")  # 오류를 보고 대본을 고쳐 다시 승인했다
    assert publish(fake) == ("Instagram", REEL)
    assert fake.sent == b"edited"
    assert fake.calls[-2:] == ["게시 box-2", "주소"]


def test_edited_item_that_was_already_published_is_not_posted_again(
    publish: Publish, tmp_path: Path
) -> None:
    fake = FakeInstagram(
        publishes=[httpx.ReadTimeout("끊김")] * 6, states=["FINISHED"] * 6 + ["PUBLISHED"] * 2
    )
    with pytest.raises(InstagramError, match="접속하지 못했습니다"):
        publish(fake)
    (tmp_path / "video.mp4").write_bytes(b"edited")
    assert publish(fake) == ("Instagram", REEL)
    assert fake.calls.count("컨테이너") == 1
    assert fake.calls[-1] == "최근 게시물"


def answers(status: int, body: dict) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(status, json=body)))


def test_token_must_point_to_one_account() -> None:
    assert account_id(answers(200, {"data": [{"id": "ig-1"}]}), "token") == "ig-1"
    for accounts in ([], [{"id": "ig-1"}, {"id": "ig-2"}]):
        with pytest.raises(InstagramError, match=f"계정이 {len(accounts)}개입니다"):
            account_id(answers(200, {"data": accounts}), "token")


def test_bad_token_explains_what_to_do_without_showing_it() -> None:
    error = {"message": "Malformed access token EAAsecret", "type": "OAuthException", "code": 190}
    with pytest.raises(InstagramError, match="INSTAGRAM_ACCESS_TOKEN") as caught:
        account_id(answers(400, {"error": error}), "EAAsecret")
    assert "EAAsecret" not in str(caught.value)
