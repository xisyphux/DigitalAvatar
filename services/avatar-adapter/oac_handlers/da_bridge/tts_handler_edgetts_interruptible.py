"""Interrupt-aware Edge TTS handler for OpenAvatarChat (DigitalAvatar adapter).

Upstream ``HandlerTTS`` (Edge TTS) keeps synthesizing the remaining sentences of an LLM reply after
the user interrupts: the interrupt cancels the current ``AVATAR_AUDIO`` stream, but text chunks that
were already queued (or a sentence being synthesized at that moment) are submitted afterwards, which
silently opens a *new* audio stream and the avatar resumes speaking the stale reply (measured: ~2 s of
old audio about 1 s after the interrupt, see docs/benchmarks/p1-liteavatar-baseline.md).

This subclass remembers which ``AVATAR_TEXT`` stream feeds the current audio. When that audio stream
or its text stream is cancelled, the text stream is marked dropped: buffered text is discarded, queued
or in-flight synthesis results are thrown away, and later chunks of that stream are ignored. A new LLM
reply arrives on a new text stream and is spoken normally.

Two further deviations from upstream (both measured, see docs/benchmarks/latency-analysis.md):

* End of reply: upstream only reacts to the legacy ``avatar_text_end`` meta, but the pinned
  openai_compatible LLM handler ends its stream with ``finish_stream`` (``is_last_data``) and never sets
  that meta. The final ``finish_stream`` audio packet was therefore never sent, LiteAvatar never left
  SPEAKING, ``CLIENT_PLAYBACK`` never ended and Silero VAD (re-enabled only on playback end) ignored
  every utterance after the first one. Both markers are accepted here.
* Synthesis runs on a small per-session thread pool as soon as a sentence is complete, while a single
  emitter thread submits the audio strictly in sentence order. Sequential Edge TTS calls (0.8-3 s each)
  left audible gaps after short sentences; concurrent calls overlap that network latency.
* Edge TTS requests go over persistent websockets (``edge_tts_pool``): upstream opens a new connection
  per sentence, whose handshake alone costs 0.4-0.95 s of every reply's first-audio latency.
* Pooled audio is decoded and submitted as it streams in rather than once a sentence is complete, and the
  first clause of each reply is spoken on its own, so speech starts before the first full sentence exists.
* A session voice ``clone:<id>`` (the caller's own voice) is synthesized by the speech service (services/speech)
  and streamed the same way; if the service fails before a sentence has audio, that sentence uses Edge TTS.
* Reply text keeps the punctuation that carries meaning, and clock times and dates are written out before synthesis
  (``spoken_text``): upstream's filter turned "16:00" into "1600".

"""

from __future__ import annotations

import io
import queue
import re
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Dict, NamedTuple, Optional, Set, Tuple, cast

import edge_tts
import handlers.tts.edgetts.tts_handler_edgetts as _upstream_tts
import librosa
import numpy as np
from chat_engine.common.handler_base import HandlerDataInfo, HandlerDetail
from chat_engine.contexts.handler_context import HandlerContext
from chat_engine.data_models.chat_data.chat_data_model import ChatData
from chat_engine.data_models.chat_data_type import ChatDataType
from chat_engine.data_models.chat_signal import ChatSignal, SignalFilterRule
from chat_engine.data_models.chat_signal_type import ChatSignalType
from chat_engine.data_models.chat_stream import ChatStreamIdentity
from chat_engine.data_models.runtime_data.data_bundle import DataBundle
from loguru import logger
from pydantic import Field

from da_bridge.edge_tts_pool import EdgeTTSPool
from da_bridge.llm_handler_orchestrator_bridge import FILLER_META
from da_bridge.playback_correlation import REPLY_AUDIO_COMPLETE
from da_bridge.session_portraits import VoicePreviewBusy
from da_bridge.session_voices import CLONE_PREFIX, SESSION_VOICES, VoiceChoice
from da_bridge.speech_client import SpeechClient, SpeechServiceError
from da_bridge.spoken_text import filter_text, is_chinese, join_ranges, spoken

_MAX_DROPPED = 64
_SYNTH_WORKERS = 3
_CLAUSE_SPLIT = re.compile(r"(?<=[,.~!?，。！？])")
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?。！？])")
_CLAUSE_END = re.compile(r"[,.~!?，。！？]")
_SENTENCE_END = frozenset(".!?。！？")
# A shorter opening clause ("嗯，") would be spoken as a choppy fragment.
_FIRST_CLAUSE_MIN_CHARS = 5
# Streamed audio is submitted in pieces of at least this many 24 kHz samples (Edge sends ~0.12 s frames).
_STREAM_PIECE_SAMPLES = 2400
_DEFAULT_RATE = "+0%"
_DEFAULT_PITCH = "+0Hz"
_END_OF_SPEECH = np.zeros(shape=(1, 240), dtype=np.float32)
_PREVIEW_TEXT = "你好，很高兴认识你。今天想聊点什么呢？"
_PREVIEW_CACHE = 32
_PREVIEW_INTERVAL_S = 0.3
_FILLER_CACHE = 64
Voice = Tuple[str, str, str]  # Edge TTS voice, rate, pitch


def first_clause_end(text: str) -> Optional[int]:
    """Index after the reply's opening clause, or None while it is still incomplete."""
    for match in _CLAUSE_END.finditer(text):
        end = match.end()
        if end >= _FIRST_CLAUSE_MIN_CHARS or match.group() in _SENTENCE_END:
            return end
    return None


class _Mp3Stream:
    """Incremental MP3 decoder for Edge TTS fragments, yielding float32 mono samples."""

    def __init__(self) -> None:
        import av

        self._codec = av.CodecContext.create("mp3", "r")

    def feed(self, data: Optional[bytes]) -> np.ndarray:
        """``None`` flushes the decoder at the end of a sentence."""
        pieces = []
        for packet in self._codec.parse(data):
            pieces += [self._samples(frame) for frame in self._codec.decode(packet)]
        if data is None:
            pieces += [self._samples(frame) for frame in self._codec.decode(None)]
        return np.concatenate(pieces) if pieces else np.zeros(0, dtype=np.float32)

    @staticmethod
    def _samples(frame) -> np.ndarray:
        audio = frame.to_ndarray().astype(np.float32)
        if frame.format.name.startswith("s16"):
            audio /= 32768.0
        return audio.mean(axis=0)


class _Done:
    def __init__(self, error: Optional[BaseException] = None) -> None:
        self.error = error


class _AudioChunks:
    """Audio of one sentence, filled by a synthesis worker and drained in order by the emitter."""

    def __init__(self) -> None:
        self._queue: "queue.Queue[np.ndarray | _Done]" = queue.Queue()

    def put(self, audio: np.ndarray) -> None:
        self._queue.put(audio)

    def close(self, error: Optional[BaseException] = None) -> None:
        self._queue.put(_Done(error))

    def get(self, timeout: float) -> "np.ndarray | _Done":
        return self._queue.get(timeout=timeout)


class _DropState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.current_text_key: Optional[str] = None  # last text stream seen by handle()
        self.audio_key: Optional[str] = None  # text stream whose audio is being emitted
        self.dropped: Set[str] = set()

    def drop(self, key: Optional[str]) -> bool:
        if key is None:
            return False
        with self.lock:
            if key in self.dropped:
                return False
            if len(self.dropped) >= _MAX_DROPPED:
                self.dropped.clear()
            self.dropped.add(key)
            return True

    def is_dropped(self, key: Optional[str]) -> bool:
        with self.lock:
            return key is not None and key in self.dropped


class _Item(NamedTuple):
    source: Optional[ChatStreamIdentity]
    text: Optional[str]
    chunks: Optional[_AudioChunks]  # None ends the reply.
    filler: bool


class _SpeechPipeline:
    """Synthesizes sentences concurrently and submits their audio strictly in order, piece by piece."""

    def __init__(self, state: _DropState,
                 synthesize: Callable[[str, Callable[[np.ndarray], None], bool, Callable[[], bool]], None],
                 submit: Callable[[Optional[ChatStreamIdentity], np.ndarray, bool, bool], None],
                 workers: int = _SYNTH_WORKERS) -> None:
        """``synthesize(text, emit, opening, cancelled)``: ``opening`` marks the first piece of each reply, and
        ``cancelled()`` turns true once the reply is interrupted (synthesis may stop early)."""
        self._state = state
        self._synthesize = synthesize
        self._last_key: object = object()
        self._submit = submit
        self._reply_key: object = object()
        self._reply_has_audio = False
        self._reply_failed = False
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="da-tts-synth")
        self._queue: "queue.Queue[Optional[_Item]]" = queue.Queue()
        self._idle = threading.Condition()
        self._pending = 0
        self._closed = False
        self._thread = threading.Thread(target=self._run, name="da-tts-emit", daemon=True)
        self._thread.start()

    def speak(self, source: Optional[ChatStreamIdentity], text: str, *, filler: bool = False) -> None:
        if self._closed:
            return
        key = source.stream_key_str if source is not None else None
        chunks = _AudioChunks()
        opening, self._last_key = key != self._last_key, key
        self._pool.submit(self._synth, key, text, chunks, opening)
        self._put(_Item(source, text, chunks, filler))

    def finish(self, source: Optional[ChatStreamIdentity]) -> None:
        self._put(_Item(source, None, None, False))

    def wait_idle(self, timeout: float) -> bool:
        with self._idle:
            return self._idle.wait_for(lambda: self._pending == 0, timeout)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._queue.put(None)
        self._pool.shutdown(wait=False, cancel_futures=True)

    def _put(self, item: _Item) -> None:
        if self._closed:
            return
        with self._idle:
            self._pending += 1
        self._queue.put(item)

    def _synth(self, key: Optional[str], text: str, chunks: _AudioChunks, opening: bool) -> None:
        error: Optional[BaseException] = None
        try:
            if self._closed or self._state.is_dropped(key):
                return
            logger.info("current sentence" + text)
            started = time.monotonic()
            first: list[float] = []

            def emit(audio: np.ndarray) -> None:
                if not first:
                    first.append(time.monotonic() - started)
                chunks.put(audio)

            self._synthesize(text, emit, opening, lambda: self._closed or self._state.is_dropped(key))
            logger.info(f"DigitalAvatar TTS: synthesized {len(text)} chars in "
                        f"{(time.monotonic() - started) * 1000:.0f} ms (first audio "
                        f"{first[0] * 1000 if first else 0:.0f} ms)")
        except Exception as exc:
            error = exc
        finally:
            chunks.close(error)

    def _run(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                return
            try:
                self._emit(*item)
            except Exception as exc:  # keep the emitter alive; one bad packet must not mute the session
                self._reply_failed |= not item.filler
                logger.opt(exception=exc).error("DigitalAvatar TTS: failed to submit audio")
            finally:
                with self._idle:
                    self._pending -= 1
                    self._idle.notify_all()

    def _emit(self, source: Optional[ChatStreamIdentity], text: Optional[str], chunks: Optional[_AudioChunks],
              filler: bool) -> None:
        state = self._state
        key = source.stream_key_str if source is not None else None
        if key != self._reply_key:
            self._reply_key = key
            self._reply_has_audio = False
            self._reply_failed = False
        if chunks is None:
            if self._closed or state.is_dropped(key):
                return
            # Always close the audio stream, even if every sentence failed: downstream end-of-speech
            # handling (LiteAvatar -> CLIENT_PLAYBACK end -> VAD re-enable) depends on it.
            self._submit(source, _END_OF_SPEECH, True, self._reply_has_audio and not self._reply_failed)
            state.audio_key = None
            self._reply_key = object()
            logger.info("speech end")
            return
        sentence_has_audio = False
        while True:
            # A cancelled network request must not hold the ordered emitter (and the next reply) hostage.
            if self._closed or state.is_dropped(key):
                logger.info(f"DigitalAvatar TTS: discarded in-flight audio of cancelled stream {key}")
                return
            try:
                piece = chunks.get(timeout=0.05)
            except queue.Empty:
                continue
            if isinstance(piece, _Done):
                self._reply_failed |= not filler and (piece.error is not None or not sentence_has_audio)
                if piece.error is not None:
                    logger.warning(f"DigitalAvatar TTS: synthesis of a {len(text or '')}-char sentence failed: "
                                   f"{type(piece.error).__name__}: {piece.error}")
                return
            if self._closed or state.is_dropped(key):
                continue
            state.audio_key = key
            self._submit(source, piece, False, False)
            if not filler and not sentence_has_audio:
                sentence_has_audio = bool(np.any(piece))
                self._reply_has_audio |= sentence_has_audio


class TTSInterruptibleConfig(_upstream_tts.TTSConfig):
    rate: str = Field(default=_DEFAULT_RATE, pattern=r"^[+-][0-9]+%$", description="Edge TTS speaking rate.")
    pitch: str = Field(default=_DEFAULT_PITCH, pattern=r"^[+-][0-9]+Hz$", description="Edge TTS pitch shift.")
    split_on_commas: bool = Field(default=True, description="Synthesize individual clauses for faster speech onset.")
    first_clause_split: bool = Field(
        default=True, description="Speak each reply's opening clause on its own even when splitting on sentences.")
    animal_voice: str = Field(default="zh-CN-XiaoyiNeural",
                              description="Voice for animal photos whose album entry leaves the voice on automatic.")
    persistent_connections: bool = Field(
        default=True, description="Reuse Edge TTS websockets (keeps one warm while a session is active).")
    hedge_after_s: float = Field(
        default=0.25, ge=0,
        description="Repeat a reply's first Edge TTS request on a second connection if it has no audio after this "
                    "many seconds, keeping whichever delivers first; 0 disables. Needs persistent connections.")
    warm_connections: int = Field(
        default=4, ge=1, le=8,
        description="Edge TTS connections kept open while a session is active (with hedging; 1 without). A reply's "
                    "sentences are synthesized in parallel and a slow first one is repeated: with 2 warm, the third "
                    "request and the hedge waited ~0.4 s for a new connection.")
    speech_url: str = Field(default="", description="Speech service for cloned voices; empty disables them.")
    speech_token_env: str = Field(default="DA_INTERNAL_LLM_KEY", description="Env var holding the service token.")
    speech_timeout_s: float = Field(default=5.0, gt=0, description="Connect timeout for cloned-voice synthesis.")


class HandlerTTSInterruptible(_upstream_tts.HandlerTTS):
    def __init__(self) -> None:
        super().__init__()
        self.da_pool: Optional[EdgeTTSPool] = None
        self.rate = _DEFAULT_RATE
        self.pitch = _DEFAULT_PITCH
        self.speech_split = _CLAUSE_SPLIT
        self.first_clause_split = True
        self.animal_voice = "zh-CN-XiaoyiNeural"
        self.hedge_after_s = 0.0
        self.da_speech: Optional[SpeechClient] = None
        self._fillers: Set[str] = set()
        self._filler_audio: Dict[Tuple[Optional[Voice], str], np.ndarray] = {}
        self._previews: "OrderedDict[Voice, bytes]" = OrderedDict()
        self._preview_lock = threading.Lock()
        self._last_preview = 0.0

    def get_handler_info(self):
        info = super().get_handler_info()
        info.config_model = TTSInterruptibleConfig
        return info

    def load(self, engine_config, handler_config=None):
        super().load(engine_config, handler_config)
        self.rate = getattr(handler_config, "rate", _DEFAULT_RATE)
        self.pitch = getattr(handler_config, "pitch", _DEFAULT_PITCH)
        self.speech_split = _CLAUSE_SPLIT if getattr(handler_config, "split_on_commas", True) else _SENTENCE_SPLIT
        self.first_clause_split = getattr(handler_config, "first_clause_split", True)
        self.animal_voice = getattr(handler_config, "animal_voice", self.animal_voice)
        self.hedge_after_s = getattr(handler_config, "hedge_after_s", 0.25)
        self.da_speech = SpeechClient.from_config(getattr(handler_config, "speech_url", ""),
                                                  getattr(handler_config, "speech_token_env", "DA_INTERNAL_LLM_KEY"),
                                                  getattr(handler_config, "speech_timeout_s", 5.0))
        if self.da_pool is not None:
            self.da_pool.close()
            self.da_pool = None
        if getattr(handler_config, "persistent_connections", True):
            # A hedged first request needs its second connection ready, not a ~0.5 s handshake.
            warm = getattr(handler_config, "warm_connections", 4) if self.hedge_after_s > 0 else 1
            self.da_pool = EdgeTTSPool(self.voice, rate=self.rate, pitch=self.pitch, warm=warm,
                                       max_idle=max(3, warm))
        # The first MP3 decode in a process costs ~0.5 s (codec/library init); pay it before the first reply.
        threading.Thread(target=self._warm_up, name="da-tts-warmup", daemon=True).start()

    def _warm_up(self) -> None:
        try:
            self._speak("你好", lambda _audio: None)
        except Exception as exc:
            logger.warning(f"DigitalAvatar TTS: warm-up synthesis failed: {type(exc).__name__}: {exc}")

    def get_handler_detail(self, session_context, context) -> HandlerDetail:
        detail = super().get_handler_detail(session_context, context)
        detail.signal_filters = [*detail.signal_filters, SignalFilterRule(ChatSignalType.STREAM_CANCEL, None, None)]
        return detail

    def create_context(self, session_context, handler_config=None):
        context = super().create_context(session_context, handler_config)
        context.da_drop = _DropState()
        context.da_definition = None
        context.da_first_clause_key = None
        context.da_chinese = True
        choice = SESSION_VOICES.take(session_context.session_info.session_id)
        voice = None if choice is None else self._resolve(choice)
        if voice is not None:
            logger.info(f"DigitalAvatar TTS: session voice {voice[0]} rate {voice[1]} pitch {voice[2]}")
        context.da_pipeline = _SpeechPipeline(
            context.da_drop,
            synthesize=lambda text, emit, opening, cancelled: self._speak(text, emit, voice, hedge=opening,
                                                                          cancelled=cancelled),
            submit=lambda source, audio, finish, complete: self._submit_audio(context, source, audio, finish, complete),
        )
        context.da_pooled = self.da_pool is not None
        if self.da_pool is not None:
            self.da_pool.open_session()
        missing = [text for text in list(self._fillers) if (voice, text) not in self._filler_audio]
        if missing:
            threading.Thread(target=self._warm_fillers, args=(missing, voice), name="da-tts-filler",
                             daemon=True).start()
        return context

    def _warm_fillers(self, texts: list[str], voice: Optional[Voice]) -> None:
        for text in texts:
            try:
                self._speak(text, lambda _audio: None, voice)
            except Exception as exc:
                logger.warning(f"DigitalAvatar TTS: filler synthesis failed: {type(exc).__name__}: {exc}")

    def destroy_context(self, context: HandlerContext):
        pipeline: Optional[_SpeechPipeline] = getattr(context, "da_pipeline", None)
        if pipeline is not None:
            pipeline.close()
        if getattr(context, "da_pooled", False) and self.da_pool is not None:
            context.da_pooled = False
            self.da_pool.close_session()
        super().destroy_context(context)

    def on_signal(self, context: HandlerContext, signal: ChatSignal):
        if signal.type != ChatSignalType.STREAM_CANCEL or signal.related_stream is None:
            return
        state: _DropState = context.da_drop
        related = signal.related_stream
        if related.data_type == ChatDataType.AVATAR_AUDIO:
            # the text stream feeding the cancelled audio
            target = state.audio_key if state.audio_key is not None else state.current_text_key
        elif related.data_type == ChatDataType.AVATAR_TEXT:
            target = related.stream_key_str
        else:
            return
        if state.drop(target):
            if target == state.current_text_key:
                cast(_upstream_tts.TTSContext, context).input_text = ""
            logger.info(f"DigitalAvatar TTS: dropping remaining text of cancelled stream {target}")

    def _resolve(self, choice: VoiceChoice) -> Voice:
        return (choice.voice or self.voice, choice.rate or self.rate, choice.pitch or self.pitch)

    def preview(self, choice: VoiceChoice) -> bytes:
        """MP3 of a fixed sample sentence; cached, and rate limited so it cannot serve as a general TTS proxy."""
        voice = self._resolve(choice)
        with self._preview_lock:
            cached = self._previews.get(voice)
            if cached is not None:
                self._previews.move_to_end(voice)
                return cached
            now = time.monotonic()
            if now - self._last_preview < _PREVIEW_INTERVAL_S:
                raise VoicePreviewBusy()
            self._last_preview = now
        if self.da_pool is not None:
            audio = self.da_pool.synthesize(_PREVIEW_TEXT, voice=voice[0], rate=voice[1], pitch=voice[2])
        else:
            audio = b"".join(chunk["data"] for chunk in edge_tts.Communicate(
                _PREVIEW_TEXT, voice[0], rate=voice[1], pitch=voice[2]).stream_sync() if chunk["type"] == "audio")
        with self._preview_lock:
            self._previews[voice] = audio
            while len(self._previews) > _PREVIEW_CACHE:
                self._previews.popitem(last=False)
        return audio

    def _speak(self, text: str, emit: Callable[[np.ndarray], None], voice: Optional[Voice] = None,
               hedge: bool = False, cancelled: Optional[Callable[[], bool]] = None) -> None:
        """Pooled synthesis streams decoded pieces to ``emit``; otherwise the whole sentence arrives at once."""
        if text in self._fillers:
            cached = self._filler_audio.get((voice, text))
            if cached is None:
                pieces: list[np.ndarray] = []
                self._speak_uncached(text, pieces.append, voice, hedge, cancelled)
                cached = np.concatenate(pieces, axis=-1)
                if len(self._filler_audio) < _FILLER_CACHE:
                    self._filler_audio[(voice, text)] = cached
            emit(cached)
            return
        self._speak_uncached(text, emit, voice, hedge, cancelled)

    def _speak_uncached(self, text: str, emit: Callable[[np.ndarray], None], voice: Optional[Voice],
                        hedge: bool, cancelled: Optional[Callable[[], bool]] = None) -> None:
        if voice is not None and voice[0].startswith(CLONE_PREFIX):
            if self._speak_cloned(text, emit, voice[0][len(CLONE_PREFIX):], cancelled):
                return
            voice = None  # the configured Edge voice
        if self.da_pool is None:
            emit(self._synthesize(text) if voice is None else self._synthesize(text, voice))
            return
        decoder = _Mp3Stream()
        pending: list[np.ndarray] = []

        def on_audio(data: Optional[bytes]) -> None:
            pending.append(decoder.feed(data))
            if data is None or sum(len(p) for p in pending) >= _STREAM_PIECE_SAMPLES:
                audio = np.concatenate(pending)
                pending.clear()
                if audio.size:
                    emit(audio[np.newaxis, ...])

        name, rate, pitch = voice or (None, None, None)
        self.da_pool.synthesize_stream(text, on_audio, voice=name, rate=rate, pitch=pitch,
                                       hedge_after_s=self.hedge_after_s if hedge and self.hedge_after_s > 0 else None)
        on_audio(None)

    def _speak_cloned(self, text: str, emit: Callable[[np.ndarray], None], voice_id: str,
                      cancelled: Optional[Callable[[], bool]] = None) -> bool:
        """Streams ``text`` in the cloned voice; False if nothing was spoken and Edge TTS should say it instead.

        An interrupted reply closes the request, which also frees the service for the next reply."""
        if self.da_speech is None:
            logger.warning("DigitalAvatar TTS: cloned voice requested but speech_url is not configured")
            return False
        spoken = [False]
        target = self.sample_rate or 24000  # the AVATAR_AUDIO definition

        def piece(audio: np.ndarray, rate: int) -> None:
            if rate != target:
                audio = librosa.resample(audio, orig_sr=rate, target_sr=target)
            spoken[0] = True
            emit(audio[np.newaxis, ...])

        try:
            self.da_speech.synthesize(voice_id, text, piece, cancelled=cancelled)
        except SpeechServiceError as exc:
            if spoken[0]:
                raise  # half a sentence was spoken; repeating it in another voice would be worse
            logger.warning(f"DigitalAvatar TTS: cloned voice failed ({exc}); using Edge TTS for: {text}")
            return False
        return True

    def _synthesize(self, text: str, voice: Optional[Voice] = None) -> np.ndarray:
        name, rate, pitch = voice or (self.voice, self.rate, self.pitch)
        if self.da_pool is not None:
            data = self.da_pool.synthesize(text, voice=name, rate=rate, pitch=pitch)
        else:
            data = b""
            for chunk in edge_tts.Communicate(text, name, rate=rate, pitch=pitch).stream_sync():
                if chunk["type"] == "audio":
                    data += chunk["data"]
        return librosa.load(io.BytesIO(data), sr=None)[0][np.newaxis, ...]

    def filter_text(self, text: str) -> str:
        return filter_text(text)

    @staticmethod
    def _say(context: HandlerContext, source: Optional[ChatStreamIdentity], sentence: str) -> None:
        context.da_chinese = is_chinese(sentence, getattr(context, "da_chinese", True))
        context.da_pipeline.speak(source, spoken(sentence, context.da_chinese))

    @staticmethod
    def _submit_audio(context: HandlerContext, source: Optional[ChatStreamIdentity], audio: np.ndarray,
                      finish: bool, complete: bool) -> None:
        output = DataBundle(context.da_definition)
        output.set_main_data(audio)
        streamer = context.data_submitter.get_streamer(ChatDataType.AVATAR_AUDIO)
        active = streamer.current_stream
        sources = [source] if source is not None else []
        if active is not None and list(active.source_streams.values()) != sources:
            streamer.finish_current()

        def open_source(_bundle: DataBundle):
            # The TTS emitter runs on its own thread. The input remembered by the upstream
            # submitter may already refer to a later reply, so use the queued text identity.
            identity = streamer.new_stream(sources=sources)
            return streamer.find_stream(identity)

        streamer.stream_data(output, missing_stream_callback=open_source, finish_stream=finish,
                             stream_meta={REPLY_AUDIO_COMPLETE: complete} if finish else None)

    def handle(self, context: HandlerContext, inputs: ChatData,
               output_definitions: Dict[ChatDataType, HandlerDataInfo]):
        if inputs.type != ChatDataType.AVATAR_TEXT:
            return
        context = cast(_upstream_tts.TTSContext, context)
        context.da_definition = output_definitions.get(ChatDataType.AVATAR_AUDIO).definition
        state: _DropState = context.da_drop
        pipeline: _SpeechPipeline = context.da_pipeline
        source = inputs.stream_id
        key = source.stream_key_str if source is not None else None
        if state.is_dropped(key):
            return
        if key != state.current_text_key:
            context.input_text = ""  # leftovers of a previous reply must not leak into this one
        state.current_text_key = key

        text = inputs.data.get_main_data()
        if inputs.data.get_meta(FILLER_META, False):
            # Spoken ahead of the reply as its own piece; the reply's opening clause is still split normally.
            if text and text.strip():
                self._fillers.add(text)
                pipeline.speak(source, text, filler=True)
            return
        if text is not None:
            context.input_text = join_ranges(context.input_text + self.filter_text(re.sub(r"<\|.*?\|>", "", text)))

        text_end = inputs.is_last_data or inputs.data.get_meta("avatar_text_end", False)
        if self.first_clause_split and self.speech_split is _SENTENCE_SPLIT and context.da_first_clause_key != key:
            end = first_clause_end(context.input_text)
            if end is not None:
                context.da_first_clause_key = key
                opening, context.input_text = context.input_text[:end], context.input_text[end:]
                if opening.strip():
                    self._say(context, source, opening)
        sentences = self.speech_split.split(context.input_text)
        if text_end:
            logger.info("last sentence" + sentences[-1])
            context.input_text = ""
        else:
            context.input_text = sentences.pop()  # incomplete tail, wait for more text
        for sentence in sentences:
            if sentence.strip():
                self._say(context, source, sentence)
        if text_end:
            pipeline.finish(source)
