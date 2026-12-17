"""테스트에서 함께 쓰는 이슈, 팩트 확인, 대본 예시."""

from datetime import datetime, timedelta
from typing import Any

from social_links.claude import MODEL, TokenUsage
from social_links.config import KST
from social_links.factcheck import FactCheck, FactCheckReport
from social_links.issues.selection import IssueArticle, IssueSelection, SelectedIssue
from social_links.script import ScriptDraft, ScriptResult

NOW = datetime(2026, 12, 15, 7, 5, tzinfo=KST)
WINDOW_END = NOW - timedelta(minutes=5)
WINDOW_START = WINDOW_END - timedelta(hours=24)
YNA_URL = "https://www.yna.co.kr/view/AKR20261215000100"
HANKYUNG_URL = "https://www.hankyung.com/article/2026121500001"


def make_issue(lineup: str = "us_stock") -> SelectedIssue:
    category = "미국주식" if lineup == "us_stock" else "경제"
    return SelectedIssue(
        lineup=lineup,
        rank=1,
        topic="엔비디아 주가가 19개월 만에 최저로 떨어졌다",
        category=category,
        reason="여러 언론사가 다뤘고 투자자 영향이 크다",
        key_numbers=["4%"],
        outlet_count=2,
        articles=[
            IssueArticle(
                title="엔비디아 4% 급락",
                source="yna.co.kr",
                url=YNA_URL,
                published_at=NOW - timedelta(hours=3),
            ),
            IssueArticle(
                title="엔비디아, 19개월 만에 최저",
                source="hankyung.com",
                url=HANKYUNG_URL,
                published_at=NOW - timedelta(hours=2),
            ),
        ],
    )


def make_selection(*issues: SelectedIssue) -> IssueSelection:
    return IssueSelection(
        selected_at=NOW,
        model=MODEL,
        window_start=WINDOW_START,
        window_end=WINDOW_END,
        candidate_count=2,
        recent_topics=[],
        issues=list(issues),
        overlap_note="",
        warnings=[],
        input_tokens=1000,
        output_tokens=100,
    )


def report_dict(**overrides: Any) -> dict[str, Any]:
    """규칙에 맞는 팩트 확인 결과 (submit_fact_check 도구의 입력)."""
    report: dict[str, Any] = {
        "summary": "엔비디아 주가가 14일(현지 시각) 4.1% 내려 19개월 만에 가장 낮았다.",
        "facts": [
            {
                "statement": "엔비디아 주가는 14일(현지 시각) 4.1% 내린 98.5달러에 마감했다.",
                "numbers": ["4.1%", "98.5달러"],
                "date": "2026-12-14",
                "region": "미국",
                "source_urls": [YNA_URL, HANKYUNG_URL],
            }
        ],
        "sources": [
            {
                "url": YNA_URL,
                "publisher": "연합뉴스",
                "title": "엔비디아 4% 급락",
                "published_date": "2026-12-15",
                "kind": "기사",
            },
            {
                "url": HANKYUNG_URL,
                "publisher": "한국경제",
                "title": "엔비디아, 19개월 만에 최저",
                "published_date": "2026-12-15",
                "kind": "기사",
            },
        ],
        "discrepancies": [],
        "unverified": [],
    }
    report.update(overrides)
    return report


def make_fact_check(**report_overrides: Any) -> FactCheck:
    return FactCheck(
        checked_at=NOW,
        model=MODEL,
        report=FactCheckReport.model_validate(report_dict(**report_overrides)),
        read_urls=[YNA_URL, HANKYUNG_URL],
        errors=[],
        warnings=[],
        usage=TokenUsage(input_tokens=30000, output_tokens=3000, web_searches=1, web_fetches=2),
    )


def scene(section: str, narration_chars: int = 80, subtitles: list[str] | None = None) -> dict:
    return {
        "section": section,
        "narration": "가" * narration_chars,
        "subtitles": subtitles or ["엔비디아 4% 하락"],
        "image_prompt": "A falling stock chart on a dark background",
    }


def chart_dict(**overrides: Any) -> dict[str, Any]:
    """규칙에 맞는 차트. 수치는 report_dict의 사실에 있다."""
    chart: dict[str, Any] = {
        "kind": "number",
        "title": "엔비디아 하락률",
        "note": "12월 14일 종가 기준",
        "points": [{"label": "하루 만에", "value": "4.1%"}],
    }
    return chart | overrides


def draft_dict(**overrides: Any) -> dict[str, Any]:
    """규칙에 맞는 대본 (나레이션 5컷 × 80자 = 400자)."""
    draft: dict[str, Any] = {
        "title": "엔비디아 19개월 만에 최저",
        "scenes": [scene("hook"), scene("body1"), scene("body1"), scene("body2"), scene("cta")],
        "caption_lines": ["엔비디아 4.1% 하락", "19개월 만에 최저", "다음 실적 발표 주목"],
        "source_line": "출처: 연합뉴스, 한국경제",
        "hashtags": ["#엔비디아", "#미국주식", "#나스닥"],
    }
    draft.update(overrides)
    return draft


def make_script_result(**draft_overrides: Any) -> ScriptResult:
    return ScriptResult(
        written_at=NOW,
        model=MODEL,
        draft=ScriptDraft.model_validate(draft_dict(**draft_overrides)),
        revised=False,
        violations=[],
        usage=TokenUsage(input_tokens=3000, output_tokens=2000),
    )
