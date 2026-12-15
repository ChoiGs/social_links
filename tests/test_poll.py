import json
from pathlib import Path
from typing import Any

import pytest
from samples import NOW, scene

from social_links.notion import NotionPage
from social_links.poll import produce
from social_links.script import Scene, ScriptError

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
