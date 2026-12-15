"""3단계: 운영자가 승인한 항목 하나를 영상으로 만들고 진행상태를 바꾼다 (docs/SPEC.md 4.3).

`제작승인` → `렌더링중` → `업로드중` 순서로 바꾸고, 중간에 실패하면 `오류`로 바꾼 뒤 이유를
페이지 본문에 적는다. 승인은 운영자만 하므로 이 모듈은 `제작승인`으로 바꾸지 않는다.
"""

from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from social_links.config import KST, OUTPUT_DIR
from social_links.items import STATUS_APPROVED, STATUS_ERROR, STATUS_RENDERING, STATUS_UPLOADING
from social_links.notion import NotionClient, NotionPage, escape_markdown
from social_links.script import Scene, ScriptError, check_scenes, parse_script_json
from social_links.speech import voice_scenes
from social_links.video import pick_backgrounds, render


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
    try:
        video = make_video(page, approved_scenes(page))
        # shortcut: MP4가 이 Mac에만 있어 주소도 이 Mac의 파일이다. 업로드 서비스를 정하면 바꾼다.
        location = {"영상URL": {"url": video.as_uri()}}
        notion.update_page(page_id, location | _status(STATUS_UPLOADING))
    except Exception as exc:  # 어떤 오류든 항목을 `렌더링중`으로 남겨 두지 않는다
        notion.update_page(page_id, _status(STATUS_ERROR))
        heading = f"## 오류 ({datetime.now(KST):%m-%d %H:%M})"
        reason = escape_markdown(str(exc) or repr(exc))
        notion.append_markdown(page_id, f"{heading}\n{reason}")
        raise
    return video


def _status(name: str) -> dict[str, Any]:
    return {"진행상태": {"status": {"name": name}}}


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
    """음성을 만들고 배경과 자막을 합쳐 output/videos/에 MP4를 만든다."""
    folder = OUTPUT_DIR / "voice" / f"{page.id}-{voice_id}"
    speeches = voice_scenes([scene.narration for scene in scenes], speak, folder=folder)
    images = pick_backgrounds(page.values.get("카테고리", ""), len(scenes))
    target = OUTPUT_DIR / "videos" / f"{page.created_at.astimezone(KST):%Y%m%d}-{page.id}.mp4"
    render([scene.subtitles for scene in scenes], speeches, images, target, folder=folder)
    return target
