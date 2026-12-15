"""Claude API 공통 설정. 이슈 선정, 팩트 확인, 대본 생성이 함께 쓴다."""

import anthropic

from social_links.config import Settings

MODEL = "claude-opus-5-5"

# 안전 정책 분류기가 요청을 거절하면 Anthropic이 권장하는 다른 모델로 서버에서 다시 실행한다.
# 요청에 fallbacks="default"와 함께 보낸다. 경제 뉴스가 거절될 일은 드물지만, 오탐 하나로
# 그날 영상이 빠지지 않게 켜 둔다.
FALLBACK_BETA = "server-side-fallback-2026-07-01"


def make_client(settings: Settings) -> anthropic.Anthropic:
    """ANTHROPIC_API_KEY가 있으면 그 키로, 없으면 `ant auth login` 로그인 정보로 접속한다.

    로그인 정보가 없으면 anthropic.CredentialsError를 낸다.
    """
    if settings.anthropic_api_key is not None:
        return anthropic.Anthropic(api_key=settings.anthropic_api_key.get_secret_value())
    return anthropic.Anthropic()
