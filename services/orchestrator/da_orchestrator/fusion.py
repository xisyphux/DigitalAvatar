"""Event fusion: turns local perception events and vision lookups into LLM context."""

from __future__ import annotations

import re
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime

from da_protocol.models import Gesture, Pose

# First line of the per-turn context system message; providers use it to tell context from persona.
CONTEXT_HEADER = "以下是系统根据本地感知与授权画面提供的实时上下文，仅供参考："

GESTURE_LABELS: dict[Gesture, str] = {
    Gesture.WAVE_HAND: "挥手",
    Gesture.THUMBS_UP: "竖起大拇指",
    Gesture.THUMBS_DOWN: "大拇指朝下",
    Gesture.OPEN_PALM: "张开手掌",
    Gesture.VICTORY: "比耶（V 字手势）",
    Gesture.POINTING_UP: "食指向上指",
    Gesture.CLOSED_FIST: "握拳",
    Gesture.I_LOVE_YOU: "比出“我爱你”手势",
    Gesture.NOD: "点头",
    Gesture.HEAD_SHAKE: "摇头",
}

# Non-verbal events that make the avatar speak proactively (via avatar.trigger).
TRIGGER_INSTRUCTIONS: dict[str, str] = {
    "gesture:wave_hand": "用户刚刚向你挥手打招呼。请热情、简短地回应问候。",
    "gesture:thumbs_up": "用户对你竖起了大拇指，表示赞同或满意。请简短地表示感谢。",
    "pose:hand_raised": "用户举起了手，似乎想提问。请简短地邀请用户说出问题。",
}

_VISION_PATTERNS = [
    r"这是什么", r"那是什么", r"是什么东西", r"手里", r"手上", r"拿着", r"看(一下|看|得到|到|见)",
    r"你能看", r"帮我看", r"什么颜色", r"我穿", r"周围", r"环境", r"身后", r"背景", r"屏幕上",
    r"\bwhat(?:'s| is) (?:this|that)\b", r"\bin my hand\b", r"\bcan you see\b", r"\blook at\b",
    r"\bwhat am i (?:holding|wearing)\b",
]
_VISION_RE = re.compile("|".join(_VISION_PATTERNS), re.IGNORECASE)


def needs_vision(text: str) -> bool:
    return bool(_VISION_RE.search(text))


@dataclass
class GestureObservation:
    gesture: Gesture
    confidence: float
    at_ms: int


@dataclass
class PerceptionState:
    window_ms: int
    gestures: deque[GestureObservation] = field(default_factory=lambda: deque(maxlen=32))
    active_poses: dict[Pose, int] = field(default_factory=dict)
    present: bool | None = None
    people_count: int = 0
    presence_changed_ms: int = 0

    def add_gesture(self, gesture: Gesture, confidence: float, at_ms: int) -> None:
        self.gestures.append(GestureObservation(gesture, confidence, at_ms))

    def set_pose(self, pose: Pose, active: bool, at_ms: int) -> None:
        if active:
            self.active_poses[pose] = at_ms
        else:
            self.active_poses.pop(pose, None)

    def set_presence(self, present: bool, people_count: int, at_ms: int) -> None:
        if present != self.present:
            self.presence_changed_ms = at_ms
        self.present = present
        self.people_count = people_count

    def recent_gestures(self, now_ms: int) -> list[GestureObservation]:
        cutoff = now_ms - self.window_ms
        return sorted((g for g in self.gestures if g.at_ms >= cutoff), key=lambda g: g.at_ms)

    def clear(self) -> None:
        self.gestures.clear()
        self.active_poses.clear()
        self.present = None
        self.people_count = 0

    def summary(self, now_ms: int | None = None) -> str:
        now_ms = now_ms if now_ms is not None else int(time.time() * 1000)
        parts: list[str] = []
        recent = self.recent_gestures(now_ms)
        if recent:
            described = [
                f"{GESTURE_LABELS[g.gesture]}（{max(0, (now_ms - g.at_ms) // 1000)} 秒前）" for g in recent[-5:]
            ]
            parts.append("用户最近的非语言动作：" + "、".join(described))
        if Pose.HAND_RAISED in self.active_poses:
            parts.append("用户正举着手")
        if Pose.LEANING_IN in self.active_poses:
            parts.append("用户正靠近屏幕")
        if self.present is False:
            parts.append("画面中暂时没有检测到用户")
        elif self.people_count > 1:
            parts.append(f"画面中有 {self.people_count} 人")
        return "；".join(parts)


def clock_text(now: datetime) -> str:
    return f"{now.year}年{now.month}月{now.day}日 星期{'一二三四五六日'[now.weekday()]} {now:%H:%M}"


def build_context_message(
    perception_summary: str,
    *,
    vision_note: str | None,
    vision_unavailable_reason: str | None,
    clock: str | None = None,
) -> str | None:
    """Build the extra system message injected before the user turn (None when nothing to add)."""
    lines: list[str] = []
    if clock:
        lines.append(f"[当前时间] {clock}")
    if perception_summary:
        lines.append(f"[非语言信号] {perception_summary}。可在合适时自然地回应，但不要逐条复述。")
    if vision_note:
        lines.append(f"[视觉观察] {vision_note}")
    if vision_unavailable_reason:
        lines.append(f"[视觉不可用] {vision_unavailable_reason}")
    if not lines:
        return None
    return CONTEXT_HEADER + "\n" + "\n".join(lines)
