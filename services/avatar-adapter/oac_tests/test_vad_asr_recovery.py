from __future__ import annotations

import inspect
import os
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from chat_engine.common.handler_base import HandlerBase
from chat_engine.data_models.chat_data_type import ChatDataType
from chat_engine.data_models.chat_signal import ChatSignal, SignalFilterRule
from chat_engine.data_models.chat_signal_type import ChatSignalSourceType, ChatSignalType
from chat_engine.data_models.chat_stream import ChatStreamIdentity
from da_bridge import asr_handler_sensevoice_empty_signal as adapted_asr
from da_bridge.vad_handler_silero_asr_recovery import HandlerAudioVADASRRecovery
from engine_utils.import_utils import import_class
from handlers.vad.silerovad.vad_handler_silero import SpeakingStatus

ROOT = Path(__file__).resolve().parents[3]


def _empty_asr_signal(stream: ChatStreamIdentity) -> ChatSignal:
    return ChatSignal(
        type=ChatSignalType.ENVIRONMENT_EVENT,
        source_type=ChatSignalSourceType.HANDLER,
        related_stream=stream,
        signal_data={"event": "asr_empty_result"},
    )


def _vad_context(stream: ChatStreamIdentity) -> SimpleNamespace:
    return SimpleNamespace(
        input_enabled=False,
        speaking_status=SpeakingStatus.END,
        current_stream_id=stream,
        da_active_playback_streams=set(),
    )


@pytest.mark.parametrize("status", [SpeakingStatus.END, SpeakingStatus.POST_END])
def test_empty_asr_result_recovers_matching_vad_stream(status: SpeakingStatus) -> None:
    current = ChatStreamIdentity(data_type=ChatDataType.HUMAN_AUDIO, builder_id=1, stream_id=2)
    handler = HandlerAudioVADASRRecovery()
    context = _vad_context(current)
    context.speaking_status = status

    handler.on_signal(context, _empty_asr_signal(current))

    assert context.input_enabled


def test_vad_subscribes_to_empty_asr_events() -> None:
    handler = HandlerAudioVADASRRecovery()

    detail = handler.get_handler_detail(SimpleNamespace(), SimpleNamespace())

    assert SignalFilterRule(
        ChatSignalType.ENVIRONMENT_EVENT,
        ChatSignalSourceType.HANDLER,
        ChatDataType.HUMAN_AUDIO,
    ) in detail.signal_filters


def test_vad_adapter_still_loads_the_upstream_silero_model_after_oac_registration() -> None:
    handler = HandlerAudioVADASRRecovery()
    # HandlerManager.register_handler sets handler_root to the directory of the module defining the class.
    handler.handler_root = os.path.split(inspect.getmodule(type(handler)).__file__)[0]

    handler.load(None)

    assert handler.model is not None


@pytest.mark.parametrize(
    ("module", "expected_class"),
    [
        ("da_bridge/asr_handler_sensevoice_empty_signal", adapted_asr.HandlerASREmptySignal),
        ("da_bridge/vad_handler_silero_asr_recovery", HandlerAudioVADASRRecovery),
    ],
)
def test_oac_loader_selects_the_adapter_handler(module: str, expected_class: type) -> None:
    _, handler_class = import_class(module, HandlerBase, [str(ROOT / "services/avatar-adapter/oac_handlers")])

    assert handler_class is expected_class


def test_empty_asr_result_does_not_reopen_during_avatar_playback() -> None:
    current = ChatStreamIdentity(data_type=ChatDataType.HUMAN_AUDIO, builder_id=1, stream_id=2)
    playback = ChatStreamIdentity(data_type=ChatDataType.CLIENT_PLAYBACK, builder_id=3, stream_id=4)
    handler = HandlerAudioVADASRRecovery()
    context = _vad_context(current)
    handler.on_signal(context, ChatSignal(type=ChatSignalType.STREAM_BEGIN, related_stream=playback))

    handler.on_signal(context, _empty_asr_signal(current))

    assert not context.input_enabled
    handler.on_signal(context, ChatSignal(type=ChatSignalType.STREAM_END, related_stream=playback))
    assert context.input_enabled


def test_stale_empty_asr_result_does_not_reopen_new_speech() -> None:
    current = ChatStreamIdentity(data_type=ChatDataType.HUMAN_AUDIO, builder_id=1, stream_id=2)
    stale = ChatStreamIdentity(data_type=ChatDataType.HUMAN_AUDIO, builder_id=1, stream_id=1)
    handler = HandlerAudioVADASRRecovery()
    context = _vad_context(current)

    handler.on_signal(context, _empty_asr_signal(stale))

    assert not context.input_enabled


def test_sensevoice_emits_recovery_signal_for_tag_only_result(monkeypatch) -> None:
    handler = adapted_asr.HandlerASREmptySignal()
    handler.model = SimpleNamespace(generate=lambda **_kwargs: [{"text": "<|en|><|Speech|>"}])
    stream = ChatStreamIdentity(data_type=ChatDataType.HUMAN_AUDIO, builder_id=1, stream_id=2)
    signals: list[ChatSignal] = []
    context = SimpleNamespace(
        audio_slice_context=SimpleNamespace(flush=lambda: None),
        output_audios=[np.zeros(16000, dtype=np.float32)],
        audio_dump_file=None,
        emit_signal=signals.append,
        submit_data=lambda *_args, **_kwargs: pytest.fail("empty ASR must not submit HUMAN_TEXT"),
    )
    inputs = SimpleNamespace(
        type=ChatDataType.HUMAN_AUDIO,
        data=SimpleNamespace(get_main_data=lambda: np.zeros(512, dtype=np.float32)),
        is_last_data=True,
        stream_id=stream,
    )
    monkeypatch.setattr(adapted_asr, "slice_data", lambda *_args: [])

    handler.handle(context, inputs, {ChatDataType.HUMAN_TEXT: SimpleNamespace(definition=object())})

    assert len(signals) == 1
    assert signals[0].type == ChatSignalType.ENVIRONMENT_EVENT
    assert signals[0].related_stream == stream
    assert signals[0].signal_data == {"event": "asr_empty_result"}


def test_sensevoice_keeps_submitting_recognized_text(monkeypatch) -> None:
    class FakeBundle:
        def __init__(self, _definition) -> None:
            self.text = None

        def set_main_data(self, text: str) -> None:
            self.text = text

    handler = adapted_asr.HandlerASREmptySignal()
    handler.model = SimpleNamespace(generate=lambda **_kwargs: [{"text": "<|zh|>你好"}])
    submitted: list[tuple[FakeBundle, bool]] = []
    context = SimpleNamespace(
        audio_slice_context=SimpleNamespace(flush=lambda: None),
        output_audios=[np.zeros(16000, dtype=np.float32)],
        audio_dump_file=None,
        emit_signal=lambda _signal: pytest.fail("recognized ASR must not emit the empty-result event"),
        submit_data=lambda bundle, finish_stream: submitted.append((bundle, finish_stream)),
    )
    inputs = SimpleNamespace(
        type=ChatDataType.HUMAN_AUDIO,
        data=SimpleNamespace(get_main_data=lambda: np.zeros(512, dtype=np.float32)),
        is_last_data=True,
        stream_id=ChatStreamIdentity(data_type=ChatDataType.HUMAN_AUDIO, builder_id=1, stream_id=2),
    )
    monkeypatch.setattr(adapted_asr, "slice_data", lambda *_args: [])
    monkeypatch.setattr(adapted_asr, "DataBundle", FakeBundle)

    handler.handle(context, inputs, {ChatDataType.HUMAN_TEXT: SimpleNamespace(definition=object())})

    assert len(submitted) == 1
    assert submitted[0][0].text == "你好"
    assert submitted[0][1]


def test_voice_like_clips_near_the_volume_gate_are_logged_once_per_second(monkeypatch) -> None:
    from da_bridge import vad_handler_silero_asr_recovery as recovery
    from handlers.vad.silerovad import vad_handler_silero as upstream

    logged: list[str] = []
    monkeypatch.setattr(recovery.logger, "info", logged.append)
    monkeypatch.setattr(upstream.HandlerAudioVAD, "_inference", lambda self, context, clip, sr=16000: 0.9)
    clock = [100.0]
    monkeypatch.setattr(recovery.time, "monotonic", lambda: clock[0])
    handler = HandlerAudioVADASRRecovery()
    context = SimpleNamespace(speaking_status=SpeakingStatus.END, current_db=-47.0, da_quiet_logged_at=0.0,
                              config=SimpleNamespace(speaking_threshold=0.5, volume_threshold=-50.0))
    clip = np.zeros(512, np.float32)

    assert handler._inference(context, clip) == 0.9
    handler._inference(context, clip)  # within the same second: not logged again
    clock[0] += 1.0
    context.current_db = -55.0
    handler._inference(context, clip)
    context.current_db = -20.0  # clearly loud: not interesting
    clock[0] += 1.0
    handler._inference(context, clip)
    context.speaking_status = SpeakingStatus.START  # already in a turn: not gated
    context.current_db = -55.0
    clock[0] += 1.0
    handler._inference(context, clip)
    assert logged == [
        "VAD quiet voice-like audio: -47.0 dB, prob 0.90, gate -50 dB (accepted)",
        "VAD quiet voice-like audio: -55.0 dB, prob 0.90, gate -50 dB (ignored)",
    ]
