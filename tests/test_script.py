import json

import pytest
from fake_claude import fake_claude_responses, request_body, request_text, response, text_block
from samples import NOW, chart_dict, draft_dict, make_fact_check, make_issue, scene

from social_links.script import (
    ScriptDraft,
    ScriptError,
    build_request,
    check_script,
    parse_script_json,
    script_json,
    write_script,
)


def problems(**overrides: object) -> list[str]:
    return check_script(ScriptDraft.model_validate(draft_dict(**overrides)), make_fact_check())


def scenes_with(**chart: object) -> list[dict]:
    """첫 장면에 차트가 있는 장면들."""
    hook, *rest = draft_dict()["scenes"]
    return [hook | {"chart": chart_dict(**chart)}, *rest]


def test_valid_draft_passes() -> None:
    assert problems() == []
    assert problems(scenes=scenes_with()) == []


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"title": "가" * 26}, "26자입니다. 25자 이내"),
        ({"scenes": [scene("hook"), scene("body1"), scene("body2"), scene("cta")]}, "장면이 4개"),
        (
            {
                "scenes": [
                    scene("hook"),
                    scene("body2"),
                    scene("body1"),
                    scene("body1"),
                    scene("cta"),
                ]
            },
            "순서가 아닙니다",
        ),
        (
            {
                "scenes": [
                    scene("body1"),
                    scene("hook"),
                    scene("body1"),
                    scene("body2"),
                    scene("cta"),
                ]
            },
            "hook으로 시작해",
        ),
        (
            {"scenes": [scene("hook"), *[scene("body1")] * 3, scene("cta")]},
            "빠진 구간이 있습니다: body2",
        ),
        (
            {
                "scenes": [
                    scene("hook", 60),
                    *[scene("body1", 60)] * 2,
                    scene("body2", 60),
                    scene("cta", 60),
                ]
            },
            "공백 포함 300자",
        ),
        (
            {
                "scenes": [
                    scene("hook", subtitles=["가" * 16]),
                    *[scene("body1")] * 2,
                    scene("body2"),
                    scene("cta"),
                ]
            },
            "16자입니다. 한 줄 15자 이내",
        ),
        (
            {
                "scenes": [
                    scene("hook", subtitles=["가"] * 4),
                    *[scene("body1")] * 2,
                    scene("body2"),
                    scene("cta"),
                ]
            },
            "자막이 4줄",
        ),
        (
            {
                "scenes": [
                    scene("hook", subtitles=["美 금리 인하"]) | {"narration": "\uf9e1" + "가" * 79},
                    *[scene("body1")] * 2,
                    scene("body2"),
                    scene("cta"),
                ]
            },
            "1번 장면에 한자가 있습니다: \uf9e1, 美",
        ),
        ({"scenes": scenes_with(title="가" * 16)}, "1번 장면: 차트의 제목"),
        (
            {"scenes": scenes_with(points=[{"label": "14일", "value": "4.2%"}])},
            "1번 장면: 차트의 수치 4.2%가 확인된 사실에 없습니다",
        ),
        ({"caption_lines": ["한 줄", "두 줄"]}, "캡션 요약은"),
        ({"source_line": "연합뉴스, 한국경제"}, "출처 표기는"),
        ({"source_line": "출처: "}, "출처 표기는"),
        ({"hashtags": ["#엔비디아", "#미국주식"]}, "해시태그가 2개"),
        ({"hashtags": ["#엔비디아", "미국주식", "#나스 닥"]}, "미국주식, #나스 닥"),
    ],
)
def test_rule_violations(overrides: dict, expected: str) -> None:
    assert any(expected in problem for problem in problems(**overrides)), problems(**overrides)


def test_build_request_lists_facts_and_what_not_to_use() -> None:
    check = make_fact_check(
        discrepancies=["종가가 기사마다 다르다"], unverified=["시간외 거래 수치"]
    )
    text = build_request(make_issue(), check, now=NOW)

    assert "편성: 미국 주식" in text
    assert "(출처: 연합뉴스, 한국경제)" in text
    assert "쓰지 말 것: 수치가 엇갈리는 내용\n- 종가가 기사마다 다르다" in text
    assert "쓰지 말 것: 확인하지 못한 내용\n- 시간외 거래 수치" in text


def answer(**overrides: object) -> dict:
    return response([text_block(json.dumps(draft_dict(**overrides), ensure_ascii=False))])


def test_write_script_returns_valid_draft() -> None:
    client, requests = fake_claude_responses([answer()])
    result = write_script(client, make_issue(), make_fact_check(), now=NOW)

    assert (result.revised, result.violations) == (False, [])
    assert result.draft.title == "엔비디아 19개월 만에 최저"
    assert "엔비디아 주가는 14일" in request_text(requests[0])
    assert request_body(requests[0])["output_config"]["effort"] == "high"


def test_write_script_repairs_violations_once() -> None:
    client, requests = fake_claude_responses([answer(title="가" * 30), answer()])
    result = write_script(client, make_issue(), make_fact_check(), now=NOW)

    assert (result.revised, result.violations) == (True, [])
    messages = request_body(requests[1])["messages"]
    assert [m["role"] for m in messages] == ["user", "assistant", "user"]
    assert "30자입니다" in messages[-1]["content"]
    assert result.usage.input_tokens == 2400


def test_write_script_keeps_violations_left_after_repair() -> None:
    client, _ = fake_claude_responses([answer(title="가" * 30), answer(title="가" * 27)])
    result = write_script(client, make_issue(), make_fact_check(), now=NOW)

    assert result.revised
    assert result.violations == ["제목 '" + "가" * 27 + "'이 27자입니다. 25자 이내여야 합니다."]


def test_write_script_reports_refusal() -> None:
    client, _ = fake_claude_responses([response([], stop_reason="refusal")])
    with pytest.raises(ScriptError, match="거절"):
        write_script(client, make_issue(), make_fact_check(), now=NOW)


def test_script_json_round_trip() -> None:
    draft = ScriptDraft.model_validate(draft_dict(scenes=scenes_with()))
    text = script_json(draft.scenes)

    assert '"version": 2' in text
    assert "엔비디아 4% 하락" in text  # 한글을 그대로 둔다
    assert text.count('"chart"') == 1  # 차트가 없는 장면에는 빈 값을 적지 않는다
    assert parse_script_json(text).scenes == draft.scenes


def test_parse_script_json_reads_old_version_without_charts() -> None:
    old = parse_script_json(json.dumps({"version": 1, "scenes": [scene("hook")]}))
    assert old.scenes[0].chart is None


def test_parse_script_json_rejects_unknown_version() -> None:
    with pytest.raises(ValueError, match="버전"):
        parse_script_json(json.dumps({"version": 3, "scenes": []}))
