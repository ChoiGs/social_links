import re
from decimal import Decimal
from itertools import pairwise, product

import pytest
from samples import chart_dict

from social_links.chart import Chart, check_chart, describe_chart, draw, read_value, unconfirmed
from social_links.chart import width as text_width


def chart(kind: str, *points: tuple[str, str], **fields: str) -> Chart:
    values = [{"label": label, "value": value} for label, value in points]
    return Chart.model_validate(chart_dict(kind=kind, points=values, **fields))


COFIX = [("8월", "3.18%"), ("9월", "3.43%"), ("10월", "3.62%"), ("11월", "3.74%")]
KOSPI = [("9일", "5240.11"), ("10일", "5198.40"), ("11일", "5105.12"), ("15일", "5010.04")]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("3.74%", ("3.74", "%")),
        ("-0.3%", ("-0.3", "%")),
        ("0.25%포인트", ("0.25", "%p")),
        ("47,713.51", ("47713.51", "")),
        ("2만3308.75", ("23308.75", "")),
        ("2조8,034억원", ("2803400000000", "원")),
        ("약 85억 달러", ("8500000000", "달러")),
        ("8천억원", ("800000000000", "원")),
        ("1억2천만원", ("120000000", "원")),
        ("4.97~6.37%", None),
        ("2년 11개월", None),
        ("3% 이상 5%", None),
        ("두 차례", None),
        ("", None),
    ],
)
def test_read_value(text: str, expected: tuple[str, str] | None) -> None:
    assert read_value(text) == (expected and (Decimal(expected[0]), expected[1]))


@pytest.mark.parametrize(
    ("bad", "expected"),
    [
        (chart("number", *COFIX[:3]), "큰 숫자 차트의 수치가 3개입니다. 1~2개"),
        (chart("line", *COFIX[:2]), "꺾은선 차트의 수치가 2개입니다. 3~5개"),
        (chart("bar", ("다우", "1.62%"), ("외국인", "8103억원")), "단위가 다른 수치"),
        (chart("bar", ("다우", "1.62%"), ("나스닥", "-0.87%")), "음수를 넣을 수 없습니다"),
        (chart("number", ("국민은행", "4.97~6.37%")), "'4.97~6.37%'를 읽을 수 없습니다"),
        (chart("number", ("열다섯 글자를 넘는 이름", "3.74%")), "차트의 이름"),
        (chart("number", COFIX[3], note=" "), "차트의 기준 ''이 0자입니다"),
    ],
)
def test_check_chart(bad: Chart, expected: str) -> None:
    assert any(expected in problem for problem in check_chart(bad)), check_chart(bad)


def test_chart_numbers_must_be_confirmed_with_their_unit() -> None:
    confirmed = ["3.74%", "0.12%포인트", "4.97~6.37%", "23,308.75", "2조8034억원", "두 차례"]
    same = [("a", "3.74%"), ("b", "0.12%p"), ("c", "4.97%"), ("d", "6.37%"), ("e", "-3.74%")]
    assert unconfirmed(chart("bar", *same), confirmed) == []
    assert unconfirmed(chart("bar", ("a", "2만3308.75"), ("b", "28034억원")), confirmed) == []

    wrong = [("a", "3.7%"), ("b", "0.12%"), ("c", "3.74"), ("d", "2조8천억원")]
    assert unconfirmed(chart("bar", *wrong), confirmed) == [value for _, value in wrong]


def test_describe_chart() -> None:
    text = describe_chart(chart("line", *COFIX[:3], title="코픽스", note="은행연합회"))
    assert text == "꺾은선 · 코픽스 · 8월 3.18%, 9월 3.43%, 10월 3.62% (은행연합회)"


def shown(lines: list[str]) -> list[tuple[str, dict[str, float], str]]:
    """ASS 줄마다 (나타나는 시각, 놓인 범위, 글자). 도형의 글자는 비운다."""
    found = []
    for line in lines:
        tags, text = re.fullmatch(r"[^{]*\{(.*)\}(.*)", line).groups()  # type: ignore[union-attr]
        if r"\p1" in tags:
            numbers = [float(n) for n in re.findall(r"-?\d+", text)]
            xs, ys, text = numbers[::2], numbers[1::2], ""
        else:
            align, x, y = re.match(r"\\an(\d)\\pos\((-?\d+),(-?\d+)\)", tags).groups()  # type: ignore[union-attr]
            size = float(re.search(r"\\fs(\d+)", tags)[1])  # type: ignore[index]
            left = float(x) - text_width(text) * size * {"7": 0, "8": 0.5, "9": 1}[align]
            # 글자의 위아래는 글자 크기의 12~87% 자리에 놓인다 (libass로 그려 잰 값)
            xs = [left, left + text_width(text) * size]
            ys = [float(y) + size * 0.12, float(y) + size * 0.87]
        box = {"left": min(xs), "right": max(xs), "top": min(ys), "bottom": max(ys)}
        found.append((line.split(",")[1], box, text))
    return found


@pytest.mark.parametrize(
    "drawn",
    [
        chart("number", *COFIX[2:]),
        chart("number", ("8거래일 연속", "10조5528억원"), title="가" * 15, note="가" * 24),
        chart("number", ("15일", "999.9포인트"), ("16일", "1,002.31포인트")),
        chart("number", ("계약 규모", "약 85억달러")),
        chart("line", *COFIX),
        chart("line", *KOSPI, ("16일", "47,713.51"), title="가" * 15, note="가" * 24),
        chart("line", *reversed(COFIX)),
        chart("line", *[("가나다라마바사아", "3.74%")] * 5),
        chart("bar", *[("가나다라마바사아", "10조5528억원")] * 5, title="가" * 15),
        chart("bar", ("기준금리", "0%"), ("물가", "0%")),
    ],
)
def test_everything_stays_clear_of_app_buttons_and_subtitles(drawn: Chart) -> None:
    for _, box, text in shown(draw(drawn, 0, 10)):
        assert box["left"] >= 48 and box["right"] <= 889, (text, box)
        assert box["top"] >= 288 and box["bottom"] <= 935, (text, box)


def test_number_counts_from_previous_value() -> None:
    frames: dict[str, str] = {}
    for start, box, text in shown(draw(chart("number", *COFIX[2:]), 0, 5)):
        if re.fullmatch(r"[\d.]", text) and box["top"] > 400:
            frames[start] = text + frames.get(start, "")  # 오른쪽 자리부터 그린다
    values = list(frames.values())
    assert (values[0], values[-1], len(values)) == ("3.62", "3.74", 13)
    assert values == sorted(values)


def test_amount_without_plain_digits_is_shown_at_once() -> None:
    lines = draw(chart("number", ("14일", "1조6930억원"), ("15일", "2조8034억원")), 0, 5)
    assert {start for start, _, _ in shown(lines)} == {"0:00:00.00"}


def test_line_values_never_touch_the_line() -> None:
    shapes = [shape for count in (3, 4, 5) for shape in product("123", repeat=count)]
    for shape in shapes:
        values = [f"{digit},010.04" for digit in shape]
        found = shown(draw(chart("line", *[("14일", value) for value in values]), 0, 5))
        labels = [box for _, box, text in found if text in values]
        dots = [
            ((box["left"] + box["right"]) / 2, (box["top"] + box["bottom"]) / 2)
            for _, box, text in found
            if not text and box["right"] - box["left"] < 50
        ]
        assert len(labels) == len(dots) == len(shape)
        for (x0, y0), (x1, y1) in pairwise(dots):
            for step in range(41):
                x, y = x0 + (x1 - x0) * step / 40, y0 + (y1 - y0) * step / 40
                assert not any(
                    box["left"] <= x <= box["right"] and box["top"] <= y <= box["bottom"]
                    for box in labels
                ), shape
