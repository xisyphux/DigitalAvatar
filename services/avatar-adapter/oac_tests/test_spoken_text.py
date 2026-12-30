"""Reply text on its way to speech: meaningful punctuation survives, times and dates are said the natural way."""

import pytest
from da_bridge.spoken_text import filter_text, join_ranges, spoken


@pytest.mark.parametrize(("text", "said"), [
    ("今天 16:00 之后有空档。", "今天 16点 之后有空档。"),
    ("9:05 开始，10：30 结束。", "9点零5分 开始，10点30分 结束。"),
    ("下午 4:00 PM 见。", "下午 4点 见。"),
    ("4:30pm 见。", "下午4点30分 见。"),
    ("14:00-15:00 有会。", "14点到15点 有会。"),
    ("下午2点~3点有空。", "下午2点到3点有空。"),
    ("会议在 2026-12-30 09:00。", "会议在 2026年12月30日 9点。"),
    ("I'm free after 16:00.", "I'm free after 4 PM."),
    ("From 9:00 to 10:30, or 13:15-14:00.", "From 9 o'clock to 10:30, or 1:15 PM to 2 PM."),
    ("It's on 2026-12-30 at 3:00 PM.", "It's on December 30, 2026 at 3 PM."),
    ("- 要 1-2 个，零下-5℃，涨了 50%", " 要 1-2 个，零下-5℃，涨了 50%"),
])
def test_spoken(text: str, said: str) -> None:
    assert spoken(join_ranges(filter_text(text))) == said


@pytest.mark.parametrize("text", ["画面是 16:9 的。", "版本 1.10:05", "编号 12:34:56:78", "电话 138-0000-0000。",
                                  "共 1600 人。"])
def test_other_numbers_are_left_alone(text: str) -> None:
    assert spoken(text) == text


def test_a_time_alone_is_read_in_the_language_of_the_reply() -> None:
    assert spoken("16:00.", chinese=False) == "4 PM."
    assert spoken("16:00。") == "16点。"


def test_markup_is_still_dropped() -> None:
    assert filter_text("**好**的😀\n（见`a.py`）") == "好的见a.py"
