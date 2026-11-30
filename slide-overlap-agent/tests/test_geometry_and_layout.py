from slidefix.geometry import Rect
from slidefix.model import Element, Kind, Paragraph
from slidefix.textlayout import layout_text


def test_rect_intersection_and_touching_edges():
    a, b = Rect(0, 0, 10, 10), Rect(5, 5, 10, 10)
    assert a.intersection(b) == Rect(5, 5, 5, 5)
    assert Rect(0, 0, 10, 10).intersection(Rect(10, 0, 10, 10)) is None  # touching is not overlap


def _box(w, h, text, size=18, anchor="top"):
    return Element(1, "t", Kind.TEXT, Rect(0, 0, w, h), anchor=anchor,
                   paragraphs=[Paragraph(text, size)])


def test_narrower_box_wraps_into_more_lines():
    text = "Regulatory review adds six to eight weeks to every market entry plan"
    assert len(layout_text(_box(200, 200, text)).lines) > len(layout_text(_box(600, 200, text)).lines)


def test_overflow_and_anchor():
    text = "one two three four five six seven eight nine ten eleven twelve"
    lay = layout_text(_box(80, 30, text))
    assert lay.overflows and lay.overflow_bottom > 0 and lay.overflow_top == 0
    mid = layout_text(_box(80, 30, text, anchor="middle"))
    assert mid.overflow_top > 0 and mid.overflow_bottom > 0  # centred text spills both ways


def test_ink_is_smaller_than_box():
    lay = layout_text(_box(600, 200, "Short"))
    assert lay.content.w < 100 and lay.content.h < 30
