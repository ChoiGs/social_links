import pytest
from fake_claude import (
    fake_claude_responses,
    fetch_blocks,
    request_body,
    request_text,
    response,
    search_blocks,
    text_block,
    tool_use_block,
)
from samples import (
    HANKYUNG_URL,
    NOW,
    WINDOW_END,
    WINDOW_START,
    YNA_URL,
    make_issue,
    report_dict,
)

from social_links.factcheck import (
    SUBMIT_REMINDER,
    SUBMIT_TOOL,
    FactCheck,
    FactCheckError,
    FactCheckReport,
    review_report,
    same_page,
    verify_issue,
)


def verify(responses: list[dict]) -> tuple[FactCheck, list]:
    client, requests = fake_claude_responses(responses)
    check = verify_issue(
        client, make_issue(), window_start=WINDOW_START, window_end=WINDOW_END, now=NOW
    )
    return check, requests


def submit(**overrides: object) -> dict:
    return tool_use_block(SUBMIT_TOOL, report_dict(**overrides))


def test_verify_issue_checks_facts_against_pages_it_read() -> None:
    content = [
        *fetch_blocks(YNA_URL, id="srvtoolu_1"),
        *fetch_blocks(HANKYUNG_URL, id="srvtoolu_2"),
        submit(),
    ]
    check, requests = verify([response(content, stop_reason="tool_use", fetches=2)])

    assert check.errors == []
    assert check.warnings == []
    assert check.read_urls == [YNA_URL, HANKYUNG_URL]
    assert check.report.sources[0].publisher == "연합뉴스"
    assert (check.usage.web_fetches, check.usage.input_tokens) == (2, 1200)

    body = request_body(requests[0])
    tools = {tool["name"]: tool for tool in body["tools"]}
    assert tools["web_search"]["type"] == "web_search_20260318"
    assert tools["web_fetch"]["type"] == "web_fetch_20260318"
    assert tools[SUBMIT_TOOL]["strict"] is True
    assert body["output_config"] == {"effort": "high"}
    assert YNA_URL in request_text(requests[0])  # 주소가 대화에 있어야 페이지를 읽을 수 있다


def test_verify_issue_resumes_paused_turn_in_same_container() -> None:
    first = response(
        fetch_blocks(YNA_URL, id="srvtoolu_1"), stop_reason="pause_turn", container="container_1"
    )
    second = response(
        [*search_blocks([HANKYUNG_URL], id="srvtoolu_2"), submit()], stop_reason="tool_use"
    )
    check, requests = verify([first, second])

    assert len(requests) == 2
    resumed = request_body(requests[1])
    assert resumed["container"] == "container_1"
    assert [m["role"] for m in resumed["messages"]] == ["user", "assistant"]
    assert check.read_urls == [YNA_URL, HANKYUNG_URL]
    assert check.errors == []
    assert check.usage.input_tokens == 2400


def test_verify_issue_asks_once_for_submission() -> None:
    first = response([*fetch_blocks(YNA_URL, id="srvtoolu_1"), text_block("확인했습니다.")])
    second = response([submit()], stop_reason="tool_use")
    check, requests = verify([first, second])

    last = request_body(requests[1])["messages"][-1]
    assert last == {"role": "user", "content": SUBMIT_REMINDER}
    assert check.report.summary


def test_verify_issue_fails_without_submission() -> None:
    no_answer = response([text_block("확인했습니다.")])
    with pytest.raises(FactCheckError, match="제출하지 않았습니다"):
        verify([no_answer, no_answer])


def test_verify_issue_reports_refusal() -> None:
    with pytest.raises(FactCheckError, match="거절"):
        verify([response([], stop_reason="refusal")])


def test_verify_issue_rejects_malformed_submission() -> None:
    broken = tool_use_block(SUBMIT_TOOL, {"summary": "요약"})
    with pytest.raises(FactCheckError, match="형식"):
        verify([response([broken], stop_reason="tool_use")])


def review(read: list[str], **overrides: object) -> tuple[list[str], list[str]]:
    report = FactCheckReport.model_validate(report_dict(**overrides))
    return review_report(report, read, window_start=WINDOW_START)


def test_review_requires_two_publishers_actually_read() -> None:
    errors, warnings = review([YNA_URL])
    assert any("1곳뿐" in error for error in errors)
    assert any(HANKYUNG_URL in warning for warning in warnings)


def test_review_requires_source_for_each_fact() -> None:
    facts = [
        {
            "statement": "엔비디아가 4% 내렸다.",
            "numbers": ["4%"],
            "date": "2026-12-14",
            "region": "미국",
            "source_urls": [],
        }
    ]
    errors, _ = review([YNA_URL, HANKYUNG_URL], facts=facts)
    assert errors == ["출처 주소가 없는 사실이 있습니다: 엔비디아가 4% 내렸다."]


def test_review_requires_facts() -> None:
    errors, _ = review([YNA_URL, HANKYUNG_URL], facts=[])
    assert "확인된 사실이 없습니다." in errors


def test_review_warns_about_articles_older_than_window() -> None:
    sources = report_dict()["sources"]
    sources[1]["published_date"] = "2026-12-01"
    errors, warnings = review([YNA_URL, HANKYUNG_URL], sources=sources)
    assert errors == []
    assert warnings == [
        "수집 기간보다 오래된 기사입니다: 한국경제 엔비디아, 19개월 만에 최저 (2026-12-01)"
    ]


def test_review_counts_official_sources_without_date_check() -> None:
    sources = report_dict()["sources"]
    sources[1].update(publisher="한국은행", kind="공식 자료", published_date="")
    errors, warnings = review([YNA_URL, HANKYUNG_URL], sources=sources)
    assert (errors, warnings) == ([], [])


def test_verify_issue_ignores_failed_fetches() -> None:
    failed = fetch_blocks(HANKYUNG_URL, id="srvtoolu_2")
    failed[1]["content"] = {
        "type": "web_fetch_tool_result_error",
        "error_code": "url_not_accessible",
    }
    content = [*fetch_blocks(YNA_URL, id="srvtoolu_1"), *failed, submit()]
    check, _ = verify([response(content, stop_reason="tool_use")])

    assert check.read_urls == [YNA_URL]
    assert any("1곳뿐" in error for error in check.errors)


@pytest.mark.parametrize(
    ("a", "b", "same"),
    [
        ("https://www.yna.co.kr/view/AKR1", "http://yna.co.kr/view/AKR1/", True),
        ("https://www.yna.co.kr/view/AKR1?input=1195m", "https://m.yna.co.kr/view/AKR1", True),
        ("https://news.example/a?utm_source=x&id=7", "https://news.example/a?id=7", True),
        ("https://news.example/read?id=7", "https://news.example/read?id=8", False),
        ("https://news.example/a", "https://news.example/b", False),
        ("https://a.example/x", "https://b.example/x", False),
    ],
)
def test_same_page(a: str, b: str, same: bool) -> None:
    assert same_page(a, b) is same
