"""테스트용 가짜 Claude API. 정해 둔 답을 실제 API처럼 스트리밍(SSE)으로 돌려준다."""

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
    requests: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        body = _sse(_events(answer, stop_reason, model))
        return httpx2.Response(200, headers={"content-type": "text/event-stream"}, content=body)

    http = httpx2.Client(transport=httpx2.MockTransport(handler))
    return anthropic.Anthropic(api_key="test-key", max_retries=0, http_client=http), requests


def request_body(request: httpx2.Request) -> dict[str, Any]:
    return json.loads(request.content)


def request_text(request: httpx2.Request) -> str:
    """요청에 담긴 사용자 메시지 본문."""
    return request_body(request)["messages"][0]["content"]


def _events(answer: dict[str, Any] | None, stop_reason: str, model: str) -> list[dict[str, Any]]:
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
    if answer is not None:
        text = json.dumps(answer, ensure_ascii=False)
        events += [
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": ""},
            },
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "text_delta", "text": text},
            },
            {"type": "content_block_stop", "index": 0},
        ]
    delta: dict[str, Any] = {"stop_reason": stop_reason, "stop_sequence": None}
    if stop_reason == "refusal":
        delta["stop_details"] = {"category": "cyber", "explanation": None}
    events += [
        {"type": "message_delta", "delta": delta, "usage": {"output_tokens": 345}},
        {"type": "message_stop"},
    ]
    return events


def _sse(events: list[dict[str, Any]]) -> bytes:
    return "".join(
        f"event: {event['type']}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"
        for event in events
    ).encode()
