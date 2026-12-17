"""YouTube 업로드: 영상을 채널에 올리고, 요청한 공개 상태로 게시됐는지 확인한다 (docs/SPEC.md 4.4).

로그인은 `social-links youtube-login`으로 한 번만 하고, 받은 refresh token을 .env에 둔다.
같은 영상을 두 번 올리지 않도록 업로드를 시작한 주소와 올린 영상의 ID를 output/uploads/에 남긴다.
결과를 듣지 못한 업로드가 있으면 그것부터 확인하고, 확인할 수 없으면 새로 올리지 않고 멈춘다.
"""

import hashlib
import json
import secrets
import time
from base64 import urlsafe_b64encode
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit

import httpx

from social_links.config import OUTPUT_DIR
from social_links.notion import NotionPage

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
API_URL = "https://www.googleapis.com/youtube/v3"
UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"
# 올리기와 읽기만 허락받는다. 올린 영상을 고치거나 지우는 권한은 필요 없다.
SCOPES = (
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
)
LOGIN_SECONDS = 600  # 다른 컴퓨터에서 로그인하고 주소를 옮겨 오는 시간까지 기다린다
NEWS_CATEGORY = "25"  # YouTube의 뉴스/정치 카테고리
PRIVACY_NAMES = {"public": "공개", "unlisted": "일부 공개", "private": "비공개"}
# 영상 처리가 끝났는지 10초마다, 10분까지 확인한다.
CHECK_SECONDS = 10
CHECKS = 60


class YouTubeError(RuntimeError):
    """YouTube에 로그인하거나 영상을 올리지 못했다."""


def login(
    http: httpx.Client, client_id: str, client_secret: str, open_browser: Callable[[str], object]
) -> dict[str, Any]:
    """브라우저에서 동의를 받아 access_token과 refresh_token을 돌려준다.

    동의 결과는 이 컴퓨터에서만 접속할 수 있는 임시 주소로 받는다.
    """
    state, verifier = secrets.token_urlsafe(16), secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode()).digest()
    answer: dict[str, str] = {}

    class Callback(BaseHTTPRequestHandler):
        timeout = 5  # 브라우저가 미리 열어 두기만 한 연결에 붙들리지 않게 한다

        def do_GET(self) -> None:
            query = dict(parse_qsl(urlsplit(self.path).query))
            if query.get("state") == state:  # 우리가 연 동의 화면에서 온 답만 받는다
                answer.update(query)
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write("이 창을 닫고 터미널에서 결과를 확인해 주세요.".encode())

        def log_message(self, format: str, *args: Any) -> None:
            pass  # 주소에 인증 코드가 들어 있어 출력하지 않는다

    with HTTPServer(("127.0.0.1", 0), Callback) as server:
        redirect_uri = f"http://127.0.0.1:{server.server_port}"
        query = {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": " ".join(SCOPES),
            "state": state,
            "code_challenge": urlsafe_b64encode(digest).decode().rstrip("="),
            "code_challenge_method": "S256",
            # 계정이 여러 개여도 채널을 가진 계정을 고를 수 있게, 늘 계정 선택 화면을 띄운다.
            "prompt": "select_account consent",
        }
        open_browser(f"{AUTH_URL}?{urlencode(query)}")
        server.timeout = 5
        deadline = time.monotonic() + LOGIN_SECONDS
        while not answer and time.monotonic() < deadline:
            server.handle_request()
    if "code" not in answer:
        raise YouTubeError(
            f"로그인을 마치지 못했습니다: {answer.get('error', '시간이 지났습니다')}"
        )
    tokens = _tokens(
        http,
        client_id=client_id,
        client_secret=client_secret,
        code=answer["code"],
        code_verifier=verifier,
        grant_type="authorization_code",
        redirect_uri=redirect_uri,
    )
    if not set(SCOPES) <= set(tokens.get("scope", "").split()):
        raise YouTubeError("동의 화면에서 YouTube 권한 두 가지를 모두 허용해 주세요.")
    return tokens


def access_token(http: httpx.Client, client_id: str, client_secret: str, refresh_token: str) -> str:
    """저장해 둔 로그인 정보로 한 시간 동안 쓸 토큰을 받는다."""
    return _tokens(
        http,
        client_id=client_id,
        client_secret=client_secret,
        refresh_token=refresh_token,
        grant_type="refresh_token",
    )["access_token"]


def channel_name(http: httpx.Client, token: str) -> str:
    """로그인한 채널의 이름. 엉뚱한 채널에 연결하지 않았는지 확인할 때 쓴다."""
    channels = _get(http, token, "channels", part="snippet", mine="true").get("items")
    if not channels:
        raise YouTubeError("이 Google 계정에는 YouTube 채널이 없습니다. 채널부터 만들어 주세요.")
    return channels[0]["snippet"]["title"]


def publish_short(
    page: NotionPage, video: Path, *, http: httpx.Client, token: str, privacy: str
) -> tuple[str, str]:
    """영상을 올리고 게시를 확인한 뒤 (이름, 주소)를 돌려준다. 이미 올린 항목은 확인만 한다."""
    record = OUTPUT_DIR / "uploads" / f"{page.id}-youtube.json"
    video_id = upload(http, token, video, video_details(page, privacy), record)
    _wait_until_processed(http, token, video_id, privacy, record)
    return f"YouTube({PRIVACY_NAMES[privacy]})", f"https://www.youtube.com/shorts/{video_id}"


def video_details(page: NotionPage, privacy: str) -> dict[str, Any]:
    """영상과 함께 보낼 제목, 설명, 공개 상태 (docs/SPEC.md 4.4)."""
    source, hashtags = page.values.get("출처표기", ""), page.values.get("해시태그", "")
    return {
        "snippet": {
            "title": page.title,
            "description": f"{source}\n\n{hashtags} #Shorts".strip(),
            "categoryId": NEWS_CATEGORY,
        },
        # 합성 음성이 실제처럼 들려 AI 생성 표시를 켠다 (docs/SPEC.md 9. 결정 기록 2026-12-17).
        "status": {
            "privacyStatus": privacy,
            "selfDeclaredMadeForKids": False,
            "containsSyntheticMedia": True,
        },
    }


def upload(
    http: httpx.Client, token: str, video: Path, details: dict[str, Any], record: Path
) -> str:
    """영상을 올리고 ID를 돌려준다. record에 이미 올린 기록이 있으면 올리지 않는다."""
    saved = json.loads(record.read_text(encoding="utf-8")) if record.exists() else {}
    if "id" in saved:
        return saved["id"]
    headers = {"Authorization": f"Bearer {token}"}
    content = video.read_bytes()
    video_id = _finished(http, headers, saved, record) if saved else None
    for wait in (2, 8, 30):
        if video_id:
            break
        saved = {"session": _start(http, headers, details, len(content)), "size": len(content)}
        # 보내다 끊겨도 올라갔는지 확인할 수 있게, 보내기 전에 남긴다.
        record.write_text(json.dumps(saved), encoding="utf-8")
        video_id = _send(http, headers, saved["session"], content, record)
        if video_id is None:
            time.sleep(wait)
            video_id = _finished(http, headers, saved, record)
    if video_id is None:
        raise YouTubeError(
            "영상을 세 번 보냈지만 끝까지 가지 않았습니다. 인터넷 연결을 확인해 주세요."
        )
    record.write_text(json.dumps({"id": video_id}), encoding="utf-8")
    return video_id


def _start(http: httpx.Client, headers: dict[str, str], details: dict[str, Any], size: int) -> str:
    """제목과 설명을 보내고, 파일을 보낼 주소를 받는다. 아직 영상이 만들어지지는 않는다."""
    file_headers = {"X-Upload-Content-Length": str(size), "X-Upload-Content-Type": "video/mp4"}
    response = _request(
        http,
        "POST",
        UPLOAD_URL,
        params={"uploadType": "resumable", "part": "snippet,status"},
        headers=headers | file_headers,
        json=details,
    )
    return _checked(response).headers["Location"]


def _send(
    http: httpx.Client, headers: dict[str, str], session: str, content: bytes, record: Path
) -> str | None:
    """파일을 보내고 영상 ID를 돌려준다. 끊기거나 서버 오류가 나서 결과를 모르면 None이다."""
    try:
        response = http.put(
            session, headers=headers | {"Content-Type": "video/mp4"}, content=content
        )
    except httpx.HTTPError:
        return None
    if response.is_success:
        return response.json()["id"]
    if response.status_code in (308, 500, 502, 503, 504):
        return None
    record.unlink()  # YouTube가 받지 않기로 한 업로드라, 고친 뒤 새로 올려도 된다
    raise YouTubeError(_error_message(response))


def _finished(
    http: httpx.Client, headers: dict[str, str], saved: dict[str, Any], record: Path
) -> str | None:
    """앞서 시작한 업로드가 끝났으면 영상 ID를, 다 보내지 못했으면 None을 돌려준다."""
    asking = headers | {"Content-Range": f"bytes */{saved['size']}"}
    response = _request(http, "PUT", saved["session"], headers=asking)
    if response.is_success:
        return response.json()["id"]
    if response.status_code == 308:
        return None
    raise YouTubeError(
        f"앞서 올리던 영상이 올라갔는지 확인하지 못했습니다({response.status_code}). YouTube Studio에 "
        f"이 영상이 없으면 output/uploads/{record.name} 파일을 지우고 다시 승인해 주세요."
    )


def _wait_until_processed(
    http: httpx.Client, token: str, video_id: str, privacy: str, record: Path
) -> None:
    """YouTube가 영상을 처리할 때까지 기다리고, 요청한 공개 상태가 맞는지 본다."""
    for _ in range(CHECKS):
        videos = _get(http, token, "videos", part="status", id=video_id).get("items")
        status = videos[0]["status"] if videos else {}
        state = status.get("uploadStatus", "uploaded")
        if state == "processed":
            actual = status["privacyStatus"]
            if actual != privacy:
                raise YouTubeError(
                    f"{PRIVACY_NAMES[privacy]}로 올렸는데 YouTube에서는 {PRIVACY_NAMES[actual]} "
                    "상태입니다. YouTube Studio에서 이유를 확인해 주세요."
                )
            return
        if state != "uploaded":
            record.unlink()  # 게시되지 않은 영상이라, 고친 뒤 새로 올려도 된다
            reason = status.get("failureReason") or status.get("rejectionReason") or state
            raise YouTubeError(f"YouTube가 영상을 받지 않았습니다: {reason}")
        time.sleep(CHECK_SECONDS)
    raise YouTubeError(
        "영상을 올렸지만 10분 안에 처리가 끝나지 않았습니다. YouTube Studio에서 확인해 주세요. 다시 "
        "승인하면 새로 올리지 않고 상태만 확인합니다. 영상을 지웠다면 "
        f"output/uploads/{record.name} 파일도 지워야 새로 올립니다."
    )


def _tokens(http: httpx.Client, **fields: str) -> dict[str, Any]:
    return _checked(_request(http, "POST", TOKEN_URL, data=fields)).json()


def _get(http: httpx.Client, token: str, resource: str, **params: str) -> dict[str, Any]:
    headers = {"Authorization": f"Bearer {token}"}
    response = _request(http, "GET", f"{API_URL}/{resource}", params=params, headers=headers)
    return _checked(response).json()


def _request(http: httpx.Client, method: str, url: str, **options: Any) -> httpx.Response:
    """두 번 보내도 되는 요청만 보낸다. 접속이 끊기거나 서버 오류가 나면 잠시 뒤 다시 보낸다."""
    for wait in (2, 8, 30, None):
        try:
            response = http.request(method, url, **options)
        except httpx.HTTPError as exc:
            if wait is None:
                raise YouTubeError(f"Google에 접속하지 못했습니다: {exc}") from exc
        else:
            if wait is None or response.status_code not in (429, 500, 502, 503, 504):
                return response
        time.sleep(wait)
    raise AssertionError("unreachable")


def _checked(response: httpx.Response) -> httpx.Response:
    if response.is_error:
        raise YouTubeError(_error_message(response))
    return response


def _error_message(response: httpx.Response) -> str:
    """Google의 오류를 읽는다. 로그인 오류는 error가 글이고, YouTube 오류는 error가 객체다."""
    try:
        data = response.json()
        error = data["error"]
        if isinstance(error, str):
            reason, message = error, data.get("error_description", "")
        else:
            reason, message = error["errors"][0]["reason"], error["message"]
    except ValueError, KeyError, TypeError, IndexError:
        reason, message = "", response.text[:200]
    hint = {
        "invalid_grant": "로그인이 만료되거나 취소됐습니다. `uv run social-links youtube-login`으로 "
        "다시 로그인해 주세요.",
        "invalid_client": "YOUTUBE_CLIENT_ID와 YOUTUBE_CLIENT_SECRET이 맞는지 확인해 주세요.",
        "accessNotConfigured": "Google Cloud 프로젝트에서 YouTube Data API v3를 켜 주세요.",
        "uploadLimitExceeded": "채널의 하루 업로드 한도를 넘었습니다. 내일 다시 승인해 주세요.",
    }.get(reason, "")
    return f"Google API 오류 {response.status_code} {reason}: {message} {hint}".strip()
