"""파이프라인 설정. 환경 변수와 프로젝트 루트의 `.env` 파일에서 읽는다."""

from functools import lru_cache
from pathlib import Path
from typing import Literal, Self
from zoneinfo import ZoneInfo

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# 예약 실행처럼 다른 폴더에서 실행해도 같은 .env를 읽도록, 이 파일 위치로 프로젝트 루트를 찾는다.
# (src/social_links/config.py → 두 단계 위가 프로젝트 루트)
PROJECT_ROOT = Path(__file__).resolve().parents[2]

# 음성·이미지·영상과 단계별 중간 결과를 저장하는 폴더. 커밋하지 않는다.
OUTPUT_DIR = PROJECT_ROOT / "output"

# 수집 기간과 파일 이름의 시각은 한국 시각으로 쓴다.
KST = ZoneInfo("Asia/Seoul")

# 파이프라인 Notion DB `경제_부동산_쇼츠_파이프라인`의 데이터 소스 ID (docs/SPEC.md 5. 데이터).
# 비밀 값이 아니라서 기본값으로 두고, DB를 새로 만들면 NOTION_DATA_SOURCE_ID로 바꾼다.
NOTION_DATA_SOURCE_ID = "43390311-9f3b-81b4-a8d0-000b45941a30"

# 나레이션에 쓰는 ElevenLabs 음성 (docs/SPEC.md 9. 결정 기록). 비밀 값이 아니다.
ELEVENLABS_VOICE_ID = "zm5lnXI1GNd186rhQ5mW"


class Settings(BaseSettings):
    """환경 변수 이름은 필드 이름을 대문자로 쓴 것이다 (예: DOMESTIC_VIDEO_COUNT)."""

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        # .env.example을 복사한 뒤 `NAVER_CLIENT_ID=`처럼 비워 둔 값은 없는 것으로 본다.
        env_ignore_empty=True,
        extra="ignore",
    )

    # 하루 편성 (docs/SPEC.md "4.1 편성"). 0이면 그 편성은 만들지 않는다.
    domestic_video_count: int = Field(
        default=1, ge=0, description="하루에 만들 국내 경제·부동산 영상 수"
    )
    us_stock_video_count: int = Field(default=1, ge=0, description="하루에 만들 미국 주식 영상 수")
    news_lookback_hours: int = Field(
        default=24, ge=1, le=168, description="뉴스 후보를 모을 기간 (실행 시각 기준 최근 N시간)"
    )
    naver_client_id: str | None = Field(default=None, description="네이버 검색 API Client ID")
    naver_client_secret: SecretStr | None = Field(
        default=None, description="네이버 검색 API Client Secret"
    )
    anthropic_api_key: SecretStr | None = Field(
        default=None, description="Claude API 키. 없으면 `ant auth login` 로그인 정보를 쓴다"
    )
    notion_token: SecretStr | None = Field(
        default=None, description="Notion 내부 연결(Developer connection)의 API 토큰"
    )
    notion_data_source_id: str = Field(
        default=NOTION_DATA_SOURCE_ID, description="파이프라인 Notion DB의 데이터 소스 ID"
    )
    elevenlabs_api_key: SecretStr | None = Field(
        default=None, description="ElevenLabs API 키 (Text to Speech 권한)"
    )
    elevenlabs_voice_id: str = Field(
        default=ELEVENLABS_VOICE_ID, description="나레이션에 쓰는 ElevenLabs 음성의 Voice ID"
    )
    youtube_client_id: str | None = Field(
        default=None, description="Google Cloud OAuth 클라이언트(데스크톱 앱)의 Client ID"
    )
    youtube_client_secret: SecretStr | None = Field(
        default=None, description="같은 클라이언트의 Client secret"
    )
    youtube_refresh_token: SecretStr | None = Field(
        default=None, description="YouTube 로그인 정보. `social-links youtube-login`이 채운다"
    )
    # 올린 영상은 되돌리기 어려워서, 게시를 시작할 때 운영자가 public으로 바꾸게 한다.
    youtube_privacy: Literal["private", "unlisted", "public"] = Field(
        default="private", description="YouTube에 올릴 때의 공개 상태"
    )
    instagram_access_token: SecretStr | None = Field(
        default=None, description="Instagram에 게시할 토큰. Meta 앱에서 만든다"
    )

    @model_validator(mode="after")
    def _at_least_one_video(self) -> Self:
        if self.domestic_video_count + self.us_stock_video_count == 0:
            raise ValueError(
                "DOMESTIC_VIDEO_COUNT와 US_STOCK_VIDEO_COUNT가 모두 0입니다. 하루 1편 이상이어야 합니다."
            )
        return self


@lru_cache
def get_settings() -> Settings:
    """설정을 한 번만 읽어 재사용한다."""
    return Settings()
