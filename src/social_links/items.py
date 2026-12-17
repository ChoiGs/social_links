"""쇼츠 항목: 이슈 하나에 대한 1단계 결과(팩트 확인, 대본)를 저장하고 Notion에 등록한다.

Notion 속성 이름과 값은 docs/SPEC.md "5. 데이터"를 따른다. 파이프라인은 `검수대기`로만
등록하고, 운영자가 검수한 뒤 `제작승인`이나 `반려`로 바꾼다.
"""

from collections.abc import Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from social_links.chart import describe_chart
from social_links.claude import TokenUsage
from social_links.factcheck import FactCheck, same_page
from social_links.issues.selection import LINEUP_NAMES, SelectedIssue
from social_links.notion import (
    NotionClient,
    NotionPage,
    escape_markdown,
    markdown_url,
    rich_text,
)
from social_links.script import SECTION_NAMES, ScriptResult, narration_length, script_json

# 진행상태 (docs/SPEC.md "진행상태"). `제작승인`과 `반려`는 운영자만 고른다.
STATUS_REVIEW = "검수대기"
STATUS_APPROVED = "제작승인"
STATUS_RENDERING = "렌더링중"
STATUS_UPLOADING = "업로드중"
STATUS_PUBLISHED = "발행완료"
STATUS_ERROR = "오류"
# 이슈 선정에서 피할 최근 주제의 기간 (docs/SPEC.md 4.1 수집 방법 2)
RECENT_DAYS = 7


class ShortsItem(BaseModel):
    """이슈 하나의 1단계 결과. output/items/에 JSON으로 저장한다."""

    created_at: datetime
    window_start: datetime  # 뉴스 수집 기간
    window_end: datetime
    issue: SelectedIssue
    fact_check: FactCheck | None = None
    script: ScriptResult | None = None
    errors: list[str] = []  # 대본을 만들지 못했거나 등록하면 안 되는 이유
    notion_url: str | None = None  # 등록한 Notion 페이지
    notion_error: str | None = None  # Notion 등록 실패. `social-links register`로 다시 등록한다

    @property
    def ready(self) -> bool:
        """대본까지 만들었고 등록을 막는 문제가 없다."""
        return self.script is not None and not self.errors

    @property
    def usage(self) -> TokenUsage:
        """팩트 확인과 대본 생성에 쓴 토큰 (이슈 선정은 두 편성이 함께 써서 빼고 센다)."""
        total = TokenUsage()
        if self.fact_check is not None:
            total += self.fact_check.usage
        if self.script is not None:
            total += self.script.usage
        return total

    @property
    def label(self) -> str:
        """예: 미국 주식 1번"""
        return f"{LINEUP_NAMES[self.issue.lineup]} {self.issue.rank}번"


def save_item(item: ShortsItem, directory: Path) -> Path:
    """directory/item-YYYYMMDD-HHMMSS-편성-순위.json에 저장한다 (다시 저장하면 덮어쓴다)."""
    directory.mkdir(parents=True, exist_ok=True)
    name = f"item-{item.created_at:%Y%m%d-%H%M%S}-{item.issue.lineup}-{item.issue.rank}.json"
    path = directory / name
    path.write_text(item.model_dump_json(indent=2), encoding="utf-8")
    return path


def recent_topics(notion: NotionClient, *, now: datetime) -> list[str]:
    """최근 7일 안에 Notion에 등록한 항목을 이슈 선정에 넘길 한 줄씩으로 만든다."""
    pages = notion.pages_created_since(now - timedelta(days=RECENT_DAYS))
    return [describe_recent(page, tz=now.tzinfo) for page in pages if page.title.strip()]


def describe_recent(page: NotionPage, *, tz: Any) -> str:
    """예: 12-15 등록 · 코스피, 하루 만에 5100선 이탈"""
    return f"{page.created_at.astimezone(tz):%m-%d} 등록 · {page.title.strip()}"


def register(notion: NotionClient, item: ShortsItem) -> NotionPage:
    """항목을 `검수대기`로 Notion DB에 등록한다."""
    if not item.ready:
        raise ValueError("대본을 만들지 못한 항목은 등록하지 않습니다.")
    return notion.create_page(notion_properties(item), notion_markdown(item))


def notion_properties(item: ShortsItem) -> dict[str, Any]:
    """Notion DB 속성 값 (docs/SPEC.md "5. 데이터")."""
    assert item.fact_check is not None and item.script is not None
    draft = item.script.draft
    return {
        "제목": {"title": rich_text([(draft.title.strip(), None)])},
        "카테고리": {"select": {"name": item.issue.category}},
        "진행상태": {"status": {"name": STATUS_REVIEW}},
        "핵심요약_출처": {"rich_text": rich_text(_summary_segments(item.fact_check))},
        "쇼츠대본_JSON": {"rich_text": rich_text([(script_json(draft.scenes), None)])},
        "해시태그": {"rich_text": rich_text([(" ".join(t.strip() for t in draft.hashtags), None)])},
        "캡션요약": {"rich_text": rich_text([("\n".join(draft.caption_lines), None)])},
        "출처표기": {"rich_text": rich_text([(draft.source_line.strip(), None)])},
    }


def _summary_segments(check: FactCheck) -> list[tuple[str, str | None]]:
    """핵심요약_출처: 요약 뒤에 사실마다 출처 링크를 단다 (검수용)."""
    report = check.report
    segments: list[tuple[str, str | None]] = [(report.summary.strip(), None)]
    for fact in report.facts:
        segments.append((f"\n• {fact.statement.strip()} (", None))
        for number, (name, url) in enumerate(_named_sources(fact.source_urls, check)):
            if number:
                segments.append((", ", None))
            segments.append((name, url))
        segments.append((")", None))
    return segments


def _named_sources(urls: Sequence[str], check: FactCheck) -> list[tuple[str, str]]:
    """출처 주소마다 (언론사·기관 이름, 주소). 출처 목록에 없는 주소는 도메인으로 적는다."""
    named: list[tuple[str, str]] = []
    for url in dict.fromkeys(urls):
        source = next((s for s in check.report.sources if same_page(s.url, url)), None)
        name = source.publisher if source else url.split("/")[2] if "//" in url else url
        named.append((name, url))
    return named


def notion_markdown(item: ShortsItem) -> str:
    """운영자가 검수할 페이지 본문 (Notion 마크다운)."""
    assert item.fact_check is not None and item.script is not None
    check, script, issue = item.fact_check, item.script, item.issue
    e = escape_markdown
    lines = [
        "## 대본",
        "렌더링은 `쇼츠대본_JSON` 속성을 읽습니다. 대본을 고치려면 그 속성의 JSON을 고쳐 주세요. "
        "아래는 보기용입니다.",
        "",
    ]
    for number, scene in enumerate(script.draft.scenes, start=1):
        lines += [
            f"**{number}. {SECTION_NAMES[scene.section]}** ({scene.section})",
            "",
            e(scene.narration),
            "",
            f"- 자막: {' / '.join(e(line) for line in scene.subtitles)}",
            *([f"- 차트: {e(describe_chart(scene.chart))}"] if scene.chart else []),
            f"- 이미지: {e(scene.image_prompt)}",
            "",
        ]
    lines += [f"나레이션 합계 {narration_length(script.draft.scenes)}자 (공백 포함)", ""]

    notes = [*script.violations, *check.warnings]
    notes += [f"수치 차이: {d}" for d in check.report.discrepancies]
    notes += [f"확인 못 함: {u}" for u in check.report.unverified]
    if notes:
        lines += ["## 확인 필요", *(f"- {e(note)}" for note in notes), ""]

    lines += ["## 확인된 사실", e(check.report.summary), ""]
    for fact in check.report.facts:
        links = ", ".join(
            f"[{e(name)}]({markdown_url(url)})"
            for name, url in _named_sources(fact.source_urls, check)
        )
        lines.append(f"- {e(fact.statement)} ({links})")
    lines += ["", "## 출처"]
    for source in check.report.sources:
        date = f" · {e(source.published_date)}" if source.published_date else ""
        lines.append(
            f"- [{e(source.publisher)} · {e(source.title)}]({markdown_url(source.url)}) "
            f"· {source.kind}{date}"
        )

    lines += ["", "## 고른 이유", e(issue.reason), "", f"## 근거 기사 ({len(issue.articles)}건)"]
    lines += [
        f"- {a.published_at:%m-%d %H:%M} · {e(a.source)} · [{e(a.title)}]({markdown_url(a.url)})"
        for a in issue.articles
    ]
    usage = item.usage
    lines += [
        "",
        "## 생성 정보",
        f"- 생성: {item.created_at:%Y-%m-%d %H:%M} (한국 시각)",
        f"- 뉴스 수집 기간: {item.window_start:%m-%d %H:%M} ~ {item.window_end:%m-%d %H:%M}",
        f"- 모델: 팩트 확인 {check.model}, 대본 {script.model}",
        f"- 팩트 확인·대본 비용: {e(usage.describe())}",
    ]
    return "\n".join(lines)
