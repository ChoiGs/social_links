"""뉴스 후보 수집: 키워드별 최신 기사를 모아 기간과 제목으로 거르고, 같은 기사는 하나로 합친다."""

import html
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import get_args
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel

from social_links.news.keywords import CATEGORY_KEYWORDS, TITLE_EXCLUDES, Category
from social_links.news.naver import (
    MAX_DISPLAY,
    MAX_START,
    NaverApiError,
    NaverFatalError,
    NaverNewsClient,
    NaverNewsItem,
)

# 키워드마다 넘겨 볼 최대 페이지 수 (한 페이지 100건). API가 1,000번째 결과까지만 주므로
# 10페이지가 최대다. 기사가 아주 많은 키워드는 기간 안이라도 최근 1,000건까지만 본다.
DEFAULT_MAX_PAGES = MAX_START // MAX_DISPLAY

_TAG = re.compile(r"<[^>]+>")


def clean_text(text: str) -> str:
    """<b> 태그를 지우고 &quot; 같은 HTML 엔티티를 글자로 바꾼 뒤 공백을 정리한다."""
    return " ".join(html.unescape(_TAG.sub("", text)).split())


def title_keywords(
    title: str, keywords: Mapping[Category, Sequence[str]] = CATEGORY_KEYWORDS
) -> list[tuple[Category, str]]:
    """제목에 든 키워드를 (카테고리, 키워드) 목록으로, 키워드 목록 순서대로 돌려준다.

    대소문자는 가리지 않고 '美'는 '미국'으로 읽는다. 여러 단어로 된 키워드는 단어가 제목에
    모두 있으면 맞는다. 띄어쓰기를 지우고 비교하지 않는 이유는 '전 세계'가 '전세',
    '11월 가계'가 '월가'로 잘못 걸리기 때문이다. TITLE_EXCLUDES에 적은 말이 제목에 있으면
    그 키워드는 맞지 않는 것으로 본다.
    """
    text = _normalize(title)
    found: list[tuple[Category, str]] = []
    for category, words in keywords.items():
        for keyword in words:
            if any(_normalize(word) in text for word in TITLE_EXCLUDES.get(keyword, ())):
                continue
            if all(_normalize(part) in text for part in keyword.split()):
                found.append((category, keyword))
    return found


def _normalize(text: str) -> str:
    return text.replace("美", "미국").lower()


class NewsCandidate(BaseModel):
    """이슈 선정에 넘길 후보 기사."""

    title: str
    summary: str
    url: str  # 기사 원문 주소. 없으면 네이버 뉴스 주소
    naver_url: str
    source: str  # 원문 주소의 도메인 (예: yna.co.kr)
    published_at: datetime
    categories: list[Category]  # 제목에 든 키워드의 카테고리. 두 개 이상일 수 있다
    keywords: list[str]  # 제목에 든 키워드


class KeywordStat(BaseModel):
    """키워드 하나를 검색한 결과. 키워드 목록을 고칠 때 참고한다."""

    category: Category
    keyword: str
    pages: int = 0
    fetched: int = 0  # API에서 받은 기사 수
    in_window: int = 0  # 그중 기간 안에 든 기사 수
    kept: int = 0  # 그중 제목에 키워드가 있어 후보로 남은 기사 수
    truncated: bool = False  # 페이지 한도에 걸려 기간 안의 기사를 다 보지 못했다
    error: str | None = None


class CandidateBatch(BaseModel):
    """한 번 수집한 결과. output/news/에 JSON으로 저장한다."""

    window_start: datetime
    window_end: datetime
    lookback_hours: int
    found: int  # 기간 안에 검색된 기사 수 (같은 기사는 한 번, 제목으로 거르기 전)
    candidates: list[NewsCandidate]  # 최신 기사부터
    stats: list[KeywordStat]


def collect_candidates(
    client: NaverNewsClient,
    *,
    now: datetime,
    lookback_hours: int,
    keywords: Mapping[Category, Sequence[str]] = CATEGORY_KEYWORDS,
    max_pages: int = DEFAULT_MAX_PAGES,
) -> CandidateBatch:
    """키워드마다 최신 기사를 모아 최근 lookback_hours시간 안에 나온 기사를 고른다.

    네이버 검색은 본문에만 키워드가 나온 기사도 돌려주므로, 제목에 keywords 중 하나라도 든
    기사만 남긴다. 검색에 쓴 키워드가 아니어도 제목에 다른 키워드가 있으면 남긴다.
    키워드 하나가 실패해도 나머지는 계속 모으고, 실패 내용은 stats에 남긴다.
    인증 실패나 하루 한도 초과처럼 다시 시도해도 소용없는 오류가 나거나(NaverFatalError),
    모든 키워드가 실패하면 NaverApiError를 낸다.
    """
    cutoff = now - timedelta(hours=lookback_hours)
    by_url: dict[str, NewsCandidate] = {}
    found: set[str] = set()
    stats: list[KeywordStat] = []
    for category, words in keywords.items():
        for keyword in words:
            stat = KeywordStat(category=category, keyword=keyword)
            stats.append(stat)
            try:
                items = _fetch_recent(
                    client, keyword, cutoff=cutoff, max_pages=max_pages, stat=stat
                )
            except NaverFatalError:
                raise
            except (NaverApiError, httpx.HTTPError, ValueError) as exc:
                stat.error = str(exc) or type(exc).__name__
                continue
            for item in items:
                url = _article_url(item)
                found.add(url)
                candidate = by_url.get(url) or _to_candidate(item, keywords)
                if candidate is None:
                    continue  # 본문에만 키워드가 나온 기사
                by_url[url] = candidate
                stat.kept += 1

    if stats and all(stat.error for stat in stats):
        raise NaverApiError(f"모든 키워드 검색이 실패했습니다. 첫 오류: {stats[0].error}")

    candidates = sorted(by_url.values(), key=lambda c: c.published_at, reverse=True)
    return CandidateBatch(
        window_start=cutoff,
        window_end=now,
        lookback_hours=lookback_hours,
        found=len(found),
        candidates=candidates,
        stats=stats,
    )


def _fetch_recent(
    client: NaverNewsClient,
    keyword: str,
    *,
    cutoff: datetime,
    max_pages: int,
    stat: KeywordStat,
) -> list[NaverNewsItem]:
    """최신순으로 페이지를 넘기며 cutoff 이후 기사만 모은다."""
    recent: list[NaverNewsItem] = []
    for page in range(max_pages):
        start = page * MAX_DISPLAY + 1
        if start > MAX_START:
            stat.truncated = True
            break
        items = client.search(keyword, start=start, display=MAX_DISPLAY, sort="date")
        stat.pages += 1
        stat.fetched += len(items)
        fresh = [item for item in items if item.pub_date >= cutoff]
        recent.extend(fresh)
        if len(fresh) < len(items) or len(items) < MAX_DISPLAY:
            break  # 기간 밖 기사가 나왔거나 결과가 끝났다
    else:
        stat.truncated = True
    stat.in_window = len(recent)
    return recent


def _article_url(item: NaverNewsItem) -> str:
    return item.originallink.strip() or item.link.strip()


def _to_candidate(
    item: NaverNewsItem, keywords: Mapping[Category, Sequence[str]]
) -> NewsCandidate | None:
    """제목에 키워드가 있으면 후보로 만들고, 없으면 None을 돌려준다."""
    title = clean_text(item.title)
    matches = title_keywords(title, keywords)
    if not matches:
        return None
    url = _article_url(item)
    return NewsCandidate(
        title=title,
        summary=clean_text(item.description),
        url=url,
        naver_url=item.link.strip(),
        source=(urlsplit(url).hostname or "").removeprefix("www."),
        published_at=item.pub_date,
        categories=list(dict.fromkeys(category for category, _ in matches)),
        keywords=[keyword for _, keyword in matches],
    )


def save_batch(batch: CandidateBatch, directory: Path) -> Path:
    """수집 결과를 directory/candidates-YYYYMMDD-HHMMSS.json에 저장한다 (수집 시각 기준)."""
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"candidates-{batch.window_end:%Y%m%d-%H%M%S}.json"
    path.write_text(batch.model_dump_json(indent=2), encoding="utf-8")
    return path


def summarize(batch: CandidateBatch) -> list[str]:
    """수집 결과를 사람이 읽을 몇 줄로 요약한다."""
    counts = Counter(category for c in batch.candidates for category in c.categories)
    by_category = ", ".join(f"{name} {counts[name]:,}건" for name in get_args(Category))
    overlap = sum(1 for c in batch.candidates if len(c.categories) > 1)
    if overlap:
        by_category += f" (두 카테고리에 걸친 {overlap:,}건은 양쪽에 셈)"
    lines = [
        f"최근 {batch.lookback_hours}시간({batch.window_start:%m-%d %H:%M} ~ "
        f"{batch.window_end:%m-%d %H:%M %Z}) 후보 {len(batch.candidates):,}건 "
        f"(검색된 기사 {batch.found:,}건 중 제목에 키워드가 있는 기사)",
        f"카테고리별: {by_category}",
    ]
    truncated = [stat.keyword for stat in batch.stats if stat.truncated]
    if truncated:
        lines.append(f"기사가 많아 최근 기사 일부만 본 키워드: {', '.join(truncated)}")
    failed = [f"{stat.keyword}({stat.error})" for stat in batch.stats if stat.error]
    if failed:
        lines.append(f"실패한 키워드: {', '.join(failed)}")
    return lines
