"""명령줄 진입점. Mac 예약 실행은 이 명령들을 호출한다.

- collect: 1~2단계. 이슈를 골라 대본을 만들고 Notion에 `검수대기`로 등록한다. 매일 아침 1회.
- poll: 3~4단계. `제작승인` 항목을 찾아 렌더링하고 3개 플랫폼에 올린다. 5~10분마다.
- news: 1단계 중 뉴스 후보 수집만 따로 실행해 결과를 확인한다.
- issues: 1단계 중 뉴스 후보 수집과 이슈 선정까지 실행해 결과를 확인한다.
"""

import argparse
import sys
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

import anthropic

from social_links.claude import MODEL, make_client
from social_links.config import KST, OUTPUT_DIR, PROJECT_ROOT, Settings, get_settings
from social_links.issues.selection import (
    SelectionError,
    describe,
    make_lineups,
    save_selection,
    select_issues,
)
from social_links.news.candidates import CandidateBatch, collect_candidates, save_batch, summarize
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
    collected = _collect_news(get_settings())
    if collected is None:
        return 1
    batch, path = collected
    lines = ["[news] 뉴스 후보 수집 결과", *summarize(batch), f"저장 위치: {_display_path(path)}"]
    print("\n- ".join(lines))
    return 0


def run_issues(args: argparse.Namespace) -> int:
    settings = get_settings()
    if args.candidates is None:
        collected = _collect_news(settings)
        if collected is None:
            return 1
        batch, path = collected
        print(
            f"[issues] 뉴스 후보 {len(batch.candidates):,}건을 모았습니다 ({_display_path(path)}).",
            file=sys.stderr,
        )
    else:
        try:
            batch = CandidateBatch.model_validate_json(args.candidates.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"[issues] 뉴스 후보 파일을 읽지 못했습니다: {exc}", file=sys.stderr)
            return 1

    lineups = make_lineups(settings.domestic_video_count, settings.us_stock_video_count)
    print(f"[issues] Claude({MODEL})로 이슈를 고릅니다. 몇 분 걸릴 수 있습니다.", file=sys.stderr)
    try:
        selection = select_issues(make_client(settings), batch, lineups, now=datetime.now(KST))
    except anthropic.CredentialsError:
        print(
            "[issues] Claude API 로그인 정보가 없습니다. 터미널에서 `ant auth login`을 실행하거나 "
            ".env에 ANTHROPIC_API_KEY를 넣어 주세요.",
            file=sys.stderr,
        )
        return 1
    except anthropic.AuthenticationError:
        print(
            "[issues] Claude API 인증에 실패했습니다. `ant auth login`으로 다시 로그인하거나 "
            ".env의 ANTHROPIC_API_KEY를 확인해 주세요.",
            file=sys.stderr,
        )
        return 1
    except (anthropic.AnthropicError, SelectionError) as exc:
        print(f"[issues] 이슈를 고르지 못했습니다: {exc}", file=sys.stderr)
        return 1

    path = save_selection(selection, OUTPUT_DIR / "issues")
    lines = [
        *describe(selection, lineups),
        "최근 7일 주제 제외: Notion 연결 전이라 아직 확인하지 않습니다.",
        f"저장 위치: {_display_path(path)}",
    ]
    print("\n".join(lines))
    return 0


def _collect_news(settings: Settings) -> tuple[CandidateBatch, Path] | None:
    """뉴스 후보를 모아 output/news/에 저장한다. 실패하면 이유를 출력하고 None을 돌려준다."""
    if settings.naver_client_id is None or settings.naver_client_secret is None:
        print(
            "[news] 네이버 API 키가 없습니다. 네이버 클라우드 플랫폼 콘솔의 NAVER API HUB에서 "
            "Application을 등록하고(API: NAVER 검색 > 뉴스), [인증 정보]의 Client ID와 "
            "Client Secret을 .env의 NAVER_CLIENT_ID, NAVER_CLIENT_SECRET에 넣어 주세요.",
            file=sys.stderr,
        )
        return None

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
            return None
    return batch, save_batch(batch, OUTPUT_DIR / "news")


def _display_path(path: Path) -> str:
    """프로젝트 안의 파일은 프로젝트 기준 상대 경로로 보여 준다."""
    try:
        return str(path.resolve().relative_to(PROJECT_ROOT))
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

    issues = commands.add_parser(
        "issues", help="뉴스 후보에서 편성별 이슈를 Claude로 골라 output/issues/에 저장"
    )
    issues.add_argument(
        "--candidates",
        type=Path,
        metavar="파일",
        help="뉴스를 새로 모으지 않고 저장된 후보 파일(output/news/의 JSON)로 고른다",
    )
    issues.set_defaults(handler=run_issues)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.handler(args)
