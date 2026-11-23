import threading
import time
from types import SimpleNamespace

import cv2
import numpy as np
import pytest
from da_bridge import ditto_processor
from da_bridge.ditto_portrait import HOP_FRAMES, SAMPLES_PER_FRAME, SourceWarpCompositor
from da_bridge.ditto_processor import DittoProcessor
from handlers.avatar.flashhead.flashhead_processor import FlashHeadProcessorCallbacks

_OUTPUT_SR = 24000
_OUTPUT_PER_FRAME = _OUTPUT_SR // 25


def _texture(height: int, width: int) -> np.ndarray:
    rng = np.random.default_rng(7)
    noise = rng.integers(0, 255, (height // 4, width // 4, 3), dtype=np.uint8)
    return cv2.resize(noise, (width, height), interpolation=cv2.INTER_CUBIC)


def _compositor(source: np.ndarray, mouth=None) -> tuple[SourceWarpCompositor, np.ndarray, np.ndarray]:
    # A 512 px crop of the 300x420 source region starting at (100, 80).
    scale = 300 / 512
    crop_to_source = np.array([[scale, 0, 100], [0, scale, 80], [0, 0, 1]], dtype=np.float64)
    to_crop = cv2.invertAffineTransform(crop_to_source[:2])
    neutral = cv2.warpAffine(source, to_crop, (512, 512), flags=cv2.INTER_LINEAR)
    return SourceWarpCompositor(source, crop_to_source, neutral, mouth), neutral, crop_to_source


def test_neutral_render_returns_the_photo_and_never_touches_pixels_outside_the_head_box():
    source = _texture(600, 520)
    compositor, neutral, _ = _compositor(source)
    frame = compositor(neutral)
    bx0, by0, bx1, by1 = compositor.box
    assert (bx0, by0) == (100, 80) and bx1 <= 520 and by1 <= 600
    outside = np.ones(source.shape[:2], bool)
    outside[by0:by1, bx0:bx1] = False
    np.testing.assert_array_equal(frame[outside], source[outside])
    assert np.abs(frame.astype(int) - source).mean() < 1.5


def test_head_motion_moves_original_pixels_and_fades_to_the_static_border():
    source = _texture(600, 520)
    compositor, neutral, _ = _compositor(source)
    shift = 12  # crop pixels, ~7 source pixels
    moved = np.roll(neutral, shift, axis=1)
    frame = compositor(moved)
    centre = np.s_[230:330, 220:320]
    expected = np.roll(source, round(shift * 300 / 512), axis=1)
    error_moved = np.abs(frame[centre].astype(int) - expected[centre]).mean()
    error_static = np.abs(frame[centre].astype(int) - source[centre]).mean()
    assert error_moved < 0.35 * error_static
    bx0, by0, bx1, _ = compositor.box
    edge = frame[by0, bx0:bx1].astype(int) - source[by0, bx0:bx1]
    assert np.abs(edge).mean() < 1.0


def test_content_missing_from_the_photo_comes_from_the_colour_matched_render():
    source = np.full((600, 520, 3), 180, np.uint8)
    compositor, neutral, crop_to_source = _compositor(source)
    render = neutral.copy()
    cv2.circle(render, (256, 330), 30, (20, 20, 20), -1)
    frame = compositor(render)
    centre = cv2.transform(np.array([[[256, 330]]], np.float64), crop_to_source[:2])[0, 0].astype(int)
    assert frame[centre[1], centre[0]].max() < 60
    assert frame[40, 40].tolist() == [180, 180, 180]


class _FakeSession:
    """Ditto stand-in with the real hop size and a fixed motion latency."""

    latency = 15

    def __init__(self) -> None:
        self.pushed: list[float] = []
        self.mouths: list[float] = []
        self.lock = threading.Lock()

    def push(self, audio: np.ndarray) -> list[dict[str, float]]:
        assert audio.shape == (HOP_FRAMES * SAMPLES_PER_FRAME,)
        with self.lock:
            self.pushed += [float(np.abs(f).max()) for f in audio.reshape(HOP_FRAMES, -1)]
            ready = len(self.pushed) - self.latency
            start = ready - HOP_FRAMES
            return [{"level": self.pushed[i]} for i in range(max(0, start), max(0, ready))]

    def render(self, motion: dict[str, float], mouth: float = 1.0) -> np.ndarray:
        self.mouths.append(mouth)
        return np.full((4, 4, 3), round(motion["level"] * 200), np.uint8)


class _IdentityCompositor:
    source = np.zeros((4, 4, 3), np.uint8)

    def __call__(self, render: np.ndarray) -> np.ndarray:
        return render


def _processor() -> tuple[DittoProcessor, _FakeSession, list[tuple[int, np.ndarray]], list[str]]:
    portrait = SimpleNamespace(compositor=_IdentityCompositor())
    session = _FakeSession()
    processor = DittoProcessor(portrait, fps=25, sample_rate=16000, output_audio_sample_rate=_OUTPUT_SR,
                               session=session)
    frames: list[tuple[int, np.ndarray]] = []
    ended: list[str] = []
    pending: list[int] = []

    def video(frame: np.ndarray) -> None:
        pending.append(int(frame[0, 0, 0]))

    def audio(samples: np.ndarray) -> None:
        frames.append((pending.pop(0), samples))

    processor.set_callbacks(FlashHeadProcessorCallbacks(on_video_frame=video, on_audio_frame=audio,
                                                        on_speech_end=ended.append))
    return processor, session, frames, ended


def _speech(frames: int, level: float = 0.5) -> tuple[np.ndarray, np.ndarray]:
    wave = np.full(frames * SAMPLES_PER_FRAME, level, np.float32)
    original = np.tile(np.linspace(0.1, 0.9, _OUTPUT_PER_FRAME, dtype=np.float32), frames)
    return wave, original


def _wait(predicate, timeout: float = 6.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            pytest.fail("timed out")
        time.sleep(0.02)


def test_idle_then_speech_keeps_frames_and_audio_paired_and_ends_once():
    processor, _, frames, ended = _processor()
    processor.start()
    try:
        _wait(lambda: len(frames) >= 10)
        assert all(not audio.any() and video == 0 for video, audio in frames)
        wave, original = _speech(30)
        arrived = len(frames)
        processor.add_audio(wave[:9000], original[:13500], "reply-1", False)
        processor.add_audio(wave[9000:], original[13500:], "reply-1", True)
        _wait(lambda: ended == ["reply-1"])
        _wait(lambda: len(frames) > 0 and not frames[-1][1].any())
    finally:
        processor.stop()
    speaking = [i for i, (_, audio) in enumerate(frames) if audio.any()]
    assert len(speaking) == 30 and speaking == list(range(speaking[0], speaking[0] + 30))
    assert speaking[0] - arrived <= _FakeSession.latency + ditto_processor._IDLE_KEEP + 2
    assert all(frames[i][0] == 100 for i in speaking)
    assert all(video == 0 for i, (video, _) in enumerate(frames) if i not in speaking)
    np.testing.assert_array_equal(np.concatenate([frames[i][1] for i in speaking]), original)
    assert all(len(audio) == _OUTPUT_PER_FRAME for _, audio in frames)
    assert processor.underruns <= 2


def test_reply_start_skips_surplus_idle_frames_but_keeps_enough_to_render_the_next_hop():
    processor, _, _, _ = _processor()
    frame = np.zeros((4, 4, 3), np.uint8)
    for _ in range(ditto_processor._READY_LIMIT - 1):
        processor._ready.put_nowait((ditto_processor._Slot(np.zeros(960, np.float32), None, 0, False), frame))
    processor._ready.put_nowait((ditto_processor._Slot(np.ones(960, np.float32), "late", 0, False), frame))
    processor._drop_idle_ahead()
    kept = [processor._ready.get_nowait()[0].speech_id for _ in range(processor._ready.qsize())]
    assert kept == [None] * ditto_processor._IDLE_KEEP + ["late"]


def test_reply_resuming_after_a_filler_gap_skips_the_silence_rendered_meanwhile():
    processor, _, frames, ended = _processor()
    processor.start()
    try:
        _wait(lambda: len(frames) >= 8)
        wave, original = _speech(40)
        filler = 8 * _OUTPUT_PER_FRAME + 100  # not a whole number of frames, like real TTS audio
        processor.add_audio(wave[:filler * 2 // 3], original[:filler], "reply-1", False)
        _wait(lambda: sum(audio.any() for _, audio in frames) >= 8)
        time.sleep(1.0)  # the LLM answer is still on its way; the avatar keeps moving on silence
        resumed_at = len(frames)
        processor.add_audio(wave[filler * 2 // 3:], original[filler:], "reply-1", True)
        _wait(lambda: ended == ["reply-1"])
    finally:
        processor.stop()
    speaking = [i for i, (_, audio) in enumerate(frames) if audio.any()]
    resumed = next(i for i in speaking if i >= resumed_at)
    assert resumed - resumed_at <= _FakeSession.latency + ditto_processor._IDLE_KEEP + 2
    np.testing.assert_array_equal(np.concatenate([frames[i][1] for i in speaking]), original[original != 0])


def test_streamed_tts_pieces_smaller_than_a_hop_play_without_silent_gaps():
    processor, _, frames, ended = _processor()
    processor.start()
    try:
        _wait(lambda: len(frames) >= 8)
        wave, original = _speech(30)
        for piece in range(15):  # 2 frames every 10 ms, as Edge TTS streams faster than real time
            processor.add_audio(wave[piece * 1280:(piece + 1) * 1280], original[piece * 1920:(piece + 1) * 1920],
                                "reply-1", piece == 14)
            time.sleep(0.01)
        _wait(lambda: ended == ["reply-1"])
    finally:
        processor.stop()
    speaking = [i for i, (_, audio) in enumerate(frames) if audio.any()]
    assert len(speaking) == 30 and speaking == list(range(speaking[0], speaking[0] + 30))


def test_interrupt_mutes_queued_speech_and_eases_the_mouth_closed():
    processor, session, frames, ended = _processor()
    processor.start()
    try:
        _wait(lambda: len(frames) >= 5)
        wave, original = _speech(100)
        processor.add_audio(wave, original, "reply-1", True)
        _wait(lambda: any(audio.any() for _, audio in frames))
        processor.interrupt()
        cut = len(frames)
        processor.add_audio(*_speech(10), "reply-1", True)
        _wait(lambda: len(frames) >= cut + 40)
        muted = frames[cut + 1:]
        processor.reset_interrupt()
        processor.add_audio(*_speech(5), "reply-2", True)
        _wait(lambda: ended == ["reply-2"])
    finally:
        processor.stop()
    assert not any(audio.any() for _, audio in muted)
    assert 0.0 in session.mouths
    first_closed = session.mouths.index(0.0)
    closing = session.mouths[first_closed - 3:first_closed + 1]
    assert closing == sorted(closing, reverse=True) and closing[0] == 1.0
    assert session.mouths[first_closed:].count(1.0) > 0
