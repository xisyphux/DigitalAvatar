from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest
from chat_engine.data_models.chat_data_type import ChatDataType
from chat_engine.data_models.chat_signal_type import ChatSignalType
from chat_engine.data_models.runtime_data.data_bundle import DataBundleDefinition, DataBundleEntry
from da_bridge import avatar_handler_liteavatar_interruptible as av
from da_bridge import tts_handler_edgetts_interruptible as tts
from da_bridge.playback_correlation import REPLY_AUDIO_COMPLETE


def _text(key: str, text: str, end: bool = False, last: bool = False) -> SimpleNamespace:
    """``end`` sets the legacy ``avatar_text_end`` meta, ``last`` the stream's ``is_last_data`` flag."""
    data = SimpleNamespace(get_main_data=lambda: text,
                           get_meta=lambda name, default=None: end if name == "avatar_text_end" else default)
    return SimpleNamespace(type=ChatDataType.AVATAR_TEXT, stream_id=SimpleNamespace(stream_key_str=key), data=data,
                           is_last_data=last)


def _cancel(data_type: ChatDataType, key: str) -> SimpleNamespace:
    return SimpleNamespace(type=ChatSignalType.STREAM_CANCEL,
                           related_stream=SimpleNamespace(data_type=data_type, stream_key_str=key))


def _wait_for(predicate, timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "condition not reached"
        time.sleep(0.005)


@pytest.fixture
def tts_env(monkeypatch):
    handler = tts.HandlerTTSInterruptible()
    handler.voice = "zh-CN-XiaoxiaoNeural"
    context = handler.create_context(SimpleNamespace(session_info=SimpleNamespace(session_id="s1")))
    submitted: list[tuple[int, bool]] = []  # (samples, finish_stream); fake audio has 10 samples per char
    reply_ends: list[tuple[str, bool]] = []

    class Streamer:
        current_stream = None

        def new_stream(self, sources):
            self.current_stream = SimpleNamespace(source_streams=dict(enumerate(sources)))
            return self.current_stream

        def find_stream(self, identity):
            return identity

        def finish_current(self):
            self.current_stream = None

        def stream_data(self, bundle, *, missing_stream_callback, finish_stream, stream_meta):
            stream = self.current_stream or missing_stream_callback(bundle)
            submitted.append((bundle.get_main_data().shape[-1], finish_stream))
            if finish_stream:
                reply_ends.append((stream.source_streams[0].stream_key_str, stream_meta[REPLY_AUDIO_COMPLETE]))
                self.finish_current()

    streamer = Streamer()
    context.data_submitter = SimpleNamespace(get_streamer=lambda _type: streamer)
    spoken: list[str] = []
    completed: list[str] = []
    hooks: dict[str, object] = {}

    def fake_synthesize(text: str) -> np.ndarray:
        spoken.append(text)
        hook = hooks.pop(text, None)
        if callable(hook):
            hook()  # e.g. block, sleep, raise, or an interrupt arriving during synthesis
        completed.append(text)
        return np.ones((1, 10 * len(text)), dtype=np.float32)

    monkeypatch.setattr(handler, "_synthesize", fake_synthesize)
    definition = DataBundleDefinition()
    definition.add_entry(DataBundleEntry.create_audio_entry("avatar_audio", 1, 24000))
    outputs = {ChatDataType.AVATAR_AUDIO: SimpleNamespace(definition=definition)}

    def idle() -> None:
        assert context.da_pipeline.wait_idle(2.0)

    yield SimpleNamespace(handler=handler, context=context, submitted=submitted, spoken=spoken,
                          completed=completed, hooks=hooks, outputs=outputs, idle=idle, reply_ends=reply_ends)
    handler.destroy_context(context)


def test_tts_finishes_reply_on_last_data_flag(tts_env) -> None:
    # The pinned openai_compatible LLM handler ends a reply only with finish_stream (is_last_data).
    h, ctx, out = tts_env.handler, tts_env.context, tts_env.outputs
    h.handle(ctx, _text("text_1", "你好。今天"), out)
    h.handle(ctx, _text("text_1", "天气不错", last=True), out)
    tts_env.idle()
    assert sorted(tts_env.spoken) == sorted(["你好。", "今天天气不错"])
    assert tts_env.submitted == [(30, False), (60, False), (240, True)]
    assert tts_env.reply_ends == [("text_1", True)]


def test_tts_completion_is_bound_to_the_queued_reply_and_excludes_failed_or_filler_audio(tts_env) -> None:
    h, ctx, out = tts_env.handler, tts_env.context, tts_env.outputs

    def fail():
        raise RuntimeError("TTS failed")

    tts_env.hooks["失败。"] = fail
    h.handle(ctx, _text("text_1", "第一句。失败。", last=True), out)
    filler = _text("text_2", "嗯，")
    filler.data.get_meta = lambda name, default=None: True if name == tts.FILLER_META else default
    h.handle(ctx, filler, out)
    h.handle(ctx, _text("text_2", "", last=True), out)
    h.handle(ctx, _text("text_3", "新问题的回答。", last=True), out)
    tts_env.idle()

    assert tts_env.reply_ends == [("text_1", False), ("text_2", False), ("text_3", True)]


@pytest.mark.parametrize("split_on_commas", [True, False])
def test_tts_respects_comma_boundaries_across_stream_chunks(tts_env, monkeypatch, split_on_commas) -> None:
    h, ctx, out = tts_env.handler, tts_env.context, tts_env.outputs
    monkeypatch.setattr(h, "_warm_up", lambda: None)
    h.load(None, tts.TTSInterruptibleConfig(voice=h.voice, persistent_connections=False,
                                          split_on_commas=split_on_commas))
    h.handle(ctx, _text("text_1", "你好，"), out)
    tts_env.idle()
    assert tts_env.spoken == (["你好，"] if split_on_commas else [])

    h.handle(ctx, _text("text_1", "今天天气不错。再见", last=True), out)
    tts_env.idle()
    expected = ["你好，", "今天天气不错。", "再见"] if split_on_commas else ["你好，今天天气不错。", "再见"]
    assert sorted(tts_env.spoken) == sorted(expected)
    assert tts_env.submitted == [(10 * len(sentence), False) for sentence in expected] + [(240, True)]


def test_tts_speaks_each_replys_opening_clause_early_when_splitting_on_sentences(tts_env, monkeypatch) -> None:
    h, ctx, out = tts_env.handler, tts_env.context, tts_env.outputs
    monkeypatch.setattr(h, "_warm_up", lambda: None)
    h.load(None, tts.TTSInterruptibleConfig(voice=h.voice, persistent_connections=False, split_on_commas=False))
    h.handle(ctx, _text("text_1", "你好，"), out)
    h.handle(ctx, _text("text_1", "今天天气"), out)
    tts_env.idle()
    assert tts_env.spoken == []  # "你好，" is too short to stand alone
    h.handle(ctx, _text("text_1", "不错，我们出去走走吧，好吗？还有"), out)
    tts_env.idle()
    assert sorted(tts_env.spoken) == sorted(["你好，今天天气不错，", "我们出去走走吧，好吗？"])
    h.handle(ctx, _text("text_1", "别的事，", last=True), out)
    h.handle(ctx, _text("text_2", "好。下一个回答，接着说。", last=True), out)
    tts_env.idle()
    # Synthesis runs on several workers, so only the set of pieces (not their start order) is fixed.
    assert sorted(tts_env.spoken[2:]) == sorted(["还有别的事，", "好。", "下一个回答，接着说。"])


@pytest.mark.parametrize(("text", "end"), [("嗯，", None), ("嗯，好的，", 5), ("好。", 2), ("Hello, world.", 6)])
def test_first_clause_needs_five_characters_unless_the_sentence_ends(text, end) -> None:
    assert tts.first_clause_end(text) == end


def test_tts_speaks_clock_times_split_across_stream_chunks(tts_env, monkeypatch) -> None:
    # Webex call of 2026-12-29: "16:00" reached Edge TTS as "1600" and the caller asked what "一千六百之后" meant.
    h, ctx, out = tts_env.handler, tts_env.context, tts_env.outputs
    monkeypatch.setattr(h, "_warm_up", lambda: None)
    h.load(None, tts.TTSInterruptibleConfig(voice=h.voice, persistent_connections=False, split_on_commas=False))
    for piece in ("今天 16", ":", "00", " 之后有空档，", "14:00", "~", "15:30 也可以。"):
        h.handle(ctx, _text("text_1", piece), out)
    h.handle(ctx, _text("text_1", "I'll book 16:00.", last=True), out)
    tts_env.idle()
    assert sorted(tts_env.spoken) == sorted(["今天 16点 之后有空档，", "14点到15点30分 也可以。", "I'll book 4 PM."])


def test_tts_streams_pooled_audio_in_order_across_sentences(tts_env, monkeypatch) -> None:
    h, ctx, out = tts_env.handler, tts_env.context, tts_env.outputs
    release = threading.Event()
    hedges: dict[str, object] = {}

    class Pool:
        def synthesize_stream(self, text, on_audio, *, voice, rate, pitch, hedge_after_s):
            hedges[text] = hedge_after_s
            if text == "第一句。":
                on_audio(b"a")
                assert release.wait(2.0)  # later pieces of this sentence are still on the way
                on_audio(b"b")
            else:
                on_audio(b"c")

    class Decoder:
        def feed(self, data):
            samples = {b"a": 3000, b"b": 2600, b"c": 2500, None: 1}[data]
            return np.ones(samples, dtype=np.float32)

    monkeypatch.setattr(tts, "_Mp3Stream", Decoder)
    h.da_pool = Pool()
    h.hedge_after_s = 0.25
    h.handle(ctx, _text("text_1", "第一句。第二句。", last=True), out)
    _wait_for(lambda: tts_env.submitted == [(3000, False)])
    time.sleep(0.1)
    assert tts_env.submitted == [(3000, False)]  # the second sentence waits for the first to finish
    release.set()
    tts_env.idle()
    # Pieces leave as soon as 0.1 s is decoded; the decoder flush at each sentence end follows separately.
    assert tts_env.submitted == [(3000, False), (2600, False), (1, False), (2500, False), (1, False), (240, True)]
    assert hedges == {"第一句。": 0.25, "第二句。": None}  # only each reply's opening request is hedged
    h.da_pool = None


def test_tts_sends_configured_voice_rate_and_pitch_without_pool(monkeypatch) -> None:
    handler = tts.HandlerTTSInterruptible()
    calls: list[tuple[str, str, str, str]] = []
    voice = "zh-CN-XiaoyiNeural"

    def communicate(text: str, voice: str, *, rate: str, pitch: str) -> SimpleNamespace:
        calls.append((text, voice, rate, pitch))
        return SimpleNamespace(stream_sync=lambda: iter([{"type": "audio", "data": b"mp3"}]))

    monkeypatch.setattr(handler, "_warm_up", lambda: None)
    monkeypatch.setattr(tts.edge_tts, "Communicate", communicate)
    monkeypatch.setattr(tts.librosa, "load", lambda _data, sr: (np.ones(10), 24000))
    handler.load(None, tts.TTSInterruptibleConfig(
        voice=voice, rate="+15%", pitch="-10Hz", persistent_connections=False,
    ))
    assert handler._synthesize("你好").shape == (1, 10)
    assert calls == [("你好", voice, "+15%", "-10Hz")]


def test_tts_synthesizes_in_parallel_but_submits_in_order(tts_env) -> None:
    h, ctx, out = tts_env.handler, tts_env.context, tts_env.outputs
    tts_env.hooks["第一句很慢。"] = lambda: time.sleep(0.2)
    h.handle(ctx, _text("text_1", "第一句很慢。短。"), out)
    h.handle(ctx, _text("text_1", "", last=True), out)
    tts_env.idle()
    assert tts_env.completed == ["短。", "第一句很慢。"]
    assert tts_env.submitted == [(60, False), (20, False), (240, True)]


def test_tts_finishes_stream_even_if_synthesis_fails(tts_env) -> None:
    h, ctx, out = tts_env.handler, tts_env.context, tts_env.outputs

    def fail() -> None:
        raise ConnectionError("edge tts unavailable")

    tts_env.hooks["坏句。"] = fail
    h.handle(ctx, _text("text_1", "坏句。好句。", end=True), out)
    tts_env.idle()
    assert tts_env.submitted == [(30, False), (240, True)]


def test_tts_drops_in_flight_and_remaining_text_after_audio_cancel(tts_env) -> None:
    h, ctx, out = tts_env.handler, tts_env.context, tts_env.outputs
    release = threading.Event()
    tts_env.hooks["第二句。"] = lambda: release.wait(2.0)

    h.handle(ctx, _text("text_1", "第一句。第二句。第三"), out)
    _wait_for(lambda: tts_env.submitted == [(40, False)])
    h.on_signal(ctx, _cancel(ChatDataType.AVATAR_AUDIO, "audio_1"))  # interrupt while 第二句 is synthesizing
    release.set()
    h.handle(ctx, _text("text_1", "句。"), out)
    h.handle(ctx, _text("text_1", "", last=True), out)
    tts_env.idle()

    assert sorted(tts_env.spoken) == sorted(["第一句。", "第二句。"])
    assert tts_env.submitted == [(40, False)]  # only the sentence finished before the interrupt

    h.handle(ctx, _text("text_2", "新的回答。"), out)
    h.handle(ctx, _text("text_2", "", last=True), out)
    tts_env.idle()
    assert tts_env.spoken[-1] == "新的回答。"
    assert tts_env.submitted[1:] == [(50, False), (240, True)]


def test_tts_drops_cancelled_text_stream(tts_env) -> None:
    h, ctx, out = tts_env.handler, tts_env.context, tts_env.outputs
    h.handle(ctx, _text("text_1", "未完成的半句"), out)
    h.on_signal(ctx, _cancel(ChatDataType.AVATAR_TEXT, "text_1"))
    h.handle(ctx, _text("text_1", "话。", last=True), out)
    tts_env.idle()
    assert tts_env.spoken == [] and tts_env.submitted == []


def test_tts_cancelled_synthesis_does_not_block_next_reply(tts_env) -> None:
    h, ctx, out = tts_env.handler, tts_env.context, tts_env.outputs
    started, release = threading.Event(), threading.Event()

    def slow() -> None:
        started.set()
        assert release.wait(2.0)

    tts_env.hooks["旧回复。"] = slow
    try:
        h.handle(ctx, _text("old", "旧回复。", last=True), out)
        assert started.wait(1.0)
        h.on_signal(ctx, _cancel(ChatDataType.AVATAR_TEXT, "old"))
        h.handle(ctx, _text("new", "新回复。", last=True), out)
        _wait_for(lambda: tts_env.submitted == [(40, False), (240, True)], timeout=0.5)
    finally:
        release.set()
        tts_env.idle()


def test_tts_destroy_discards_pending_audio_and_end_marker(tts_env) -> None:
    h, ctx, out = tts_env.handler, tts_env.context, tts_env.outputs
    started, release = threading.Event(), threading.Event()

    def slow() -> None:
        started.set()
        assert release.wait(2.0)

    tts_env.hooks["旧回复。"] = slow
    try:
        h.handle(ctx, _text("old", "旧回复。", last=True), out)
        assert started.wait(1.0)
        h.destroy_context(ctx)
    finally:
        release.set()
        tts_env.idle()
    assert tts_env.submitted == []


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


def _filler(key: str, text: str) -> SimpleNamespace:
    data = SimpleNamespace(get_main_data=lambda: text,
                           get_meta=lambda name, default=None: name == tts.FILLER_META or default)
    return SimpleNamespace(type=ChatDataType.AVATAR_TEXT, stream_id=SimpleNamespace(stream_key_str=key), data=data,
                           is_last_data=False)


def test_tts_speaks_the_filler_first_and_reuses_its_audio_for_later_replies(tts_env, monkeypatch) -> None:
    h, ctx, out = tts_env.handler, tts_env.context, tts_env.outputs
    monkeypatch.setattr(h, "_warm_up", lambda: None)
    h.load(None, tts.TTSInterruptibleConfig(voice=h.voice, persistent_connections=False, split_on_commas=False))
    h.handle(ctx, _filler("text_1", "嗯，"), out)
    tts_env.idle()
    assert tts_env.spoken == ["嗯，"] and tts_env.submitted == [(20, False)]  # before any reply text arrives
    h.handle(ctx, _text("text_1", "你好呀朋友，今天想聊点什么？", last=True), out)
    tts_env.idle()
    h.handle(ctx, _filler("text_2", "嗯，"), out)
    h.handle(ctx, _text("text_2", "好的。", last=True), out)
    tts_env.idle()
    assert tts_env.spoken.count("嗯，") == 1  # cached per voice after the first synthesis
    assert "你好呀朋友，" in tts_env.spoken  # the reply's opening clause is still split off
    assert [samples for samples, _ in tts_env.submitted] == [20, 60, 80, 240, 20, 30, 240]
