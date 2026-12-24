"""Per-session Edge TTS voice choices, staged next to the session portrait.

The orchestrator forwards the voice with the photo for one exact RTC ID; the TTS handler claims it when that
session's context is created. ``None`` fields fall back to the handler's configured voice, rate and pitch.
``clone:<id>`` is the caller's own voice, registered with the speech service by the orchestrator.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, replace

from da_bridge.session_portraits import PendingPortraits

# Voices offered by the desktop album; Edge TTS rejects names outside its catalogue anyway.
VOICES = frozenset({
    "zh-CN-XiaoxiaoNeural", "zh-CN-XiaoyiNeural", "zh-CN-YunxiaNeural", "zh-CN-YunxiNeural",
    "zh-CN-YunjianNeural", "zh-CN-YunyangNeural", "zh-CN-liaoning-XiaobeiNeural", "zh-CN-shaanxi-XiaoniNeural",
    "zh-HK-HiuMaanNeural", "zh-HK-WanLungNeural", "zh-TW-HsiaoChenNeural", "zh-TW-HsiaoYuNeural",
})
CLONE_PREFIX = "clone:"
_CLONE = re.compile(r"clone:[0-9a-f]{32}")
_RATE = re.compile(r"[+-](\d{1,3})%")
_PITCH = re.compile(r"[+-](\d{1,2})Hz")
_RATE_LIMITS = (-50, 100)
_PITCH_LIMITS = (-50, 50)


@dataclass(frozen=True)
class VoiceChoice:
    voice: str | None = None
    rate: str | None = None
    pitch: str | None = None

    def with_voice(self, voice: str) -> VoiceChoice:
        return replace(self, voice=voice)


def _signed(value: str) -> int:
    return int(value[:-1] if value.endswith("%") else value[:-2])


def parse_voice(voice: str | None, rate: str | None, pitch: str | None) -> VoiceChoice:
    """Validate client-supplied voice settings; raises ``ValueError`` on anything outside the offered range."""
    if voice is not None and voice not in VOICES and _CLONE.fullmatch(voice) is None:
        raise ValueError("unsupported voice")
    if rate is not None and (_RATE.fullmatch(rate) is None or not _RATE_LIMITS[0] <= _signed(rate) <= _RATE_LIMITS[1]):
        raise ValueError("rate must be a signed percentage between -50% and +100%")
    if pitch is not None and (_PITCH.fullmatch(pitch) is None
                              or not _PITCH_LIMITS[0] <= _signed(pitch) <= _PITCH_LIMITS[1]):
        raise ValueError("pitch must be signed hertz between -50Hz and +50Hz")
    return VoiceChoice(voice, rate, pitch)


SESSION_VOICES: PendingPortraits[VoiceChoice] = PendingPortraits(ttl_s=120, capacity=8)


def stage_voice(webrtc_id: str, choice: VoiceChoice) -> None:
    SESSION_VOICES.take(webrtc_id)  # a repeated upload for the same peer replaces its choice
    SESSION_VOICES.put(webrtc_id, choice)


def voice_stager(animal_voice: str | None) -> Callable[[str, VoiceChoice, object], None]:
    """Stages a choice for one RTC ID; an automatic voice becomes ``animal_voice`` for animal portraits."""
    def stage(webrtc_id: str, choice: VoiceChoice, prepared: object) -> None:
        if choice.voice is None and animal_voice and getattr(prepared, "animal", False):
            choice = choice.with_voice(animal_voice)
        if choice != VoiceChoice():
            stage_voice(webrtc_id, choice)
    return stage
