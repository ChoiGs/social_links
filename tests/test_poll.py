import json
import shutil
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from samples import NOW, scene

from social_links import poll
from social_links.config import KST
from social_links.instagram import InstagramError
from social_links.notion import NotionPage
from social_links.poll import approved_scenes, make_video, produce, publish, stop_stuck, video_path
from social_links.script import Scene, ScriptError
from social_links.speech import SpeechError
from social_links.video import VideoError

SCENES = [scene("hook"), scene("body1"), scene("body1"), scene("body2"), scene("cta")]


class FakeNotion:
    """페이지 하나의 상태와 주소, 본문에 덧붙인 글을 기억한다."""

    def __init__(self, *, status: str = "제작승인", scenes: list[dict] = SCENES) -> None:
        script = json.dumps({"version": 1, "scenes": scenes}, ensure_ascii=False)
        self.values = {"진행상태": status, "쇼츠대본_JSON": script, "카테고리": "경제"}
        self.statuses: list[str] = []
        self.video_url: str | None = None
        self.notes: list[str] = []
        self.unchanged_since: dict[str, datetime] = {}

    def page(self, page_id: str) -> NotionPage:
        return NotionPage(page_id, "", "제목", NOW, dict(self.values))

    def update_page(self, page_id: str, properties: dict[str, Any]) -> None:
        self.values["진행상태"] = properties["진행상태"]["status"]["name"]
        self.statuses.append(self.values["진행상태"])
        self.video_url = properties.get("영상URL", {}).get("url")

    def append_markdown(self, page_id: str, markdown: str) -> None:
        self.notes.append(markdown)

    def pages_unchanged_since(self, status: str, since: datetime) -> list[NotionPage]:
        self.unchanged_since[status] = since
        return [self.page("p")] if status == self.values["진행상태"] else []


def no_video(page: NotionPage, scenes: list[Scene]) -> Path:
    raise AssertionError("영상을 만들면 안 됩니다.")


def test_approved_item_becomes_video() -> None:
    notion = FakeNotion()

    def make_video(page: NotionPage, scenes: list[Scene]) -> Path:
        assert notion.statuses == ["렌더링중"]  # 만들기 전에 가져갔다고 표시한다
        assert len(scenes) == 5
        return Path("/tmp/영상.mp4")

    assert produce(notion, "p", make_video) == Path("/tmp/영상.mp4")  # type: ignore[arg-type]
    assert notion.statuses == ["렌더링중", "업로드중"]
    assert notion.video_url == "file:///tmp/%EC%98%81%EC%83%81.mp4"
    assert notion.notes == []


@pytest.mark.parametrize("status", ["검수대기", "반려", "렌더링중", ""])
def test_item_that_is_not_approved_is_left_alone(status: str) -> None:
    notion = FakeNotion(status=status)
    assert produce(notion, "p", no_video) is None  # type: ignore[arg-type]
    assert notion.statuses == []


def test_failure_is_written_to_the_page() -> None:
    notion = FakeNotion()

    def make_video(page: NotionPage, scenes: list[Scene]) -> Path:
        raise KeyError("audio_base64")

    with pytest.raises(KeyError):
        produce(notion, "p", make_video)  # type: ignore[arg-type]
    assert notion.statuses == ["렌더링중", "오류"]
    assert notion.notes[0].startswith("## 오류 (")
    assert "audio\\_base64" in notion.notes[0]


def test_script_is_checked_again_before_rendering() -> None:
    long_subtitle = scene("body1", subtitles=["열다섯 글자를 넘는 긴 자막입니다"])
    broken = FakeNotion(scenes=[*SCENES[:2], long_subtitle, *SCENES[3:]])
    with pytest.raises(ScriptError, match="3번 장면의 자막"):
        produce(broken, "p", no_video)  # type: ignore[arg-type]
    assert broken.statuses == ["렌더링중", "오류"]

    unreadable = FakeNotion()
    unreadable.values["쇼츠대본_JSON"] = '{"version": 1, "scenes": ['
    with pytest.raises(ScriptError, match="따옴표나 쉼표"):
        produce(unreadable, "p", no_video)  # type: ignore[arg-type]


@pytest.fixture
def renders(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[Path]:
    """음성과 영상을 흉내만 내고, 영상을 새로 만들 때마다 그 경로를 남긴다."""
    made: list[Path] = []

    def fake_voice(narrations: list[str], speak: object, *, folder: Path) -> list:
        folder.mkdir(parents=True, exist_ok=True)
        return []

    def fake_render(
        subtitles: object, speeches: object, images: object, target: Path, *, folder: Path
    ) -> None:
        target.parent.mkdir(exist_ok=True)
        target.touch()
        made.append(target)

    monkeypatch.setattr(poll, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(poll, "voice_scenes", fake_voice)
    monkeypatch.setattr(poll, "render", fake_render)
    return made


def make(notion: FakeNotion, voice_id: str = "voice") -> Path:
    page = notion.page("p")
    return make_video(page, approved_scenes(page), speak=lambda *texts: {}, voice_id=voice_id)


def test_video_is_reused_until_script_or_voice_changes(renders: list[Path], tmp_path: Path) -> None:
    notion = FakeNotion()
    first = make(notion)
    notion.values["캡션요약"] = "고친 캡션"  # 영상에 들어가지 않는 값
    assert make(notion) == first
    assert renders == [first]

    notion.values["쇼츠대본_JSON"] = notion.values["쇼츠대본_JSON"].replace("4% 하락", "5% 하락")
    edited = make(notion)
    assert renders == [first, edited] and edited != first

    notion.values["카테고리"] = "부동산"  # 배경이 달라진다
    assert make(notion) not in (first, edited)
    make(notion, "other-voice")
    assert len(renders) == 4
    shutil.rmtree(tmp_path / "voice")
    make(notion)
    assert len(renders) == 5


def test_old_voice_is_not_used_after_a_failed_remake(
    renders: list[Path], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    notion = FakeNotion()
    old = make(notion)
    shutil.rmtree(tmp_path / "voice")  # 유료 요금제로 바꾸고 음성을 비웠다

    def failing_voice(narrations: list[str], speak: object, *, folder: Path) -> list:
        folder.mkdir(parents=True, exist_ok=True)
        raise SpeechError("크레딧이 모자랍니다.")

    monkeypatch.setattr(poll, "voice_scenes", failing_voice)
    with pytest.raises(SpeechError):
        make(notion)
    assert not old.exists()


def test_reapproved_item_gets_the_same_video_on_every_platform(renders: list[Path]) -> None:
    notion = FakeNotion()
    sent: list[Path] = []

    def render_it(page: NotionPage, scenes: list[Scene]) -> Path:
        return make_video(page, scenes, speak=lambda *texts: {}, voice_id="voice")

    def upload(page: NotionPage, video: Path) -> tuple[str, str]:
        sent.append(video)
        return "플랫폼", "https://example.com/1"

    def broken(page: NotionPage, video: Path) -> tuple[str, str]:
        raise InstagramError("서버 오류")

    produce(notion, "p", render_it)  # type: ignore[arg-type]
    with pytest.raises(InstagramError):
        publish(notion, "p", [upload, broken])  # type: ignore[arg-type]
    notion.values["진행상태"] = "제작승인"  # 운영자가 다시 승인한다
    produce(notion, "p", render_it)  # type: ignore[arg-type]
    publish(notion, "p", [upload, upload])  # type: ignore[arg-type]

    assert notion.statuses == ["렌더링중", "업로드중", "오류", "렌더링중", "업로드중", "발행완료"]
    assert len(renders) == 1 and set(sent) == set(renders)


def no_upload(page: NotionPage, video: Path) -> tuple[str, str]:
    raise AssertionError("올리면 안 됩니다.")


@pytest.fixture
def rendered(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """만들어 둔 영상 파일."""
    monkeypatch.setattr(poll, "OUTPUT_DIR", tmp_path)
    video = video_path(FakeNotion().page("p"))
    video.parent.mkdir()
    video.touch()
    return video


def test_rendered_item_is_published(rendered: Path) -> None:
    notion = FakeNotion(status="업로드중")

    def upload(page: NotionPage, video: Path) -> tuple[str, str]:
        assert video == rendered
        return "YouTube(공개)", "https://www.youtube.com/shorts/a_b"

    def second(page: NotionPage, video: Path) -> tuple[str, str]:
        assert notion.statuses == []  # 모두 올린 뒤에만 발행완료로 바꾼다
        return "Instagram", "https://www.instagram.com/reel/c/"

    posted = publish(notion, "p", [upload, second])  # type: ignore[arg-type]
    assert posted == (
        "YouTube(공개) https://www.youtube.com/shorts/a_b, "
        "Instagram https://www.instagram.com/reel/c/"
    )
    assert notion.statuses == ["발행완료"]
    assert "- [YouTube(공개)](https://www.youtube.com/shorts/a_b)" in notion.notes[0]
    assert "- [Instagram](https://www.instagram.com/reel/c/)" in notion.notes[1]


def test_page_shows_where_it_was_posted_before_the_failure(rendered: Path) -> None:
    notion = FakeNotion(status="업로드중")
    posted = "YouTube(공개)", "https://www.youtube.com/shorts/a_b"
    with pytest.raises(AssertionError):
        publish(notion, "p", [lambda page, video: posted, no_upload])  # type: ignore[arg-type]
    assert notion.statuses == ["오류"]
    assert "youtube.com/shorts/a_b" in notion.notes[0]
    assert notion.notes[1].startswith("## 오류 (")


@pytest.mark.parametrize("status", ["검수대기", "제작승인", "반려", "발행완료"])
def test_only_rendered_items_are_published(rendered: Path, status: str) -> None:
    notion = FakeNotion(status=status)
    assert publish(notion, "p", [no_upload]) is None  # type: ignore[arg-type]
    assert notion.statuses == []


def test_missing_video_is_an_error(rendered: Path) -> None:
    rendered.unlink()
    notion = FakeNotion(status="업로드중")
    with pytest.raises(VideoError, match="영상 파일이 없습니다"):
        publish(notion, "p", [no_upload])  # type: ignore[arg-type]
    assert notion.statuses == ["오류"]


def test_video_made_before_an_edit_is_not_published(rendered: Path) -> None:
    notion = FakeNotion(status="업로드중")
    notion.values["쇼츠대본_JSON"] = notion.values["쇼츠대본_JSON"].replace("4% 하락", "5% 하락")
    with pytest.raises(VideoError, match="지금 대본으로 만든"):
        publish(notion, "p", [no_upload])  # type: ignore[arg-type]
    assert notion.statuses == ["오류"]


@pytest.mark.parametrize(
    ("status", "advice"), [("렌더링중", "다시 만듭니다"), ("업로드중", "poll.log")]
)
def test_stuck_item_becomes_an_error(status: str, advice: str) -> None:
    notion = FakeNotion(status=status)
    assert stop_stuck(notion) == ["제목"]  # type: ignore[arg-type]
    assert notion.statuses == ["오류"]
    assert f"{status}에서 30분 넘게" in notion.notes[0] and advice in notion.notes[0]
    waited = datetime.now(KST) - notion.unchanged_since[status]
    assert timedelta(minutes=30) <= waited < timedelta(minutes=31)


@pytest.mark.parametrize("status", ["검수대기", "제작승인", "반려", "발행완료", "오류"])
def test_waiting_for_the_operator_is_not_stuck(status: str) -> None:
    notion = FakeNotion(status=status)
    assert stop_stuck(notion) == []  # type: ignore[arg-type]
    assert notion.statuses == [] and notion.notes == []
