import json
from pathlib import Path
from typing import Any

import pytest
from samples import NOW, scene

from social_links import poll
from social_links.notion import NotionPage
from social_links.poll import produce, publish
from social_links.script import Scene, ScriptError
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

    def page(self, page_id: str) -> NotionPage:
        return NotionPage(page_id, "", "제목", NOW, dict(self.values))

    def update_page(self, page_id: str, properties: dict[str, Any]) -> None:
        self.statuses.append(properties["진행상태"]["status"]["name"])
        self.video_url = properties.get("영상URL", {}).get("url")

    def append_markdown(self, page_id: str, markdown: str) -> None:
        self.notes.append(markdown)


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


def no_upload(page: NotionPage, video: Path) -> tuple[str, str]:
    raise AssertionError("올리면 안 됩니다.")


@pytest.fixture
def rendered(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """만들어 둔 영상 파일."""
    monkeypatch.setattr(poll, "OUTPUT_DIR", tmp_path)
    video = tmp_path / "videos" / "20261215-p.mp4"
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
