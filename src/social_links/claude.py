"""Claude API 공통 설정. 이슈 선정, 팩트 확인, 대본 생성이 함께 쓴다."""

from typing import Any, Self

import anthropic
from anthropic.types.beta import BetaUsage
from pydantic import BaseModel

from social_links.config import Settings

MODEL = "claude-opus-5-5"

# 안전 정책 분류기가 요청을 거절하면 Anthropic이 권장하는 다른 모델로 서버에서 다시 실행한다.
# 요청에 fallbacks="default"와 함께 보낸다. 경제 뉴스가 거절될 일은 드물지만, 오탐 하나로
# 그날 영상이 빠지지 않게 켜 둔다.
FALLBACK_BETA = "server-side-fallback-2026-07-01"

# Claude Opus 5.5 요금 (2026-12 기준, 100만 토큰당 달러). 실행 비용을 어림하는 데만 쓴다.
# 거절되어 다른 모델이 대신 답한 경우에는 실제 요금과 조금 다를 수 있다.
PRICE_INPUT = 4.0
PRICE_OUTPUT = 20.0
PRICE_CACHE_WRITE = 5.0  # 5분 캐시에 쓰기 (입력 요금의 1.25배)
PRICE_CACHE_READ = 0.2
PRICE_WEB_SEARCH = 0.01  # 웹 검색 1회 (1,000회에 10달러). 페이지 읽기는 토큰 요금만 든다


def make_client(settings: Settings) -> anthropic.Anthropic:
    """ANTHROPIC_API_KEY가 있으면 그 키로, 없으면 `ant auth login` 로그인 정보로 접속한다.

    로그인 정보가 없으면 anthropic.CredentialsError를 낸다.
    """
    if settings.anthropic_api_key is not None:
        return anthropic.Anthropic(api_key=settings.anthropic_api_key.get_secret_value())
    return anthropic.Anthropic()


class TokenUsage(BaseModel):
    """한 단계에서 쓴 토큰과 웹 도구 횟수. 요청을 여러 번 보내면 더해 간다."""

    input_tokens: int = 0
    output_tokens: int = 0  # 생각(thinking) 토큰 포함
    cache_write_tokens: int = 0
    cache_read_tokens: int = 0
    web_searches: int = 0
    web_fetches: int = 0

    def add(self, usage: BetaUsage) -> None:
        """응답 하나의 사용량을 더한다.

        반복별 내역(iterations)이 있으면 그 합을 쓴다. 거절되어 다른 모델이 이어 답하면 위쪽
        합계에는 마지막 시도만 들어가므로, 반복별 내역이 실제 사용량에 더 가깝다.
        """
        parts = usage.iterations or [usage]
        for part in parts:
            self.input_tokens += part.input_tokens
            self.output_tokens += part.output_tokens
            self.cache_write_tokens += part.cache_creation_input_tokens or 0
            self.cache_read_tokens += part.cache_read_input_tokens or 0
        if usage.server_tool_use is not None:
            self.web_searches += usage.server_tool_use.web_search_requests or 0
            self.web_fetches += usage.server_tool_use.web_fetch_requests or 0

    def __add__(self, other: Self) -> Self:
        fields: dict[str, Any] = {
            name: getattr(self, name) + getattr(other, name) for name in type(self).model_fields
        }
        return type(self)(**fields)

    @property
    def cost_usd(self) -> float:
        """위 요금표로 어림한 비용 (달러)."""
        tokens = (
            self.input_tokens * PRICE_INPUT
            + self.output_tokens * PRICE_OUTPUT
            + self.cache_write_tokens * PRICE_CACHE_WRITE
            + self.cache_read_tokens * PRICE_CACHE_READ
        )
        return tokens / 1_000_000 + self.web_searches * PRICE_WEB_SEARCH

    def describe(self) -> str:
        """예: 입력 12,345 · 출력 2,345 토큰, 검색 2회 · 페이지 3회, 약 $0.12"""
        text = f"입력 {self.input_tokens:,} · 출력 {self.output_tokens:,} 토큰"
        if self.cache_write_tokens or self.cache_read_tokens:
            text += f" (캐시 쓰기 {self.cache_write_tokens:,} · 읽기 {self.cache_read_tokens:,})"
        if self.web_searches or self.web_fetches:
            text += f", 검색 {self.web_searches}회 · 페이지 {self.web_fetches}회"
        return f"{text}, 약 ${self.cost_usd:.2f}"
