import hashlib
import json
import threading
from base64 import urlsafe_b64encode
from collections.abc import Callable
from pathlib import Path
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit
from urllib.request import urlopen

import httpx
import pytest
from samples import NOW

from social_links import youtube
from social_links.notion import NotionPage
from social_links.youtube import YouTubeError, access_token, login, publish_short, upload

SESSION = "https://www.googleapis.com/upload/youtube/v3/videos?upload_id=session"
PAGE = NotionPage(
    "page-1",
    "",
    "S&P 7000 붕괴",
    NOW,
    {"출처표기": "출처: 연합뉴스, 연준", "해시태그": "#미국주식 #나스닥"},
)


class FakeYouTube:
    """업로드 시작, 파일 받기, 업로드 확인, 영상 상태 조회에 정해 둔 답을 준다."""

    def __init__(
        self,
        *,
        files: list[int | Exception] | None = None,
        checks: list[int] | None = None,
        statuses: list[dict] | None = None,
    ) -> None:
        self.files = files or [200]
        self.checks = checks or []
        self.statuses = statuses or [{"uploadStatus": "processed", "privacyStatus": "private"}]
        self.calls: list[str] = []
        self.details: dict = {}
        self.http = httpx.Client(transport=httpx.MockTransport(self._answer))

    def _answer(self, request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            self.calls.append("조회")
            return httpx.Response(200, json={"items": [{"status": self.statuses.pop(0)}]})
        if request.method == "POST":
            self.calls.append("시작")
            self.details = json.loads(request.content)
            assert request.headers["X-Upload-Content-Length"] == "3"
            return httpx.Response(200, headers={"Location": SESSION})
        assert str(request.url) == SESSION
        if "Content-Range" in request.headers:
            self.calls.append("확인")
            assert request.headers["Content-Range"] == "bytes */3"
            assert request.headers["Content-Length"] == "0"
            return self._result(self.checks.pop(0))
        self.calls.append("파일")
        assert request.content == b"mp4"
        answer = self.files.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return self._result(answer)

    @staticmethod
    def _result(status: int) -> httpx.Response:
        if status == 200:
            return httpx.Response(200, json={"id": "video-1"})
        error = {"message": "Bad title", "errors": [{"reason": "invalidTitle"}]}
        return httpx.Response(status, json={"error": error} if status == 400 else None)


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(youtube.time, "sleep", lambda seconds: None)


@pytest.fixture
def send(tmp_path: Path) -> Callable[[FakeYouTube], str]:
    """3바이트짜리 영상을 올린다. 기록은 tmp_path/record.json에 남는다."""
    video = tmp_path / "video.mp4"
    video.write_bytes(b"mp4")
    return lambda fake: upload(fake.http, "token", video, {}, tmp_path / "record.json")


def test_video_is_uploaded_only_once(send: Callable[[FakeYouTube], str]) -> None:
    fake = FakeYouTube()
    assert send(fake) == "video-1"
    assert send(fake) == "video-1"
    assert fake.calls == ["시작", "파일"]


def test_lost_reply_is_checked_before_sending_again(send: Callable[[FakeYouTube], str]) -> None:
    fake = FakeYouTube(files=[httpx.ReadTimeout("끊김")], checks=[200])
    assert send(fake) == "video-1"
    assert fake.calls == ["시작", "파일", "확인"]


def test_interrupted_upload_is_sent_again(send: Callable[[FakeYouTube], str]) -> None:
    fake = FakeYouTube(files=[503, 200], checks=[308])
    assert send(fake) == "video-1"
    assert fake.calls == ["시작", "파일", "확인", "시작", "파일"]


def test_next_run_checks_the_unfinished_upload_first(
    send: Callable[[FakeYouTube], str], tmp_path: Path
) -> None:
    record = tmp_path / "record.json"
    record.write_text(json.dumps({"session": SESSION, "size": 3}), encoding="utf-8")
    fake = FakeYouTube(checks=[200])
    assert send(fake) == "video-1"
    assert fake.calls == ["확인"]


def test_upload_with_unknown_result_is_not_sent_again(
    send: Callable[[FakeYouTube], str], tmp_path: Path
) -> None:
    record = tmp_path / "record.json"
    record.write_text(json.dumps({"session": SESSION, "size": 3}), encoding="utf-8")
    fake = FakeYouTube(checks=[404, 404])
    for _ in range(2):  # 다시 승인해도 사람이 확인할 때까지 올리지 않는다
        with pytest.raises(YouTubeError, match="record.json 파일을 지우고"):
            send(fake)
    assert fake.calls == ["확인", "확인"]


def test_refused_upload_can_be_sent_again(send: Callable[[FakeYouTube], str]) -> None:
    fake = FakeYouTube(files=[400, 200])
    with pytest.raises(YouTubeError, match="invalidTitle: Bad title"):
        send(fake)
    assert send(fake) == "video-1"
    assert fake.calls == ["시작", "파일", "시작", "파일"]


@pytest.fixture
def publish(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Callable[[FakeYouTube], tuple[str, str]]:
    """PAGE를 비공개로 올린다. 기록은 tmp_path/uploads/page-1-youtube.json에 남는다."""
    monkeypatch.setattr(youtube, "OUTPUT_DIR", tmp_path)
    (tmp_path / "uploads").mkdir()
    video = tmp_path / "video.mp4"
    video.write_bytes(b"mp4")
    return lambda fake: publish_short(PAGE, video, http=fake.http, token="token", privacy="private")


def test_publish_waits_until_processed(publish: Callable[[FakeYouTube], tuple[str, str]]) -> None:
    done = {"uploadStatus": "processed", "privacyStatus": "private"}
    fake = FakeYouTube(statuses=[{"uploadStatus": "uploaded"}, done])
    assert publish(fake) == ("YouTube(비공개)", "https://www.youtube.com/shorts/video-1")
    assert fake.calls == ["시작", "파일", "조회", "조회"]
    assert fake.details["snippet"]["title"] == "S&P 7000 붕괴"
    assert fake.details["snippet"]["description"] == (
        "출처: 연합뉴스, 연준\n\n#미국주식 #나스닥 #Shorts"
    )
    assert fake.details["status"] == {
        "privacyStatus": "private",
        "selfDeclaredMadeForKids": False,
        "containsSyntheticMedia": True,
    }


def test_publish_reports_unexpected_privacy(
    publish: Callable[[FakeYouTube], tuple[str, str]], tmp_path: Path
) -> None:
    fake = FakeYouTube(statuses=[{"uploadStatus": "processed", "privacyStatus": "public"}])
    with pytest.raises(YouTubeError, match="비공개로 올렸는데 YouTube에서는 공개"):
        publish(fake)
    assert (tmp_path / "uploads" / "page-1-youtube.json").exists()  # 올라가 있으니 또 올리지 않는다


def test_publish_reports_rejected_video(
    publish: Callable[[FakeYouTube], tuple[str, str]], tmp_path: Path
) -> None:
    fake = FakeYouTube(statuses=[{"uploadStatus": "rejected", "rejectionReason": "duplicate"}])
    with pytest.raises(YouTubeError, match="duplicate"):
        publish(fake)
    assert not (tmp_path / "uploads" / "page-1-youtube.json").exists()


def test_login_accepts_only_its_own_answer() -> None:
    asked: dict[str, str] = {}

    def browser(url: str) -> None:
        asked.update(parse_qsl(urlsplit(url).query))

        def answer() -> None:
            for state, code in (("다른 화면", "wrong"), (asked["state"], "right")):
                query = urlencode({"state": state, "code": code})
                urlopen(f"{asked['redirect_uri']}/?{query}").read()

        threading.Thread(target=answer).start()

    def google(request: httpx.Request) -> httpx.Response:
        form = {key: values[0] for key, values in parse_qs(request.content.decode()).items()}
        assert form["code"] == "right"
        digest = hashlib.sha256(form["code_verifier"].encode()).digest()
        assert urlsafe_b64encode(digest).decode().rstrip("=") == asked["code_challenge"]
        tokens = {"access_token": "a", "refresh_token": "r", "scope": asked["scope"]}
        return httpx.Response(200, json=tokens)

    http = httpx.Client(transport=httpx.MockTransport(google))
    assert login(http, "id", "secret", browser)["refresh_token"] == "r"
    assert asked["redirect_uri"].startswith("http://127.0.0.1:")


def test_expired_login_explains_what_to_do() -> None:
    body = {"error": "invalid_grant", "error_description": "Token has been expired or revoked."}
    http = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(400, json=body)))
    with pytest.raises(YouTubeError, match="youtube-login"):
        access_token(http, "id", "secret", "refresh")
