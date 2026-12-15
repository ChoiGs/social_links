"""이슈 선정 테스트. Claude API는 가짜 클라이언트(fake_claude.py)로 대신한다."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from fake_claude import fake_claude_client, request_body, request_text

from social_links.claude import FALLBACK_BETA, MODEL
from social_links.issues.selection import (
    IssueSelection,
    SelectionError,
    describe,
    make_lineups,
    save_selection,
    select_issues,
)
from social_links.news.candidates import CandidateBatch, NewsCandidate
from social_links.news.keywords import Category

KST = timezone(timedelta(hours=9))
NOW = datetime(2026, 12, 15, 7, 0, tzinfo=KST)
LINEUPS = make_lineups(1, 1)


def candidate(number: int, title: str, source: str, categories: list[Category]) -> NewsCandidate:
    """후보 기사 한 건. 번호가 클수록 10분씩 오래된 기사다."""
    return NewsCandidate(
        title=title,
        summary="",
        url=f"https://{source}/news/{number}",
        naver_url=f"https://n.news.naver.com/{number}",
        source=source,
        published_at=NOW - timedelta(minutes=10 * number),
        categories=categories,
        keywords=[],
    )


BATCH = CandidateBatch(
    window_start=NOW - timedelta(hours=24),
    window_end=NOW,
    lookback_hours=24,
    found=50,
    candidates=[
        candidate(1, "코스피 5% 급락…매도 사이드카 발동", "yna.co.kr", ["경제"]),
        candidate(2, "코스피 5.36% 내린 5064 마감", "news1.kr", ["경제"]),
        candidate(3, "서울 아파트값 2주째 하락", "hankyung.com", ["부동산"]),
        candidate(4, "뉴욕증시 급락…나스닥 3%↓", "yna.co.kr", ["미국주식"]),
        candidate(5, "엔비디아 5% 급락", "mk.co.kr", ["미국주식"]),
        candidate(6, "美증시 급락에 코스피 휘청", "newsis.com", ["경제", "미국주식"]),
    ],
    stats=[],
)


def pick(topic: str, category: str, ids: list[int], numbers: list[str] | None = None) -> dict:
    return {
        "topic": topic,
        "category": category,
        "article_ids": ids,
        "key_numbers": numbers or [],
        "reason": f"{topic}을 고른 이유",
    }


def answer(domestic: list[dict], us_stock: list[dict], overlap_note: str = "") -> dict[str, Any]:
    return {"domestic": domestic, "us_stock": us_stock, "overlap_note": overlap_note}


GOOD = answer(
    [pick("코스피 5% 급락", "경제", [1, 2, 1], ["5.36%"])],
    [pick("뉴욕증시 급락", "미국주식", [4, 5], ["3%"])],
    "코스피 급락은 국내, 뉴욕증시 급락은 미국 편성에서 다룬다.",
)


def test_select_issues_sends_one_request_for_both_lineups() -> None:
    client, requests = fake_claude_client(GOOD)

    selection = select_issues(client, BATCH, LINEUPS, now=NOW)

    assert len(requests) == 1
    assert FALLBACK_BETA in requests[0].headers["anthropic-beta"]
    body = request_body(requests[0])
    assert body["model"] == MODEL
    assert body["fallbacks"] == "default"
    assert body["stream"] is True
    assert body["output_config"]["effort"] == "high"
    assert body["output_config"]["format"]["type"] == "json_schema"
    text = request_text(requests[0])
    assert "- domestic (국내 경제·부동산): 1개\n- us_stock (미국 주식): 1개" in text
    assert "최근 7일 안에 다룬 주제\n(없음)" in text
    assert "1\t12-15 06:50\tyna.co.kr\t경제\t코스피 5% 급락…매도 사이드카 발동" in text
    assert "6\t12-15 06:00\tnewsis.com\t경제,미국주식\t美증시 급락에 코스피 휘청" in text
    assert selection.model == MODEL
    assert (selection.input_tokens, selection.output_tokens) == (1200, 345)
    assert selection.candidate_count == 6
    assert selection.warnings == []


def test_select_issues_turns_article_numbers_into_articles() -> None:
    client, _ = fake_claude_client(GOOD)

    domestic, us_stock = select_issues(client, BATCH, LINEUPS, now=NOW).issues

    assert (domestic.lineup, domestic.rank, domestic.category) == ("domestic", 1, "경제")
    # 같은 번호를 두 번 적어도 기사는 한 번만 들어간다
    assert [a.title for a in domestic.articles] == [
        "코스피 5% 급락…매도 사이드카 발동",
        "코스피 5.36% 내린 5064 마감",
    ]
    assert domestic.articles[0].url == "https://yna.co.kr/news/1"
    assert domestic.outlet_count == 2
    assert (us_stock.lineup, us_stock.topic, us_stock.outlet_count) == (
        "us_stock",
        "뉴욕증시 급락",
        2,
    )


def test_select_issues_sends_recent_topics() -> None:
    client, requests = fake_claude_client(GOOD)

    select_issues(client, BATCH, LINEUPS, now=NOW, recent_topics=["한은 기준금리 동결"])

    assert "최근 7일 안에 다룬 주제\n- 한은 기준금리 동결" in request_text(requests[0])


def test_lineup_with_zero_count_is_not_selected() -> None:
    client, requests = fake_claude_client(answer([pick("코스피 급락", "경제", [1])], []))
    lineups = make_lineups(1, 0)

    selection = select_issues(client, BATCH, lineups, now=NOW)

    assert "- us_stock (미국 주식): 0개" in request_text(requests[0])
    assert [issue.lineup for issue in selection.issues] == ["domestic"]
    assert "■ 미국 주식" not in describe(selection, lineups)


@pytest.mark.parametrize(
    ("bad_answer", "message"),
    [
        (answer([], [pick("뉴욕증시", "미국주식", [4])]), "이슈 1개를 골라야 하는데 0개"),
        (answer([pick("코스피", "경제", [99])], [pick("뉴욕증시", "미국주식", [4])]), "없는 기사"),
        (
            answer([pick("코스피", "경제", [])], [pick("뉴욕증시", "미국주식", [4])]),
            "번호가 없습니다",
        ),
        (
            answer([pick("나스닥", "미국주식", [4])], [pick("엔비디아", "미국주식", [5])]),
            "카테고리",
        ),
        (answer([pick("뉴욕증시", "경제", [4])], [pick("엔비디아", "미국주식", [5])]), "분야 밖"),
        ({"domestic": []}, "형식"),
    ],
)
def test_select_issues_rejects_answers_that_break_rules(bad_answer: dict, message: str) -> None:
    client, _ = fake_claude_client(bad_answer)

    with pytest.raises(SelectionError, match=message):
        select_issues(client, BATCH, LINEUPS, now=NOW)


def test_select_issues_reports_refusal() -> None:
    client, _ = fake_claude_client(None, stop_reason="refusal")

    with pytest.raises(SelectionError, match="거절"):
        select_issues(client, BATCH, LINEUPS, now=NOW)


def test_select_issues_warns_when_lineups_share_articles() -> None:
    shared = answer(
        [pick("코스피 급락", "경제", [1, 6])], [pick("뉴욕증시 급락", "미국주식", [4, 6])]
    )
    client, _ = fake_claude_client(shared)

    selection = select_issues(client, BATCH, LINEUPS, now=NOW)

    assert len(selection.warnings) == 1
    assert "같은 기사 1건(번호 [6])" in selection.warnings[0]
    assert f"확인 필요: {selection.warnings[0]}" in describe(selection, LINEUPS)


def test_select_issues_records_model_that_answered() -> None:
    # 거절되어 다른 모델이 대신 답하면 그 모델 이름이 남는다
    client, _ = fake_claude_client(GOOD, model="claude-opus-4-8")

    assert select_issues(client, BATCH, LINEUPS, now=NOW).model == "claude-opus-4-8"


def test_describe_lists_issues_by_lineup() -> None:
    client, _ = fake_claude_client(GOOD)

    lines = describe(select_issues(client, BATCH, LINEUPS, now=NOW), LINEUPS)

    assert lines[1:4] == [
        "■ 국내 경제·부동산",
        "  1. [경제] 코스피 5% 급락",
        "     언론사 2곳 · 기사 2건 · 수치: 5.36%",
    ]
    assert "편성 나누기: 코스피 급락은 국내, 뉴욕증시 급락은 미국 편성에서 다룬다." in lines


def test_save_selection_writes_readable_json(tmp_path: Path) -> None:
    client, _ = fake_claude_client(GOOD)
    selection = select_issues(client, BATCH, LINEUPS, now=NOW)

    path = save_selection(selection, tmp_path / "issues")

    assert path.name == "issues-20261215-070000.json"
    text = path.read_text(encoding="utf-8")
    assert "코스피 5% 급락" in text
    assert IssueSelection.model_validate_json(text) == selection
