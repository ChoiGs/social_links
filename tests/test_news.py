from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path

import httpx
import pytest

from social_links.news.candidates import (
    CandidateBatch,
    clean_text,
    collect_candidates,
    save_batch,
    summarize,
    title_keywords,
)
from social_links.news.keywords import Category
from social_links.news.naver import (
    MAX_DISPLAY,
    NaverApiError,
    NaverAuthError,
    NaverNewsClient,
    NaverQuotaError,
)

KST = timezone(timedelta(hours=9))
NOW = datetime(2026, 12, 11, 7, 0, tzinfo=KST)

# (검색어, 시작 위치)마다 돌려줄 기사 목록. 숫자면 그 HTTP 상태 코드로 실패한다.
type Pages = dict[tuple[str, int], list[dict[str, str]] | int]


def article(title: str, url: str, published: datetime) -> dict[str, str]:
    """네이버 API 응답의 기사 한 건."""
    return {
        "title": title,
        "originallink": url,
        "link": url,
        "description": f"<b>{title}</b> 요약",
        "pubDate": format_datetime(published),
    }


def recent_page(prefix: str) -> list[dict[str, str]]:
    """모두 기간 안에 드는 기사로 가득 찬 한 페이지."""
    return [
        article(f"{prefix} {i}", f"https://news.example/{prefix}/{i}", NOW - timedelta(minutes=i))
        for i in range(MAX_DISPLAY)
    ]


def fake_client(pages: Pages) -> tuple[NaverNewsClient, list[httpx.Request]]:
    """미리 정한 응답을 돌려주는 클라이언트와, 받은 요청 목록."""
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        result = pages.get((request.url.params["query"], int(request.url.params["start"])), [])
        if result == 401:  # 게이트웨이 오류 형식
            error = {"errorCode": "200", "message": "Authentication Failed", "details": "bad key"}
            return httpx.Response(401, json={"error": error})
        if isinstance(result, int):  # 검색 API 오류 형식
            return httpx.Response(
                result, json={"errorCode": "SE99", "errorMessage": "System Error"}
            )
        return httpx.Response(200, json={"items": result})

    http = httpx.Client(transport=httpx.MockTransport(handler))
    return NaverNewsClient("my-id", "my-secret", http=http, min_interval=0), requests


def test_clean_text_removes_tags_and_entities() -> None:
    text = "<b>코스피</b> &quot;2,500&quot;  회복 &amp; 반등"
    assert clean_text(text) == '코스피 "2,500" 회복 & 반등'


def test_search_sends_keys_and_parses_items() -> None:
    published = NOW - timedelta(hours=1)
    client, requests = fake_client(
        {("환율", 1): [article("<b>환율</b> 급등", "https://www.yna.co.kr/a", published)]}
    )

    items = client.search("환율")

    request = requests[0]
    assert request.url.host == "naverapihub.apigw.ntruss.com"
    assert request.url.path == "/search/v1/news"
    assert request.headers["X-NCP-APIGW-API-KEY-ID"] == "my-id"
    assert request.headers["X-NCP-APIGW-API-KEY"] == "my-secret"
    assert request.url.params["sort"] == "date"
    assert request.url.params["display"] == str(MAX_DISPLAY)
    assert request.url.params["format"] == "json"
    assert items[0].pub_date == published


def test_collect_keeps_recent_articles_and_merges_duplicates() -> None:
    shared = article(
        "<b>기준금리</b> 동결에 나스닥 반등", "https://www.yna.co.kr/rate", NOW - timedelta(hours=2)
    )
    client, _ = fake_client(
        {
            ("기준금리", 1): [
                shared,
                article("기준금리 이틀 전", "https://news.example/old", NOW - timedelta(hours=30)),
            ],
            ("나스닥", 1): [
                article("나스닥 최고치", "https://news.example/nasdaq", NOW - timedelta(hours=1)),
                shared,
            ],
        }
    )

    batch = collect_candidates(
        client,
        now=NOW,
        lookback_hours=24,
        keywords={"경제": ["기준금리"], "미국주식": ["나스닥"]},
    )

    assert [c.title for c in batch.candidates] == ["나스닥 최고치", "기준금리 동결에 나스닥 반등"]
    rate = batch.candidates[1]
    assert rate.categories == ["경제", "미국주식"]
    assert rate.keywords == ["기준금리", "나스닥"]
    assert rate.source == "yna.co.kr"
    assert rate.summary == "기준금리 동결에 나스닥 반등 요약"
    assert batch.found == 2
    assert [stat.kept for stat in batch.stats] == [1, 2]
    assert batch.window_start == NOW - timedelta(hours=24)
    assert any("두 카테고리에 걸친 1건은 양쪽에 셈" in line for line in summarize(batch))


def test_collect_keeps_only_articles_with_keyword_in_title() -> None:
    client, _ = fake_client(
        {
            ("수출", 1): [
                # 본문에만 '수출'이 나온 기사
                article(
                    "우크라이나서 차량 폭발", "https://news.example/a", NOW - timedelta(hours=1)
                ),
                article("반도체 수출 20% 증가", "https://news.example/b", NOW - timedelta(hours=2)),
                # 검색어는 아니지만 다른 키워드가 제목에 있는 기사
                article(
                    "외국인 매도에 코스피 급락", "https://news.example/c", NOW - timedelta(hours=3)
                ),
            ]
        }
    )

    batch = collect_candidates(
        client, now=NOW, lookback_hours=24, keywords={"경제": ["수출", "코스피"]}
    )

    assert [(c.title, c.keywords) for c in batch.candidates] == [
        ("반도체 수출 20% 증가", ["수출"]),
        ("외국인 매도에 코스피 급락", ["코스피"]),
    ]
    assert batch.found == 3
    assert (batch.stats[0].in_window, batch.stats[0].kept) == (3, 2)
    assert "검색된 기사 3건 중 제목에 키워드가 있는 기사" in summarize(batch)[0]


TITLE_TEST_KEYWORDS: dict[Category, list[str]] = {
    "경제": ["가계대출"],
    "부동산": ["집값", "주담대", "청약", "전세"],
    "미국주식": ["뉴욕 증시", "미국 증시", "월가", "S&P 500", "미국 국채 금리"],
}


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("뉴욕증시, 금리 인상에 급락", ["뉴욕 증시"]),  # 띄어쓰기가 달라도 맞는다
        ("美 증시 하루새 2500조원 증발", ["미국 증시"]),  # '美'는 '미국'으로 읽는다
        ("美 국채 10년물 금리 4.9%로 하락", ["미국 국채 금리"]),  # 단어 사이에 다른 말이 있어도
        ("s&p500 사상 최고", ["S&P 500"]),  # 대소문자를 가리지 않는다
        ("주담대 금리 오르자 집값 주춤", ["집값", "주담대"]),  # 키워드 목록 순서로 돌려준다
        ("11월 가계대출 증가폭 축소", ["가계대출"]),  # '11월 가계'는 '월가'가 아니다
        ("서초 아파트 14일 청약 돌입", ["청약"]),
        ("제논, 공모가 확정…14일 일반청약", []),  # 공모주 청약은 빼는 말에 걸린다
        ("전세계 경기 둔화 우려", []),
        ("반도체 업황 회복 기대", []),
    ],
)
def test_title_keywords(title: str, expected: list[str]) -> None:
    assert [keyword for _, keyword in title_keywords(title, TITLE_TEST_KEYWORDS)] == expected


def test_collect_pages_until_older_articles_appear() -> None:
    second_page = [
        article("어제 오후 환율", "https://news.example/new", NOW - timedelta(hours=20)),
        article("기간 밖 환율", "https://news.example/old", NOW - timedelta(hours=25)),
    ]
    client, requests = fake_client({("환율", 1): recent_page("환율"), ("환율", 101): second_page})

    batch = collect_candidates(client, now=NOW, lookback_hours=24, keywords={"경제": ["환율"]})

    assert [r.url.params["start"] for r in requests] == ["1", "101"]
    assert len(batch.candidates) == MAX_DISPLAY + 1
    stat = batch.stats[0]
    assert (stat.pages, stat.fetched, stat.in_window) == (2, MAX_DISPLAY + 2, MAX_DISPLAY + 1)
    assert not stat.truncated


def test_collect_reads_up_to_api_limit_by_default() -> None:
    pages: Pages = {
        ("코스피", page * MAX_DISPLAY + 1): recent_page(f"코스피{page}") for page in range(12)
    }
    client, requests = fake_client(pages)

    batch = collect_candidates(client, now=NOW, lookback_hours=24, keywords={"경제": ["코스피"]})

    assert [r.url.params["start"] for r in requests] == [str(p * 100 + 1) for p in range(10)]
    assert len(batch.candidates) == 1000
    assert batch.stats[0].truncated


def test_collect_marks_keyword_truncated_at_page_limit() -> None:
    client, requests = fake_client({("코스피", 1): recent_page("코스피")})

    batch = collect_candidates(
        client, now=NOW, lookback_hours=24, keywords={"경제": ["코스피"]}, max_pages=1
    )

    assert len(requests) == 1
    assert batch.stats[0].truncated
    assert "기사가 많아 최근 기사 일부만 본 키워드: 코스피" in summarize(batch)


def test_collect_skips_failed_keyword_and_reports_it() -> None:
    client, _ = fake_client(
        {
            ("환율", 1): 500,
            ("청약", 1): [
                article("청약 경쟁률", "https://news.example/a", NOW - timedelta(hours=3))
            ],
        }
    )

    batch = collect_candidates(
        client, now=NOW, lookback_hours=24, keywords={"경제": ["환율"], "부동산": ["청약"]}
    )

    assert [c.title for c in batch.candidates] == ["청약 경쟁률"]
    assert batch.stats[0].error == "네이버 API 오류(500): SE99 System Error"
    assert any(line.startswith("실패한 키워드: 환율") for line in summarize(batch))


def test_collect_stops_on_auth_error() -> None:
    client, requests = fake_client({("환율", 1): 401})

    with pytest.raises(NaverAuthError, match="Authentication Failed"):
        collect_candidates(
            client, now=NOW, lookback_hours=24, keywords={"경제": ["환율", "코스피"]}
        )
    assert len(requests) == 1


def test_collect_stops_when_daily_limit_exceeded() -> None:
    client, requests = fake_client({("환율", 1): 429})

    with pytest.raises(NaverQuotaError):
        collect_candidates(
            client, now=NOW, lookback_hours=24, keywords={"경제": ["환율", "코스피"]}
        )
    assert len(requests) == 1


def test_collect_fails_when_every_keyword_fails() -> None:
    client, _ = fake_client({("환율", 1): 500, ("코스피", 1): 503})

    with pytest.raises(NaverApiError):
        collect_candidates(
            client, now=NOW, lookback_hours=24, keywords={"경제": ["환율", "코스피"]}
        )


def test_save_batch_writes_readable_json(tmp_path: Path) -> None:
    client, _ = fake_client(
        {("청약", 1): [article("청약 경쟁률", "https://news.example/a", NOW - timedelta(hours=3))]}
    )
    batch = collect_candidates(client, now=NOW, lookback_hours=24, keywords={"부동산": ["청약"]})

    path = save_batch(batch, tmp_path / "news")

    assert path.name == "candidates-20261211-070000.json"
    text = path.read_text(encoding="utf-8")
    assert "청약 경쟁률" in text  # 한글이 \u 이스케이프 없이 그대로 저장된다
    assert CandidateBatch.model_validate_json(text) == batch
