# TODO

완료한 항목은 `[x]`로 바꿉니다. 1~3주차 일정은 기획안의 구축 로드맵을 따릅니다.

## 0단계: 기획

- [x] 기본 문서 만들기 (CLAUDE.md, docs/SPEC.md, docs/TODO.md)
- [x] 기획안(`code_artifact.md`)을 docs/SPEC.md와 docs/TODO.md에 반영
- [x] 영상 단위 결정: 하루 1편 (하루 영상 수는 설정값)
- [x] `진행상태` 값과 전환 규칙 정리
- [x] 기술 스택 확정 (Python + Mac 예약 실행) 후 CLAUDE.md에 반영
- [x] Instagram 캡션 출처 결정: 1단계에서 3줄 요약을 만들어 `캡션요약` 속성에 저장
- [x] 뉴스 수집 방식 결정: 네이버 뉴스 검색 API로 후보 수집, Claude로 선정과 팩트 확인
- [x] 수집 대상에 미국 주식 추가, 출처 표기 결정 (Notion `카테고리`에 `미국주식`, `출처표기` 속성 추가)
- [x] 편성 변경: 하루 2편 (국내 경제·부동산 1편 + 미국 주식 1편, 설정 `DOMESTIC_VIDEO_COUNT`·`US_STOCK_VIDEO_COUNT`)
- [ ] docs/SPEC.md의 나머지 "미정 사항" 결정
- [ ] 사용할 서비스의 계정과 API 키 준비 (Claude API, Notion, 네이버 클라우드 플랫폼(NAVER API HUB), ElevenLabs, YouTube(Google Cloud)·Instagram(Meta 앱)·TikTok 계정)

## 1주차: 1~2단계 (이슈 수집·대본화, Notion 적재·검수)

- [x] 프로젝트 셋업 (Python 3.14 + uv, 폴더 구조, `.env`, `.gitignore`)과 CLAUDE.md의 명령어·코딩 규칙 채우기
- [x] Notion DB `경제_부동산_쇼츠_파이프라인` 생성 (속성 8개, `진행상태` 값 7개)
- [x] 뉴스 후보 수집: 네이버 뉴스 검색 API로 경제·부동산·미국 주식 키워드 기사 수집 (최근 24시간, 중복 제거, `output/news/`에 저장)
- [x] NAVER API HUB 키를 `.env`에 넣고 `uv run social-links news`로 실제 수집 확인, 키워드 조정 (제목에 키워드가 든 기사만 후보로 남김)
- [x] Claude로 편성별 이슈 선정, `uv run social-links issues` (국내 경제·부동산 1건, 미국 주식 1건, 두 편성이 같은 사건을 다루지 않게, 보도량·영향·수치 기준, 고른 이유 기록. 최근 7일 주제 제외는 아래 Notion 연결 뒤 항목에서 채움)
- [x] Claude 웹 검색·페이지 읽기로 팩트 확인과 출처 정리, 결과 검사 (날짜 범위, 출처 2개 이상, 수치별 출처 링크)
- [x] `쇼츠대본_JSON` 스키마 정의 (장면별 나레이션, 자막, 이미지 프롬프트)
- [x] 장면별(5~6컷) 대본 JSON과 `캡션요약`(3줄), `출처표기` 생성, 규칙 검사 (제목 25자, 자막 1줄 15자, 350~450자)
- [x] Notion 통합 토큰 발급과 DB 연결 (DB가 있는 운영자 개인 워크스페이스에서 발급, 토큰은 `.env`에 저장)
- [x] 최근 7일 안에 Notion에 등록한 주제를 이슈 선정에 넘겨 같은 주제 피하기
- [x] 생성 결과를 `검수대기` 상태로 Notion DB에 자동 등록
- [x] Mac 예약 실행 등록 (매일 오전 7시, `uv run social-links schedule --at 07:00`)
- [x] 매일 아침 적재 테스트 (오전 7시 예약 실행으로 Notion에 2건이 `검수대기`로 등록되는지 확인, 2026-12-17 성공)

## 2주차: 3단계 (숏폼 영상 렌더링)

- [x] FFmpeg 설치 (`brew install ffmpeg-full`, 한글 ASS 자막을 입힌 1080×1920 MP4로 확인)
- [x] 자막용 한글 폰트 준비 (Pretendard ExtraBold, `brew install font-pretendard`, 한글 자막을 입힌 1080×1920 영상으로 확인)
- [x] `제작승인` 감지와 `렌더링중` 전환 (`uv run social-links poll`, 10분마다 실행은 `schedule --poll 10`)
- [x] `쇼츠대본_JSON` 파싱과 규칙 재검사
- [x] 한국어 음성 확정 (ElevenLabs, 시험 영상으로 확인)
- [x] TTS 음성 합성 (장면별 `.mp3` + 타임스탬프, 긴 숫자는 한글로 바꿔 보내고 받아써서 검사)
- [x] 카테고리별(경제·부동산·미국주식) 배경 이미지 준비와 Ken Burns 모션 (`assets/backgrounds/`에 6장씩)
- [x] 자막 싱크를 맞춘 1080×1920 MP4 렌더링 (FFmpeg, ASS 자막)
- [x] `영상URL` 기록과 `업로드중` 전환, 실패 시 `오류`와 에러 로그 기록 (`영상URL`은 이 Mac의 파일 주소)
- [x] 운영자가 승인한 항목 1건으로 실제 확인 (2026-12-15, 55초 영상, Notion이 `file://` 주소도 받음)
- [x] 큰 숫자·꺾은선·막대 장면과 가리지 않는 자막 위치 (`쇼츠대본_JSON` 버전 2, 차트의 수치는 확인된 사실과 대조하고 Notion 페이지에 표시)
- [ ] `poll` 예약 켜기 (아래 첫 공개 게시를 확인한 뒤. 그 전에 켜면 게시할 수 없는 영상에 크레딧을 쓴다)

## 3주차: 4단계 (SNS 멀티 업로드)

- [x] 업로드 방식 결정: YouTube·Instagram은 공식 API로 직접, TikTok은 당분간 손으로 (업로드 서비스 비교는 Notion 문서)
- [x] YouTube 업로드 (`uv run social-links upload`, `poll`도 렌더링 뒤에 올림): 제목·설명 매핑, 게시 확인, 두 번 올리지 않기, `발행완료`·`오류` 전환
- [x] YouTube 키 만들기(`.env.example` 참고)와 `uv run social-links youtube-login` (운영자, 쇼츠 전용 계정의 @데일뉴 채널)
- [x] 비공개로 1편 올려 확인 (2026-12-16, 12월 15일 시험 항목. 무료 요금제 음성이라 공개로 바꾸면 안 됨)
- [x] YouTube 로그인이 7일마다 풀리지 않게 하기 (쇼츠 전용 Google 계정의 기본 채널과 개인 모드 키)
- [x] Instagram 계정 준비 (운영자): 프로페셔널 계정으로 전환, 비즈니스 포트폴리오와 Meta 앱, 토큰 만들기 (`.env.example` 참고. Facebook 페이지는 필요 없음)
- [x] Instagram 업로드: `캡션요약`·`출처표기`·`해시태그` 캡션, AI 생성 표시, 게시 확인, 두 번 올리지 않기 (`YOUTUBE_PRIVACY=public`일 때만 올림)
- [x] Instagram에 시험 영상 1편을 올려 게시물이 모두에게 보이는지 확인 (2026-12-17, 로그인하지 않아도 보임. 확인한 뒤 지움)
- [ ] ElevenLabs 유료 요금제로 바꾸고 `output/voice/` 비우기 (무료로 만든 음성은 게시할 수 없음)
- [ ] 첫 공개 게시: `.env`의 `YOUTUBE_PRIVACY=public`, 다른 사람에게도 보이는지, 차트와 세 줄 자막이 앱 화면의 글과 버튼에 가리지 않는지 확인 (계산한 영역 안에는 들어가지만 실제 앱에서는 보지 못함)
- [ ] TikTok 계정 준비와 손으로 올리기 시작 (운영자)
- [x] 재실행할 때 만든 영상 재사용, 30분 넘게 멈춘 항목을 `오류`로 바꾸기 (이미 게시된 플랫폼은 건너뛰고, 고친 대본은 영상을 새로 만듦)
- [ ] 전체 워크플로우 무인 테스트
