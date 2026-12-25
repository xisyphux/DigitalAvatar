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
from da_bridge.playback_correlation import WEBEX_DUPLEX_STATE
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
        da_active_playback_streams={},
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


def _real_vad_context(*, webex_duplex: bool = False):
    from handlers.vad.silerovad.vad_handler_silero import SileroVADConfigModel

    handler = HandlerAudioVADASRRecovery()
    session = SimpleNamespace(session_info=SimpleNamespace(session_id="s1"),
                              shared_states=SimpleNamespace(**{WEBEX_DUPLEX_STATE: webex_duplex}))
    return handler, handler.create_context(session, SileroVADConfigModel(end_delay=9600))


def test_energy_detected_reconnection_resumes_the_turn_instead_of_ending_it_again() -> None:
    _, context = _real_vad_context()
    clip = np.zeros(context.clip_size, np.float32)
    context.speaking_status = SpeakingStatus.POST_END
    context.last_stream_end_time = 0
    context.silence_length = context.config.end_delay + 4 * context.clip_size
    context.current_db = -22.0  # above post_end_energy_threshold, while the model still says "not speech"
    extra: dict = {}
    for index in range(context.config.start_delay // context.clip_size):
        _, extra = context.update_status(0.1, clip, timestamp=(index + 1) * context.clip_size)
    assert extra.get("reconnect_triggered") and context.speaking_status == SpeakingStatus.START
    _, extra = context.update_status(0.1, clip, timestamp=5000)
    assert not extra.get("human_speech_end")  # upstream alone ended the resumed turn on this very clip
    assert context.speaking_status == SpeakingStatus.START


@pytest.mark.parametrize("webex_duplex", [True, False])
def test_only_webex_vad_keeps_listening_and_interrupts_once_at_confirmed_speech_start(webex_duplex) -> None:
    handler, context = _real_vad_context(webex_duplex=webex_duplex)
    playback = ChatStreamIdentity(data_type=ChatDataType.CLIENT_PLAYBACK, builder_id=3, stream_id=4)
    handler.on_signal(context, ChatSignal(type=ChatSignalType.STREAM_BEGIN, related_stream=playback))
    assert context.input_enabled == webex_duplex

    signals = []
    context.emit_signal = signals.append
    context.speaking_status = SpeakingStatus.PRE_START
    context.speech_length = context.config.start_delay
    clip = np.zeros(context.clip_size, np.float32)
    context.audio_history.append((clip, 0))
    _, extra = context.update_status(0.95, clip, timestamp=0)
    assert extra.get("human_speech_start")
    context.update_status(0.95, clip, timestamp=context.clip_size)
    assert [signal.type for signal in signals] == ([ChatSignalType.INTERRUPT] if webex_duplex else [])
    assert [signal.related_stream for signal in signals] == ([playback] if webex_duplex else [])


def test_webex_vad_reopens_the_gate_after_upstream_ended_the_previous_utterance(monkeypatch) -> None:
    from handlers.vad.silerovad import vad_handler_silero as upstream

    listened: list[bool] = []

    def consume(_handler, context, _audio, _outputs):
        listened.append(context.input_enabled)
        context.input_enabled = False  # upstream self-disables after the end of a human reply

    monkeypatch.setattr(upstream.HandlerAudioVAD, "handle", consume)
    handler, context = _real_vad_context(webex_duplex=True)
    _, ordinary = _real_vad_context(webex_duplex=False)
    sample = SimpleNamespace(type=ChatDataType.MIC_AUDIO, data=SimpleNamespace(get_main_data=lambda: None))
    context.input_enabled = ordinary.input_enabled = False
    handler.handle(context, sample, {})
    handler.handle(context, sample, {})
    handler.handle(ordinary, sample, {})
    assert listened == [True, True, False]


def test_mic_input_is_summarised_every_five_seconds(monkeypatch) -> None:
    from da_bridge import vad_handler_silero_asr_recovery as recovery

    logged: list[str] = []
    monkeypatch.setattr(recovery.logger, "info", logged.append)
    clock = [10.0]
    monkeypatch.setattr(recovery.time, "monotonic", lambda: clock[0])
    context = SimpleNamespace(da_mic=recovery._MicStats(10.0), input_enabled=True, speaking_status=SpeakingStatus.END)

    def mic(value: int) -> SimpleNamespace:
        audio = np.full((1, 320), value, np.int16)
        return SimpleNamespace(type=ChatDataType.MIC_AUDIO, data=SimpleNamespace(get_main_data=lambda: audio))

    recovery.HandlerAudioVADASRRecovery._count_mic(context, mic(3277))
    context.da_mic.max_prob = 0.42
    context.input_enabled = False
    clock[0] += 5.0
    recovery.HandlerAudioVADASRRecovery._count_mic(context, mic(100))
    assert logged == ["VAD mic: 640 samples in 5.0s (320 while listening), peak -20.0 dBFS, max speech prob 0.42"]
    assert context.da_mic.samples == 0 and context.da_mic.since == 15.0


@pytest.mark.parametrize(("raw", "noise"), [
    ("<|zh|><|NEUTRAL|><|Speech|><|withitn|>91是质数吗？", False),
    ("<|zh|><|NEUTRAL|><|Speech|><|withitn|>两个。", False),
    ("<|zh|><|NEUTRAL|><|Speech|><|withitn|>喂喂喂。", False),
    ("<|zh|><|EMO_UNKNOWN|><|Speech|><|withitn|>嗯。", True),
    ("<|zh|><|EMO_UNKNOWN|><|Speech|><|withitn|>啊，嗯", True),
    ("<|nospeech|><|EMO_UNKNOWN|><|Event_UNK|><|woitn|>the", True),
    ("<|en|><|EMO_UNKNOWN|><|Cough|><|woitn|>ok", True),
    ("<|en|><|EMO_UNKNOWN|><|Speech|><|withitn|>The.", True),
    ("<|en|><|EMO_UNKNOWN|><|Speech|><|withitn|>The plan is ready.", False),
])
def test_noise_transcripts_are_recognised(raw: str, noise: bool) -> None:
    text = adapted_asr._TAG.sub("", raw).strip()
    assert adapted_asr.is_noise(raw, text) is noise


def test_sensevoice_detects_the_language_and_drops_noise(monkeypatch) -> None:
    calls: list[dict] = []
    handler = adapted_asr.HandlerASREmptySignal()
    handler.model = SimpleNamespace(generate=lambda **kwargs: calls.append(kwargs) or [
        {"text": "<|zh|><|EMO_UNKNOWN|><|Speech|><|withitn|>嗯。"}])
    signals: list[ChatSignal] = []
    context = SimpleNamespace(
        audio_slice_context=SimpleNamespace(flush=lambda: None),
        output_audios=[np.zeros(16000, dtype=np.float32)],
        audio_dump_file=None,
        emit_signal=signals.append,
        submit_data=lambda *_args, **_kwargs: pytest.fail("noise must not reach the LLM"),
    )
    stream = ChatStreamIdentity(data_type=ChatDataType.HUMAN_AUDIO, builder_id=1, stream_id=2)
    inputs = SimpleNamespace(type=ChatDataType.HUMAN_AUDIO, is_last_data=True, stream_id=stream,
                             data=SimpleNamespace(get_main_data=lambda: np.zeros(512, dtype=np.float32)))
    monkeypatch.setattr(adapted_asr, "slice_data", lambda *_args: [])

    handler.handle(context, inputs, {ChatDataType.HUMAN_TEXT: SimpleNamespace(definition=object())})

    assert calls[0]["language"] == "auto" and calls[0]["use_itn"] is True
    assert [s.signal_data for s in signals] == [{"event": "asr_empty_result"}]


def test_sensevoice_does_not_keep_user_audio_on_disk(tmp_path, monkeypatch) -> None:
    from handlers.asr.sensevoice import asr_handler_sensevoice as upstream

    monkeypatch.setattr(upstream.DirectoryInfo, "get_project_dir", staticmethod(lambda: str(tmp_path)))
    handler = adapted_asr.HandlerASREmptySignal()
    context = handler.create_context(SimpleNamespace(session_info=SimpleNamespace(session_id="s1")))
    assert context.audio_dump_file is None
    assert not (tmp_path / "dump_talk_audio.pcm").exists()


def test_turn_gate_reports_each_utterances_verdict() -> None:
    from da_bridge.turn_commit import CONFIRMED, MERGED, TIMEOUT, TurnGate

    gate = TurnGate()
    gate.resolve("a", MERGED)
    gate.resolve("b", CONFIRMED)
    assert (gate.wait("a", 1.0), gate.wait("b", 1.0)) == (MERGED, CONFIRMED)
    assert gate.wait("c", 0.01) == TIMEOUT


def _vad_with_stream(stream: ChatStreamIdentity):
    handler, context = _real_vad_context()
    streamer = SimpleNamespace(current_stream=SimpleNamespace(identity=stream))
    context.data_submitter = SimpleNamespace(get_streamer=lambda _type: streamer)
    return handler, context


def _end_utterance(context) -> None:
    clip = np.zeros(context.clip_size, np.float32)
    context.speaking_status = SpeakingStatus.START
    context.silence_length = context.config.end_delay
    _, extra = context.update_status(0.0, clip, timestamp=0)
    assert extra.get("entering_post_end")
    context.last_stream_end_time = 0


def test_vad_marks_an_utterance_merged_when_speech_resumes_in_the_monitoring_window() -> None:
    from da_bridge.turn_commit import MERGED

    stream = ChatStreamIdentity(data_type=ChatDataType.HUMAN_AUDIO, builder_id=1, stream_id=7)
    _, context = _vad_with_stream(stream)
    _end_utterance(context)
    clip = np.zeros(context.clip_size, np.float32)
    context.current_db = -20.0  # speech by energy
    extra: dict = {}
    for index in range(context.config.start_delay // context.clip_size):
        _, extra = context.update_status(0.0, clip, timestamp=(index + 1) * context.clip_size)
    assert extra.get("reconnect_triggered")
    assert context.da_turn_gate.wait(stream.stream_key_str, 0.01) == MERGED


def test_vad_confirms_an_utterance_when_the_monitoring_window_passes_in_silence() -> None:
    from da_bridge.turn_commit import CONFIRMED

    stream = ChatStreamIdentity(data_type=ChatDataType.HUMAN_AUDIO, builder_id=1, stream_id=8)
    _, context = _vad_with_stream(stream)
    _end_utterance(context)
    clip = np.zeros(context.clip_size, np.float32)
    context.current_db = -90.0
    extra: dict = {}
    clips = -(-context.config.post_end_monitor_samples // context.clip_size)  # ceil: the window must fully pass
    for index in range(clips):
        _, extra = context.update_status(0.0, clip, timestamp=(index + 1) * context.clip_size)
    assert extra.get("post_end_timeout")
    assert context.da_turn_gate.wait(stream.stream_key_str, 0.01) == CONFIRMED


@pytest.mark.parametrize(("timeout_s", "verdict", "submitted"), [
    (2.0, "merged", False),
    (2.0, "confirmed", True),
    (0.0, "merged", True),  # disabled: upstream behaviour, submitted at once
])
def test_sensevoice_submits_only_confirmed_utterances(monkeypatch, timeout_s, verdict, submitted) -> None:
    from da_bridge.turn_commit import TurnGate

    class FakeBundle:
        def __init__(self, _definition) -> None:
            self.text = None

        def set_main_data(self, text: str) -> None:
            self.text = text

    stream = ChatStreamIdentity(data_type=ChatDataType.HUMAN_AUDIO, builder_id=1, stream_id=9)
    gate = TurnGate()
    gate.resolve(stream.stream_key_str, verdict)
    handler = adapted_asr.HandlerASREmptySignal()
    handler.da_turn_commit_timeout_s = timeout_s
    handler.model = SimpleNamespace(generate=lambda **_kwargs: [{"text": "<|zh|><|NEUTRAL|><|Speech|>嗯，看起来。"}])
    results: list[str] = []
    context = SimpleNamespace(
        audio_slice_context=SimpleNamespace(flush=lambda: None),
        output_audios=[np.zeros(16000, dtype=np.float32)],
        audio_dump_file=None,
        da_turn_gate=gate,
        emit_signal=lambda _signal: pytest.fail("a recognised result must not emit the empty-result event"),
        submit_data=lambda bundle, finish_stream: results.append(bundle.text),
    )
    inputs = SimpleNamespace(type=ChatDataType.HUMAN_AUDIO, is_last_data=True, stream_id=stream,
                             data=SimpleNamespace(get_main_data=lambda: np.zeros(512, dtype=np.float32)))
    monkeypatch.setattr(adapted_asr, "slice_data", lambda *_args: [])
    monkeypatch.setattr(adapted_asr, "DataBundle", FakeBundle)

    handler.handle(context, inputs, {ChatDataType.HUMAN_TEXT: SimpleNamespace(definition=object())})

    assert results == (["嗯，看起来。"] if submitted else [])


def test_an_utterance_is_confirmed_early_only_before_any_verdict_or_resumed_speech() -> None:
    from da_bridge.turn_commit import CONFIRMED, MERGED, TurnGate

    gate = TurnGate()
    assert gate.confirm_early("a") and gate.wait("a", 0.01) == CONFIRMED
    assert gate.take_early("a") and not gate.take_early("a")  # the VAD stops monitoring once
    gate.resolve("b", MERGED)
    assert not gate.confirm_early("b") and gate.wait("b", 0.01) == MERGED
    gate.note_resumed("c")
    assert not gate.confirm_early("c") and not gate.take_early("c")


def test_vad_ends_the_monitoring_window_of_an_early_confirmed_utterance() -> None:
    stream = ChatStreamIdentity(data_type=ChatDataType.HUMAN_AUDIO, builder_id=1, stream_id=10)
    _, context = _vad_with_stream(stream)
    _end_utterance(context)
    assert context.da_turn_gate.confirm_early(stream.stream_key_str)
    clip = np.zeros(context.clip_size, np.float32)
    context.current_db = -90.0
    _, extra = context.update_status(0.0, clip, timestamp=context.clip_size)
    assert extra.get("post_end_timeout") and context.speaking_status == SpeakingStatus.END
    context.current_db = -20.0  # the caller speaks again: a new turn, not a merge into the answered one
    for index in range(context.config.start_delay // context.clip_size + 2):
        _, extra = context.update_status(1.0, clip, timestamp=(index + 2) * context.clip_size)
        assert not extra.get("reconnect_triggered")


def test_speech_in_the_monitoring_window_rules_out_an_early_confirmation() -> None:
    stream = ChatStreamIdentity(data_type=ChatDataType.HUMAN_AUDIO, builder_id=1, stream_id=11)
    _, context = _vad_with_stream(stream)
    _end_utterance(context)
    clip = np.zeros(context.clip_size, np.float32)
    context.current_db = -20.0
    for index in range(2):  # 1024 samples: less than start_delay, so not merged yet
        _, extra = context.update_status(0.0, clip, timestamp=(index + 1) * context.clip_size)
    assert not extra.get("reconnect_triggered")
    assert not context.da_turn_gate.confirm_early(stream.stream_key_str)


@pytest.mark.parametrize(("probability", "submitted"), [(0.93, True), (0.6, False), (None, False)])
def test_sensevoice_submits_a_complete_utterance_without_waiting_for_the_window(monkeypatch, probability,
                                                                                 submitted) -> None:
    import time

    from da_bridge.turn_commit import TurnGate

    class FakeBundle:
        def __init__(self, _definition) -> None:
            self.text = None

        def set_main_data(self, text: str) -> None:
            self.text = text

    stream = ChatStreamIdentity(data_type=ChatDataType.HUMAN_AUDIO, builder_id=1, stream_id=12)
    handler = adapted_asr.HandlerASREmptySignal()
    handler.da_turn_commit_timeout_s = 0.3  # no VAD verdict arrives in this test
    asked: list[str] = []
    handler.da_judge = SimpleNamespace(complete_probability=lambda text: asked.append(text) or probability)
    raw = "<|zh|><|NEUTRAL|><|Speech|>他明天上午有空吗？"
    handler.model = SimpleNamespace(generate=lambda **_kwargs: [{"text": raw}])
    results: list[tuple[str, float]] = []
    context = SimpleNamespace(
        audio_slice_context=SimpleNamespace(flush=lambda: None), output_audios=[np.zeros(16000, dtype=np.float32)],
        audio_dump_file=None, da_turn_gate=TurnGate(), emit_signal=lambda _signal: None,
        submit_data=lambda bundle, finish_stream: results.append((bundle.text, time.monotonic())),
    )
    inputs = SimpleNamespace(type=ChatDataType.HUMAN_AUDIO, is_last_data=True, stream_id=stream,
                             data=SimpleNamespace(get_main_data=lambda: np.zeros(512, dtype=np.float32)))
    monkeypatch.setattr(adapted_asr, "slice_data", lambda *_args: [])
    monkeypatch.setattr(adapted_asr, "DataBundle", FakeBundle)

    started = time.monotonic()
    handler.handle(context, inputs, {ChatDataType.HUMAN_TEXT: SimpleNamespace(definition=object())})

    assert asked == ["他明天上午有空吗？"] and results[0][0] == "他明天上午有空吗？"
    waited = results[0][1] - started
    assert (waited < 0.1) if submitted else (waited >= 0.3)  # otherwise only after the (timed-out) verdict
    assert context.da_turn_gate.take_early(stream.stream_key_str) is submitted
