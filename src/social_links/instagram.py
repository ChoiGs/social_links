"""Instagram 업로드: 영상을 릴스로 게시한다 (docs/SPEC.md 4.4).

영상을 보내면 Meta가 '컨테이너'에 담아 처리하고, 그 컨테이너의 게시를 요청해야 올라간다. 그전에는
아무에게도 보이지 않는다. 같은 영상을 두 번 게시하지 않도록 게시를 요청하기 전에 컨테이너 ID를
output/uploads/에 남기고, 결과를 듣지 못했으면 그 컨테이너가 게시됐는지부터 확인한다.
"""

import hashlib
import json
import time
from collections.abc import Callable, Iterable
from functools import partial
from pathlib import Path
from typing import Any

import httpx

from social_links.config import OUTPUT_DIR
from social_links.notion import NotionPage
from social_links.video import light_copy

API_URL = "https://graph.facebook.com/v27.0"
UPLOAD_URL = "https://rupload.facebook.com/ig-api-upload/v27.0"
# 2025년 12월부터 앱에서는 게시물마다 5개까지만 받는다. API 문서에는 30개로 남아 있어 적은 쪽에 맞춘다.
MAX_HASHTAGS = 5
# 영상 처리가 끝났는지 Meta가 권하는 대로 1분마다, 5분까지 확인한다.
CHECK_WAITS = (60,) * 5
# Meta 문서가 잠시 뒤 다시 하라고 안내하는 오류: 서버 오류, 일시적인 게시 오류, 아직 준비 중,
# 컨테이너를 만들지 못함, 파일을 받다가 생긴 알 수 없는 오류
TRY_AGAIN_CODES = {2207001, 2207008, 2207027, 2207032, 2207053}


class InstagramError(RuntimeError):
    """Instagram에 영상을 올리지 못했다."""


class _TryAgain(InstagramError):
    """잠시 뒤 다시 하면 될 수 있는 오류. 요청이 처리됐는지는 알 수 없다."""


def account_id(http: httpx.Client, token: str) -> str:
    """토큰으로 게시할 계정의 ID. 토큰이 만료됐는지도 여기서 알 수 있다."""
    accounts = _call(http, token, "GET", f"{API_URL}/me/assigned_instagram_accounts")["data"]
    if len(accounts) != 1:
        raise InstagramError(
            f"토큰에 연결된 Instagram 계정이 {len(accounts)}개입니다. 토큰을 다시 만들면서 게시할 "
            "계정 하나만 골라 주세요."
        )
    return accounts[0]["id"]


def publish_reel(
    page: NotionPage, video: Path, *, http: httpx.Client, token: str, account: str
) -> tuple[str, str]:
    """영상을 게시하고 (이름, 주소)를 돌려준다. 이미 게시한 항목은 다시 올리지 않는다."""
    record = OUTPUT_DIR / "uploads" / f"{page.id}-instagram.json"
    saved = json.loads(record.read_text(encoding="utf-8")) if record.exists() else {}
    if "url" in saved:
        return "Instagram", saved["url"]
    content, text = light_copy(video).read_bytes(), caption(page)
    version = hashlib.sha256(content + text.encode()).hexdigest()
    container = saved.get("container")
    if container is None or _must_resend(http, token, saved, version, record):
        container = _retry(partial(_send, http, token, account, content, text))
        # 게시를 요청한 뒤 끊겨도 게시됐는지 확인할 수 있게, 요청하기 전에 남긴다.
        saved = {"container": container, "version": version}
        record.write_text(json.dumps(saved), encoding="utf-8")
    posted = _retry(partial(_publish, http, token, account, container), CHECK_WAITS)
    url = _retry(partial(_address, http, token, account, posted.get("id")))
    record.write_text(json.dumps({"url": url}), encoding="utf-8")
    if posted.get("config_issue") == "CAPTION_NOT_ATTACHED":
        return "Instagram(캡션이 빠졌습니다. 앱에서 넣어 주세요)", url
    return "Instagram", url


def caption(page: NotionPage) -> str:
    """릴스와 함께 보여 줄 핵심 요약 3줄, 출처, 해시태그 (docs/SPEC.md 4.4)."""
    hashtags = " ".join(page.values.get("해시태그", "").split()[:MAX_HASHTAGS])
    parts = (page.values.get("캡션요약", ""), page.values.get("출처표기", ""), hashtags)
    return "\n\n".join(part for part in parts if part)


def _must_resend(
    http: httpx.Client, token: str, saved: dict[str, str], version: str, record: Path
) -> bool:
    """앞서 보낸 영상을 게시하지 않고 새로 보낼지. 처리에 실패했거나, 보낸 뒤에 대본이나 캡션을 고쳤을 때다."""
    try:
        state = _retry(partial(_state, http, token, saved["container"]))["status_code"]
    except InstagramError as exc:
        raise InstagramError(
            "앞서 올리던 영상이 게시됐는지 확인하지 못했습니다. Instagram에 이 영상이 없으면 "
            f"output/uploads/{record.name} 파일을 지우고 다시 승인해 주세요. {exc}"
        ) from exc
    if state == "PUBLISHED":
        return False
    return state in ("ERROR", "EXPIRED") or saved.get("version") != version


def _send(http: httpx.Client, token: str, account: str, content: bytes, text: str) -> str:
    """영상을 보내고 컨테이너 ID를 돌려준다. 게시하기 전이라, 끊기면 처음부터 다시 해도 된다."""
    details = {
        "media_type": "REELS",
        "upload_type": "resumable",
        "caption": text,
        # 실제처럼 들리는 AI 음성에는 표시해야 하고, 표시가 없으면 추천에서 빠진다.
        "is_ai_generated": "true",
    }
    container = _call(http, token, "POST", f"{API_URL}/{account}/media", data=details)["id"]
    headers = {"offset": "0", "file_size": str(len(content))}
    _call(http, token, "POST", f"{UPLOAD_URL}/{container}", headers=headers, content=content)
    return container


def _publish(http: httpx.Client, token: str, account: str, container: str) -> dict[str, Any]:
    """처리가 끝난 컨테이너를 게시한다. 앞선 요청으로 이미 게시됐으면 다시 요청하지 않는다."""
    state = _state(http, token, container)
    match state["status_code"]:
        case "PUBLISHED":
            return {}
        case "FINISHED":
            creation = {"creation_id": container}
            posted = _call(http, token, "POST", f"{API_URL}/{account}/media_publish", data=creation)
            if "id" not in posted:  # Meta 문서는 이때 게시됐는지 컨테이너의 상태로 확인하라고 한다
                raise _TryAgain("Instagram이 영상을 게시했는지 알려 주지 않았습니다.")
            return posted
        case "IN_PROGRESS":
            raise _TryAgain(
                "영상을 보냈지만 Instagram이 5분 안에 처리를 끝내지 않았습니다. 다시 승인하면 "
                "새로 올리지 않고 이어서 게시합니다."
            )
        case code:
            raise InstagramError(f"Instagram이 영상을 받지 않았습니다: {state.get('status', code)}")


def _state(http: httpx.Client, token: str, container: str) -> dict[str, Any]:
    fields = {"fields": "status_code,status"}
    return _call(http, token, "GET", f"{API_URL}/{container}", params=fields)


def _address(http: httpx.Client, token: str, account: str, media: str | None) -> str:
    """게시한 릴스의 주소. 게시 응답을 듣지 못했으면 ID(media)가 없다."""
    fields = {"fields": "permalink"}
    if media:
        return _call(http, token, "GET", f"{API_URL}/{media}", params=fields)["permalink"]
    # shortcut: 가장 최근 게시물로 본다. 그사이 다른 영상을 올렸으면 그 주소가 된다,
    # 주소가 틀린 일이 생기면 캡션이 같은 게시물을 찾는다.
    latest = fields | {"limit": "1"}
    posts = _call(http, token, "GET", f"{API_URL}/{account}/media", params=latest)["data"]
    if not posts:
        raise _TryAgain("게시한 영상을 계정에서 찾지 못했습니다. 앱에서 확인해 주세요.")
    return posts[0]["permalink"]


def _retry[T](work: Callable[[], T], waits: Iterable[float] = (2, 8, 30)) -> T:
    """잠시 뒤 다시 하면 될 수 있는 오류가 나면 기다렸다 다시 한다."""
    for wait in waits:
        try:
            return work()
        except _TryAgain:
            time.sleep(wait)
    return work()


def _call(http: httpx.Client, token: str, method: str, url: str, **options: Any) -> dict[str, Any]:
    """Meta에 요청을 한 번 보내고 답을 돌려준다."""
    headers = {"Authorization": f"OAuth {token}"} | options.pop("headers", {})
    try:
        response = http.request(method, url, headers=headers, **options)
    except httpx.HTTPError as exc:
        raise _TryAgain(f"Instagram에 접속하지 못했습니다: {exc}") from exc
    if response.is_success:
        return response.json()
    try:
        data = response.json()
        error = data.get("error") or data["debug_info"]  # 파일을 받는 서버는 debug_info로 답한다
    except ValueError, AttributeError, KeyError:
        error = {}
    code = error.get("error_subcode") or error.get("code", "")
    message = error.get("error_user_msg") or error.get("message") or response.text[:200]
    hint = (
        "토큰이 만료되거나 취소됐습니다. .env.example의 Instagram 설명대로 토큰을 다시 만들어 "
        ".env의 INSTAGRAM_ACCESS_TOKEN에 넣어 주세요."
        if error.get("code") == 190
        else ""
    )
    text = f"Instagram API 오류 {response.status_code} {code}: {message} {hint}".strip()
    again = (
        response.status_code in (429, 500, 502, 503, 504)
        or error.get("is_transient")
        or error.get("retriable")
        or code in TRY_AGAIN_CODES
    )
    # 토큰이 잘못됐다는 오류에는 토큰이 그대로 들어 있을 수 있는데, 이 글은 Notion에도 적힌다.
    raise (_TryAgain if again else InstagramError)(text.replace(token, "(토큰)"))
