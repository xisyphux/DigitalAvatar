from __future__ import annotations

import time
from types import SimpleNamespace

import numpy as np
import pytest
from chat_engine.data_models.chat_data_type import ChatDataType
from chat_engine.data_models.chat_signal_type import ChatSignalType
from chat_engine.data_models.runtime_data.data_bundle import DataBundleDefinition, DataBundleEntry
from da_bridge import avatar_handler_liteavatar_interruptible as av
from da_bridge import tts_handler_edgetts_interruptible as tts


def _text(key: str, text: str, end: bool = False) -> SimpleNamespace:
    data = SimpleNamespace(get_main_data=lambda: text, get_meta=lambda name, default=None: end)
    return SimpleNamespace(type=ChatDataType.AVATAR_TEXT, stream_id=SimpleNamespace(stream_key_str=key), data=data)


def _cancel(data_type: ChatDataType, key: str) -> SimpleNamespace:
    return SimpleNamespace(type=ChatSignalType.STREAM_CANCEL,
                           related_stream=SimpleNamespace(data_type=data_type, stream_key_str=key))


@pytest.fixture
def tts_env(monkeypatch):
    handler = tts.HandlerTTSInterruptible()
    handler.voice = "zh-CN-XiaoxiaoNeural"
    context = handler.create_context(SimpleNamespace(session_info=SimpleNamespace(session_id="s1")))
    submitted: list[tuple[int, bool]] = []
    context.submit_data = lambda bundle, finish_stream=False: submitted.append(
        (bundle.get_main_data().shape[-1], finish_stream))
    spoken: list[str] = []
    hooks: dict[str, object] = {}

    def fake_synthesize(text: str) -> np.ndarray:
        spoken.append(text)
        hook = hooks.pop(text, None)
        if callable(hook):
            hook()  # e.g. an interrupt arriving while this sentence is being synthesized
        return np.ones((1, 100), dtype=np.float32)

    monkeypatch.setattr(handler, "_synthesize", fake_synthesize)
    definition = DataBundleDefinition()
    definition.add_entry(DataBundleEntry.create_audio_entry("avatar_audio", 1, 24000))
    outputs = {ChatDataType.AVATAR_AUDIO: SimpleNamespace(definition=definition)}
    return SimpleNamespace(handler=handler, context=context, submitted=submitted, spoken=spoken, hooks=hooks,
                           outputs=outputs)


def test_tts_drops_in_flight_and_remaining_text_after_audio_cancel(tts_env) -> None:
    h, ctx, out = tts_env.handler, tts_env.context, tts_env.outputs
    tts_env.hooks["第二句。"] = lambda: h.on_signal(ctx, _cancel(ChatDataType.AVATAR_AUDIO, "audio_1"))

    h.handle(ctx, _text("text_1", "第一句。第二句。第三"), out)
    h.handle(ctx, _text("text_1", "句。"), out)
    h.handle(ctx, _text("text_1", "", end=True), out)

    assert tts_env.spoken == ["第一句。", "第二句。"]
    assert tts_env.submitted == [(100, False)]  # only the sentence finished before the interrupt

    h.handle(ctx, _text("text_2", "新的回答。"), out)
    h.handle(ctx, _text("text_2", "", end=True), out)
    assert tts_env.spoken[-1] == "新的回答。"
    assert tts_env.submitted[1:] == [(100, False), (240, True)]


def test_tts_drops_cancelled_text_stream(tts_env) -> None:
    h, ctx, out = tts_env.handler, tts_env.context, tts_env.outputs
    h.handle(ctx, _text("text_1", "未完成的半句"), out)
    h.on_signal(ctx, _cancel(ChatDataType.AVATAR_TEXT, "text_1"))
    h.handle(ctx, _text("text_1", "话。", end=True), out)
    assert tts_env.spoken == [] and tts_env.submitted == []


@pytest.fixture
def avatar_env(monkeypatch):
    monkeypatch.setattr(av, "FOLLOW_UP_DELAYS_S", (0.02, 0.05))
    passed: list[str] = []
    monkeypatch.setattr(av._upstream_avatar.HandlerTts2Face, "handle",
                        lambda self, ctx, inputs, defs: passed.append(inputs.stream_id.stream_key_str))
    handler = av.HandlerLiteAvatarInterruptible()
    context = object.__new__(av._upstream_avatar.HandlerTts2FaceContext)
    context.loop_running = True
    context.interrupts = 0

    def interrupt() -> None:
        context.interrupts += 1
        context._current_tts_stream_key = None

    context.interrupt = interrupt
    return SimpleNamespace(handler=handler, context=context, passed=passed)


def _audio(key: str) -> SimpleNamespace:
    return SimpleNamespace(type=ChatDataType.AVATAR_AUDIO, stream_id=SimpleNamespace(stream_key_str=key))


def test_avatar_handler_root_points_at_upstream(avatar_env) -> None:
    avatar_env.handler.handler_root = "/somewhere/da_bridge"
    assert avatar_env.handler.handler_root.endswith("handlers/avatar/liteavatar")


def test_avatar_repeats_interrupt_and_rejects_cancelled_stream(avatar_env) -> None:
    h, ctx = avatar_env.handler, avatar_env.context
    h.handle(ctx, _audio("audio_1"), {})
    ctx._current_tts_stream_key = "audio_1"
    h.on_signal(ctx, _cancel(ChatDataType.CLIENT_PLAYBACK, "playback_1"))
    h.handle(ctx, _audio("audio_1"), {})  # late audio of the interrupted reply
    time.sleep(0.15)
    assert ctx.interrupts == 1 + 2
    assert avatar_env.passed == ["audio_1"]


def test_avatar_follow_up_does_not_cut_new_reply(avatar_env) -> None:
    h, ctx = avatar_env.handler, avatar_env.context
    h.handle(ctx, _audio("audio_1"), {})
    ctx._current_tts_stream_key = "audio_1"
    h.on_signal(ctx, _cancel(ChatDataType.CLIENT_PLAYBACK, "playback_1"))
    h.handle(ctx, _audio("audio_2"), {})  # new reply starts before the follow-ups fire
    time.sleep(0.15)
    assert ctx.interrupts == 1
    assert avatar_env.passed == ["audio_1", "audio_2"]
