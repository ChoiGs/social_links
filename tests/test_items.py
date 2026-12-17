from datetime import datetime
from pathlib import Path

import pytest
from samples import (
    NOW,
    WINDOW_END,
    WINDOW_START,
    YNA_URL,
    chart_dict,
    draft_dict,
    make_fact_check,
    make_issue,
    make_script_result,
)

from social_links.config import KST
from social_links.items import (
    ShortsItem,
    describe_recent,
    notion_markdown,
    notion_properties,
    register,
    save_item,
)
from social_links.notion import NotionPage
from social_links.script import parse_script_json


def make_item(**fields: object) -> ShortsItem:
    values: dict[str, object] = {
        "created_at": NOW,
        "window_start": WINDOW_START,
        "window_end": WINDOW_END,
        "issue": make_issue(),
        "fact_check": make_fact_check(),
        "script": make_script_result(),
    }
    values.update(fields)
    return ShortsItem.model_validate(values)


def plain(prop: dict) -> str:
    key = "title" if "title" in prop else "rich_text"
    return "".join(part["text"]["content"] for part in prop[key])


def test_notion_properties_follow_spec() -> None:
    properties = notion_properties(make_item())

    assert set(properties) == {
        "제목",
        "카테고리",
        "진행상태",
        "핵심요약_출처",
        "쇼츠대본_JSON",
        "해시태그",
        "캡션요약",
        "출처표기",
    }
    assert plain(properties["제목"]) == "엔비디아 19개월 만에 최저"
    assert properties["카테고리"] == {"select": {"name": "미국주식"}}
    assert properties["진행상태"] == {"status": {"name": "검수대기"}}
    assert plain(properties["해시태그"]) == "#엔비디아 #미국주식 #나스닥"
    assert plain(properties["캡션요약"]).count("\n") == 2
    assert plain(properties["출처표기"]) == "출처: 연합뉴스, 한국경제"
    assert len(parse_script_json(plain(properties["쇼츠대본_JSON"])).scenes) == 5


def test_summary_links_each_fact_to_its_sources() -> None:
    parts = notion_properties(make_item())["핵심요약_출처"]["rich_text"]

    linked = [
        (p["text"]["content"], p["text"]["link"]["url"]) for p in parts if "link" in p["text"]
    ]
    assert ("연합뉴스", YNA_URL) in linked
    assert plain({"rich_text": parts}).startswith("엔비디아 주가가 14일")


def test_notion_markdown_shows_script_checks_and_sources() -> None:
    item = make_item(fact_check=make_fact_check(unverified=["시간외 거래 수치"]))
    text = notion_markdown(item)

    assert "## 대본" in text
    assert "**1. 훅** (hook)" in text
    assert "나레이션 합계 400자" in text
    assert "## 확인 필요\n- 확인 못 함: 시간외 거래 수치" in text
    assert f"[연합뉴스]({YNA_URL})" in text
    assert "## 근거 기사 (2건)" in text
    assert "\\$" in text  # 비용의 $가 수식으로 읽히지 않게 한다


def test_notion_markdown_shows_chart_numbers() -> None:
    hook, *rest = draft_dict()["scenes"]
    script = make_script_result(scenes=[hook | {"chart": chart_dict()}, *rest])
    text = notion_markdown(make_item(script=script))

    line = "- 차트: 큰 숫자 · 엔비디아 하락률 · 하루 만에 4.1% (12월 14일 종가 기준)"
    assert text.count("- 차트:") == 1
    assert line in text


def test_notion_markdown_has_no_check_section_when_clean() -> None:
    assert "## 확인 필요" not in notion_markdown(make_item())


def test_register_refuses_items_with_errors() -> None:
    item = make_item(script=None, errors=["출처가 1곳뿐입니다."])
    with pytest.raises(ValueError):
        register(object(), item)  # type: ignore[arg-type]


def test_item_usage_adds_fact_check_and_script() -> None:
    usage = make_item().usage
    assert (usage.input_tokens, usage.output_tokens, usage.web_fetches) == (33000, 5000, 2)


def test_save_item_names_file_by_lineup(tmp_path: Path) -> None:
    path = save_item(make_item(), tmp_path)
    assert path.name == "item-20261215-070500-us_stock-1.json"
    assert ShortsItem.model_validate_json(path.read_text(encoding="utf-8")).ready


def test_describe_recent_uses_korean_date() -> None:
    page = NotionPage(
        id="p",
        url="u",
        title="코스피, 5100선 이탈 ",
        created_at=datetime.fromisoformat("2026-12-14T22:30:00Z"),
    )
    assert describe_recent(page, tz=KST) == "12-15 등록 · 코스피, 5100선 이탈"
