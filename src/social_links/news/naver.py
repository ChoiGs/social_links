"""네이버 뉴스 검색 API 클라이언트 (NAVER API HUB).

네이버 검색 API는 네이버 개발자센터에서 네이버 클라우드 플랫폼의 NAVER API HUB로 옮겨졌다.
콘솔의 NAVER API HUB에서 Application을 등록하고(API: NAVER 검색 > 뉴스) 받은
Client ID와 Client Secret을 요청 헤더에 넣는다. 하루 호출 한도는 25,000회다.

- API 문서: https://api.ncloud-docs.com/docs/naver-api-hub-search-news
- 공통 헤더·상태 코드: https://api.ncloud-docs.com/docs/naver-api-hub-overview
"""

import time
from datetime import datetime
from email.utils import parsedate_to_datetime
from types import TracebackType
from typing import Literal, Self

import httpx
from pydantic import BaseModel, Field, field_validator

API_URL = "https://naverapihub.apigw.ntruss.com/search/v1/news"
MAX_DISPLAY = 100  # 한 번에 받을 수 있는 결과 수의 최댓값
MAX_START = 1000  # 검색 시작 위치의 최댓값


class NaverApiError(RuntimeError):
    """네이버 API 호출이 실패했다."""


class NaverFatalError(NaverApiError):
    """다시 시도해도 같은 결과가 나오는 실패. 수집을 바로 멈춘다."""


class NaverAuthError(NaverFatalError):
    """인증에 실패했다 (401). 키나 Application 설정을 고쳐야 한다."""


class NaverQuotaError(NaverFatalError):
    """하루 호출 한도를 넘었다 (429). 한국 시각 자정에 초기화된다."""


class NaverNewsItem(BaseModel):
    """API가 돌려준 기사 한 건. 제목과 요약에는 검색어를 감싼 <b> 태그가 섞여 있다."""

    title: str
    originallink: str = ""  # 기사 원문 주소
    link: str  # 네이버 뉴스 주소. 네이버에 없는 기사면 원문 주소
    description: str = ""
    pub_date: datetime = Field(alias="pubDate")  # 기사가 네이버에 제공된 시각

    @field_validator("pub_date", mode="before")
    @classmethod
    def _parse_rfc822(cls, value: object) -> object:
        """'Thu, 11 Jun 2026 18:34:00 +0900' 형식의 시각을 datetime으로 바꾼다."""
        if isinstance(value, str):
            return parsedate_to_datetime(value)
        return value


class NaverNewsClient:
    """뉴스 검색 API를 부른다. 너무 빠르게 부르지 않도록 요청 사이에 간격을 둔다."""

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        *,
        http: httpx.Client | None = None,
        min_interval: float = 0.12,
    ) -> None:
        self._http = http or httpx.Client(timeout=10.0)
        self._headers = {
            "X-NCP-APIGW-API-KEY-ID": client_id,
            "X-NCP-APIGW-API-KEY": client_secret,
        }
        self._min_interval = min_interval
        self._last_request: float | None = None

    def search(
        self,
        query: str,
        *,
        start: int = 1,
        display: int = MAX_DISPLAY,
        sort: Literal["date", "sim"] = "date",
    ) -> list[NaverNewsItem]:
        """검색어로 기사를 찾는다. sort="date"면 최신 기사부터 돌려준다."""
        self._wait_turn()
        response = self._http.get(
            API_URL,
            params={
                "query": query,
                "start": start,
                "display": display,
                "sort": sort,
                "format": "json",
            },
            headers=self._headers,
        )
        if response.status_code == 401:
            raise NaverAuthError(
                f"네이버 API 인증 실패(401): {_error_detail(response)}. Client ID와 Secret이 "
                "맞는지, NAVER API HUB의 Application에 'NAVER 검색 > 뉴스' API가 있는지 확인하세요."
            )
        if response.status_code == 429:
            raise NaverQuotaError(
                "네이버 API 하루 호출 한도(25,000건)를 넘었습니다. 한국 시각 자정에 초기화됩니다."
            )
        if response.status_code != 200:
            raise NaverApiError(
                f"네이버 API 오류({response.status_code}): {_error_detail(response)}"
            )
        return [NaverNewsItem.model_validate(item) for item in response.json().get("items", [])]

    def _wait_turn(self) -> None:
        if self._last_request is not None:
            elapsed = time.monotonic() - self._last_request
            if elapsed < self._min_interval:
                time.sleep(self._min_interval - elapsed)
        self._last_request = time.monotonic()

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()


def _error_detail(response: httpx.Response) -> str:
    """오류 응답 본문에서 사람이 읽을 메시지를 꺼낸다.

    게이트웨이 오류는 {"error": {"errorCode", "message", "details"}},
    검색 API 오류는 {"errorCode", "errorMessage"} 형식이다.
    """
    try:
        body = response.json()
    except ValueError:
        return response.text[:200]
    if not isinstance(body, dict):
        return response.text[:200]
    error = body.get("error")
    if isinstance(error, dict):
        parts = (error.get("errorCode"), error.get("message"), error.get("details"))
        return " ".join(str(part) for part in parts if part)
    if "errorMessage" in body:
        return f"{body.get('errorCode', '')} {body['errorMessage']}".strip()
    return response.text[:200]
