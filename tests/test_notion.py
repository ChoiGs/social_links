import json
from collections.abc import Callable
from datetime import datetime

import httpx
import pytest

from social_links.config import KST
from social_links.notion import (
    NOTION_VERSION,
    NotionClient,
    NotionError,
    escape_markdown,
    markdown_url,
    rich_text,
)

DATA_SOURCE = "ds-123"


def page_json(number: int, title: str = "제목") -> dict:
    return {
        "object": "page",
        "id": f"page-{number}",
        "url": f"https://www.notion.so/page-{number}",
        "created_time": "2026-12-14T22:00:00.000Z",
        "properties": {"제목": {"type": "title", "title": [{"plain_text": title}]}},
    }


def make_client(
    handler: Callable[[httpx.Request], httpx.Response],
) -> tuple[NotionClient, list[float]]:
    waits: list[float] = []
    http = httpx.Client(transport=httpx.MockTransport(handler))
    return NotionClient("secret-token", DATA_SOURCE, http=http, sleep=waits.append), waits


def test_create_page_sends_properties_and_markdown() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=page_json(1, "새 항목"))

    client, _ = make_client(handler)
    page = client.create_page({"제목": {"title": []}}, "## 대본")

    request = seen[0]
    assert request.url == "https://api.notion.com/v1/pages"
    assert request.headers["Notion-Version"] == NOTION_VERSION
    assert request.headers["Authorization"] == "Bearer secret-token"
    body = json.loads(request.content)
    assert body["parent"] == {"type": "data_source_id", "data_source_id": DATA_SOURCE}
    assert body["markdown"] == "## 대본"
    assert (page.id, page.title) == ("page-1", "새 항목")


def test_pages_created_since_follows_cursor() -> None:
    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == f"/v1/data_sources/{DATA_SOURCE}/query"
        bodies.append(json.loads(request.content))
        if len(bodies) == 1:
            return httpx.Response(
                200, json={"results": [page_json(1)], "has_more": True, "next_cursor": "c2"}
            )
        return httpx.Response(200, json={"results": [page_json(2)], "has_more": False})

    client, _ = make_client(handler)
    pages = client.pages_created_since(datetime(2026, 12, 8, 7, 0, tzinfo=KST))

    assert [p.id for p in pages] == ["page-1", "page-2"]
    assert bodies[0]["filter"] == {
        "timestamp": "created_time",
        "created_time": {"on_or_after": "2026-12-08T07:00:00+09:00"},
    }
    assert bodies[1]["start_cursor"] == "c2"
    assert pages[0].created_at == datetime(2026, 12, 15, 7, 0, tzinfo=KST)


def test_rate_limit_waits_for_retry_after() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(429, headers={"Retry-After": "2"}, json={"code": "rate_limited"})
        return httpx.Response(200, json=page_json(1))

    client, waits = make_client(handler)
    client.create_page({}, "")
    assert waits == [2.0]
    assert len(calls) == 2


def test_page_creation_is_not_retried_on_server_error() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(503, json={"code": "service_unavailable", "message": "busy"})

    client, _ = make_client(handler)
    with pytest.raises(NotionError, match="저장됐을 수 있으니"):
        client.create_page({}, "")
    assert len(calls) == 1


def test_query_is_retried_on_server_error() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) < 3:
            return httpx.Response(502, json={})
        return httpx.Response(200, json={"results": [], "has_more": False})

    client, waits = make_client(handler)
    assert client.pages_created_since(datetime(2026, 12, 8, tzinfo=KST)) == []
    assert waits == [1, 2]


def test_missing_access_explains_content_access() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = {"code": "object_not_found", "message": "Could not find data source"}
        return httpx.Response(404, json=body)

    client, _ = make_client(handler)
    with pytest.raises(NotionError, match="Content access"):
        client.pages_created_since(datetime(2026, 12, 8, tzinfo=KST))


def test_rich_text_splits_long_text_and_keeps_links() -> None:
    items = rich_text([("가" * 4500, None), ("연합뉴스", "https://www.yna.co.kr/view/1")])

    assert [len(i["text"]["content"]) for i in items] == [2000, 2000, 500, 4]
    assert items[-1]["text"]["link"] == {"url": "https://www.yna.co.kr/view/1"}


def test_rich_text_caps_item_count() -> None:
    items = rich_text([("가", None)] * 150)
    assert len(items) == 100
    assert "생략" in items[-1]["text"]["content"]


def test_escape_markdown() -> None:
    assert escape_markdown("S&P 500 *급등* [속보] $10\n다음 줄") == (
        "S&P 500 \\*급등\\* \\[속보\\] \\$10 다음 줄"
    )
    assert markdown_url("https://a.example/x (1)") == "https://a.example/x%20%281%29"


def test_pages_unchanged_since_filters_by_status_and_edit_time() -> None:
    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"results": [page_json(1)], "has_more": False})

    client, _ = make_client(handler)
    since = datetime(2026, 12, 15, 7, 0, tzinfo=KST)
    assert [page.id for page in client.pages_unchanged_since("업로드중", since)] == ["page-1"]
    assert bodies[0]["filter"] == {
        "and": [
            {"property": "진행상태", "status": {"equals": "업로드중"}},
            {
                "timestamp": "last_edited_time",
                "last_edited_time": {"before": "2026-12-15T07:00:00+09:00"},
            },
        ]
    }


def test_pages_with_status_filters_by_status() -> None:
    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"results": [page_json(1)], "has_more": False})

    client, _ = make_client(handler)
    assert [page.id for page in client.pages_with_status("제작승인")] == ["page-1"]
    assert bodies[0]["filter"] == {"property": "진행상태", "status": {"equals": "제작승인"}}
    assert bodies[0]["sorts"] == [{"timestamp": "created_time", "direction": "ascending"}]


def test_page_reads_property_values_as_text() -> None:
    data = page_json(1, "엔비디아")
    data["properties"] |= {
        "카테고리": {"type": "select", "select": {"name": "미국주식"}},
        "진행상태": {"type": "status", "status": {"name": "제작승인"}},
        "쇼츠대본_JSON": {
            "type": "rich_text",
            "rich_text": [{"plain_text": '{"version"'}, {"plain_text": ": 1}"}],
        },
        "영상URL": {"type": "url", "url": None},
    }

    def handler(request: httpx.Request) -> httpx.Response:
        assert (request.method, request.url.path) == ("GET", "/v1/pages/page-1")
        assert request.content == b""
        return httpx.Response(200, json=data)

    client, _ = make_client(handler)
    page = client.page("page-1")
    assert page.title == "엔비디아"
    assert page.values == {
        "제목": "엔비디아",
        "카테고리": "미국주식",
        "진행상태": "제작승인",
        "쇼츠대본_JSON": '{"version": 1}',
        "영상URL": "",
    }


def test_update_page_and_append_markdown() -> None:
    seen: list[tuple[str, str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, json.loads(request.content)))
        return httpx.Response(200, json=page_json(1))

    client, _ = make_client(handler)
    client.update_page("page-1", {"진행상태": {"status": {"name": "오류"}}})
    client.append_markdown("page-1", "## 오류")
    assert seen == [
        ("PATCH", "/v1/pages/page-1", {"properties": {"진행상태": {"status": {"name": "오류"}}}}),
        (
            "PATCH",
            "/v1/pages/page-1/markdown",
            {"type": "insert_content", "insert_content": {"content": "## 오류"}},
        ),
    ]
