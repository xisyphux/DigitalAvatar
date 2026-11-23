import os
import time
from typing import Optional, cast

import numpy as np
from chat_engine.common.handler_base import HandlerDetail
from chat_engine.contexts.handler_context import HandlerContext
from chat_engine.contexts.session_context import SessionContext
from chat_engine.data_models.chat_data_type import ChatDataType
from chat_engine.data_models.chat_signal import ChatSignal, SignalFilterRule
from chat_engine.data_models.chat_signal_type import ChatSignalSourceType, ChatSignalType
from chat_engine.data_models.chat_stream import ChatStreamIdentity
from handlers.vad.silerovad import vad_handler_silero as _upstream_vad
from loguru import logger

_EMPTY_ASR_EVENT = "asr_empty_result"
_UPSTREAM_ROOT = os.path.dirname(os.path.abspath(_upstream_vad.__file__))
_QUIET_MARGIN_DB = 10.0
_QUIET_LOG_INTERVAL_S = 1.0


class HandlerAudioVADASRRecovery(_upstream_vad.HandlerAudioVAD):
    # OAC sets handler_root to the directory of the module defining the handler class; upstream load()
    # resolves silero_vad.onnx from it, so keep pointing at the upstream handler directory.
    @property
    def handler_root(self) -> str:
        return _UPSTREAM_ROOT

    @handler_root.setter
    def handler_root(self, _value: Optional[str]) -> None:
        pass

    def create_context(self, session_context: SessionContext, handler_config=None) -> HandlerContext:
        context = cast(_upstream_vad.HumanAudioVADContext, super().create_context(session_context, handler_config))
        context.da_active_playback_streams: set[str] = set()
        context.da_quiet_logged_at = 0.0
        return context

    def _inference(self, context: _upstream_vad.HumanAudioVADContext, clip: np.ndarray, sr: int = 16000):
        prob = super()._inference(context, clip, sr)
        # Upstream zeroes the probability of clips under volume_threshold while idle; log voice-like clips near or
        # under that gate (upstream stores the clip's level in current_db first) to diagnose missed turns.
        if (context.speaking_status == _upstream_vad.SpeakingStatus.END
                and prob > context.config.speaking_threshold
                and context.current_db < context.config.volume_threshold + _QUIET_MARGIN_DB):
            now = time.monotonic()
            if now - context.da_quiet_logged_at >= _QUIET_LOG_INTERVAL_S:
                context.da_quiet_logged_at = now
                gated = context.current_db < context.config.volume_threshold
                logger.info(f"VAD quiet voice-like audio: {context.current_db:.1f} dB, prob {float(prob):.2f}, "
                            f"gate {context.config.volume_threshold:.0f} dB ({'ignored' if gated else 'accepted'})")
        return prob

    def get_handler_detail(self, session_context: SessionContext, context: HandlerContext) -> HandlerDetail:
        detail = super().get_handler_detail(session_context, context)
        detail.signal_filters = [
            *(detail.signal_filters or []),
            SignalFilterRule(
                ChatSignalType.ENVIRONMENT_EVENT,
                ChatSignalSourceType.HANDLER,
                ChatDataType.HUMAN_AUDIO,
            ),
        ]
        return detail

    def on_signal(self, context: HandlerContext, signal: ChatSignal) -> None:
        vad_context = cast(_upstream_vad.HumanAudioVADContext, context)
        stream = signal.related_stream

        if stream is not None and stream.data_type == ChatDataType.CLIENT_PLAYBACK:
            active_streams: set[str] = vad_context.da_active_playback_streams
            stream_key = stream.stream_key_str
            if stream_key is not None:
                if signal.type == ChatSignalType.STREAM_BEGIN:
                    active_streams.add(stream_key)
                elif signal.type in (ChatSignalType.STREAM_END, ChatSignalType.STREAM_CANCEL):
                    active_streams.discard(stream_key)

        if (
            signal.type == ChatSignalType.ENVIRONMENT_EVENT
            and signal.source_type == ChatSignalSourceType.HANDLER
            and stream is not None
            and stream.data_type == ChatDataType.HUMAN_AUDIO
            and signal.signal_data is not None
            and signal.signal_data.get("event") == _EMPTY_ASR_EVENT
        ):
            current_stream: ChatStreamIdentity | None = vad_context.current_stream_id
            is_current_stream = (
                current_stream is not None
                and current_stream.key is not None
                and current_stream.key == stream.key
            )
            can_reenable = (
                is_current_stream
                and not vad_context.da_active_playback_streams
            )
            if can_reenable and not vad_context.input_enabled:
                vad_context.input_enabled = True
                logger.info(f"VAD input re-enabled after empty ASR result for {stream.stream_key_str}")

        super().on_signal(context, signal)
