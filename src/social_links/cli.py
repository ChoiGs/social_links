"""명령줄 진입점. Mac 예약 실행은 이 명령들을 호출한다.

- collect: 1~2단계. 이슈를 골라 대본을 만들고 Notion에 `검수대기`로 등록한다. 매일 아침 1회.
- poll: 3~4단계. `제작승인` 항목을 찾아 렌더링하고 3개 플랫폼에 올린다. 5~10분마다.
- news: 1단계 중 뉴스 후보 수집만 따로 실행해 결과를 확인한다.
"""

import argparse
import sys
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

from social_links.config import KST, OUTPUT_DIR, PROJECT_ROOT, get_settings
from social_links.news.candidates import collect_candidates, save_batch, summarize
from social_links.news.keywords import CATEGORY_KEYWORDS
from social_links.news.naver import NaverApiError, NaverNewsClient


def run_collect(args: argparse.Namespace) -> int:
    settings = get_settings()
    print(
        f"[collect] 국내 경제·부동산 {settings.domestic_video_count}편, "
        f"미국 주식 {settings.us_stock_video_count}편. 아직 구현 전입니다 (docs/TODO.md 1주차).",
        file=sys.stderr,
    )
    return 1


def run_poll(args: argparse.Namespace) -> int:
    print("[poll] 아직 구현 전입니다 (docs/TODO.md 2~3주차).", file=sys.stderr)
    return 1


def run_news(args: argparse.Namespace) -> int:
    settings = get_settings()
    if settings.naver_client_id is None or settings.naver_client_secret is None:
        print(
            "[news] 네이버 API 키가 없습니다. 네이버 클라우드 플랫폼 콘솔의 NAVER API HUB에서 "
            "Application을 등록하고(API: NAVER 검색 > 뉴스), [인증 정보]의 Client ID와 "
            "Client Secret을 .env의 NAVER_CLIENT_ID, NAVER_CLIENT_SECRET에 넣어 주세요.",
            file=sys.stderr,
        )
        return 1

    keyword_count = sum(len(words) for words in CATEGORY_KEYWORDS.values())
    print(
        f"[news] 키워드 {keyword_count}개로 최근 {settings.news_lookback_hours}시간 기사를 모읍니다.",
        file=sys.stderr,
    )
    with NaverNewsClient(
        settings.naver_client_id, settings.naver_client_secret.get_secret_value()
    ) as client:
        try:
            batch = collect_candidates(
                client, now=datetime.now(KST), lookback_hours=settings.news_lookback_hours
            )
        except NaverApiError as exc:
            print(f"[news] {exc}", file=sys.stderr)
            return 1

    path = save_batch(batch, OUTPUT_DIR / "news")
    lines = ["[news] 뉴스 후보 수집 결과", *summarize(batch), f"저장 위치: {_display_path(path)}"]
    print("\n- ".join(lines))
    return 0


def _display_path(path: Path) -> str:
    """프로젝트 안의 파일은 프로젝트 기준 상대 경로로 보여 준다."""
    try:
        return str(path.relative_to(PROJECT_ROOT))
    except ValueError:
        return str(path)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="social-links",
        description="경제·부동산·미국 주식 이슈를 숏폼 영상으로 만들어 SNS에 발행하는 파이프라인",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    collect = commands.add_parser(
        "collect", help="1~2단계: 이슈 선정, 대본 생성, Notion 등록 (매일 아침 1회)"
    )
    collect.set_defaults(handler=run_collect)

    poll = commands.add_parser("poll", help="3~4단계: 제작승인 항목 렌더링과 업로드 (5~10분마다)")
    poll.set_defaults(handler=run_poll)

    news = commands.add_parser(
        "news", help="뉴스 후보만 모아 output/news/에 저장 (네이버 뉴스 검색 API)"
    )
    news.set_defaults(handler=run_news)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.handler(args)
