"""3~4단계: 운영자가 승인한 항목을 영상으로 만들어 올리고 진행상태를 바꾼다 (docs/SPEC.md 4.3~4.4).

`제작승인` → `렌더링중` → `업로드중` → `발행완료` 순서로 바꾸고, 중간에 실패하면 `오류`로 바꾼 뒤
이유를 페이지 본문에 적는다. 승인은 운영자만 하므로 이 모듈은 `제작승인`으로 바꾸지 않는다.
"""

import hashlib
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from social_links.config import KST, OUTPUT_DIR
from social_links.items import (
    STATUS_APPROVED,
    STATUS_ERROR,
    STATUS_PUBLISHED,
    STATUS_RENDERING,
    STATUS_UPLOADING,
)
from social_links.notion import NotionClient, NotionPage, escape_markdown, markdown_url
from social_links.script import Scene, ScriptError, check_scenes, parse_script_json
from social_links.speech import voice_scenes
from social_links.video import VideoError, pick_backgrounds, render

# 이보다 오래 그대로면 멈춘 것으로 본다. 상태마다 운영자에게 알릴 이유와 할 일을 적는다.
STUCK_AFTER = timedelta(minutes=30)
STUCK_REASONS = {
    STATUS_RENDERING: "영상을 만들다가 Mac이 꺼지거나 실행이 중단된 것 같습니다. 제작승인으로 "
    "되돌리면 다시 만듭니다.",
    STATUS_UPLOADING: "YouTube나 Instagram에 연결하지 못한 것 같습니다. 실행 기록"
    "(output/logs/poll.log)에서 이유를 확인해 해결한 뒤 제작승인으로 되돌리면, 만들어 둔 영상을 "
    "올립니다.",
}


def produce(
    notion: NotionClient, page_id: str, make_video: Callable[[NotionPage, list[Scene]], Path]
) -> Path | None:
    """승인된 항목을 영상으로 만든다. 목록을 읽은 뒤 승인이 취소됐으면 None을 돌려준다.

    실패하면 항목을 `오류`로 바꾸고 예외를 다시 낸다.
    """
    page = notion.page(page_id)
    if page.values.get("진행상태") != STATUS_APPROVED:
        return None
    notion.update_page(page_id, _status(STATUS_RENDERING))
    with _errors_on_page(notion, page_id):
        video = make_video(page, approved_scenes(page))
        # 업로드는 이 Mac의 파일을 바로 읽으므로 주소도 이 Mac의 파일 주소다.
        location = {"영상URL": {"url": video.as_uri()}}
        notion.update_page(page_id, location | _status(STATUS_UPLOADING))
    return video


# 플랫폼 한 곳에 영상을 올리고 (이름, 주소)를 돌려주는 함수
Upload = Callable[[NotionPage, Path], tuple[str, str]]


def publish(notion: NotionClient, page_id: str, uploads: Sequence[Upload]) -> str | None:
    """영상을 만든 항목을 모든 플랫폼에 올리고 `발행완료`로 바꾼 뒤 게시한 곳을 돌려준다.

    목록을 읽은 뒤 `업로드중`이 아니게 됐으면 올리지 않고 None을 돌려준다. 한 곳이라도 실패하면 항목을
    `오류`로 바꾸고 예외를 다시 낸다.
    """
    page = notion.page(page_id)
    if page.values.get("진행상태") != STATUS_UPLOADING:
        return None
    with _errors_on_page(notion, page_id):
        video = video_path(page)
        if not video.exists():
            raise VideoError(
                "지금 대본으로 만든 영상 파일이 없습니다. 제작승인으로 되돌리면 다시 만듭니다."
            )
        posted: list[str] = []
        for upload in uploads:
            name, url = upload(page, video)
            # 다음 플랫폼에서 실패해도 어디에 올라갔는지 보이게, 올릴 때마다 적는다.
            heading = f"## 게시 ({datetime.now(KST):%m-%d %H:%M})"
            notion.append_markdown(page_id, f"{heading}\n- [{name}]({markdown_url(url)})")
            posted.append(f"{name} {url}")
        notion.update_page(page_id, _status(STATUS_PUBLISHED))
    return ", ".join(posted)


def stop_stuck(notion: NotionClient) -> list[str]:
    """`렌더링중`이나 `업로드중`에서 멈춘 항목을 `오류`로 바꾸고 제목을 돌려준다."""
    stopped: list[str] = []
    since = datetime.now(KST) - STUCK_AFTER
    for status, reason in STUCK_REASONS.items():
        for page in notion.pages_unchanged_since(status, since):
            _fail(notion, page.id, f"{status}에서 30분 넘게 바뀌지 않았습니다. {reason}")
            stopped.append(page.title)
    return stopped


@contextmanager
def _errors_on_page(notion: NotionClient, page_id: str) -> Iterator[None]:
    """어떤 오류든 항목을 `렌더링중`이나 `업로드중`으로 남겨 두지 않고 `오류`로 바꾼다."""
    try:
        yield
    except Exception as exc:
        _fail(notion, page_id, str(exc) or repr(exc))
        raise


def _fail(notion: NotionClient, page_id: str, reason: str) -> None:
    """항목을 `오류`로 바꾸고 이유를 본문에 적는다."""
    notion.update_page(page_id, _status(STATUS_ERROR))
    heading = f"## 오류 ({datetime.now(KST):%m-%d %H:%M})"
    notion.append_markdown(page_id, f"{heading}\n{escape_markdown(reason)}")


def _status(name: str) -> dict[str, Any]:
    return {"진행상태": {"status": {"name": name}}}


def video_path(page: NotionPage) -> Path:
    """항목의 MP4를 두는 곳. 대본이나 카테고리를 고치면 달라져서 고치기 전의 영상을 쓰지 않는다."""
    source = page.values.get("쇼츠대본_JSON", "") + page.values.get("카테고리", "")
    version = hashlib.sha256(source.encode()).hexdigest()[:8]
    date = f"{page.created_at.astimezone(KST):%Y%m%d}"
    return OUTPUT_DIR / "videos" / f"{date}-{page.id}-{version}.mp4"


def approved_scenes(page: NotionPage) -> list[Scene]:
    """대본을 읽고 규칙을 다시 검사한다. 운영자가 검수하며 고쳤을 수 있다."""
    try:
        scenes = parse_script_json(page.values.get("쇼츠대본_JSON", "")).scenes
    except ValueError as exc:
        raise ScriptError(
            "쇼츠대본_JSON을 읽지 못했습니다. 고치면서 따옴표나 쉼표가 빠지지 않았는지 확인해 "
            f"주세요. {exc}"
        ) from exc
    if problems := check_scenes(scenes):
        raise ScriptError(f"쇼츠대본_JSON이 규칙에 어긋납니다. {' '.join(problems)}")
    return scenes


def make_video(
    page: NotionPage,
    scenes: list[Scene],
    *,
    speak: Callable[[str, str, str], dict[str, Any]],
    voice_id: str,
) -> Path:
    """음성을 만들고 배경과 자막을 합쳐 output/videos/에 MP4를 만든다.

    대본과 음성이 그대로면 앞서 만든 영상을 쓴다. 한 곳에만 올라간 항목을 다시 승인했을 때 나머지
    플랫폼에도 같은 영상을 올리기 위해서다.
    """
    folder = OUTPUT_DIR / "voice" / f"{page.id}-{voice_id}"
    target = video_path(page)
    if target.exists() and folder.exists():
        return target
    target.unlink(missing_ok=True)  # 새로 만들다가 실패해도 다음에 옛 영상을 쓰지 않게 한다
    speeches = voice_scenes([scene.narration for scene in scenes], speak, folder=folder)
    images = pick_backgrounds(page.values.get("카테고리", ""), len(scenes))
    render([scene.subtitles for scene in scenes], speeches, images, target, folder=folder)
    return target
