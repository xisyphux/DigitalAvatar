"""Interrupt-hardened LiteAvatar handler for OpenAvatarChat (DigitalAvatar adapter).

Upstream LiteAvatar interrupts by clearing its queues once (parent output queues, then the worker
process's input queue and processor pipeline). Audio handed to the worker just before the interrupt
can still be in flight (multiprocessing queue feeder thread, or already taken by the worker's input
thread), so it is spoken *after* the clear: measured ~0.1–1 s of stale speech in some P1 rounds
(docs/benchmarks/p1-liteavatar-baseline.md).

This subclass:
* remembers the cancelled AVATAR_AUDIO stream and refuses further input from it;
* re-sends the (idempotent) interrupt a few times shortly after the first one, unless audio from a
  new stream has arrived in the meantime, so late in-flight audio is flushed as well.
"""

from __future__ import annotations

import os
import threading
from typing import Dict, Optional, Set

import handlers.avatar.liteavatar.avatar_handler_liteavatar as _upstream_avatar
from chat_engine.common.handler_base import HandlerDataInfo
from chat_engine.contexts.handler_context import HandlerContext
from chat_engine.data_models.chat_data.chat_data_model import ChatData
from chat_engine.data_models.chat_data_type import ChatDataType
from chat_engine.data_models.chat_signal import ChatSignal
from chat_engine.data_models.chat_signal_type import ChatSignalType
from loguru import logger

# Follow-up interrupts after the first one (seconds). In-flight audio surfaced ~30–60 ms after
# the interrupt in measurements, so the first follow-up comes quickly.
FOLLOW_UP_DELAYS_S = (0.08, 0.25, 0.6)
_MAX_CANCELLED = 64
_UPSTREAM_ROOT = os.path.dirname(os.path.abspath(_upstream_avatar.__file__))


class _InterruptState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.generation = 0
        self.last_key: Optional[str] = None
        self.cancelled: Set[str] = set()
        self.timers: list[threading.Timer] = []


def _state(context: HandlerContext) -> _InterruptState:
    state = getattr(context, "da_interrupt", None)
    if state is None:
        state = _InterruptState()
        context.da_interrupt = state
    return state


class HandlerLiteAvatarInterruptible(_upstream_avatar.HandlerTts2Face):
    # OAC sets handler_root to the loaded module's directory; LiteAvatar resolves its algo/ and
    # model paths from it, so keep pointing at the upstream handler directory.
    @property
    def handler_root(self) -> str:
        return _UPSTREAM_ROOT

    @handler_root.setter
    def handler_root(self, _value: Optional[str]) -> None:
        pass

    def handle(self, context: HandlerContext, inputs: ChatData,
               output_definitions: Dict[ChatDataType, HandlerDataInfo]):
        if inputs.type == ChatDataType.AVATAR_AUDIO and inputs.stream_id is not None:
            key = inputs.stream_id.stream_key_str
            state = _state(context)
            with state.lock:
                if key in state.cancelled:
                    return
                if key != state.last_key:
                    state.last_key = key
                    state.generation += 1
        super().handle(context, inputs, output_definitions)

    def on_signal(self, context: HandlerContext, signal: ChatSignal):
        is_cancel = (
            signal.type == ChatSignalType.STREAM_CANCEL
            and signal.related_stream is not None
            and signal.related_stream.data_type == ChatDataType.CLIENT_PLAYBACK
        )
        if not is_cancel or not isinstance(context, _upstream_avatar.HandlerTts2FaceContext):
            super().on_signal(context, signal)
            return
        state = _state(context)
        with state.lock:
            cancelled_key = context._current_tts_stream_key or state.last_key
            if cancelled_key:
                if len(state.cancelled) >= _MAX_CANCELLED:
                    state.cancelled.clear()
                state.cancelled.add(cancelled_key)
            generation = state.generation
            for timer in state.timers:
                timer.cancel()
            state.timers = [
                threading.Timer(delay, self._follow_up_interrupt, args=(context, generation))
                for delay in FOLLOW_UP_DELAYS_S
            ]
            for timer in state.timers:
                timer.daemon = True
                timer.start()
        super().on_signal(context, signal)

    @staticmethod
    def _follow_up_interrupt(context: _upstream_avatar.HandlerTts2FaceContext, generation: int) -> None:
        state = _state(context)
        # Held during interrupt() so new-reply audio in handle() cannot slip in between check and clear.
        with state.lock:
            if state.generation != generation or not context.loop_running:
                return  # a new reply started (or the session is closing); do not cut it
            try:
                context.interrupt()
            except Exception as exc:  # worker already gone during shutdown
                logger.warning(f"DigitalAvatar LiteAvatar: follow-up interrupt failed: {exc}")

    def destroy_context(self, context: HandlerContext):
        state = getattr(context, "da_interrupt", None)
        if state is not None:
            with state.lock:
                for timer in state.timers:
                    timer.cancel()
                state.timers = []
        super().destroy_context(context)
