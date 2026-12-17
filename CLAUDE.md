# social_links

매일 국내 경제·부동산 이슈 1건과 미국 주식 이슈 1건을 Claude로 골라 요약해 Notion DB에 쌓고, 운영자가 승인한 대본을 60초 이내 9:16 숏폼 영상으로 렌더링해 YouTube Shorts와 Instagram Reels에 발행하는 자동화 파이프라인. TikTok에는 당분간 운영자가 손으로 올린다.

## 문서

- 요구사항: @docs/SPEC.md
- 진행 상황: @docs/TODO.md

## 기술 스택

2026-12-11 확정. 선택 이유는 docs/SPEC.md "6. 기술 스택"에 있다.

- 언어·실행: Python 3.14 (uv로 관리), Mac에서 예약 실행
- 뉴스 후보 수집: 네이버 뉴스 검색 API (네이버 클라우드 플랫폼의 NAVER API HUB, 최근 24시간 기사)
- 이슈 선정·팩트 확인·대본 생성: Claude API (Claude Opus 5.5) + 웹 검색·페이지 읽기 도구
- 데이터·상태 관리: Notion API (승인 여부는 5~10분마다 조회)
- 음성: ElevenLabs (긴 숫자는 한글로 바꿔 보내고, 만든 음성을 Mac 음성 인식으로 받아써 숫자를 검사)
- 영상: 로컬 FFmpeg, 자막과 차트는 ASS, 배경은 카테고리별로 준비한 이미지(`assets/backgrounds/`)
- 업로드: YouTube Data API와 Instagram API를 직접 사용, TikTok은 손으로

각 단계는 명령줄에서 따로 실행할 수 있는 스크립트로 만든다. 나중에 GitHub Actions 같은 클라우드 예약 실행으로 옮기기 쉽게 하기 위해서다.

## 명령어

- 준비: `brew install uv ffmpeg-full font-pretendard` (Python 3.14는 uv가 알아서 받는다. 일반 `ffmpeg` 패키지에는 ASS 자막에 필요한 libass가 없다)
- 자막 폰트: `Pretendard ExtraBold`. FFmpeg에 `ass=자막.ass:fontsdir=$HOME/Library/Fonts`처럼 폰트 폴더를 꼭 지정한다 (지정하지 않으면 폰트를 못 찾고 오류 없이 다른 글꼴로 바뀐다)
- Claude API 로그인: `brew install anthropics/tap/ant` 후 `ant auth login` (사람 없이 도는 예약 실행에는 `.env`의 `ANTHROPIC_API_KEY`)
- 설치: `uv sync`
- 실행: `uv run social-links collect` (1~2단계: 이슈 선정 → 팩트 확인 → 대본 → Notion `검수대기` 등록. Claude API 사용료가 든다), `uv run social-links poll` (3~4단계: `제작승인` 항목을 영상으로 만들어 `output/videos/`에 저장하고 YouTube와 Instagram에 올린다. ElevenLabs 크레딧이 든다)
  - `collect --issues 파일`: 이슈를 새로 고르지 않고 저장된 선정 결과(`output/issues/`)로 이어서 만든다
  - `collect --lineup domestic` 또는 `us_stock`: 한 편성만 만든다 (예: `반려` 뒤 다시 만들 때)
  - `collect --no-notion`: Notion에 등록하지 않고 결과를 `output/items/`에만 저장한다
- 업로드만 하기: `uv run social-links upload` (4단계: 영상을 만들어 둔 `업로드중` 항목을 YouTube와 Instagram에 올린다). YouTube에 로그인한 뒤에는 `poll`과 `upload`가 실제로 영상을 올리므로 실행 전에 확인을 받는다
- YouTube 로그인: `.env`의 `YOUTUBE_CLIENT_ID`, `YOUTUBE_CLIENT_SECRET`(만드는 방법은 `.env.example`)을 채우고 `uv run social-links youtube-login`. 공개 상태는 `YOUTUBE_PRIVACY` (기본값 비공개)
- Instagram 연결: `.env`의 `INSTAGRAM_ACCESS_TOKEN` (만드는 방법은 `.env.example`). 비공개로 올릴 수 없어서 `YOUTUBE_PRIVACY`가 `public`일 때만 올린다
- Notion 등록만 다시 하기: `uv run social-links register output/items/파일` (Claude API를 다시 부르지 않는다)
- 예약 실행: `uv run social-links schedule --at 07:00` (매일 collect 실행 등록·시각 변경), `schedule --poll 10` (10분마다 poll 실행), `schedule --off` (둘 다 해제), `schedule` (상태 보기). 실행 기록은 `output/logs/collect.log`, `output/logs/poll.log`
- Notion 토큰: `.env`의 `NOTION_TOKEN` (만드는 방법은 `.env.example`)
- ElevenLabs 키: `.env`의 `ELEVENLABS_API_KEY` (Text to Speech 권한만). 음성을 바꾸려면 `ELEVENLABS_VOICE_ID`
- 뉴스 후보만 모아 보기: `uv run social-links news` (결과는 `output/news/`에 저장)
- 이슈 선정까지 해 보기: `uv run social-links issues` (뉴스를 새로 모으거나 `--candidates 파일`로 저장된 후보를 쓴다. 결과는 `output/issues/`에 저장되고 Claude API 사용료가 든다)
- 테스트: `uv run pytest`
- 포맷·린트: `uv run ruff format`, `uv run ruff check`

## 작업 방식

- docs/TODO.md의 순서대로 한 단계씩 진행한다.
- 한 단계를 마치면 docs/TODO.md에서 해당 항목을 `[x]`로 바꾼다.
- 요구사항이 모호하거나 docs/SPEC.md와 다르게 구현해야 하면 진행하기 전에 먼저 묻는다.
- 요구사항이 바뀌면 docs/SPEC.md도 함께 고친다.
- 답변과 문서는 한국어로 작성한다.

## 주의 사항

- SNS 게시나 Notion의 `제작승인` 변경처럼 실제로 발행되거나 다음 단계를 트리거하는 동작은 테스트 중이라도 실행 전에 확인을 받는다.
- 운영자가 `제작승인`하지 않은 항목은 렌더링하거나 발행하지 않는다. 운영자 검수를 건너뛰는 경로를 만들지 않는다.
- API 키 같은 비밀 값은 코드에 넣지 않고 환경 변수(`.env`)로 관리하며, `.env`는 커밋하지 않는다.
- Notion 속성 이름, `진행상태` 값과 전환 규칙은 docs/SPEC.md를 그대로 따른다.

## 코딩 규칙

- 의존성은 uv로 관리한다(`uv add`, 개발용은 `uv add --dev`). `pip`로 직접 설치하지 않는다.
- 코드는 `src/social_links/` 아래에 둔다. 새 명령은 `cli.py`에 하위 명령으로 추가한다.
- 설정과 비밀 값은 `config.py`의 `Settings`로 읽는다. 환경 변수를 추가하면 `.env.example`에도 적는다.
- 음성·이미지·영상 같은 생성물은 `output/`에 두고 커밋하지 않는다. 영상의 재료인 배경 이미지는 `assets/backgrounds/`에 두고 커밋한다.
- 작업을 마치기 전에 `uv run ruff format`, `uv run ruff check`, `uv run pytest`를 통과시킨다.
- 타입 힌트를 붙이고, 주석과 docstring은 한국어로 쓴다.
