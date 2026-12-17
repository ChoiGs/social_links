"""차트: 장면의 수치를 큰 숫자, 꺾은선, 막대로 보여 준다 (docs/SPEC.md 4.1, 4.3).

Claude가 대본과 함께 고른 수치(Chart)의 형식을 검사하고, 자막과 같은 ASS로 그린다. 글자와 도형은 모두
YouTube와 Instagram의 버튼과 글에 가리지 않는 영역(가로 48~888, 세로 288~1248) 안에 둔다.
"""

import math
import re
from collections.abc import Iterable, Sequence
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field

ChartKind = Literal["number", "line", "bar"]
KIND_NAMES: dict[ChartKind, str] = {"number": "큰 숫자", "line": "꺾은선", "bar": "막대"}
# 종류마다 넣을 수 있는 수치의 개수
POINTS: dict[ChartKind, tuple[int, int]] = {"number": (1, 2), "line": (3, 5), "bar": (2, 5)}
TITLE_MAX, NOTE_MAX, LABEL_MAX = 15, 24, 8  # 공백 포함 글자 수


class ChartPoint(BaseModel):
    """차트에 넣는 수치 하나."""

    label: str = Field(description="시점이나 대상의 이름. 공백 포함 8자 이내. 예: 11월, 엔비디아")
    value: str = Field(description="확인된 사실에 적힌 그대로 옮긴 수치와 단위. 예: 3.74%")


class Chart(BaseModel):
    """장면에 보여 줄 큰 숫자나 차트."""

    kind: ChartKind = Field(description="number(큰 숫자), line(꺾은선), bar(막대)")
    title: str = Field(description="무엇의 수치인지. 공백 포함 15자 이내")
    note: str = Field(
        description="자료와 기준. 공백 포함 24자 이내. 예: 은행연합회, 신규취급액 기준"
    )
    points: list[ChartPoint] = Field(description="수치. number 1~2개, line 3~5개, bar 2~5개")


# --- 수치 읽기와 검사 ---

_NUMBER = r"\d+(?:,\d{3})*(?:\.\d+)?"
_PART = re.compile(rf"({_NUMBER})(천?)([조억만]?)")
_VALUE = re.compile(rf"(약?)([+-]?)((?:{_NUMBER}천?[조억만])*(?:{_NUMBER}천?)?)(\D*)")
_SCALES = {"조": 10**12, "억": 10**8, "만": 10**4, "": 1}


def _clean(text: str) -> str:
    return "".join(text.split()).replace("%포인트", "%p")


def read_value(text: str) -> tuple[Decimal, str] | None:
    """수치를 (값, 단위)로 읽는다: '약 2조8,034억원' → (2803400000000, '원'). 못 읽으면 None."""
    match = _VALUE.fullmatch(_clean(text))
    if match is None or not match[3]:
        return None
    parts = [
        Decimal(number.replace(",", "")) * (1000 if thousand else 1) * _SCALES[scale]
        for number, thousand, scale in _PART.findall(match[3])
    ]
    return (-sum(parts) if match[2] == "-" else Decimal(sum(parts))), match[4]


def check_chart(chart: Chart) -> list[str]:
    """차트의 형식을 검사해 어긋난 점을 돌려준다."""
    name = KIND_NAMES[chart.kind]
    problems: list[str] = []
    low, high = POINTS[chart.kind]
    if not low <= len(chart.points) <= high:
        problems.append(
            f"{name} 차트의 수치가 {len(chart.points)}개입니다. {low}~{high}개여야 합니다."
        )
    texts = [("제목", chart.title, TITLE_MAX), ("기준", chart.note, NOTE_MAX)]
    texts += [("이름", point.label, LABEL_MAX) for point in chart.points]
    for what, text, limit in texts:
        if not 1 <= len(text.strip()) <= limit:
            problems.append(
                f"차트의 {what} '{text.strip()}'이 {len(text.strip())}자입니다. "
                f"1~{limit}자여야 합니다."
            )
    values = [read_value(point.value) for point in chart.points]
    for point, value in zip(chart.points, values, strict=True):
        if value is None:
            problems.append(
                f"차트의 수치 '{point.value}'를 읽을 수 없습니다. '3.74%'처럼 숫자 하나와 단위만 "
                "적어야 합니다."
            )
    if len({value[1] for value in values if value}) > 1:
        problems.append("한 차트에 단위가 다른 수치가 섞여 있습니다.")
    if chart.kind == "bar" and any(value[0] < 0 for value in values if value):
        problems.append(
            "막대 차트에는 음수를 넣을 수 없습니다. 내린 폭은 제목에 하락률이라고 적습니다."
        )
    return problems


def unconfirmed(chart: Chart, numbers: Iterable[str]) -> list[str]:
    """확인된 사실의 수치(numbers)에 없는 차트 수치. 오르내린 방향은 문장에 있어 부호는 보지 않는다."""
    confirmed: set[tuple[Decimal, str]] = set()
    for number in numbers:
        values = [read_value(part) for part in number.split("~")]  # 4.97~6.37%는 두 값이다
        unit = values[-1][1] if values[-1] else ""
        confirmed |= {(abs(value[0]), value[1] or unit) for value in values if value}
    return [
        point.value
        for point in chart.points
        if (value := read_value(point.value)) and (abs(value[0]), value[1]) not in confirmed
    ]


def describe_chart(chart: Chart) -> str:
    """운영자가 검수할 한 줄."""
    values = ", ".join(f"{point.label} {point.value}" for point in chart.points)
    return f"{KIND_NAMES[chart.kind]} · {chart.title} · {values} ({chart.note})"


# --- ASS로 그리기 ---

LEFT, RIGHT, CENTER = 60, 888, 468  # 글자와 도형을 놓는 가로 범위와 그 가운데
ROOM = RIGHT - LEFT
YELLOW, WHITE = "&H00E5FF&", "&HFFFFFF&"  # ASS 색은 BGR 순서다
GREY, DIM = "&HC9B8A8&", "&H8A7A6C&"
COUNT_STEPS = 12
# 글자 크기가 1일 때의 너비. Pretendard ExtraBold를 libass로 그려 쟀다 (한글은 모두 0.72).
_WIDTHS = dict.fromkeys("0123456789+", 0.55) | dict.fromkeys(" .,", 0.23) | {"%": 0.84, "-": 0.38}


def width(text: str) -> float:
    """글자 크기가 1일 때 글의 너비."""
    return sum(_WIDTHS.get(char, 0.74) for char in text)


def fit(text: str, size: float, room: float) -> float:
    """글이 room 안에 들어가는 글자 크기. size보다 크게 하지는 않는다."""
    return min(size, room / width(text))


def event(start: float, end: float, tags: str, text: str) -> str:
    """ASS 한 줄. 글의 중괄호와 역슬래시는 명령으로 읽히므로 바꾼다."""
    safe = text.strip().translate(str.maketrans("{}\\", "()/"))
    return f"Dialogue: 0,{_clock(start)},{_clock(end)},Sub,,0,0,0,,{{{tags}}}{safe}"


def _clock(seconds: float) -> str:
    cs = round(seconds * 100)
    return f"{cs // 360_000}:{cs // 6_000 % 60:02}:{cs // 100 % 60:02}.{cs % 100:02}"


def draw(chart: Chart, begin: float, end: float) -> list[str]:
    """차트를 begin부터 end(초)까지 보여 주는 ASS 줄들."""
    # shortcut: 말하는 때와 상관없이 장면이 시작하면 차례로 그린다. 어색하면 자막처럼 음성 시각에 맞춘다.
    amounts = [float(value[0]) for point in chart.points if (value := read_value(point.value))]
    if chart.kind == "number":
        return _number(chart, amounts, begin, end)
    heading = [
        _text(begin, end, LEFT, 296, fit(chart.title, 76, ROOM), WHITE, chart.title, align=7),
        _text(begin, end, LEFT, 384, fit(chart.note, 38, ROOM), GREY, chart.note, align=7),
    ]
    body = _line if chart.kind == "line" else _bars
    return heading + body(chart, amounts, begin, end)


def _number(chart: Chart, amounts: Sequence[float], begin: float, end: float) -> list[str]:
    """큰 숫자. 이전 값이 있으면 그 값에서 지금 값으로 움직인다."""
    match = _VALUE.fullmatch(_clean(chart.points[-1].value))
    assert match is not None  # check_chart가 먼저 검사한다
    about, digits, unit = match[1], match[2] + match[3], match[4]
    frames = [digits]
    if len(amounts) == 2 and not set(digits) & set("조억만천"):
        form = f"{',' if ',' in digits else ''}.{len(digits.partition('.')[2])}f"
        before, after = amounts
        steps = [before + (after - before) * i / COUNT_STEPS for i in range(COUNT_STEPS)]
        frames = [*(format(step, form) for step in steps), digits]
    below = " → ".join(f"{point.label} {point.value}" for point in chart.points)
    if len(chart.points) == 1:
        below = chart.points[0].label
    events = [
        _text(begin, end, CENTER, 330, fit(chart.title, 62, ROOM), GREY, chart.title),
        _text(begin, end, CENTER, 752, fit(below, 64, ROOM), WHITE, below),
        _text(begin, end, CENTER, 850, fit(chart.note, 38, ROOM), GREY, chart.note),
    ]
    # '약'과 단위는 숫자의 0.6배 크기로 양옆에 적는다.
    head, body, tail = 0.7 * width(about), max(map(width, frames)), 0.6 * width(unit)
    size = min(330, ROOM / (head + body + tail))
    left = CENTER - (head + body + tail) / 2 * size
    top, edge = 573 - size / 2, left + (head + body) * size
    for x, text in ((left, about), (edge, unit)):
        events.append(_text(begin, end, x, top + size * 0.32, size * 0.6, YELLOW, text, align=7))
    shows = [begin, *(begin + 0.35 + 0.07 * i for i in range(1, len(frames))), end]
    for i, frame in enumerate(frames):
        x = edge
        for char in reversed(frame):  # 자리마다 칸을 고정해 숫자가 바뀔 때 흔들리지 않게 한다
            cell = width(char) * size
            x -= cell
            events.append(
                _text(shows[i], shows[i + 1], x + cell / 2, top, size, YELLOW, char, fade=0)
            )
    return events


def _line(chart: Chart, amounts: Sequence[float], begin: float, end: float) -> list[str]:
    """꺾은선. 점이 차례로 찍히고 마지막 값을 크게 보여 준다."""
    count, low, high = len(amounts), min(amounts), max(amounts)
    gap = 600 / (count - 1)
    spots = [
        (138 + gap * i, 720 - 170 * (amount - low) / ((high - low) or 1))
        for i, amount in enumerate(amounts)
    ]
    name_size = min(fit(point.label, 46, gap * 0.9) for point in chart.points)
    small = min(fit(point.value, 58, min(180, gap * 0.9)) for point in chart.points)
    widest = max(width(point.value) for point in chart.points) * small
    big = fit(chart.points[-1].value, 100, min(300, gap * 2 - widest - 20))
    lines, marks = [_shape(begin, end, DIM, _box(LEFT, 834, RIGHT, 837))], []
    for i, (point, (x, y)) in enumerate(zip(chart.points, spots, strict=True)):
        last = i == count - 1
        show = begin + 0.4 + 0.4 * i
        color, radius, size = (YELLOW, 20, big) if last else (WHITE, 14, small)
        if i:
            x0, y0 = spots[i - 1]
            length = math.hypot(x - x0, y - y0)
            dx, dy = (y0 - y) / length * 6, (x - x0) / length * 6  # 선에 수직인 두께의 절반
            path = _polygon(
                (x0 + dx, y0 + dy), (x + dx, y + dy), (x - dx, y - dy), (x0 - dx, y0 - dy)
            )
            lines.append(_shape(show - 0.4, end, color, path, grow=(x0, x)))
        # 양옆 점의 가운데보다 높으면 위에, 낮으면 아래에 적어야 값이 선과 겹치지 않는다.
        beside = [amounts[j] for j in (i - 1, i + 1) if 0 <= j < count]
        above = amounts[i] >= sum(beside) / len(beside)
        top = y - 46 - size * 0.8 if above else y + 44 - size * 0.19  # 숫자의 높이는 글자의 19~80%
        marks += [
            _shape(show, end, color, _circle(x, y, radius)),
            _text(show, end, x, top, size, color, point.value),
            _text(begin, end, x, 846, name_size, YELLOW if last else GREY, point.label),
        ]
    return lines + marks


def _bars(chart: Chart, amounts: Sequence[float], begin: float, end: float) -> list[str]:
    """가로 막대. 가장 큰 값을 노란색으로 보여 준다."""
    row = min(160, 450 / len(amounts))
    size = min(64, row * 0.55)
    longest = max(amounts)
    events: list[str] = []
    for i, (point, amount) in enumerate(zip(chart.points, amounts, strict=True)):
        y, show = 446 + row * i, begin + 0.3 + 0.25 * i
        color = YELLOW if amount == longest else GREY
        top, tip = y + size + 4, LEFT + ROOM * amount / (longest or 1)
        bar = _box(LEFT, top, tip, top + row * 0.22)
        events += [
            _text(begin, end, LEFT, y, fit(point.label, size, 380), WHITE, point.label, align=7),
            _text(show, end, RIGHT, y, fit(point.value, size, 430), color, point.value, align=9),
            _shape(show, end, color, bar, grow=(LEFT, tip)),
        ]
    return events


def _text(
    start: float,
    end: float,
    x: float,
    y: float,
    size: float,
    color: str,
    text: str,
    *,
    align: int = 8,
    fade: int = 120,
) -> str:
    place = rf"\an{align}\pos({x:.0f},{y:.0f})\fs{int(size)}\c{color}"
    return event(start, end, rf"{place}\bord0\shad0\fad({fade},0)", text)


def _shape(
    start: float, end: float, color: str, path: str, *, grow: tuple[float, float] | None = None
) -> str:
    """도형. grow로 가로 범위를 주면 왼쪽에서 오른쪽으로 자란다."""
    tags = rf"\an7\pos(0,0)\p1\bord0\shad0\c{color}"
    if grow:
        left, right = grow
        clip = rf"\clip({left:.0f},0,{{}},1920)"
        tags += clip.format(f"{left:.0f}") + rf"\t(0,400,{clip.format(f'{right:.0f}')})"
    return event(start, end, tags, path)


def _polygon(*corners: tuple[float, float]) -> str:
    return "m " + " l ".join(f"{x:.0f} {y:.0f}" for x, y in corners)


def _box(left: float, top: float, right: float, bottom: float) -> str:
    return _polygon((left, top), (right, top), (right, bottom), (left, bottom))


def _circle(x: float, y: float, r: float) -> str:
    k = r * 0.5523  # 베지어 곡선 네 개로 원을 그리는 비율
    curves = (
        (x - r, y - k, x - k, y - r, x, y - r),
        (x + k, y - r, x + r, y - k, x + r, y),
        (x + r, y + k, x + k, y + r, x, y + r),
        (x - k, y + r, x - r, y + k, x - r, y),
    )
    return f"m {x - r:.0f} {y:.0f} " + " ".join(
        "b " + " ".join(f"{value:.0f}" for value in curve) for curve in curves
    )
