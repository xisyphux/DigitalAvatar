"""Interrupt-aware Edge TTS handler for OpenAvatarChat (DigitalAvatar adapter).

Upstream ``HandlerTTS`` (Edge TTS) keeps synthesizing the remaining sentences of an LLM reply after
the user interrupts: the interrupt cancels the current ``AVATAR_AUDIO`` stream, but text chunks that
were already queued (or a sentence being synthesized at that moment) are submitted afterwards, which
silently opens a *new* audio stream and the avatar resumes speaking the stale reply (measured: ~2 s of
old audio about 1 s after the interrupt, see docs/benchmarks/p1-liteavatar-baseline.md).

This subclass remembers which ``AVATAR_TEXT`` stream feeds the current audio. When that audio stream
or its text stream is cancelled, the text stream is marked dropped: buffered text is discarded, an
in-flight synthesis result is thrown away, and later chunks of that stream are ignored. A new LLM
reply arrives on a new text stream and is spoken normally.

The sentence-splitting/synthesis logic mirrors upstream ``tts_handler_edgetts.py`` (Apache-2.0,
pinned commit in third_party/LOCK.json) with drop checks added. Upstream is imported as a module alias
because OAC's ``import_class`` picks the first ``HandlerBase`` subclass among module attributes.
"""

from __future__ import annotations

import io
import re
import threading
from typing import Dict, Optional, Set, cast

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
from chat_engine.data_models.runtime_data.data_bundle import DataBundle
from loguru import logger

_MAX_DROPPED = 64
_SENTENCE_SPLIT = re.compile(r"(?<=[,.~!?，。！？])")


class _DropState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.current_text_key: Optional[str] = None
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


class HandlerTTSInterruptible(_upstream_tts.HandlerTTS):
    def get_handler_detail(self, session_context, context) -> HandlerDetail:
        detail = super().get_handler_detail(session_context, context)
        detail.signal_filters = [*detail.signal_filters, SignalFilterRule(ChatSignalType.STREAM_CANCEL, None, None)]
        return detail

    def create_context(self, session_context, handler_config=None):
        context = super().create_context(session_context, handler_config)
        context.da_drop = _DropState()
        return context

    def on_signal(self, context: HandlerContext, signal: ChatSignal):
        if signal.type != ChatSignalType.STREAM_CANCEL or signal.related_stream is None:
            return
        state: _DropState = context.da_drop
        related = signal.related_stream
        if related.data_type == ChatDataType.AVATAR_AUDIO:
            target = state.current_text_key  # the text stream feeding the cancelled audio
        elif related.data_type == ChatDataType.AVATAR_TEXT:
            target = related.stream_key_str
        else:
            return
        if state.drop(target):
            cast(_upstream_tts.TTSContext, context).input_text = ""
            logger.info(f"DigitalAvatar TTS: dropping remaining text of cancelled stream {target}")

    def _synthesize(self, text: str) -> np.ndarray:
        data = b""
        for chunk in edge_tts.Communicate(text, self.voice).stream_sync():
            if chunk["type"] == "audio":
                data += chunk["data"]
        return librosa.load(io.BytesIO(data), sr=None)[0][np.newaxis, ...]

    def _speak(self, context: _upstream_tts.TTSContext, definition, text: str, key: Optional[str]) -> bool:
        """Synthesize and submit ``text``; returns False if the stream was dropped meanwhile."""
        logger.info("current sentence" + text)
        audio = self._synthesize(text)
        if context.da_drop.is_dropped(key):
            logger.info(f"DigitalAvatar TTS: discarded in-flight audio of cancelled stream {key}")
            return False
        output = DataBundle(definition)
        output.set_main_data(audio)
        context.submit_data(output)
        return True

    def handle(self, context: HandlerContext, inputs: ChatData,
               output_definitions: Dict[ChatDataType, HandlerDataInfo]):
        if inputs.type != ChatDataType.AVATAR_TEXT:
            return
        definition = output_definitions.get(ChatDataType.AVATAR_AUDIO).definition
        context = cast(_upstream_tts.TTSContext, context)
        state: _DropState = context.da_drop
        key = inputs.stream_id.stream_key_str if inputs.stream_id is not None else None
        if state.is_dropped(key):
            return
        state.current_text_key = key

        text = inputs.data.get_main_data()
        if text is not None:
            context.input_text += self.filter_text(re.sub(r"<\|.*?\|>", "", text))

        if not inputs.data.get_meta("avatar_text_end", False):
            sentences = _SENTENCE_SPLIT.split(context.input_text)
            if len(sentences) > 1:
                context.input_text = sentences[-1]
                for sentence in sentences[:-1]:
                    if sentence.strip() and not self._speak(context, definition, sentence, key):
                        return
            return

        logger.info("last sentence" + context.input_text)
        if context.input_text.strip() and not self._speak(context, definition, context.input_text, key):
            return
        context.input_text = ""
        if state.is_dropped(key):
            return
        output = DataBundle(definition)
        output.set_main_data(np.zeros(shape=(1, 240), dtype=np.float32))
        context.submit_data(output, finish_stream=True)
        logger.info("speech end")
