import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import numpy as np
import pytest
import torch
from chat_engine.contexts.session_clock import SessionClock
from chat_engine.core.signal_manager import SignalManager
from chat_engine.core.stream_manager import StreamManager
from chat_engine.data_models.chat_data.chat_data_model import ChatData
from chat_engine.data_models.chat_data_type import ChatDataType
from chat_engine.data_models.chat_signal import ChatSignal
from chat_engine.data_models.chat_signal_type import ChatSignalType
from chat_engine.data_models.chat_stream_status import ChatStreamStatus
from da_bridge.avatar_handler_flashhead import (
    FlashHeadSessionPortraitConfig,
    HandlerAvatarFlashHeadInterruptible,
    _AudioClockQueue,
)
from da_bridge.ditto_portrait import DittoPortrait
from da_bridge.ditto_processor import DittoProcessor
from da_bridge.painting_portrait import PaintingPortrait
from da_bridge.painting_processor import PaintingProcessor
from handlers.avatar.flashhead import avatar_handler_flashhead as upstream
from handlers.avatar.flashhead.flashhead_config import FlashHeadConfig
from handlers.avatar.flashhead.flashhead_processor import FrameQueueItem
from PIL import Image


@pytest.fixture
def flashhead():
    handler = HandlerAvatarFlashHeadInterruptible()
    handler.pipeline = SimpleNamespace(
        ref_img_latent=torch.zeros(1, 1),
        original_color_reference=torch.zeros(1, 3, 1, 2, 2),
    )
    handler.infer_params = {
        "sample_rate": 16000, "tgt_fps": 25, "frame_num": 33,
        "motion_frames_num": 9, "cached_audio_duration": 8,
    }
    session = SimpleNamespace(session_info=SimpleNamespace(session_id="test"))
    # Keep the two sample rates equal for this CPU unit test so the handler does not load librosa.
    context = handler.create_context(session, FlashHeadConfig(algo_audio_sample_rate=24000))
    clock = SessionClock()
    clock.start()
    context.stream_manager = StreamManager(SignalManager(clock))
    return handler, context


def test_registration_keeps_upstream_model_path():
    handler = HandlerAvatarFlashHeadInterruptible()
    handler.handler_root = "/adapter"
    assert Path(handler.handler_root) == Path(upstream.__file__).resolve().parent


def test_personal_context_keeps_default_and_claims_only_matching_rtc_id(flashhead, monkeypatch):
    handler, default = flashhead
    config = FlashHeadSessionPortraitConfig(session_portraits=True, base_seed=9)
    handler._handler_config = config
    weights = object()
    handler.pipeline.weights = weights
    path = None

    def prepare(pipeline, portrait, *, base_seed, use_face_crop):
        nonlocal path
        path = Path(portrait)
        assert path.read_bytes() == b"normalized-photo"
        assert base_seed == 9 and not use_face_crop
        pipeline.original_color_reference = torch.ones(1, 3, 1, 2, 2)
        pipeline.ref_img_latent = torch.ones(1, 1)

    inference = ModuleType("flash_head.inference")
    inference.get_base_data = prepare
    monkeypatch.setitem(sys.modules, "flash_head.inference", inference)
    prepared = handler.prepare_session_portrait(b"normalized-photo")
    assert path is not None and not path.exists()
    assert prepared.weights is handler.pipeline.weights is weights
    assert handler.pending_portraits.put("session-001", prepared)

    def context(identifier):
        session = SimpleNamespace(session_info=SimpleNamespace(session_id=identifier))
        return handler.create_context(session, config)

    wrong = context("session-001-reconnect")
    assert wrong.processor.pipeline is handler.pipeline
    custom = context("session-001")
    assert custom.processor.pipeline is prepared
    np.testing.assert_array_equal(custom.processor._idle_frame, np.full((2, 2, 3), 255, dtype=np.uint8))
    assert custom.processor._inference_lock is wrong.processor._inference_lock is default.processor._inference_lock
    handler.destroy_context(custom)
    next_context = context("session-001")
    assert next_context.processor.pipeline is handler.pipeline
    np.testing.assert_array_equal(next_context.processor._idle_frame, default.processor._idle_frame)


def test_audio_clock_pairs_animated_and_speech_frames(flashhead):
    _, context = flashhead
    queue = context.processor._output_queue
    pixels = np.zeros((2, 2, 3), dtype=np.uint8)
    partial = np.ones(100, dtype=np.float32)
    idle = FrameQueueItem(pixels, None, None, False)
    speech = FrameQueueItem(pixels, partial, "test_speech", True)
    end_marker = FrameQueueItem(None, None, "test_speech", True)
    for item in (idle, speech, end_marker):
        queue.put(item)

    idle_frame = queue.get_nowait()
    speech_frame = queue.get_nowait()
    assert idle_frame.video_frame is pixels
    np.testing.assert_array_equal(idle_frame.audio_segment, np.zeros(960))
    assert speech_frame.end_of_speech and speech_frame.speech_id == "test_speech"
    np.testing.assert_array_equal(speech_frame.audio_segment, np.pad(partial, (0, 860)))
    assert queue.get_nowait() is end_marker


def test_painting_context_uses_no_gpu_pipeline_or_lock(flashhead):
    handler, default = flashhead
    pipeline = handler.pipeline
    portrait = PaintingPortrait(np.full((64, 64, 3), 71, dtype=np.uint8))
    assert handler.pending_portraits.put("painting-001", portrait)
    session = SimpleNamespace(session_info=SimpleNamespace(session_id="painting-001"))
    config = FlashHeadSessionPortraitConfig(session_portraits=True)

    with handler._inference_lock:
        context = handler.create_context(session, config)
    assert isinstance(context.processor, PaintingProcessor)
    assert context.processor.portrait is portrait
    assert handler.pipeline is default.processor.pipeline is pipeline
    handler.destroy_context(context)
    assert handler.create_context(session, config).processor.pipeline is pipeline


def test_ditto_context_streams_its_own_processor_without_the_flashhead_clock(flashhead, monkeypatch):
    handler, default = flashhead
    session_state = object()
    monkeypatch.setattr(DittoPortrait, "session", lambda self: session_state)
    compositor = SimpleNamespace(source=np.zeros((8, 6, 3), np.uint8))
    portrait = DittoPortrait(runtime=None, source={}, compositor=compositor, size=(6, 8))
    assert handler.pending_portraits.put("ditto-001", portrait)
    session = SimpleNamespace(session_info=SimpleNamespace(session_id="ditto-001"))
    config = FlashHeadSessionPortraitConfig(session_portraits=True, whole_scene_renderer="ditto")

    context = handler.create_context(session, config)
    assert isinstance(context.processor, DittoProcessor)
    assert context.processor.portrait is portrait and context.processor.session is session_state
    assert not isinstance(context.processor._ready, _AudioClockQueue)
    assert handler.pipeline is default.processor.pipeline
    assert handler.prepare_ditto_whole_scene(Image.new("RGB", (4, 4))) is None


def test_cancelled_playback_blocks_late_tts_eos_and_allows_next_reply(flashhead, monkeypatch):
    handler, context = flashhead
    playback = context.init_playback_streamer()
    tts = context.stream_manager.create_lifecycle_streamer(ChatDataType.AVATAR_AUDIO, "tts")
    submitted = []

    def add_audio(*, audio_data_16k, original_audio, speech_id, end_of_speech):
        submitted.append((speech_id, end_of_speech))

    def send_audio(stream_id, end_of_speech):
        data = SimpleNamespace(
            get_main_definition_entry=lambda: SimpleNamespace(sample_rate=24000),
            get_main_data=lambda: np.zeros((1, 240), dtype=np.float32),
        )
        handler.handle(context, ChatData(type=ChatDataType.AVATAR_AUDIO, data=data,
                                         stream_id=stream_id, is_last_data=end_of_speech), {})

    monkeypatch.setattr(context.processor, "add_audio", add_audio)
    old = tts.open_stream()
    tts.finish_current()
    send_audio(old, False)
    cancelled_playback = playback.current_stream.identity
    # TTS ended before the user cancelled playback, so the graph can cancel only the leaf.
    assert context.stream_manager.cancel_stream_chain(cancelled_playback) == [cancelled_playback]
    cancel = ChatSignal(type=ChatSignalType.STREAM_CANCEL, related_stream=cancelled_playback)
    handler.on_signal(context, cancel)
    send_audio(old, True)
    assert submitted == [(old.stream_key_str, False)]
    assert playback.current_stream is None

    new = tts.open_stream()
    send_audio(new, True)
    handler.on_signal(context, cancel)
    assert not context.processor._interrupted
    assert submitted[-1] == (new.stream_key_str, True)
    new_playback = playback.current_stream
    context.processor.callbacks.on_speech_end(new.stream_key_str)
    assert new_playback.status == ChatStreamStatus.ENDED
