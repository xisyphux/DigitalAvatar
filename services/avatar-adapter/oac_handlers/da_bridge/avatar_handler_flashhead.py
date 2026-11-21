"""Keep FlashHead's WebRTC audio clock aligned and suppress cancelled TTS input."""

from __future__ import annotations

import threading
from copy import copy, deepcopy
from dataclasses import replace
from pathlib import Path
from queue import Queue
from tempfile import TemporaryFile
from typing import TYPE_CHECKING, cast

import handlers.avatar.flashhead.avatar_handler_flashhead as upstream
import numpy as np
from chat_engine.common.handler_base import HandlerDataInfo
from chat_engine.contexts.handler_context import HandlerContext
from chat_engine.contexts.session_context import SessionContext
from chat_engine.data_models.chat_data.chat_data_model import ChatData
from chat_engine.data_models.chat_data_type import ChatDataType
from chat_engine.data_models.chat_signal import ChatSignal
from chat_engine.data_models.chat_signal_type import ChatSignalType
from handlers.avatar.flashhead.flashhead_config import FlashHeadConfig
from handlers.avatar.flashhead.flashhead_processor import FlashHeadProcessor, FrameQueueItem
from pydantic import Field

from da_bridge.painting_portrait import PaintingPortrait
from da_bridge.painting_processor import PaintingProcessor
from da_bridge.session_portraits import PendingPortraits

if TYPE_CHECKING:
    from flash_head.src.pipeline.flash_head_pipeline import FlashHeadPipeline

_UPSTREAM_ROOT = str(Path(upstream.__file__).resolve().parent)


class _AudioClockQueue(Queue[FrameQueueItem]):
    def __init__(self, samples_per_frame: int) -> None:
        super().__init__()
        self._silence = np.zeros(samples_per_frame, dtype=np.float32)

    def put(self, item: FrameQueueItem, block: bool = True, timeout: float | None = None) -> None:
        # The collector already emits silence for its static fallback and EOS-only items.
        # Animated idle frames and short speech segments also need one audio frame's worth of samples.
        if item.video_frame is not None:
            audio = item.audio_segment
            if audio is None:
                item = replace(item, audio_segment=self._silence)
            elif len(audio) < len(self._silence):
                item = replace(item, audio_segment=np.pad(audio, (0, len(self._silence) - len(audio))))
        super().put(item, block, timeout)


class FlashHeadSessionPortraitConfig(FlashHeadConfig):
    session_portraits: bool = Field(default=False, description="Accept exact-RTC-ID portraits from the orchestrator.")


class HandlerAvatarFlashHeadInterruptible(upstream.HandlerAvatarFlashHead):
    def __init__(self) -> None:
        super().__init__()
        self.pending_portraits: PendingPortraits[FlashHeadPipeline | PaintingPortrait] = PendingPortraits()
        # Session processors share GPU model weights. Include one-time preparation and the tail of a
        # previous context's inference in the same lock, including during a client reconnect.
        self._inference_lock = threading.Lock()

    def get_handler_info(self):
        info = super().get_handler_info()
        info.config_model = FlashHeadSessionPortraitConfig
        return info

    def prepare_session_portrait(self, content: bytes) -> FlashHeadPipeline:
        from flash_head.inference import get_base_data

        with self._inference_lock:
            # get_base_data replaces the portrait tensors, generator and render state. The VAE, DiT
            # and audio encoder keep sharing weights with the default pipeline.
            pipeline = copy(self.pipeline)
            with TemporaryFile(dir="/dev/shm") as portrait:
                portrait.write(content)
                portrait.flush()
                get_base_data(pipeline, f"/proc/self/fd/{portrait.fileno()}",
                              base_seed=self._handler_config.base_seed, use_face_crop=False)
        return pipeline

    @property
    def handler_root(self) -> str:
        # OAC normally derives this from the adapter module, but load() locates the submodule here.
        return _UPSTREAM_ROOT

    @handler_root.setter
    def handler_root(self, _value: str | None) -> None:
        pass

    def create_context(self, session_context: SessionContext,
                       handler_config: FlashHeadConfig | None = None) -> upstream.FlashHeadContext:
        session_id = session_context.session_info.session_id
        portrait = (self.pending_portraits.take(session_id)
                    if isinstance(handler_config, FlashHeadSessionPortraitConfig) and handler_config.session_portraits
                    else None)
        if portrait is None:
            with self._inference_lock:
                context = cast(upstream.FlashHeadContext, super().create_context(session_context, handler_config))
        else:
            config = cast(FlashHeadSessionPortraitConfig, handler_config)
            if isinstance(portrait, PaintingPortrait):
                processor = PaintingProcessor(portrait, fps=config.fps, sample_rate=config.algo_audio_sample_rate,
                                              output_audio_sample_rate=config.output_audio_sample_rate)
            else:
                with self._inference_lock:
                    processor = FlashHeadProcessor(pipeline=portrait, infer_params=deepcopy(self.infer_params),
                                                   output_audio_sample_rate=config.output_audio_sample_rate,
                                                   idle_noise_amplitude=config.idle_noise_amplitude)
            context = upstream.FlashHeadContext(session_id, processor)
            context.config = config
            context.output_data_definitions = self.output_data_definitions
            processor.set_callbacks(context._build_callbacks())
        if not isinstance(context.processor, PaintingProcessor):
            context.processor._inference_lock = self._inference_lock
            context.processor._output_queue = _AudioClockQueue(context.processor._original_audio_per_frame)
        context.da_cancelled_tts = set()
        # interrupt() also takes this lock while clearing the active TTS key.
        context._stream_key_lock = threading.RLock()
        return context

    def handle(self, context: HandlerContext, inputs: ChatData,
               output_definitions: dict[ChatDataType, HandlerDataInfo]) -> None:
        if inputs.type == ChatDataType.AVATAR_AUDIO and inputs.stream_id is not None:
            flashhead = cast(upstream.FlashHeadContext, context)
            with flashhead._stream_key_lock:
                if inputs.stream_id.stream_key_str in flashhead.da_cancelled_tts:
                    return
        super().handle(context, inputs, output_definitions)

    def on_signal(self, context: HandlerContext, signal: ChatSignal) -> None:
        playback_id = signal.related_stream
        if (not isinstance(context, upstream.FlashHeadContext)
                or signal.type != ChatSignalType.STREAM_CANCEL
                or playback_id is None or playback_id.data_type != ChatDataType.CLIENT_PLAYBACK):
            return
        playback = context.stream_manager.find_stream(playback_id)
        if playback is None:
            return
        cancelled_tts = {
            source.stream_key_str for source in playback.source_streams.values()
            if source.data_type == ChatDataType.AVATAR_AUDIO and source.stream_key_str is not None
        }
        # A finished TTS stream may still have packets queued while its playback is cancelled.
        # Preserve their originating keys, and let a delayed cancel leave a newer reply alone.
        with context._stream_key_lock:
            context.da_cancelled_tts.update(cancelled_tts)
            if context._current_tts_stream_key in cancelled_tts:
                super().on_signal(context, signal)
