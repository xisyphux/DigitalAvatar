"""What the avatar's reply text becomes on its way to speech.

Upstream keeps only letters, digits, CJK and ``,.~!?，。！？`` when it cleans text for TTS and for the chat history, so
"今天 16:00 之后" was spoken (and remembered) as "今天 1600 之后", "1-2 个" as "12 个" and "I'll" as "Ill". Here the
punctuation that carries meaning is kept, and clock times and dates are written out the way they are said.
"""

from __future__ import annotations

import re

# Everything else (Markdown marks, emoji, brackets, quotes, line breaks) is still dropped.
_DROPPED = re.compile(r"[^a-zA-Z0-9\u4e00-\u9fff,.~!?，。！？ :：、；;'’%％℃°+/\-–—～]")
_CJK = re.compile(r"[\u4e00-\u9fff]")
_LATIN = re.compile(r"[a-zA-Z]")

_CLOCK = r"(?<![\d:：.])(?:[01]?\d|2[0-4])[:：][0-5]\d(?:[:：][0-5]\d)?(?![\d:：])"
_TIME = re.compile(r"(?<![\d:：.])(?P<h>[01]?\d|2[0-4])[:：](?P<m>[0-5]\d)(?:[:：](?P<s>[0-5]\d))?(?![\d:：])"
                   r"(?:\s*(?P<half>[ap])(?:m\b|\.m\b\.?))?", re.IGNORECASE)
_HALF_BEFORE = re.compile(r"(?:上午|下午|早上|凌晨|中午|晚上|傍晚)\s*$")
_DATE = re.compile(r"(?<![\d\-/])(?P<y>(?:19|20)\d\d)(?P<sep>[-/])(?P<m>0?[1-9]|1[0-2])(?P=sep)"
                   r"(?P<d>0?[1-9]|[12]\d|3[01])(?![\d\-/])")
_DASH = r"\s*[-–—~～]+\s*"
_TIME_RANGE = re.compile(rf"({_CLOCK}(?:\s*[ap](?:m\b|\.m\b\.?))?){_DASH}(?=(?:上午|下午|晚上)?\s*{_CLOCK})",
                         re.IGNORECASE)
_UNIT_RANGE = re.compile(rf"(?<=[点分时日号月]){_DASH}(?=\d|上午|下午|晚上)")
# "~" ends a clause for the sentence splitter; between numbers it is a range and must not split the text.
_RANGE_TILDE = re.compile(r"(?<=[\d点分时日号月])(\s*)[~～]+")
# A dash or slash that joins nothing (a Markdown bullet) is not read out; "-5" keeps its sign.
_STRAY = re.compile(r"(?<![0-9a-zA-Z\u4e00-\u9fff])(?:[-–—]+(?!\d)|/+)")
_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
           "November", "December")


def filter_text(text: str) -> str:
    """Drop-in for upstream's ``filter_text``; safe on streamed fragments."""
    return _DROPPED.sub("", text)


def join_ranges(text: str) -> str:
    """"14:00~15:00" -> "14:00-15:00", applied to the buffered text before it is split into sentences."""
    return _RANGE_TILDE.sub(r"\1-", text)


def is_chinese(text: str, default: bool = True) -> bool:
    if _CJK.search(text):
        return True
    return False if _LATIN.search(_TIME.sub("", text)) else default


def _time_zh(match: re.Match[str]) -> str:
    hour, minute, second = int(match["h"]), int(match["m"]), match["s"]
    prefix = ""
    if match["half"] and not _HALF_BEFORE.search(match.string[:match.start()]):
        prefix = "上午" if match["half"].lower() == "a" else "下午"
    text = f"{prefix}{hour}点"
    if minute or second:
        text += f"{minute}分" if minute >= 10 else f"零{minute}分" if minute else "零分"
    if second and int(second):
        text += f"{int(second)}秒"
    return text


def _time_en(match: re.Match[str]) -> str:
    hour, minute = int(match["h"]), int(match["m"])
    if match["half"]:
        half = " AM" if match["half"].lower() == "a" else " PM"
    elif hour >= 13 or hour == 0:
        half = " PM" if 13 <= hour < 24 else " AM"
        hour = hour % 12 or 12
    else:
        half = ""
    if minute:
        return f"{hour}:{minute:02d}{half}"
    return f"{hour}{half}" if half else f"{hour} o'clock"


def spoken(text: str, chinese: bool | None = None) -> str:
    """One sentence as it should be read aloud. ``chinese``: its language if the sentence itself does not show it."""
    zh = is_chinese(text, True if chinese is None else chinese)
    text = _STRAY.sub("", text)
    if zh:
        text = _TIME_RANGE.sub(r"\1到", text)
        text = _DATE.sub(lambda d: f"{d['y']}年{int(d['m'])}月{int(d['d'])}日", text)
        text = _TIME.sub(_time_zh, text)
        return _UNIT_RANGE.sub("到", text)
    text = _TIME_RANGE.sub(r"\1 to ", text)
    text = _DATE.sub(lambda d: f"{_MONTHS[int(d['m']) - 1]} {int(d['d'])}, {d['y']}", text)
    return _TIME.sub(_time_en, text)
