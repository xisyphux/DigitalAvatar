"""Keep FlashHead's WebRTC audio clock aligned and suppress cancelled TTS input."""

from __future__ import annotations

import os
import threading
from copy import copy, deepcopy
from dataclasses import replace
from pathlib import Path
from queue import Queue
from tempfile import TemporaryFile
from typing import TYPE_CHECKING, Literal, cast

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
from loguru import logger
from PIL import Image
from pydantic import Field

from da_bridge.ditto_portrait import HOP_SAMPLES, AnimalAssets, DittoPortrait, DittoRuntime
from da_bridge.ditto_processor import DittoProcessor
from da_bridge.painting_portrait import PaintingPortrait
from da_bridge.painting_processor import PaintingProcessor
from da_bridge.realita_client import RealitaClient, describe_motions
from da_bridge.realita_portrait import RealitaPortrait
from da_bridge.realita_processor import RealitaProcessor
from da_bridge.session_portraits import PendingPortraits

if TYPE_CHECKING:
    from flash_head.src.pipeline.flash_head_pipeline import FlashHeadPipeline

    from da_bridge.flashhead_portrait_framing import WholeScene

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
    whole_scene_renderer: Literal["flashhead", "ditto", "realita"] = Field(
        default="flashhead",
        description="Whole-photo sessions: FlashHead repaints the canvas; Ditto moves the photo's own pixels; "
                    "Realita regenerates the whole picture in the separate realita-live service.",
    )
    realita_host: str = Field(default="127.0.0.1", description="Realita live service host (loopback).")
    realita_port: int = Field(default=8390, description="Realita live service port.")
    realita_pixels: int = Field(default=384 * 576, description="Realita canvas pixel budget per frame.")
    realita_max_seconds: float = Field(default=900.0, description="Longest Realita session, then a still photo.")
    ditto_source_dir: str = Field(default="/opt/ditto", description="Pinned ditto-talkinghead checkout.")
    ditto_model_dir: str = Field(default="models/ditto-talkinghead", description="Ditto cfg and PyTorch weights.")
    ditto_animals: bool = Field(default=True,
                                description="Route frontal mammal faces to LivePortrait animal networks.")
    ditto_liveportrait_dir: str = Field(default="/opt/liveportrait", description="LivePortrait X-Pose and crop code.")
    ditto_animal_model_dir: str = Field(default="models/liveportrait-animals",
                                        description="Animal v1.1 weights, xpose.pth and the COCO detector.")


class HandlerAvatarFlashHeadInterruptible(upstream.HandlerAvatarFlashHead):
    def __init__(self) -> None:
        super().__init__()
        self.pending_portraits: PendingPortraits[
            FlashHeadPipeline | PaintingPortrait | DittoPortrait | RealitaPortrait] = PendingPortraits()
        # Session processors share GPU model weights. Include one-time preparation and the tail of a
        # previous context's inference in the same lock, including during a client reconnect.
        self._inference_lock = threading.Lock()
        self.ditto: DittoRuntime | None = None
        self.realita: FlashHeadSessionPortraitConfig | None = None
        # Live Realita processors by OAC session id (== WebRTC id), for motion commands.
        self._realita_sessions: dict[str, RealitaProcessor] = {}
        self._realita_lock = threading.Lock()

    def get_handler_info(self):
        info = super().get_handler_info()
        info.config_model = FlashHeadSessionPortraitConfig
        return info

    def load(self, engine_config, handler_config: FlashHeadConfig | None = None) -> None:
        super().load(engine_config, handler_config)
        if isinstance(handler_config, FlashHeadSessionPortraitConfig) and handler_config.session_portraits:
            if handler_config.whole_scene_renderer == "ditto":
                self.ditto = self._load_ditto(handler_config)
            elif handler_config.whole_scene_renderer == "realita":
                # The service loads separately (minutes); photos are only staged here.
                self.realita = handler_config
                logger.info("Whole-photo sessions use the Realita service at {}:{}", handler_config.realita_host,
                            handler_config.realita_port)

    @staticmethod
    def _load_ditto(config: FlashHeadSessionPortraitConfig) -> DittoRuntime | None:
        model_dir, animal_dir = (Path(d) if Path(d).is_absolute() else Path(os.getcwd()) / d
                                 for d in (config.ditto_model_dir, config.ditto_animal_model_dir))
        assets = (AnimalAssets(Path(config.ditto_liveportrait_dir), animal_dir / "base_models_v1.1",
                               animal_dir / "xpose.pth", animal_dir / "efficientdet_lite2.tflite")
                  if config.ditto_animals else None)
        try:
            try:
                runtime = DittoRuntime(config.ditto_source_dir, model_dir, animals=assets)
            except Exception:
                if assets is None:
                    raise
                logger.exception("Ditto animal routing unavailable; whole photos use the person renderer only")
                runtime = DittoRuntime(config.ditto_source_dir, model_dir)
            # First registrations and audio hops initialise ONNX Runtime, X-Pose and cuDNN (~50 s); pay that here.
            runtime.warm_animals()
            if config.cond_image_path:
                with Image.open(config.cond_image_path) as photo:
                    portrait = runtime.prepare(photo)
                if portrait is not None:
                    session = portrait.session()
                    for motion in session.push(np.zeros(HOP_SAMPLES * 6, dtype=np.float32)):
                        portrait.compositor(session.render(motion))
            return runtime
        except Exception:
            # Whole-photo sessions keep working with FlashHead when the optional Ditto install is broken.
            logger.exception("Ditto whole-scene renderer unavailable; falling back to FlashHead")
            return None

    def prepare_ditto_whole_scene(self, image: Image.Image) -> tuple[DittoPortrait, WholeScene] | None:
        if self.ditto is None:
            return None
        portrait = self.ditto.prepare(image)
        return None if portrait is None else (portrait, portrait.scene)

    def prepare_realita_whole_scene(self, image: Image.Image) -> tuple[RealitaPortrait, WholeScene] | None:
        config = self.realita
        if config is None:
            return None
        portrait = RealitaPortrait.prepare(image, config.realita_pixels)
        logger.info("Realita portrait status=staged canvas={}x{}", portrait.width, portrait.height)
        return portrait, portrait.scene

    def realita_motions(self) -> list[dict[str, object]] | None:
        """Preset motions for the client (id, label, keywords), or None while the service is unavailable."""
        config = self.realita
        return None if config is None else describe_motions(config.realita_host, config.realita_port)

    def request_realita_motion(self, session_id: str, motion: str) -> bool:
        """Queue a preset motion for a live Realita session; False when no such session exists."""
        with self._realita_lock:
            processor = self._realita_sessions.get(session_id)
        if processor is None:
            return False
        processor.request_motion(motion)
        logger.info("Realita motion {} requested for session {}", motion, session_id)
        return True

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
            elif isinstance(portrait, DittoPortrait):
                processor = DittoProcessor(portrait, fps=config.fps, sample_rate=config.algo_audio_sample_rate,
                                           output_audio_sample_rate=config.output_audio_sample_rate)
            elif isinstance(portrait, RealitaPortrait):
                host, port = config.realita_host, config.realita_port
                # The service shares the bridge's internal key; it binds to loopback only.
                token = os.environ.get("DA_INTERNAL_LLM_KEY", "")
                processor = RealitaProcessor(portrait, connect=lambda: RealitaClient(host, port, token=token),
                                             fps=config.fps,
                                             sample_rate=config.algo_audio_sample_rate,
                                             output_audio_sample_rate=config.output_audio_sample_rate,
                                             seed=config.base_seed, max_seconds=config.realita_max_seconds)
                with self._realita_lock:
                    self._realita_sessions[session_id] = processor
            else:
                with self._inference_lock:
                    processor = FlashHeadProcessor(pipeline=portrait, infer_params=deepcopy(self.infer_params),
                                                   output_audio_sample_rate=config.output_audio_sample_rate,
                                                   idle_noise_amplitude=config.idle_noise_amplitude)
            context = upstream.FlashHeadContext(session_id, processor)
            context.config = config
            context.output_data_definitions = self.output_data_definitions
            processor.set_callbacks(context._build_callbacks())
        if not isinstance(context.processor, (PaintingProcessor, DittoProcessor, RealitaProcessor)):
            context.processor._inference_lock = self._inference_lock
            context.processor._output_queue = _AudioClockQueue(context.processor._original_audio_per_frame)
        context.da_cancelled_tts = set()
        # interrupt() also takes this lock while clearing the active TTS key.
        context._stream_key_lock = threading.RLock()
        return context

    def destroy_context(self, context: HandlerContext) -> None:
        if isinstance(context, upstream.FlashHeadContext) and isinstance(context.processor, RealitaProcessor):
            with self._realita_lock:
                if self._realita_sessions.get(context.session_id) is context.processor:
                    del self._realita_sessions[context.session_id]
        super().destroy_context(context)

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
