import threading
import time

import numpy as np
import pytest
from da_bridge.realita_client import RealitaServiceError
from da_bridge.realita_portrait import BUCKET_ASPECTS, RealitaPortrait, bucket, fit_canvas
from da_bridge.realita_processor import RealitaProcessor
from handlers.avatar.flashhead.flashhead_processor import FlashHeadProcessorCallbacks
from PIL import Image

OUTPUT_SR = 24000
CHUNK_16K = 28 * 400  # one 17-frame chunk is 28-29 audio latents of 400 samples at 16 kHz


@pytest.mark.parametrize(("size", "canvas"), [((768, 1152), (384, 576)), ((1000, 1000), (448, 448)),
                                               ((1920, 1080), (640, 352))])
def test_canvas_contains_the_photo_on_one_full_axis(size, canvas):
    plan = fit_canvas(size, 384 * 576)
    assert (plan.width, plan.height) == canvas
    assert plan.width % 32 == 0 and plan.height % 32 == 0
    source = plan.source
    assert source["width"] == 1 or source["height"] == 1
    assert abs(source["width"] * plan.width / (source["height"] * plan.height) - size[0] / size[1]) < 0.02


def test_buckets_stay_near_the_pixel_budget():
    for aspect in BUCKET_ASPECTS:
        width, height = bucket(aspect, 384 * 576)
        assert width * height <= 384 * 576 * 1.03
        assert abs(width / height / aspect - 1) < 0.1


def _encode(index: int, height: int, width: int) -> np.ndarray:
    frame = np.zeros((height, width, 3), np.uint8)
    frame[..., 0], frame[..., 1] = index % 256, index // 256
    return frame


class FakeService:
    """Answers like realita-live: chunk i returns the frames of chunk i - 1."""

    def __init__(self, width: int, height: int, *, fail_at: int | None = None, unavailable: bool = False,
                 busy_starts: int = 0):
        self.size = (height, width)
        self.busy_starts = busy_starts
        self.fail_at = fail_at
        self.unavailable = unavailable
        self.chunks: list[tuple[int, np.ndarray, str | None]] = []
        self.lock = threading.Lock()

    def connect(self):
        if self.unavailable:
            raise ConnectionRefusedError("service down")
        return self

    def start(self, png, *, width, height, seed, max_seconds):
        assert png.startswith(b"\x89PNG") and (height, width) == self.size
        if self.busy_starts:
            self.busy_starts -= 1
            raise RealitaServiceError("BUSY", "previous peer still closing")
        return {"next_audio_samples": CHUNK_16K, "open_ms": 1}

    def chunk(self, index, samples, motion):
        with self.lock:
            assert len(samples) == CHUNK_16K
            self.chunks.append((index, samples.copy(), motion))
        if index == self.fail_at:
            raise RealitaServiceError("STEP_FAILED", "boom")
        time.sleep(0.005)
        reply = {"index": index, "next_audio_samples": CHUNK_16K, "step_ms": 5.0, "motion": motion, "ended": False}
        if index == 0:
            return {**reply, "first_frame": 0, "count": 0}, None
        first = 17 * (index - 1)
        frames = np.stack([_encode(first + j, *self.size) for j in range(17)])
        return {**reply, "first_frame": first, "count": 17}, frames

    def close(self):
        pass


class Recorder:
    def __init__(self):
        self.frames: list[np.ndarray] = []
        self.audio: list[np.ndarray] = []
        self.ended: list[str] = []
        self.done = threading.Event()

    def callbacks(self) -> FlashHeadProcessorCallbacks:
        def end(speech_id):
            self.ended.append(speech_id)
            self.done.set()
        return FlashHeadProcessorCallbacks(on_video_frame=self.frames.append, on_audio_frame=self.audio.append,
                                           on_speech_end=end)


def _portrait() -> RealitaPortrait:
    return RealitaPortrait.prepare(Image.new("RGB", (512, 768), (90, 120, 150)), 256 * 384)


def _processor(service: FakeService, recorder: Recorder, portrait: RealitaPortrait) -> RealitaProcessor:
    processor = RealitaProcessor(portrait, connect=service.connect, fps=25, sample_rate=16000,
                                 output_audio_sample_rate=OUTPUT_SR)
    processor.set_callbacks(recorder.callbacks())
    return processor


def _speech(seconds: float) -> tuple[np.ndarray, np.ndarray]:
    """16 kHz and 24 kHz speech whose 24 kHz samples encode their own index (value = (i + 1) / 1e6)."""
    playback = (np.arange(int(seconds * OUTPUT_SR)) + 1).astype(np.float32) / 1e6
    model = np.full(int(seconds * 16000), 0.25, np.float32)
    return model, playback


def _feed(processor: RealitaProcessor, speech_id: str, seconds: float) -> None:
    model, playback = _speech(seconds)
    pieces = 5
    for k in range(pieces):
        processor.add_audio(np.array_split(model, pieces)[k], np.array_split(playback, pieces)[k], speech_id,
                            k == pieces - 1)


def _wait_live(processor: RealitaProcessor, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not processor.live and time.monotonic() < deadline:
        time.sleep(0.01)
    assert processor.live


def test_speech_plays_in_order_with_the_frames_rendered_for_it():
    portrait = _portrait()
    service, recorder = FakeService(portrait.width, portrait.height), Recorder()
    processor = _processor(service, recorder, portrait)
    processor.start()
    try:
        _wait_live(processor)
        time.sleep(0.3)
        _feed(processor, "reply-1", 1.5)
        assert recorder.done.wait(10)
    finally:
        processor.stop()
    assert recorder.ended == ["reply-1"]
    # Every speech sample reaches playback once, in order, with nothing else interleaved.
    audio = np.concatenate(recorder.audio)
    spoken = audio[audio > 0]
    np.testing.assert_allclose(spoken, _speech(1.5)[1], rtol=0, atol=1e-9)
    # The model received the 16 kHz speech contiguously.
    sent = np.concatenate([samples for _, samples, _ in service.chunks])
    assert np.count_nonzero(sent == 0.25) == int(1.5 * 16000)
    # Lip sync: speech time minus video time is constant (within one 24 fps frame) across the reply.
    offsets = []
    for frame, chunk in zip(recorder.frames, recorder.audio, strict=True):
        if chunk[0] > 0 and frame[0, 0, 0] == 0:  # live BGR frames carry their index; the still canvas is blue-grey
            source = int(frame[0, 0, 2]) + 256 * int(frame[0, 0, 1])
            offsets.append(round(chunk[0] * 1e6 - 1) / OUTPUT_SR - source / 24)
    assert len(offsets) > 25
    assert max(offsets) - min(offsets) <= 1 / 24 + 1e-6


def test_interrupt_mutes_the_reply_and_holds_the_picture():
    portrait = _portrait()
    service, recorder = FakeService(portrait.width, portrait.height), Recorder()
    processor = _processor(service, recorder, portrait)
    processor.start()
    try:
        _wait_live(processor)
        _feed(processor, "reply-1", 3.0)
        deadline = time.monotonic() + 5
        while not any(chunk[0] > 0 for chunk in recorder.audio) and time.monotonic() < deadline:
            time.sleep(0.01)
        processor.interrupt()
        cut = len(recorder.audio) + 1  # the clock may be mid-tick
        time.sleep(1.5)
    finally:
        processor.stop()
    assert any(chunk[0] > 0 for chunk in recorder.audio[:cut])
    assert all(not chunk.any() for chunk in recorder.audio[cut:])
    assert recorder.ended == []


def test_busy_service_is_retried_until_the_session_goes_live(monkeypatch):
    from da_bridge import realita_processor

    monkeypatch.setattr(realita_processor, "_OPEN_RETRY_INTERVAL_S", 0.05)
    portrait = _portrait()
    service, recorder = FakeService(portrait.width, portrait.height, busy_starts=2), Recorder()
    processor = _processor(service, recorder, portrait)
    processor.start()
    try:
        _wait_live(processor)
    finally:
        processor.stop()
    assert service.busy_starts == 0


def test_motion_request_rides_on_exactly_one_chunk():
    portrait = _portrait()
    service, recorder = FakeService(portrait.width, portrait.height), Recorder()
    processor = _processor(service, recorder, portrait)
    processor.start()
    try:
        _wait_live(processor)
        processor.request_motion("blink")
        time.sleep(1.5)
    finally:
        processor.stop()
    assert [motion for _, _, motion in service.chunks if motion] == ["blink"]


@pytest.mark.parametrize("failure", ["unavailable", "step"])
def test_conversation_continues_over_the_still_photo_when_the_service_fails(failure):
    portrait = _portrait()
    service = FakeService(portrait.width, portrait.height, unavailable=failure == "unavailable",
                          fail_at=3 if failure == "step" else None)
    recorder = Recorder()
    processor = _processor(service, recorder, portrait)
    processor.start()
    try:
        time.sleep(0.5)
        _feed(processor, "reply-1", 1.0)
        assert recorder.done.wait(10)
    finally:
        processor.stop()
    audio = np.concatenate(recorder.audio)
    np.testing.assert_allclose(audio[audio > 0], _speech(1.0)[1], rtol=0, atol=1e-9)
    np.testing.assert_array_equal(recorder.frames[-1], portrait.still_bgr)
