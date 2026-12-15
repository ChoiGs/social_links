import base64
import json
from pathlib import Path

import httpx
import pytest

from social_links import speech
from social_links.speech import Speech, SpeechError, misread, read_number, to_speech, voice_scenes


def spoken(text: str) -> dict:
    """ElevenLabs 응답. 글자마다 0.1초씩 말한다."""
    return {
        "audio_base64": base64.b64encode(b"mp3").decode(),
        "alignment": {
            "characters": list(text),
            "character_start_times_seconds": [i / 10 for i in range(len(text))],
            "character_end_times_seconds": [(i + 1) / 10 for i in range(len(text))],
        },
    }


@pytest.mark.parametrize(
    ("number", "expected"),
    [
        ("6984", "육천 구백 팔십사"),
        ("1,200", "천 이백"),
        ("10000", "만"),
        ("21000", "이만 천"),
        ("110000", "십일만"),
        ("3.07", "삼점영칠"),
        ("0.25", "영점이오"),
    ],
)
def test_read_number(number: str, expected: str) -> None:
    assert read_number(number) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("S&P500은 1.15% 내렸어요.", "에스앤피 오백은 일점일오퍼센트 내렸어요."),
        ("연 3.50~3.75%로 0.25%p", "연 삼점오영에서 삼점칠오퍼센트로 영점이오퍼센트포인트"),
        ("84㎡가 19개월 만에", "84제곱미터가 19개월 만에"),  # 짧은 숫자는 음성 모델에 맡긴다
        ("AI 투자, OpenAI", "에이아이 투자, OpenAI"),
    ],
)
def test_to_speech(text: str, expected: str) -> None:
    assert to_speech(text) == expected


@pytest.mark.parametrize(
    ("sentence", "heard", "expected"),
    [
        ("지수는 6984로 끝났어요.", "지수는 6,984로 끝났어요", []),
        ("지수는 6984로 끝났어요.", "지수는 69984로 끝났어요", ["6984"]),
        ("지수는 1.15% 내렸어요.", "지수는 1.5% 내렸어요", ["1.15"]),
        ("2만1000가구", "2만 1천 가구", []),
        ("12억5000만원", "12억 5천만 원", []),
        ("S&P500이 7000선을", "S&P 500이 7천선을", []),  # 조사 '이'는 숫자가 아니다
        ("한 번 더 볼까요?", "아무 말", []),  # 긴 숫자가 없으면 보지 않는다
    ],
)
def test_misread(sentence: str, heard: str, expected: list[str]) -> None:
    assert misread(sentence, [heard]) == expected


def test_misread_needs_majority() -> None:
    good, bad = "7,000선 아래", "700선 아래"
    assert misread("7000선 아래", [good, bad, good]) == []
    assert misread("7000선 아래", [bad, good, bad]) == ["7000"]


def fake_ears(monkeypatch: pytest.MonkeyPatch, rounds: list[str]) -> None:
    """음성을 자르거나 받아쓰지 않고, 부를 때마다 정해 둔 글을 들은 것으로 한다."""
    monkeypatch.setattr(speech, "_cut", lambda *args: None)
    monkeypatch.setattr(speech, "transcribe", lambda clips: [rounds.pop(0)] * len(clips))


def test_voice_scenes_remakes_only_misread_scene(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake_ears(monkeypatch, ["69984로 끝", "6984로 끝", "6984로 끝"])
    calls: list[tuple[str, str, str]] = []

    def speak(text: str, before: str, after: str) -> dict:
        calls.append((text, before, after))
        return spoken(text)

    narrations = ["왜 내렸을까요?", "6984로 끝. 그래요."]
    first, second = voice_scenes(narrations, speak, folder=tmp_path)

    number = "육천 구백 팔십사로 끝. 그래요."
    assert calls == [
        ("왜 내렸을까요?", "", number),
        (number, "왜 내렸을까요?", ""),
        (number, "왜 내렸을까요?", ""),
    ]
    assert first.sentences == ["왜 내렸을까요?"]
    assert [" ".join(second.sentences)[at] for at in second.offsets] == ["육", "그"]

    voice_scenes(narrations, speak, folder=tmp_path)
    assert len(calls) == 3  # 다시 실행하면 받아 둔 음성을 쓴다


def test_voice_scenes_gives_up_after_three_takes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake_ears(monkeypatch, ["69984로 끝"] * 3)
    with pytest.raises(SpeechError, match="1번 장면의 6984"):
        voice_scenes(["6984로 끝."], lambda text, before, after: spoken(text), folder=tmp_path)
    assert list(tmp_path.glob("*.json")) == []  # 다시 승인하면 새로 만든다


def test_misread_scenes_cuts_sentences_by_time(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cuts: list[tuple[float, float]] = []
    monkeypatch.setattr(speech, "_cut", lambda audio, start, end, clip: cuts.append((start, end)))
    monkeypatch.setattr(speech, "transcribe", lambda clips: ["오백"] * len(clips))
    voice = Speech(
        audio=tmp_path / "1.mp3",
        sentences=["가나.", "오백."],
        starts=[0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6],
        length=0.7,
    )
    assert speech._misread_scenes([["가나.", "500."]], [voice]) == {}
    # 긴 숫자가 든 문장만, 시작을 조금씩 바꿔 세 번 자른다
    assert cuts == [(0.4, 0.7), (pytest.approx(0.35), 0.7), (pytest.approx(0.28), 0.7)]


def test_speak_sends_text_and_reports_errors() -> None:
    replies = [
        httpx.Response(200, json=spoken("안녕")),
        httpx.Response(402, json={"detail": {"message": "Not enough credits"}}),
        httpx.Response(200, json=spoken("다른 글")),
    ]
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return replies.pop(0)

    http = httpx.Client(transport=httpx.MockTransport(handler))
    assert speech.speak(http, "secret", "voice", "안녕", "", "다음")["audio_base64"]
    body = json.loads(requests[0].content)
    assert (body["text"], body["previous_text"], body["next_text"]) == ("안녕", None, "다음")
    assert requests[0].url.path == "/v1/text-to-speech/voice/with-timestamps"
    assert requests[0].headers["xi-api-key"] == "secret"

    with pytest.raises(SpeechError, match="402: Not enough credits 크레딧이 모자라거나"):
        speech.speak(http, "secret", "voice", "안녕", "", "")
    with pytest.raises(SpeechError, match="글자별 시각"):
        speech.speak(http, "secret", "voice", "안녕", "", "")
