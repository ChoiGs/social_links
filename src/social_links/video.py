"""영상 합성: 음성 길이에 맞춰 배경을 움직이고 자막과 차트를 입힌다 (docs/SPEC.md 4.3).

로컬 FFmpeg로 1080×1920 MP4를 만든다. 자막과 차트는 ASS이고, libass가 폰트를 못 찾으면 오류 없이 다른
글꼴로 바꾸므로 폰트 파일이 있는지 먼저 확인하고 폰트 폴더를 직접 알려 준다.
"""

import math
import os
import random
import subprocess
from collections.abc import Sequence
from pathlib import Path

from social_links.chart import CENTER, ROOM, WHITE, YELLOW, draw, event, fit
from social_links.config import PROJECT_ROOT
from social_links.news.keywords import Category
from social_links.script import Scene
from social_links.speech import Speech, to_speech

# 카테고리별 배경 이미지. 폴더에 세로 이미지를 더 넣으면 그 가운데서 무작위로 고른다.
BACKGROUND_DIR = PROJECT_ROOT / "assets" / "backgrounds"
BACKGROUND_FOLDERS: dict[Category, str] = {
    "경제": "economy",
    "부동산": "real_estate",
    "미국주식": "us_stock",
}
FONT_FILE = Path.home() / "Library" / "Fonts" / "Pretendard-ExtraBold.otf"

FPS = 30
PAUSE = 0.1  # 장면이 바뀔 때 쉬는 시간(초)
MAX_SECONDS = 55  # 영상 길이의 상한 (docs/SPEC.md 4.1 대본 구성)
MAX_TEMPO = 1.25  # 이보다 빠르게 하면 알아듣기 어렵다
# 배경이 JPG든 PNG든 동영상 표준 색(BT.709, 제한 범위)으로 맞춘다. 안 맞추면 플랫폼에서 색이 변한다.
COLOR = "out_color_matrix=bt709:out_range=tv"
# 차트 뒤의 배경은 흐리게 하고, 밝은 그림에서도 글자가 읽히게 밝기를 최대 30%로 누른다.
BACKDROP = (
    ",gblur=sigma=360,lutyuv=y='16+66*sqrt(max(val-16,0)/219)'"
    ":u='128+(val-128)*0.6':v='128+(val-128)*0.6'"
)

# 자막: 세 줄까지 쌓고, 지금 말하는 줄은 노란색, 지나간 줄은 흰색으로 보여 준다. 세 줄이 모두 앱의
# 버튼과 글에 가리지 않는 높이(1248 위)에 들어간다.
SUBTITLE_TOP, SUBTITLE_LINE_HEIGHT, SUBTITLE_SIZE = 930, 108, 86
ASS_HEADER = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, \
Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, \
Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Sub,Pretendard ExtraBold,86,&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,\
0,0,0,0,100,100,0,0,1,7,3,8,40,40,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"""


class VideoError(RuntimeError):
    """영상을 만들지 못했다."""


def pick_backgrounds(category: str, count: int) -> list[Path]:
    """장면 수만큼 배경을 고른다. 이미지가 모자랄 때만 같은 것을 다시 쓴다."""
    folder = BACKGROUND_DIR / BACKGROUND_FOLDERS.get(category, "")
    images = [p for p in folder.glob("*") if p.suffix.lower() in (".jpg", ".jpeg", ".png")]
    if not images:
        raise VideoError(f"카테고리 '{category}'의 배경 이미지가 없습니다 ({BACKGROUND_DIR}).")
    random.shuffle(images)
    return [images[i % len(images)] for i in range(count)]


def render(
    scenes: Sequence[Scene],
    speeches: Sequence[Speech],
    images: Sequence[Path],
    target: Path,
    *,
    folder: Path,
) -> None:
    """MP4를 만든다. folder에는 중간 파일을 둔다."""
    if not FONT_FILE.exists():
        raise VideoError("자막 폰트가 없습니다. `brew install font-pretendard`로 설치해 주세요.")
    tempo = fit_tempo([speech.length for speech in speeches])
    # 장면 길이를 프레임 단위로 맞춰야 장면이 이어질수록 음성과 화면이 어긋나지 않는다.
    frames = [math.ceil((speech.length / tempo + PAUSE) * FPS) for speech in speeches]
    ass = subtitle_file(scenes, speeches, frames, tempo)
    (folder / "subtitles.ass").write_text(ass, encoding="utf-8")

    command = ["ffmpeg", "-v", "error", "-y"]
    for path in (*images, *(speech.audio for speech in speeches)):
        command += ["-i", str(path.resolve())]
    graph = _filter_graph(frames, tempo, [scene.chart is not None for scene in scenes])
    command += ["-filter_complex", graph, "-map", "[v]", "-map", "[a]"]
    command += ["-c:v", "libx264", "-preset", "medium", "-crf", "18", "-r", str(FPS)]
    command += ["-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709"]
    command += ["-c:a", "aac", "-b:a", "192k", "-ac", "2"]
    # YouTube와 Instagram의 파일 규격: 목차(moov)는 파일 앞에 두고, 편집 목록은 넣지 않는다.
    command += ["-movflags", "+faststart", "-use_editlist", "0", "video.mp4"]
    result = subprocess.run(
        command, cwd=folder, capture_output=True, text=True, timeout=900, check=False
    )
    if result.returncode:
        raise VideoError(f"FFmpeg 렌더링에 실패했습니다: {result.stderr.strip()[-1000:]}")
    target.parent.mkdir(parents=True, exist_ok=True)
    os.replace(folder / "video.mp4", target)  # 다 만든 뒤에 옮겨 반쯤 만든 파일을 남기지 않는다


def light_copy(video: Path) -> Path:
    """Instagram에 올릴 720×1280 사본을 원본 옆에 만들어 돌려준다. 있으면 그대로 쓴다.

    Instagram 파일 서버는 영상을 받은 뒤 약 30초 안에 처리하지 못하면 거절하는데, 처리 시간이 해상도와
    길이에 비례해 55초짜리 1080×1920은 29~33초, 720×1280은 22초쯤 걸렸다 (docs/SPEC.md 9. 결정 기록).
    """
    target = video.with_name(f"{video.stem}-instagram.mp4")
    if target.exists():
        return target
    part = video.with_name(f"{video.stem}-instagram-part.mp4")
    command = [
        "ffmpeg",
        "-v",
        "error",
        "-y",
        "-i",
        str(video),
        "-vf",
        "scale=720:1280:flags=lanczos",
    ]
    command += ["-c:v", "libx264", "-preset", "medium", "-crf", "18", "-c:a", "copy"]
    command += ["-movflags", "+faststart", "-use_editlist", "0", str(part)]
    result = subprocess.run(command, capture_output=True, text=True, timeout=900, check=False)
    if result.returncode:
        raise VideoError(
            f"Instagram에 올릴 사본을 만들지 못했습니다: {result.stderr.strip()[-1000:]}"
        )
    os.replace(part, target)
    return target


def _filter_graph(frames: Sequence[int], tempo: float, charted: Sequence[bool]) -> str:
    count = len(frames)
    graph: list[str] = []
    for i, length in enumerate(frames):
        backdrop = BACKDROP if charted[i] else ""
        zoom = f"1+0.1*on/{length}" if i % 2 == 0 else f"1.1-0.1*on/{length}"  # 줌인, 줌아웃 번갈아
        graph += [
            # 네 배로 키운 뒤 줌해야 좌표가 반올림되면서 화면이 떨리지 않는다.
            f"[{i}:v]scale=4320:7680:force_original_aspect_ratio=increase:{COLOR},"
            f"format=yuv420p,crop=4320:7680{backdrop},"
            f"zoompan=z='{zoom}':x='(iw-iw/zoom)/2':y='(ih-ih/zoom)*0.35':d={length}"
            f":s=1080x1920:fps={FPS},setsar=1[v{i}]",
            f"[{count + i}:a]atempo={tempo:.5f},aresample=48000,apad,"
            f"atrim=duration={length / FPS:.6f}[a{i}]",
        ]
    pairs = "".join(f"[v{i}][a{i}]" for i in range(count))
    graph += [
        f"{pairs}concat=n={count}:v=1:a=1[picture][voice]",
        f"[picture]ass=subtitles.ass:fontsdir={FONT_FILE.parent}[v]",
        "[voice]loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000[a]",
    ]
    return ";".join(graph)


def fit_tempo(lengths: Sequence[float]) -> float:
    """영상이 MAX_SECONDS 안에 들도록 음성을 빠르게 할 배율. 이미 들면 1이다."""
    room = MAX_SECONDS - len(lengths) * (PAUSE + 1 / FPS)
    tempo = max(1.0, sum(lengths) / room)
    if tempo > MAX_TEMPO:
        raise VideoError(
            f"나레이션을 읽는 데 {sum(lengths):.0f}초가 걸려 {MAX_SECONDS}초에 맞출 수 없습니다. "
            "나레이션을 줄여 주세요."
        )
    return tempo


def subtitle_file(
    scenes: Sequence[Scene],
    speeches: Sequence[Speech],
    frames: Sequence[int],
    tempo: float,
) -> str:
    """말하는 때에 맞춰 나타나는 자막과 장면의 차트(ASS)."""
    events: list[str] = []
    begin = 0.0
    for scene, speech, length in zip(scenes, speeches, frames, strict=True):
        end = begin + length / FPS
        if scene.chart:
            events += draw(scene.chart, begin, end)
        lines = scene.subtitles
        shows = [begin + speech.starts[at] / tempo for at in cue_positions(lines, speech)]
        for i, (line, show) in enumerate(zip(lines, shows, strict=True)):
            y = SUBTITLE_TOP + i * SUBTITLE_LINE_HEIGHT
            size = fit(line, SUBTITLE_SIZE, ROOM)
            effect = rf"\pos({CENTER},{y})\fs{int(size)}\c{YELLOW}\fad(60,0)\fscx72\fscy72"
            effect += r"\t(0,110,\fscx105\fscy105)\t(110,170,\fscx100\fscy100)"
            if i + 1 < len(lines):
                passed = round((shows[i + 1] - show) * 1000)
                effect += rf"\t({passed},{passed + 1},\c{WHITE})"
            events.append(event(show, end, effect, line))
        begin = end
    return "\n".join([ASS_HEADER, *events, ""])


def cue_positions(lines: Sequence[str], speech: Speech) -> list[int]:
    """자막 줄마다 나타날 때를 나레이션의 글자 위치로 정한다.

    자막과 문장의 수가 같으면 문장이 시작될 때, 다르면 자막의 단어를 처음 말할 때 보여 준다.
    말하지 않는 단어뿐이면 글을 고르게 나눈 자리의 단어에 맞춘다.
    """
    if len(lines) == len(speech.sentences):
        return speech.offsets
    text = " ".join(speech.sentences)
    positions = [0]
    for i, line in enumerate(lines[1:], start=1):
        earliest = positions[-1] + 1
        # '댓글로'처럼 조사가 달라도 찾도록 뒤에서부터 줄여 가며 본다. 한 글자는 엉뚱한 곳에 맞는다.
        starts = [word[:n] for word in to_speech(line).split() for n in range(len(word), 1, -1)]
        found = [text.find(start, earliest) for start in starts]
        even = text.rfind(" ", 0, len(text) * i // len(lines)) + 1
        position = next((at for at in found if at >= 0), max(earliest, even))
        positions.append(min(position, len(text) - 1))
    return positions
