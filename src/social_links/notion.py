"""Notion API 클라이언트: 파이프라인 DB의 페이지를 만들고, 찾고, 읽고, 고친다.

토큰은 Notion 내부 연결(Developer connection)의 API 토큰이고, 연결에 DB 접근 권한을 줘야 한다
(.env.example 참고). 요청 한도(연결마다 분당 약 180회)를 넘으면 Retry-After만큼 기다렸다 다시
보낸다. 페이지 만들기와 본문 덧붙이기는 서버 오류가 나도 저장됐을 수 있어서 다시 보내지 않는다.
"""

import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime
from types import TracebackType
from typing import Any, Self

import httpx

API_URL = "https://api.notion.com/v1"
NOTION_VERSION = "2026-12-01"
# rich text 조각 하나의 최대 글자 수와 속성 하나에 넣을 수 있는 조각 수
TEXT_LIMIT = 2000
RICH_TEXT_ITEMS_LIMIT = 100
MAX_RETRIES = 3
MAX_RETRY_WAIT = 60.0  # 초


class NotionError(RuntimeError):
    """Notion API 호출이 실패했다."""


@dataclass(frozen=True)
class NotionPage:
    """DB 안의 페이지 하나."""

    id: str
    url: str
    title: str
    created_at: datetime
    # 속성마다 글로 읽은 값. DB를 조회한 결과에는 제목만 오고, page()로 읽으면 모두 온다.
    values: dict[str, str] = field(default_factory=dict)


class NotionClient:
    """파이프라인 DB(데이터 소스) 하나를 다루는 클라이언트."""

    def __init__(
        self,
        token: str,
        data_source_id: str,
        *,
        http: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._data_source_id = data_source_id
        self._http = http or httpx.Client(timeout=httpx.Timeout(30.0))
        self._headers = {"Authorization": f"Bearer {token}", "Notion-Version": NOTION_VERSION}
        self._sleep = sleep

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        self._http.close()

    def pages_created_since(self, since: datetime) -> list[NotionPage]:
        """since 이후에 만든 페이지를 최근 것부터 돌려준다."""
        created = {
            "timestamp": "created_time",
            "created_time": {"on_or_after": since.isoformat()},
        }
        return self._query(created, "descending")

    def pages_with_status(self, status: str) -> list[NotionPage]:
        """진행상태가 status인 페이지를 먼저 만든 것부터 돌려준다."""
        return self._query({"property": "진행상태", "status": {"equals": status}}, "ascending")

    def pages_unchanged_since(self, status: str, since: datetime) -> list[NotionPage]:
        """진행상태가 status이고 since 뒤로 한 번도 고치지 않은 페이지를 돌려준다."""
        conditions = [
            {"property": "진행상태", "status": {"equals": status}},
            {"timestamp": "last_edited_time", "last_edited_time": {"before": since.isoformat()}},
        ]
        return self._query({"and": conditions}, "ascending")

    def _query(self, condition: dict[str, Any], direction: str) -> list[NotionPage]:
        body: dict[str, Any] = {
            "filter": condition,
            "sorts": [{"timestamp": "created_time", "direction": direction}],
            "page_size": 100,
        }
        pages: list[NotionPage] = []
        while True:
            data = self._request(
                "POST", f"/data_sources/{self._data_source_id}/query", body, idempotent=True
            )
            pages += [_page(result) for result in data.get("results", [])]
            if not data.get("has_more") or not data.get("next_cursor"):
                return pages
            body["start_cursor"] = data["next_cursor"]

    def create_page(self, properties: dict[str, Any], markdown: str) -> NotionPage:
        """DB에 페이지를 만든다. 본문은 Notion 마크다운으로 보낸다."""
        body = {
            "parent": {"type": "data_source_id", "data_source_id": self._data_source_id},
            "properties": properties,
            "markdown": markdown,
        }
        return _page(self._request("POST", "/pages", body, idempotent=False))

    def page(self, page_id: str) -> NotionPage:
        """페이지 하나를 속성 값까지 읽는다."""
        return _page(self._request("GET", f"/pages/{page_id}", None, idempotent=True))

    def update_page(self, page_id: str, properties: dict[str, Any]) -> None:
        body = {"properties": properties}
        self._request("PATCH", f"/pages/{page_id}", body, idempotent=True)

    def append_markdown(self, page_id: str, markdown: str) -> None:
        """페이지 본문 끝에 덧붙인다."""
        body = {"type": "insert_content", "insert_content": {"content": markdown}}
        self._request("PATCH", f"/pages/{page_id}/markdown", body, idempotent=False)

    def _request(
        self, method: str, path: str, body: dict[str, Any] | None, *, idempotent: bool
    ) -> dict[str, Any]:
        for attempt in range(MAX_RETRIES + 1):
            try:
                response = self._http.request(
                    method, API_URL + path, headers=self._headers, json=body
                )
            except httpx.HTTPError as exc:
                if idempotent and attempt < MAX_RETRIES:
                    self._sleep(2**attempt)
                    continue
                raise NotionError(f"Notion API에 접속하지 못했습니다: {exc}") from exc
            if attempt < MAX_RETRIES:
                # 요청 한도 초과는 처리되지 않은 요청이라 언제나 다시 보낸다.
                if response.status_code == 429:
                    self._sleep(_retry_after(response))
                    continue
                if idempotent and response.status_code in (500, 502, 503, 504):
                    self._sleep(2**attempt)
                    continue
            if response.is_error:
                raise NotionError(_error_message(response))
            return response.json()
        raise AssertionError("unreachable")


def _retry_after(response: httpx.Response) -> float:
    try:
        return min(float(response.headers.get("Retry-After", "1")), MAX_RETRY_WAIT)
    except ValueError:
        return 1.0


def _error_message(response: httpx.Response) -> str:
    try:
        data = response.json()
        code, message = data.get("code", ""), data.get("message", "")
    except ValueError:
        code, message = "", response.text[:200]
    hint = {
        401: "NOTION_TOKEN이 맞는지 확인해 주세요.",
        403: "연결의 Capabilities에서 Read·Update·Insert content를 켰는지 확인해 주세요.",
        404: "연결의 Content access에서 파이프라인 DB에 접근 권한을 줬는지, "
        "NOTION_DATA_SOURCE_ID가 맞는지 확인해 주세요.",
    }.get(response.status_code, "")
    if response.status_code >= 500 and response.request.method == "POST":
        hint = "페이지 만들기였다면 저장됐을 수 있으니 DB를 확인해 주세요."
    text = f"Notion API 오류 {response.status_code} {code}: {message}".strip()
    return f"{text} {hint}".strip()


def _page(data: dict[str, Any]) -> NotionPage:
    title = ""
    properties = data.get("properties", {})
    for prop in properties.values():
        if prop.get("type") == "title":
            title = _plain(prop)
            break
    return NotionPage(
        id=data["id"],
        url=data.get("url", ""),
        title=title,
        created_at=datetime.fromisoformat(data["created_time"]),
        values={name: _plain(prop) for name, prop in properties.items()},
    )


def _plain(prop: dict[str, Any]) -> str:
    """속성 값을 글로 읽는다 (제목·글, 선택·상태의 이름, 주소). 비어 있으면 빈 글이다."""
    value = prop.get(prop.get("type", ""))
    if isinstance(value, list):
        return "".join(part.get("plain_text", "") for part in value)
    if isinstance(value, dict):
        return value.get("name", "")
    return value if isinstance(value, str) else ""


def text_items(content: str, *, link: str | None = None) -> list[dict[str, Any]]:
    """글을 rich text 조각으로 나눈다 (조각마다 2,000자 이하)."""
    chunks = [content[i : i + TEXT_LIMIT] for i in range(0, len(content), TEXT_LIMIT)] or [""]
    items: list[dict[str, Any]] = []
    for chunk in chunks:
        text: dict[str, Any] = {"content": chunk}
        if link:
            text["link"] = {"url": link}
        items.append({"type": "text", "text": text})
    return items


def rich_text(segments: Iterable[tuple[str, str | None]]) -> list[dict[str, Any]]:
    """(글, 링크) 조각들로 rich text 속성 값을 만든다. 조각 수 한도를 넘으면 뒤를 줄인다."""
    items: list[dict[str, Any]] = []
    for content, link in segments:
        items += text_items(content, link=link)
    if len(items) > RICH_TEXT_ITEMS_LIMIT:
        items = items[: RICH_TEXT_ITEMS_LIMIT - 1] + text_items("\n…(이하 생략)")
    return items


# 마크다운 문법으로 읽힐 수 있는 글자. 앞에 \를 붙여 글자 그대로 보이게 한다.
_MARKDOWN_SPECIAL = set("\\`*_[]<>~$|")


def markdown_url(url: str) -> str:
    """마크다운 링크 주소에서 괄호와 공백이 링크를 끊지 않게 한다."""
    return url.strip().replace(" ", "%20").replace("(", "%28").replace(")", "%29")


def escape_markdown(text: str) -> str:
    """기사 제목처럼 바깥에서 온 글을 Notion 마크다운 본문에 그대로 넣을 수 있게 한다."""
    escaped = "".join(f"\\{char}" if char in _MARKDOWN_SPECIAL else char for char in text)
    return " ".join(escaped.split())  # 줄바꿈이 목록·문단을 깨지 않게 한 줄로 만든다
