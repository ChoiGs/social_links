"""음성 합성: 장면마다 ElevenLabs로 음성과 글자별 시각을 받는다 (docs/SPEC.md 4.3).

긴 숫자와 소수를 그대로 보내면 가끔 잘못 읽어서(6984 → 69984) 한글로 바꿔 보낸다. 그래도 틀릴
수 있으므로, 만든 음성을 이 Mac의 음성 인식으로 받아써 대본의 숫자와 대조하고 어긋난 장면은 다시
만든다. 게시 전에 사람이 듣지 않기 때문에 이 검사를 건너뛰지 않는다.
"""

import base64
import hashlib
import json
import re
import subprocess
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from itertools import batched
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import httpx

API_URL = "https://api.elevenlabs.io/v1/text-to-speech"
MODEL = "eleven_multilingual_v2"
SPEED = 1.1  # 기본 속도로 읽으면 435자가 약 59초라 길다
TAKES = 3  # 숫자를 잘못 읽은 장면을 다시 만드는 것까지 포함한 횟수
TRANSCRIBER = Path(__file__).with_name("transcribe.swift")
# 숫자가 든 문장을 이만큼(초) 앞에서부터 잘라 세 번 듣는다. 한 번만 들으면 또렷한 숫자도 자르는
# 위치에 따라 가끔 틀리게 들린다.
LEADS = (0.0, 0.05, 0.12)


class SpeechError(RuntimeError):
    """음성을 만들지 못했다."""


@dataclass(frozen=True)
class Speech:
    """장면 하나의 음성. 시각은 초로 적는다."""

    audio: Path
    sentences: list[str]  # ElevenLabs에 보낸 글 (긴 숫자는 한글)
    starts: list[float]  # 문장을 공백으로 이은 글의 글자마다 말하기 시작하는 시각
    length: float

    @property
    def offsets(self) -> list[int]:
        """이은 글에서 문장마다 시작하는 글자 위치."""
        return [sum(len(s) + 1 for s in self.sentences[:i]) for i in range(len(self.sentences))]


def voice_scenes(
    narrations: Sequence[str],
    speak: Callable[[str, str, str], dict[str, Any]],
    *,
    folder: Path,
) -> list[Speech]:
    """장면마다 음성을 만든다.

    받은 음성은 folder에 남겨, 뒤 단계가 실패해 다시 실행할 때 사용료를 또 내지 않는다.
    """
    folder.mkdir(parents=True, exist_ok=True)
    originals = [split_sentences(narration) for narration in narrations]
    scripts = [[to_speech(sentence) for sentence in sentences] for sentences in originals]
    texts = [" ".join(sentences) for sentences in scripts]
    digests = [hashlib.sha256(text.encode()).hexdigest()[:16] for text in texts]
    saved = [folder / f"{n}-{digest}.json" for n, digest in enumerate(digests, start=1)]
    wrong: dict[int, list[str]] = {}
    for _ in range(TAKES):
        speeches: list[Speech] = []
        for i, path in enumerate(saved):
            if not path.exists():
                data = speak(texts[i], " ".join(texts[:i]), " ".join(texts[i + 1 :]))
                path.write_text(json.dumps(data), encoding="utf-8")
            speeches.append(_load(path, scripts[i]))
        wrong = _misread_scenes(originals, speeches)
        if not wrong:
            return speeches
        for i in wrong:
            saved[i].unlink()
    places = ", ".join(f"{i + 1}번 장면의 {'·'.join(numbers)}" for i, numbers in wrong.items())
    raise SpeechError(
        f"음성을 {TAKES}번 만들어도 숫자가 대본과 다르게 들립니다: {places}. 그대로 다시 승인해 새로 "
        "만들거나, 나레이션에서 그 숫자를 빼거나 한글로 풀어 쓴 뒤 승인해 주세요."
    )


def _load(path: Path, sentences: list[str]) -> Speech:
    data = json.loads(path.read_text(encoding="utf-8"))
    audio = path.with_suffix(".mp3")
    audio.write_bytes(base64.b64decode(data["audio_base64"]))
    alignment = data["alignment"]
    return Speech(
        audio=audio,
        sentences=sentences,
        starts=alignment["character_start_times_seconds"],
        length=alignment["character_end_times_seconds"][-1],
    )


def speak(
    http: httpx.Client, api_key: str, voice_id: str, text: str, before: str, after: str
) -> dict[str, Any]:
    """글 하나의 음성(mp3)과 글자별 시각을 받는다. before와 after는 앞뒤 장면의 글이다."""
    body = {
        "text": text,
        "model_id": MODEL,
        "voice_settings": {"speed": SPEED},
        "previous_text": before or None,
        "next_text": after or None,
    }
    for wait in (2, 8, None):
        try:
            response = http.post(
                f"{API_URL}/{voice_id}/with-timestamps",
                params={"output_format": "mp3_44100_128"},
                headers={"xi-api-key": api_key},
                json=body,
            )
        except httpx.HTTPError as exc:
            raise SpeechError(f"ElevenLabs에 접속하지 못했습니다: {exc}") from exc
        if wait is None or response.status_code not in (429, 500, 502, 503, 504):
            break
        time.sleep(wait)
    if response.is_error:
        raise SpeechError(_error_message(response))
    data = response.json()
    if "".join(data["alignment"]["characters"]) != text:
        raise SpeechError("ElevenLabs가 준 글자별 시각이 보낸 글과 다릅니다.")
    return data


def _error_message(response: httpx.Response) -> str:
    try:
        detail = response.json()["detail"]
        message = detail["message"] if isinstance(detail, dict) else str(detail)
    except ValueError, KeyError, TypeError:
        message = response.text[:200]
    hint = {
        401: "ELEVENLABS_API_KEY가 맞는지, 키에 Text to Speech 권한이 있는지 확인해 주세요.",
        402: "크레딧이 모자라거나 지금 요금제에서 쓸 수 없는 음성입니다.",
        404: "ELEVENLABS_VOICE_ID가 맞는지 확인해 주세요.",
    }.get(response.status_code, "")
    return f"ElevenLabs API 오류 {response.status_code}: {message} {hint}".strip()


def split_sentences(text: str) -> list[str]:
    """문장으로 나눈다. 소수점은 뒤에 공백이 없어 끊기지 않는다."""
    return re.split(r"(?<=[.?!])\s+", text.strip())


# --- 숫자 읽기와 대조 ---

_NUMBER = re.compile(r"\d+(?:,\d{3})*(?:\.\d+)?")
_DIGITS = "영일이삼사오육칠팔구"
_NUMERALS = _DIGITS + "십백천만억조경점"
_READINGS = (("S&P", "에스앤피"), ("%p", "%포인트"), ("%", "퍼센트"), ("㎡", "제곱미터"))


def to_speech(text: str, *, every_number: bool = False) -> str:
    """나레이션을 음성으로 보낼 글로 바꾼다.

    잘못 읽기 쉬운 세 자리 이상의 숫자와 소수만 한글로 쓴다. '두 번', '14일'처럼 짧은 숫자는
    뒤에 오는 말에 따라 읽는 법이 달라서 음성 모델에 맡긴다.
    """

    def replace(match: re.Match[str]) -> str:
        if not every_number and not _is_long(match[0]):
            return match[0]
        attached = text[match.start() - 1 : match.start()].isalpha()
        return (" " if attached else "") + read_number(match[0])

    text = re.sub(r"(?<=[\d%])~(?=\d)", "에서 ", text)  # 3.50~3.75%
    spoken = _NUMBER.sub(replace, text)
    for written, reading in _READINGS:
        spoken = spoken.replace(written, reading)
    return re.sub(r"(?<![A-Za-z])AI(?![A-Za-z])", "에이아이", spoken)


def _is_long(number: str) -> bool:
    return "." in number or sum(c.isdigit() for c in number) >= 3


def read_number(number: str) -> str:
    """숫자를 한글로 쓴다: 6,984 → 육천 구백 팔십사, 3.07 → 삼점영칠"""
    whole, _, fraction = number.replace(",", "").partition(".")
    rest, parts = int(whole), []
    for unit in ("", "만", "억", "조", "경"):
        rest, group = divmod(rest, 10_000)
        if group:
            parts.append("만" if (unit, group) == ("만", 1) else _read_group(group) + unit)
    return (" ".join(reversed(parts)) or "영") + (_read_fraction(fraction) if fraction else "")


def _read_fraction(digits: str) -> str:
    return "점" + "".join(_DIGITS[int(digit)] for digit in digits)


def _read_group(group: int) -> str:
    """네 자리까지 읽는다. 천·백 뒤를 띄우면 음성이 더 또렷하다."""
    thousand, hundred, ten, one = (int(d) for d in f"{group:04d}")
    places = [
        "" if digit == 0 else ("" if digit == 1 else _DIGITS[digit]) + unit
        for digit, unit in ((thousand, "천"), (hundred, "백"), (ten, "십"))
    ]
    last = places[2] + (_DIGITS[one] if one else "")
    return " ".join(part for part in (*places[:2], last) if part)


def misread(sentence: str, heard: Sequence[str]) -> list[str]:
    """문장의 긴 숫자 가운데, 들은 글의 절반 넘게에서 맞지 않은 것을 돌려준다."""
    versions = [_canonical(text) for text in heard]
    wrong: list[str] = []
    for match in _NUMBER.finditer(sentence):
        if not _is_long(match[0]):
            continue
        # 앞뒤에 다른 숫자가 붙으면 다른 수다 (6984와 69984). 대본에서도 붙어 있으면 빼고 본다.
        before = _canonical(sentence[: match.start()])[-1:] or " "
        after = _canonical(sentence[match.end() :])[:1] or " "
        pattern = "" if before in _NUMERALS else f"(?<![{_NUMERALS}])"
        pattern += _canonical(match[0])
        pattern += "" if after in _NUMERALS else f"(?![{_NUMERALS}])"
        if sum(bool(re.search(pattern, version)) for version in versions) * 2 <= len(versions):
            wrong.append(match[0])
    return wrong


def _canonical(text: str) -> str:
    """비교할 수 있게 숫자를 모두 한글로 바꾸고 띄어쓰기와 문장 부호를 없앤다."""
    # "일.18%"처럼 한글과 숫자를 섞어 받아쓴 소수
    text = re.sub(r"(?<=[가-힣])\.(\d+)", lambda match: _read_fraction(match[1]), text)
    text = re.sub(r"[^가-힣A-Za-z]", "", to_speech(text, every_number=True))
    # 2만 1천은 이만 천과, 1만은 만과 같은 수다. 십일만의 '일'은 남긴다.
    return re.sub(rf"일(?=[천백십])|(?<![{_NUMERALS}])일(?=만)", "", text)


def _misread_scenes(
    originals: Sequence[Sequence[str]], speeches: Sequence[Speech]
) -> dict[int, list[str]]:
    """긴 숫자가 든 문장을 잘라 받아쓰고, 잘못 읽은 숫자를 장면 번호(0부터)별로 모은다."""
    checked: list[tuple[int, str]] = []
    clips: list[Path] = []
    with TemporaryDirectory() as folder:
        for i, (sentences, speech) in enumerate(zip(originals, speeches, strict=True)):
            bounds = [*(speech.starts[offset] for offset in speech.offsets), speech.length]
            for n, sentence in enumerate(sentences):
                if any(_is_long(number) for number in _NUMBER.findall(sentence)):
                    checked.append((i, sentence))
                    for lead in LEADS:
                        clips.append(Path(folder, f"{len(clips)}.wav"))
                        _cut(speech.audio, bounds[n] - lead, bounds[n + 1], clips[-1])
        heard = transcribe(clips) if clips else []
    wrong: dict[int, list[str]] = {}
    for (i, sentence), texts in zip(checked, batched(heard, len(LEADS), strict=True), strict=True):
        if numbers := misread(sentence, texts):
            wrong.setdefault(i, []).extend(numbers)
    return wrong


def _cut(audio: Path, start: float, end: float, clip: Path) -> None:
    """앞뒤에 조용한 시간을 붙여 자른다. 바로 말이 시작하거나 끝나면 첫 글자와 끝 글자를 놓친다."""
    command = ["ffmpeg", "-v", "error", "-y", "-ss", f"{max(0.0, start):.3f}"]
    command += ["-to", f"{end:.3f}", "-i", str(audio), "-af", "adelay=300,apad=pad_dur=0.5"]
    result = subprocess.run([*command, str(clip)], capture_output=True, text=True, check=False)
    if result.returncode:
        raise SpeechError(f"음성을 자르지 못했습니다: {result.stderr.strip()[-500:]}")


def transcribe(clips: Sequence[Path]) -> list[str]:
    """이 Mac의 음성 인식으로 받아쓴다. 음성을 밖으로 보내지 않고 비용도 없다."""
    # shortcut: macOS 26 이상에서만 된다. 클라우드로 옮기면 음성 인식 API로 바꾼다.
    command = ["xcrun", "swift", str(TRANSCRIBER), *map(str, clips)]
    result = subprocess.run(command, capture_output=True, text=True, timeout=300, check=False)
    if result.returncode:
        raise SpeechError(f"음성 인식을 실행하지 못했습니다: {result.stderr.strip()[-500:]}")
    return result.stdout.splitlines()
