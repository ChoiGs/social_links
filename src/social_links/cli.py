"""명령줄 진입점. Mac 예약 실행은 이 명령들을 호출한다.

- collect: 1~2단계. 이슈를 골라 팩트를 확인하고 대본을 만들어 Notion에 `검수대기`로 등록한다.
  매일 아침 1회.
- poll: 3~4단계. `제작승인` 항목을 찾아 영상을 만들고 YouTube와 Instagram에 올린다. 5~10분마다.
- upload: 4단계만 실행한다. 영상을 만들어 둔 `업로드중` 항목을 YouTube와 Instagram에 올린다.
- youtube-login: 올릴 YouTube 채널에 로그인한다. 처음 한 번, 로그인이 만료되면 다시.
- news: 1단계 중 뉴스 후보 수집만 따로 실행해 결과를 확인한다.
- issues: 1단계 중 뉴스 후보 수집과 이슈 선정까지 실행해 결과를 확인한다.
- register: 저장된 항목(output/items/)을 Notion에 등록한다. Notion 등록만 실패했을 때 쓴다.
- schedule: collect와 poll을 정해진 때에 실행하도록 Mac(launchd)에 등록하거나 해제한다.
"""

import argparse
import fcntl
import sys
import traceback
import webbrowser
from collections.abc import Callable, Sequence
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Any

import anthropic
import httpx
from dotenv import set_key

from social_links import factcheck, instagram, schedule, script, youtube
from social_links.claude import MODEL, TokenUsage, make_client
from social_links.config import KST, OUTPUT_DIR, PROJECT_ROOT, Settings, get_settings
from social_links.factcheck import FactCheckError, verify_issue
from social_links.instagram import InstagramError, publish_reel
from social_links.issues.selection import (
    LINEUP_NAMES,
    IssueSelection,
    Lineup,
    LineupKey,
    SelectionError,
    describe,
    make_lineups,
    save_selection,
    select_issues,
)
from social_links.items import (
    STATUS_APPROVED,
    STATUS_UPLOADING,
    ShortsItem,
    recent_topics,
    register,
    save_item,
)
from social_links.news.candidates import CandidateBatch, collect_candidates, save_batch, summarize
from social_links.news.keywords import CATEGORY_KEYWORDS
from social_links.news.naver import NaverApiError, NaverNewsClient
from social_links.notion import NotionClient, NotionError, NotionPage
from social_links.poll import Upload, make_video, produce, publish, stop_stuck
from social_links.script import ScriptError, write_script
from social_links.speech import SpeechError, speak
from social_links.video import VideoError
from social_links.youtube import YouTubeError, publish_short

NOTION_SETUP = (
    "Notion 토큰이 없습니다. DB가 있는 워크스페이스의 https://app.notion.com/developers/connections "
    "에서 연결을 만들고(API token), Content access에서 `경제_부동산_쇼츠_파이프라인` DB에 접근 "
    "권한을 준 뒤 토큰을 .env의 NOTION_TOKEN에 넣어 주세요. Notion 없이 결과만 보려면 "
    "--no-notion을 붙입니다."
)
YOUTUBE_SETUP = (
    "YouTube에 연결하지 않았습니다. .env.example의 YouTube 설명대로 키를 만들어 .env의 "
    "YOUTUBE_CLIENT_ID와 YOUTUBE_CLIENT_SECRET에 넣고 `uv run social-links youtube-login`을 "
    "실행해 주세요."
)


def run_collect(args: argparse.Namespace) -> int:
    settings = get_settings()
    now = datetime.now(KST)
    print(f"[collect] {now:%Y-%m-%d %H:%M} 시작", file=sys.stderr)

    selection: IssueSelection | None = None
    if args.issues is not None:
        try:
            selection = IssueSelection.model_validate_json(args.issues.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"[collect] 이슈 선정 파일을 읽지 못했습니다: {exc}", file=sys.stderr)
            return 1

    # Claude 사용료를 쓰기 전에 Notion에 접근할 수 있는지 먼저 확인한다.
    notion: NotionClient | None = None
    recent: list[str] = []
    if not args.no_notion:
        if settings.notion_token is None:
            print(f"[collect] {NOTION_SETUP}", file=sys.stderr)
            return 1
        notion = NotionClient(
            settings.notion_token.get_secret_value(), settings.notion_data_source_id
        )
        try:
            recent = recent_topics(notion, now=now)
        except NotionError as exc:
            print(f"[collect] Notion DB를 읽지 못했습니다. {exc}", file=sys.stderr)
            notion.close()
            return 1
        print(f"[collect] 최근 7일 안에 등록한 주제 {len(recent)}건을 피합니다.", file=sys.stderr)

    try:
        return _collect(args, settings, selection, notion, recent, now)
    finally:
        if notion is not None:
            notion.close()


def _collect(
    args: argparse.Namespace,
    settings: Settings,
    selection: IssueSelection | None,
    notion: NotionClient | None,
    recent: list[str],
    now: datetime,
) -> int:
    try:
        client = make_client(settings)
        if selection is None:
            selection = _select(client, settings, args.lineup, recent, now)
    except anthropic.AnthropicError as exc:
        print(f"[collect] {_claude_failure(exc)}", file=sys.stderr)
        return 1
    if selection is None:
        return 1

    issues = [i for i in selection.issues if args.lineup is None or i.lineup == args.lineup]
    if not issues:
        print("[collect] 처리할 이슈가 없습니다.", file=sys.stderr)
        return 1

    items: list[ShortsItem] = []
    for issue in issues:
        item = ShortsItem(
            created_at=datetime.now(KST),
            window_start=selection.window_start,
            window_end=selection.window_end,
            issue=issue,
        )
        print(f"\n■ {item.label}: [{issue.category}] {issue.topic}")
        try:
            _make_item(client, item)
        except anthropic.AuthenticationError as exc:
            print(f"[collect] {_claude_failure(exc)}", file=sys.stderr)
            return 1
        path = save_item(item, OUTPUT_DIR / "items")
        if item.ready and notion is not None:
            _register(notion, item)
            save_item(item, OUTPUT_DIR / "items")
        print(*_item_result(item, path), sep="\n")
        items.append(item)

    print("", *_collect_summary(selection, items, args.issues is None, notion is None), sep="\n")
    done = all(item.ready and (notion is None or item.notion_url) for item in items)
    return 0 if done else 1


def _select(
    client: anthropic.Anthropic,
    settings: Settings,
    lineup: LineupKey | None,
    recent: list[str],
    now: datetime,
) -> IssueSelection | None:
    """뉴스 후보를 모아 이슈를 고르고 저장한다. 실패하면 이유를 출력하고 None을 돌려준다."""
    collected = _collect_news(settings)
    if collected is None:
        return None
    batch, path = collected
    print(
        f"[collect] 뉴스 후보 {len(batch.candidates):,}건을 모았습니다 ({_display_path(path)}).",
        file=sys.stderr,
    )
    lineups = _lineups(settings, lineup)
    print(f"[collect] Claude({MODEL})로 이슈를 고릅니다.", file=sys.stderr)
    try:
        selection = select_issues(client, batch, lineups, now=now, recent_topics=recent)
    except SelectionError as exc:
        print(f"[collect] 이슈를 고르지 못했습니다: {exc}", file=sys.stderr)
        return None
    path = save_selection(selection, OUTPUT_DIR / "issues")
    print(*describe(selection, lineups), f"저장 위치: {_display_path(path)}", sep="\n")
    return selection


def _lineups(settings: Settings, only: LineupKey | None) -> tuple[Lineup, ...]:
    """설정의 편성. 한 편성만 만들면 다른 편성은 0편으로 둔다."""
    domestic, us_stock = settings.domestic_video_count, settings.us_stock_video_count
    if only == "domestic":
        return make_lineups(max(domestic, 1), 0)
    if only == "us_stock":
        return make_lineups(0, max(us_stock, 1))
    return make_lineups(domestic, us_stock)


def _make_item(client: anthropic.Anthropic, item: ShortsItem) -> None:
    """팩트를 확인하고 대본을 쓴다. 실패한 이유는 item.errors에 담는다.

    Claude 인증 실패는 다른 이슈도 똑같이 실패하므로 anthropic.AuthenticationError를 그대로 낸다.
    """
    print("[collect] 팩트 확인 중 (웹 검색·페이지 읽기, 몇 분 걸릴 수 있습니다)", file=sys.stderr)
    try:
        item.fact_check = verify_issue(
            client,
            item.issue,
            window_start=item.window_start,
            window_end=item.window_end,
            now=item.created_at,
        )
    except anthropic.AuthenticationError:
        raise
    except (FactCheckError, anthropic.APIError) as exc:
        item.errors.append(f"팩트 확인을 마치지 못했습니다: {exc}")
        return
    print(*factcheck.describe(item.fact_check), sep="\n")
    if item.fact_check.errors:
        item.errors += item.fact_check.errors
        return

    print("[collect] 대본 쓰는 중", file=sys.stderr)
    try:
        item.script = write_script(client, item.issue, item.fact_check, now=item.created_at)
    except anthropic.AuthenticationError:
        raise
    except (ScriptError, anthropic.APIError) as exc:
        item.errors.append(f"대본을 만들지 못했습니다: {exc}")
        return
    print(*script.describe(item.script), sep="\n")


def _register(notion: NotionClient, item: ShortsItem) -> None:
    """항목을 Notion에 `검수대기`로 등록하고 결과를 item에 적는다."""
    try:
        page = register(notion, item)
    except NotionError as exc:
        item.notion_error = str(exc)
    else:
        item.notion_url, item.notion_error = page.url, None


def _item_result(item: ShortsItem, path: Path) -> list[str]:
    lines = [f"결과 저장: {_display_path(path)}"]
    if item.notion_url:
        lines.append(f"Notion 등록(검수대기): {item.notion_url}")
    if item.notion_error:
        lines.append(
            f"Notion 등록 실패: {item.notion_error} "
            f"(`social-links register {_display_path(path)}`로 다시 등록할 수 있습니다)"
        )
    lines += [f"등록 안 함: {error}" for error in item.errors]
    return lines


def _collect_summary(
    selection: IssueSelection, items: Sequence[ShortsItem], selected_now: bool, no_notion: bool
) -> list[str]:
    usage = sum((item.usage for item in items), TokenUsage())
    if selected_now:
        usage += TokenUsage(
            input_tokens=selection.input_tokens, output_tokens=selection.output_tokens
        )
    registered = sum(1 for item in items if item.notion_url)
    ready = sum(1 for item in items if item.ready)
    target = "Notion 없이 결과만 저장" if no_notion else f"Notion 등록 {registered}건"
    return [
        f"[collect] 끝: 이슈 {len(items)}건 중 대본 {ready}건, {target}",
        f"[collect] Claude 사용량 합계: {usage.describe()}",
    ]


def _claude_failure(exc: anthropic.AnthropicError) -> str:
    if isinstance(exc, anthropic.CredentialsError):
        return (
            "Claude API 로그인 정보가 없습니다. 터미널에서 `ant auth login`을 실행하거나 "
            ".env에 ANTHROPIC_API_KEY를 넣어 주세요."
        )
    if isinstance(exc, anthropic.AuthenticationError):
        return (
            "Claude API 인증에 실패했습니다. `ant auth login`으로 다시 로그인하거나 "
            ".env의 ANTHROPIC_API_KEY를 확인해 주세요."
        )
    return f"Claude API 호출이 실패했습니다: {exc}"


def run_poll(args: argparse.Namespace) -> int:
    settings = get_settings()
    if settings.notion_token is None:
        print(f"[poll] {NOTION_SETUP}", file=sys.stderr)
        return 1
    if settings.elevenlabs_api_key is None:
        print(
            "[poll] ElevenLabs API 키가 없습니다. 키를 만들어(Text to Speech 권한) .env의 "
            "ELEVENLABS_API_KEY에 넣어 주세요.",
            file=sys.stderr,
        )
        return 1
    with (
        NotionClient(
            settings.notion_token.get_secret_value(), settings.notion_data_source_id
        ) as notion,
        httpx.Client(timeout=120) as http,
    ):
        key, voice_id = settings.elevenlabs_api_key.get_secret_value(), settings.elevenlabs_voice_id
        make = partial(make_video, speak=partial(speak, http, key, voice_id), voice_id=voice_id)

        def render(page: NotionPage) -> str:
            video = produce(notion, page.id, make)
            if video is None:
                return "승인이 취소됐습니다"
            return f"영상을 준비했습니다: {_display_path(video)}"

        done = _for_each(notion, STATUS_APPROVED, "poll", render)
        if _youtube_keys(settings) is None:
            print("[poll] YouTube에 연결하지 않아 올리지 않습니다.")
        else:
            done = _upload(settings, notion, http) and done
        # 이어서 올릴 수 있는 항목은 올린 뒤에 봐야, 정말 멈춘 항목만 남는다.
        done = _stop_stuck(notion) and done
    return 0 if done else 1


def _stop_stuck(notion: NotionClient) -> bool:
    """멈춘 항목을 `오류`로 바꾸고 알린다. 하나도 없으면 True."""
    try:
        titles = stop_stuck(notion)
    except NotionError as exc:
        print(f"[poll] {exc}", file=sys.stderr)
        return False
    for title in titles:
        print(f"[poll] 30분 넘게 멈춰 있어 `오류`로 바꿨습니다: {title}", file=sys.stderr)
    return not titles


def run_upload(args: argparse.Namespace) -> int:
    settings = get_settings()
    if settings.notion_token is None:
        print(f"[upload] {NOTION_SETUP}", file=sys.stderr)
        return 1
    if _youtube_keys(settings) is None:
        print(f"[upload] {YOUTUBE_SETUP}", file=sys.stderr)
        return 1
    with (
        NotionClient(
            settings.notion_token.get_secret_value(), settings.notion_data_source_id
        ) as notion,
        httpx.Client(timeout=120) as http,
    ):
        return 0 if _upload(settings, notion, http) else 1


def _upload(settings: Settings, notion: NotionClient, http: httpx.Client) -> bool:
    """`업로드중` 항목을 연결한 플랫폼에 올린다. 모두 성공하면 True."""
    folder = OUTPUT_DIR / "uploads"
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / "lock").open("w") as lock:
        # 예약 실행과 손으로 실행한 명령이 겹쳐도 같은 영상을 두 번 올리지 않게 차례로 실행한다.
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            uploads = _connect(settings, http)
        except (YouTubeError, InstagramError) as exc:
            # 로그인 문제는 항목 탓이 아니라서 `업로드중`으로 두고, 다음 실행 때 이어서 올린다.
            print(f"[upload] {exc}", file=sys.stderr)
            return False

        def send(page: NotionPage) -> str:
            posted = publish(notion, page.id, uploads)
            return f"올렸습니다: {posted}" if posted else "`업로드중`이 아니게 되어 건너뜁니다"

        return _for_each(notion, STATUS_UPLOADING, "upload", send)


def _connect(settings: Settings, http: httpx.Client) -> list[Upload]:
    """로그인을 확인하고 플랫폼마다 영상을 올리는 함수를 돌려준다."""
    keys, privacy = _youtube_keys(settings), settings.youtube_privacy
    assert keys is not None
    token = youtube.access_token(http, *keys)
    uploads: list[Upload] = [partial(publish_short, http=http, token=token, privacy=privacy)]
    if privacy != "public":  # Instagram에는 비공개로 올리는 기능이 없다
        print("[upload] YOUTUBE_PRIVACY가 public이 아니라서 YouTube에만 올립니다.")
        return uploads
    if settings.instagram_access_token is None:
        print("[upload] .env에 INSTAGRAM_ACCESS_TOKEN이 없어 YouTube에만 올립니다.")
        return uploads
    token = settings.instagram_access_token.get_secret_value()
    account = instagram.account_id(http, token)
    return [*uploads, partial(publish_reel, http=http, token=token, account=account)]


def _for_each(
    notion: NotionClient, status: str, command: str, work: Callable[[NotionPage], str]
) -> bool:
    """진행상태가 status인 항목마다 work를 실행하고 결과를 출력한다. 모두 성공하면 True.

    한 항목이 실패해도 나머지를 계속한다.
    """
    try:
        pages = notion.pages_with_status(status)
    except NotionError as exc:
        print(f"[{command}] {exc}", file=sys.stderr)
        return False
    print(f"[{command}] {datetime.now(KST):%Y-%m-%d %H:%M} {status} {len(pages)}건")
    failed = 0
    for page in pages:
        try:
            result = work(page)
        except Exception as exc:
            expected = SpeechError | VideoError | ScriptError | YouTubeError | InstagramError
            if not isinstance(exc, expected):
                traceback.print_exc()
            print(f"[{command}] 실패: {page.title}: {exc}", file=sys.stderr)
            failed += 1
            continue
        print(f"[{command}] {page.title}: {result}")
    return not failed


def _youtube_keys(settings: Settings) -> tuple[str, str, str] | None:
    """Client ID, Client secret, 로그인 정보. 하나라도 없으면 None."""
    client_id, secret = settings.youtube_client_id, settings.youtube_client_secret
    refresh_token = settings.youtube_refresh_token
    if client_id is None or secret is None or refresh_token is None:
        return None
    return client_id, secret.get_secret_value(), refresh_token.get_secret_value()


def run_youtube_login(args: argparse.Namespace) -> int:
    settings = get_settings()
    client_id, secret = settings.youtube_client_id, settings.youtube_client_secret
    if client_id is None or secret is None:
        print(f"[youtube-login] {YOUTUBE_SETUP}", file=sys.stderr)
        return 1

    def open_browser(url: str) -> None:
        print(
            "[youtube-login] 브라우저에서 채널을 가진 Google 계정으로 로그인하고 권한 두 가지를 "
            f"허용해 주세요. 브라우저가 열리지 않으면 이 Mac의 브라우저에서 이 주소를 여세요:\n{url}",
            flush=True,
        )
        webbrowser.open(url)

    with httpx.Client(timeout=30) as http:
        try:
            tokens = youtube.login(http, client_id, secret.get_secret_value(), open_browser)
            channel = youtube.channel_name(http, tokens["access_token"])
        except YouTubeError as exc:
            print(f"[youtube-login] {exc}", file=sys.stderr)
            return 1
    set_key(PROJECT_ROOT / ".env", "YOUTUBE_REFRESH_TOKEN", tokens["refresh_token"])
    privacy = youtube.PRIVACY_NAMES[settings.youtube_privacy]
    print(
        f"[youtube-login] '{channel}' 채널에 연결했습니다. 로그인 정보는 .env에 저장했습니다.\n"
        f"[youtube-login] 지금은 영상을 '{privacy}' 상태로 올립니다 (.env의 YOUTUBE_PRIVACY)."
    )
    return 0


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
    now = datetime.now(KST)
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

    recent, recent_note = _recent_topics_for_issues(settings, now)
    lineups = make_lineups(settings.domestic_video_count, settings.us_stock_video_count)
    print(f"[issues] Claude({MODEL})로 이슈를 고릅니다. 몇 분 걸릴 수 있습니다.", file=sys.stderr)
    try:
        selection = select_issues(
            make_client(settings), batch, lineups, now=now, recent_topics=recent
        )
    except anthropic.AnthropicError as exc:
        print(f"[issues] {_claude_failure(exc)}", file=sys.stderr)
        return 1
    except SelectionError as exc:
        print(f"[issues] 이슈를 고르지 못했습니다: {exc}", file=sys.stderr)
        return 1

    path = save_selection(selection, OUTPUT_DIR / "issues")
    print(*describe(selection, lineups), recent_note, f"저장 위치: {_display_path(path)}", sep="\n")
    return 0


def _recent_topics_for_issues(settings: Settings, now: datetime) -> tuple[list[str], str]:
    """issues 명령은 결과를 보기 위한 것이라 Notion을 못 읽어도 멈추지 않고 이유만 알린다."""
    if settings.notion_token is None:
        return [], "최근 7일 주제: NOTION_TOKEN이 없어 확인하지 않았습니다."
    with NotionClient(
        settings.notion_token.get_secret_value(), settings.notion_data_source_id
    ) as notion:
        try:
            recent = recent_topics(notion, now=now)
        except NotionError as exc:
            return [], f"최근 7일 주제: Notion을 읽지 못해 확인하지 않았습니다. {exc}"
    return recent, f"최근 7일 주제: Notion에 등록된 {len(recent)}건을 피했습니다."


def run_register(args: argparse.Namespace) -> int:
    settings = get_settings()
    if settings.notion_token is None:
        print(f"[register] {NOTION_SETUP}", file=sys.stderr)
        return 1
    failed = 0
    with NotionClient(
        settings.notion_token.get_secret_value(), settings.notion_data_source_id
    ) as notion:
        for path in args.items:
            try:
                item = ShortsItem.model_validate_json(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                print(f"[register] 항목 파일을 읽지 못했습니다: {path}: {exc}", file=sys.stderr)
                failed += 1
                continue
            if item.notion_url:
                print(f"[register] 이미 등록한 항목입니다: {item.notion_url}")
                continue
            if not item.ready:
                print(f"[register] 등록할 수 없는 항목입니다: {'; '.join(item.errors)}")
                failed += 1
                continue
            _register(notion, item)
            path.write_text(item.model_dump_json(indent=2), encoding="utf-8")
            if item.notion_error:
                print(f"[register] Notion 등록 실패: {item.notion_error}", file=sys.stderr)
                failed += 1
            else:
                print(f"[register] {item.label} Notion 등록(검수대기): {item.notion_url}")
    return 1 if failed else 0


def run_schedule(args: argparse.Namespace) -> int:
    try:
        if args.off:
            removed = [
                command
                for command in schedule.COMMANDS
                if schedule.uninstall(path=schedule.agent_path(command))
            ]
            print(
                f"[schedule] 예약 실행을 해제했습니다: {', '.join(removed)}"
                if removed
                else "[schedule] 등록된 예약 실행이 없습니다."
            )
            return 0
        if args.at is not None:
            hour, minute = schedule.parse_time(args.at)
            _install("collect", {"StartCalendarInterval": {"Hour": hour, "Minute": minute}})
        if args.poll is not None:
            _install("poll", {"StartInterval": args.poll * 60})
    except (ValueError, schedule.ScheduleError) as exc:
        print(f"[schedule] {exc}", file=sys.stderr)
        return 1

    for command, example in (("collect", "--at 07:00"), ("poll", "--poll 10")):
        state = schedule.status(path=schedule.agent_path(command))
        if not state.installed:
            print(f"[schedule] {command}: 등록 안 됨 (`schedule {example}`처럼 등록합니다)")
            continue
        loaded = "켜짐" if state.loaded else "꺼짐 (launchd에 올라가 있지 않음)"
        last = state.last_exit if state.last_exit is not None else "아직 실행 전"
        print(
            f"[schedule] {command}: {state.when} 실행 · {loaded} · 마지막 종료 코드: {last} · "
            f"실행 기록: {_display_path(_log_path(command))}"
        )
    return 0


def _install(command: str, timing: dict[str, Any]) -> None:
    agent = schedule.build_agent(
        command,
        timing,
        uv=schedule.find_uv(),
        project_root=PROJECT_ROOT,
        log_path=_log_path(command),
        home=Path.home(),
    )
    schedule.install(agent, path=schedule.agent_path(command))


def _log_path(command: str) -> Path:
    return OUTPUT_DIR / "logs" / f"{command}.log"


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
        "collect", help="1~2단계: 이슈 선정, 팩트 확인, 대본 생성, Notion 등록 (매일 아침 1회)"
    )
    collect.add_argument(
        "--issues",
        type=Path,
        metavar="파일",
        help="이슈를 새로 고르지 않고 저장된 선정 결과(output/issues/의 JSON)로 이어서 만든다",
    )
    collect.add_argument(
        "--lineup",
        choices=list(LINEUP_NAMES),
        help="이 편성만 만든다 (domestic: 국내 경제·부동산, us_stock: 미국 주식)",
    )
    collect.add_argument(
        "--no-notion",
        action="store_true",
        help="Notion에 등록하지 않고 결과를 output/items/에만 저장한다",
    )
    collect.set_defaults(handler=run_collect)

    poll = commands.add_parser(
        "poll", help="3~4단계: 제작승인 항목을 영상으로 만들어 올린다 (5~10분마다)"
    )
    poll.set_defaults(handler=run_poll)

    upload = commands.add_parser(
        "upload", help="4단계: 영상을 만들어 둔 업로드중 항목을 YouTube와 Instagram에 올린다"
    )
    upload.set_defaults(handler=run_upload)

    youtube_login = commands.add_parser(
        "youtube-login", help="올릴 YouTube 채널에 로그인하고 로그인 정보를 .env에 저장한다"
    )
    youtube_login.set_defaults(handler=run_youtube_login)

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

    register_items = commands.add_parser(
        "register",
        help="저장된 항목(output/items/의 JSON)을 Notion에 검수대기로 등록 (Claude 사용료 없음)",
    )
    register_items.add_argument("items", type=Path, nargs="+", metavar="파일")
    register_items.set_defaults(handler=run_register)

    plan = commands.add_parser(
        "schedule", help="collect와 poll을 정해진 때에 실행하도록 Mac(launchd)에 등록·해제·확인"
    )
    when = plan.add_mutually_exclusive_group()
    when.add_argument("--at", metavar="HH:MM", help="collect를 매일 이 시각에 실행한다 (예: 07:00)")
    when.add_argument(
        "--poll",
        type=int,
        choices=range(5, 11),
        metavar="분",
        help="poll을 몇 분마다 실행한다 (5~10). 승인한 항목을 영상으로 만들어 올리기 시작한다",
    )
    when.add_argument("--off", action="store_true", help="두 예약 실행을 모두 해제한다")
    plan.set_defaults(handler=run_schedule)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.handler(args)
