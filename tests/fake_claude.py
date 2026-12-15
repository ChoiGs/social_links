"""테스트용 가짜 Claude API. 정해 둔 응답을 실제 API처럼 스트리밍(SSE)으로 돌려준다."""

import json
from typing import Any

import anthropic
import httpx2

from social_links.claude import MODEL


def fake_claude_client(
    answer: dict[str, Any] | None, *, stop_reason: str = "end_turn", model: str = MODEL
) -> tuple[anthropic.Anthropic, list[httpx2.Request]]:
    """answer를 JSON 텍스트로 답하는 클라이언트와, 받은 요청 목록을 만든다.

    answer가 None이면 내용 없이 끝난다 (출력하기 전에 거절된 경우).
    """
    content = [] if answer is None else [text_block(json.dumps(answer, ensure_ascii=False))]
    return fake_claude_responses([response(content, stop_reason=stop_reason)], model=model)


def fake_claude_responses(
    responses: list[dict[str, Any]], *, model: str = MODEL
) -> tuple[anthropic.Anthropic, list[httpx2.Request]]:
    """요청을 받을 때마다 responses를 차례로 돌려주는 클라이언트와, 받은 요청 목록을 만든다."""
    requests: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        if len(requests) > len(responses):
            raise AssertionError(f"요청이 {len(responses)}번보다 많습니다.")
        body = _sse(_events(responses[len(requests) - 1], model))
        return httpx2.Response(200, headers={"content-type": "text/event-stream"}, content=body)

    http = httpx2.Client(transport=httpx2.MockTransport(handler))
    return anthropic.Anthropic(api_key="test-key", max_retries=0, http_client=http), requests


def response(
    content: list[dict[str, Any]],
    *,
    stop_reason: str = "end_turn",
    container: str | None = None,
    searches: int = 0,
    fetches: int = 0,
) -> dict[str, Any]:
    """가짜 응답 하나. content는 응답 블록 목록이다."""
    return {
        "content": content,
        "stop_reason": stop_reason,
        "container": container,
        "searches": searches,
        "fetches": fetches,
    }


def text_block(text: str) -> dict[str, Any]:
    return {"type": "text", "text": text}


def tool_use_block(name: str, tool_input: dict[str, Any], *, id: str = "toolu_1") -> dict[str, Any]:
    return {"type": "tool_use", "id": id, "name": name, "input": tool_input}


def fetch_blocks(url: str, *, id: str) -> list[dict[str, Any]]:
    """웹 페이지 읽기 호출과 결과 블록."""
    return [
        {"type": "server_tool_use", "id": id, "name": "web_fetch", "input": {"url": url}},
        {
            "type": "web_fetch_tool_result",
            "tool_use_id": id,
            "content": {
                "type": "web_fetch_result",
                "url": url,
                "retrieved_at": "2026-12-15T07:01:00Z",
                "content": {
                    "type": "document",
                    "source": {"type": "text", "media_type": "text/plain", "data": "본문"},
                    "title": "기사",
                },
            },
        },
    ]


def search_blocks(urls: list[str], *, id: str) -> list[dict[str, Any]]:
    """웹 검색 호출과 결과 블록."""
    return [
        {"type": "server_tool_use", "id": id, "name": "web_search", "input": {"query": "검색"}},
        {
            "type": "web_search_tool_result",
            "tool_use_id": id,
            "content": [
                {
                    "type": "web_search_result",
                    "url": url,
                    "title": "검색 결과",
                    "encrypted_content": "x",
                    "page_age": "1 day",
                }
                for url in urls
            ],
        },
    ]


def request_body(request: httpx2.Request) -> dict[str, Any]:
    return json.loads(request.content)


def request_text(request: httpx2.Request) -> str:
    """요청에 담긴 첫 사용자 메시지 본문."""
    return request_body(request)["messages"][0]["content"]


def _events(spec: dict[str, Any], model: str) -> list[dict[str, Any]]:
    message = {
        "id": "msg_test",
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": [],
        "stop_reason": None,
        "stop_sequence": None,
        "usage": {"input_tokens": 1200, "output_tokens": 1},
    }
    events: list[dict[str, Any]] = [{"type": "message_start", "message": message}]
    for index, block in enumerate(spec["content"]):
        events += _block_events(index, block)

    stop_reason = spec["stop_reason"]
    delta: dict[str, Any] = {"stop_reason": stop_reason, "stop_sequence": None}
    if stop_reason == "refusal":
        delta["stop_details"] = {"category": "cyber", "explanation": None}
    if spec["container"]:
        delta["container"] = {"id": spec["container"], "expires_at": "2026-12-15T08:00:00Z"}
    usage: dict[str, Any] = {"output_tokens": 345}
    if spec["searches"] or spec["fetches"]:
        usage["server_tool_use"] = {
            "web_search_requests": spec["searches"],
            "web_fetch_requests": spec["fetches"],
        }
    events += [
        {"type": "message_delta", "delta": delta, "usage": usage},
        {"type": "message_stop"},
    ]
    return events


def _block_events(index: int, block: dict[str, Any]) -> list[dict[str, Any]]:
    if block["type"] == "text":
        start: dict[str, Any] = {"type": "text", "text": ""}
        delta: dict[str, Any] | None = {"type": "text_delta", "text": block["text"]}
    elif block["type"] == "tool_use":
        start = {**block, "input": {}}
        partial = json.dumps(block["input"], ensure_ascii=False)
        delta = {"type": "input_json_delta", "partial_json": partial}
    else:  # 서버 도구 블록은 시작 이벤트에 내용을 다 담아 보낸다
        start, delta = block, None
    events: list[dict[str, Any]] = [
        {"type": "content_block_start", "index": index, "content_block": start}
    ]
    if delta is not None:
        events.append({"type": "content_block_delta", "index": index, "delta": delta})
    events.append({"type": "content_block_stop", "index": index})
    return events


def _sse(events: list[dict[str, Any]]) -> bytes:
    return "".join(
        f"event: {event['type']}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"
        for event in events
    ).encode()
