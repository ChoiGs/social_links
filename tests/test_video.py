import shutil
import subprocess
from pathlib import Path
from typing import get_args

import pytest
from samples import chart_dict, scene

from social_links import video
from social_links.news.keywords import Category
from social_links.script import Scene
from social_links.speech import Speech
from social_links.video import VideoError, cue_positions, fit_tempo, pick_backgrounds, subtitle_file


def voice(*sentences: str, audio: Path = Path("1.mp3"), length: float | None = None) -> Speech:
    """글자마다 0.1초씩 말하는 음성."""
    count = len(" ".join(sentences))
    starts = [i / 10 for i in range(count)]
    return Speech(audio, list(sentences), starts, length or count / 10)


def shown(*subtitles: str, **fields: object) -> Scene:
    return Scene.model_validate(scene("body1", subtitles=list(subtitles)) | fields)


def test_every_category_has_enough_backgrounds() -> None:
    for category in get_args(Category):
        assert len(set(pick_backgrounds(category, 6))) == 6


def test_missing_background_is_reported(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(video, "BACKGROUND_DIR", tmp_path)
    with pytest.raises(VideoError, match="배경 이미지가 없습니다"):
        pick_backgrounds("경제", 5)


@pytest.mark.parametrize(
    ("lines", "sentences", "words"),
    [
        # 자막과 문장의 수가 같으면 문장이 시작될 때
        (["첫 줄", "둘째 줄"], ["가나다 라마.", "바사 아자."], ["가나다", "바사"]),
        # 다르면 자막의 단어를 처음 말할 때 (긴 숫자는 한글로 바꿔 찾는다)
        (
            ["지수 하락", "7000선 붕괴"],
            ["지수가 내려 칠천선이 무너졌어요."],
            ["지수가", "칠천선이"],
        ),
        (["궁금하면", "댓글 남기기"], ["궁금한 점은 지금 댓글로 남겨요."], ["궁금한", "댓글로"]),
        (
            ["빌렸다면", "연 125만원 절약"],
            ["빌렸다면 한 해 백 이십오만원쯤"],
            ["빌렸다면", "이십오만원쯤"],
        ),
        # 말하지 않는 단어뿐이면 글을 고르게 나눈 자리의 단어에
        (["하나", "없는말"], ["가가 나나 다다 라라"], ["가가", "나나"]),
    ],
)
def test_cue_positions(lines: list[str], sentences: list[str], words: list[str]) -> None:
    text = " ".join(sentences)
    positions = cue_positions(lines, voice(*sentences))
    assert [text[at:].split()[0] for at in positions] == words


def test_subtitles_follow_speech_and_scenes() -> None:
    speeches = [voice("가나다 라마.", "바사."), voice("아자.")]
    text = subtitle_file([shown("하나", "{둘}"), shown("셋")], speeches, [60, 30], 1.0)
    lines = [line for line in text.splitlines() if line.startswith("Dialogue")]
    times = [line.split(",")[1:3] for line in lines]
    assert times == [
        ["0:00:00.00", "0:00:02.00"],
        ["0:00:00.80", "0:00:02.00"],
        [
            "0:00:02.00",
            "0:00:03.00",
        ],
    ]
    assert r"\t(800,801,\c&HFFFFFF&)" in lines[0]  # 다음 줄이 나오면 흰색이 된다
    assert lines[1].endswith("}(둘)")  # 자막의 중괄호를 명령으로 읽지 않는다


def test_chart_stays_for_its_scene() -> None:
    scenes = [shown("하나"), shown("둘", chart=chart_dict())]
    text = subtitle_file(scenes, [voice("가나.")] * 2, [60, 90], 1.0)
    title = next(line for line in text.splitlines() if line.endswith("}엔비디아 하락률"))
    assert title.split(",")[1:3] == ["0:00:02.00", "0:00:05.00"]


def test_fit_tempo() -> None:
    assert fit_tempo([9.0] * 5) == 1.0
    assert 1.0 < fit_tempo([11.6] * 5) < video.MAX_TEMPO
    with pytest.raises(VideoError, match="나레이션을 줄여"):
        fit_tempo([15.0] * 5)


@pytest.mark.skipif(
    shutil.which("ffmpeg") is None or not video.FONT_FILE.exists(),
    reason="FFmpeg와 Pretendard 폰트가 필요하다",
)
def test_render_makes_vertical_mp4(tmp_path: Path) -> None:
    audio = tmp_path / "1.mp3"
    tone = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=300:duration=0.4"]
    subprocess.run([*tone, str(audio)], check=True)
    speeches = [voice("가나.", audio=audio, length=0.4)] * 2
    target = tmp_path / "videos" / "a.mp4"

    images = pick_backgrounds("경제", 2)
    scenes = [shown("하나"), shown("둘", chart=chart_dict())]
    video.render(scenes, speeches, images, target, folder=tmp_path)

    copy = video.light_copy(target)  # Instagram에 올릴 사본도 같은 규격이어야 한다
    assert copy == tmp_path / "videos" / "a-instagram.mp4" == video.light_copy(target)

    entries = "stream=codec_name,width,height,pix_fmt,color_range,color_space:format=duration"
    for path, size in ((target, "1080,1920"), (copy, "720,1280")):
        probe = ["ffprobe", "-v", "error", "-show_entries", entries, "-of", "csv=p=0", str(path)]
        result = subprocess.run(probe, capture_output=True, text=True, check=True).stdout.split()
        assert result[:2] == [f"h264,{size},yuv420p,tv,bt709", "aac"]
        assert float(result[2]) == pytest.approx(1.0, abs=0.1)  # 장면마다 0.4초 + 쉬는 0.1초
        content = path.read_bytes()  # 두 플랫폼의 파일 규격: 목차가 앞에 있고 편집 목록이 없다
        assert content.index(b"moov") < content.index(b"mdat")
        assert b"elst" not in content
