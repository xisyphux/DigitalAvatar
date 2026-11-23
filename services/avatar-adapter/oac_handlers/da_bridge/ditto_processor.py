"""Stream Ditto whole-photo frames through the FlashHead context callbacks at a fixed frame rate."""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from queue import Empty, Full, Queue
from typing import TypeVar

import cv2
import numpy as np
from handlers.avatar.flashhead.flashhead_processor import FlashHeadProcessor, FlashHeadProcessorCallbacks
from loguru import logger

from da_bridge.ditto_portrait import HOP_FRAMES, SAMPLES_PER_FRAME, DittoPortrait, DittoSession

# Frames rendered ahead of playback while idle. Speech queued behind them waits this long.
_IDLE_AHEAD = 4
_READY_LIMIT = 6
# Per-frame step when easing a cancelled reply's mouth back to the photo's expression.
_MOUTH_EASE = 0.34
_SPEECH_WAIT_S = 0.12
# Rendering the next hop takes ~0.1 s; fewer idle frames than this left at a reply start show as a stall.
_IDLE_KEEP = 3
_Item = TypeVar("_Item")


@dataclass(frozen=True)
class _Slot:
    """Audio paired with one output frame; ``speech_id`` is None for idle frames."""

    original: np.ndarray
    speech_id: str | None
    generation: int
    end_of_speech: bool


class DittoProcessor(FlashHeadProcessor):
    """Feed TTS audio (or silence) to Ditto in 200 ms hops; emit composited frames with their audio."""

    def __init__(self, portrait: DittoPortrait, *, fps: int, sample_rate: int,
                 output_audio_sample_rate: int, session: DittoSession | None = None) -> None:
        if fps != 25 or sample_rate != 16000:
            raise ValueError("Ditto streams 16 kHz audio at 25 fps")
        self.portrait = portrait
        self.session = session if session is not None else portrait.session()
        self.callbacks: FlashHeadProcessorCallbacks | None = None
        self.tgt_fps = fps
        self.sample_rate = sample_rate
        self._output_sr = output_audio_sample_rate
        self._lock = threading.Lock()
        self._wake = threading.Condition(self._lock)
        self._stop_event = threading.Event()
        self._interrupted = False
        self._generation = 0
        self._speech: deque[tuple[np.ndarray, _Slot]] = deque()
        self._speech_id: str | None = None
        self._frame_index = 0
        self._pending_audio = np.empty(0, dtype=np.float32)
        self._pending_original_audio = np.empty(0, dtype=np.float32)
        self._in_flight: deque[_Slot] = deque()
        self._rendered: Queue[tuple[_Slot, np.ndarray] | None] = Queue(maxsize=2)
        self._ready: Queue[tuple[_Slot, np.ndarray]] = Queue(maxsize=_READY_LIMIT)
        self._mouth = 1.0
        self._threads: list[threading.Thread] = []
        self.underruns = 0
        self._speech_arrived: tuple[str | None, float] | None = None
        idle = cv2.cvtColor(portrait.compositor.source, cv2.COLOR_RGB2BGR)
        self._last_frame = np.ascontiguousarray(idle)

    def start(self) -> None:
        if any(thread.is_alive() for thread in self._threads):
            return
        self._stop_event.clear()
        self._threads = [
            threading.Thread(target=self._guard(self._motion_worker), name="Ditto-Motion", daemon=True),
            threading.Thread(target=self._guard(self._composite_worker), name="Ditto-Composite", daemon=True),
            threading.Thread(target=self._guard(self._clock_worker), name="Ditto-Clock", daemon=True),
        ]
        for thread in self._threads:
            thread.start()

    def _guard(self, target: Callable[[], None]) -> Callable[[], None]:
        def run() -> None:
            try:
                target()
            except Exception:
                logger.exception("Ditto worker {} stopped", threading.current_thread().name)
                self._stop_event.set()
        return run

    def _samples_per_frame(self, sample_rate: int, index: int) -> int:
        return (index + 1) * sample_rate // self.tgt_fps - index * sample_rate // self.tgt_fps

    def _discard_pending(self) -> None:
        self._pending_audio = np.empty(0, dtype=np.float32)
        self._pending_original_audio = np.empty(0, dtype=np.float32)
        self._frame_index = 0
        self._speech_id = None

    def add_audio(self, audio_data_16k: np.ndarray, original_audio: np.ndarray,
                  speech_id: str | None, end_of_speech: bool) -> None:
        with self._wake:
            if self._interrupted or self._stop_event.is_set():
                return
            if self._speech_id != speech_id:
                self._discard_pending()
                self._speech_id = speech_id
                self._speech_arrived = (speech_id, time.monotonic())
                if not self._speech:
                    self._drop_idle_ahead()
            elif (not self._speech and len(self._pending_original_audio)
                  < self._samples_per_frame(self._output_sr, self._frame_index)):
                # The same reply resumes after a gap (e.g. a filler, then the LLM's answer): skip the silence
                # rendered meanwhile instead of playing it before the new audio.
                self._drop_idle_ahead()
            self._pending_audio = np.concatenate((self._pending_audio, np.asarray(audio_data_16k).reshape(-1)))
            self._pending_original_audio = np.concatenate((
                self._pending_original_audio, np.asarray(original_audio).reshape(-1)))
            while True:
                samples = self._samples_per_frame(self._output_sr, self._frame_index)
                available = len(self._pending_original_audio)
                if available < samples and not end_of_speech:
                    break
                original = self._pending_original_audio[:samples]
                wave = self._pending_audio[:SAMPLES_PER_FRAME]
                if available < samples:
                    original = np.pad(original, (0, samples - available))
                if len(wave) < SAMPLES_PER_FRAME:
                    wave = np.pad(wave, (0, SAMPLES_PER_FRAME - len(wave)))
                last = end_of_speech and available <= samples
                self._speech.append((wave, _Slot(original, speech_id, self._generation, last)))
                if last:
                    self._discard_pending()
                    break
                self._pending_original_audio = self._pending_original_audio[samples:]
                self._pending_audio = self._pending_audio[SAMPLES_PER_FRAME:]
                self._frame_index += 1
            self._wake.notify_all()

    def _drop_idle_ahead(self) -> None:
        """A reply starts: skip surplus rendered idle frames, keeping enough to cover rendering the next hop."""
        kept = []
        while True:
            try:
                item = self._ready.get_nowait()
            except Empty:
                break
            if item[0].speech_id is not None or len(kept) < _IDLE_KEEP:
                kept.append(item)
        for item in kept:
            self._ready.put_nowait(item)

    def _next_hop(self) -> tuple[np.ndarray, list[_Slot]] | None:
        """One hop of speech frames padded with silence; waits while enough idle frames are rendered."""
        with self._wake:
            while not self._stop_event.is_set():
                if self._speech or self._ready.qsize() + self._rendered.qsize() < _IDLE_AHEAD:
                    break
                self._wake.wait(0.02)
            # Streamed TTS arrives in ~0.1 s pieces, faster than real time: wait for a full hop rather than
            # padding the middle of a reply with silence.
            deadline = time.monotonic() + _SPEECH_WAIT_S
            while (self._speech and len(self._speech) < HOP_FRAMES and not self._speech[-1][1].end_of_speech
                   and self._speech[-1][1].generation == self._generation and not self._stop_event.is_set()):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._wake.wait(remaining)
            if self._stop_event.is_set():
                return None
            waves, slots = [], []
            for _ in range(HOP_FRAMES):
                if self._speech:
                    wave, slot = self._speech.popleft()
                else:
                    wave = np.zeros(SAMPLES_PER_FRAME, dtype=np.float32)
                    slot = _Slot(np.zeros(self._output_sr // self.tgt_fps, dtype=np.float32), None,
                                 self._generation, False)
                waves.append(wave)
                slots.append(slot)
            return np.concatenate(waves), slots

    def _motion_worker(self) -> None:
        while not self._stop_event.is_set():
            hop = self._next_hop()
            if hop is None:
                break
            audio, slots = hop
            self._in_flight.extend(slots)
            for motion in self.session.push(audio):
                slot = self._in_flight.popleft()
                with self._lock:
                    stale = slot.speech_id is not None and slot.generation != self._generation
                target = 0.0 if stale else 1.0
                self._mouth = min(1.0, max(0.0, self._mouth + np.clip(target - self._mouth, -_MOUTH_EASE, _MOUTH_EASE)))
                render = self.session.render(motion, self._mouth)
                self._put(self._rendered, (slot, render))
        self._put(self._rendered, None)

    def _composite_worker(self) -> None:
        while True:
            item = self._get(self._rendered)
            if item is None:
                break
            slot, render = item
            frame = cv2.cvtColor(self.portrait.compositor(render), cv2.COLOR_RGB2BGR)
            self._put(self._ready, (slot, frame))

    def _put(self, queue: Queue[_Item], item: _Item) -> None:
        while not self._stop_event.is_set():
            try:
                queue.put(item, timeout=0.05)
                return
            except Full:
                continue

    def _get(self, queue: Queue[_Item]) -> _Item | None:
        while not self._stop_event.is_set():
            try:
                return queue.get(timeout=0.05)
            except Empty:
                continue
        return None

    def _clock_worker(self) -> None:
        origin = time.monotonic()
        frame_index = 0
        while not self._stop_event.wait(max(0.0, origin + frame_index / self.tgt_fps - time.monotonic())):
            try:
                slot, frame = self._ready.get_nowait()
            except Empty:
                slot, frame = None, self._last_frame
                self.underruns += 1
            with self._wake:
                self._wake.notify_all()
                if slot is not None and slot.speech_id is not None and slot.generation != self._generation:
                    slot = _Slot(np.zeros_like(slot.original), None, self._generation, False)
                arrived = self._speech_arrived
                if slot is not None and arrived is not None and slot.speech_id == arrived[0]:
                    self._speech_arrived = None
                    logger.info("Ditto speech start {:.0f} ms after its first audio (underruns so far {})",
                                1000 * (time.monotonic() - arrived[1]), self.underruns)
            self._last_frame = frame
            callbacks = self.callbacks
            if callbacks is not None:
                if callbacks.on_video_frame is not None:
                    callbacks.on_video_frame(frame)
                if callbacks.on_audio_frame is not None:
                    audio = slot.original if slot is not None else np.zeros(
                        self._output_sr // self.tgt_fps, dtype=np.float32)
                    callbacks.on_audio_frame(audio)
                if slot is not None and slot.end_of_speech and callbacks.on_speech_end is not None:
                    callbacks.on_speech_end(slot.speech_id)
            frame_index += 1

    def _reset(self, interrupted: bool) -> None:
        with self._wake:
            self._interrupted = interrupted
            self._generation += 1
            self._discard_pending()
            self._speech.clear()
            self._wake.notify_all()

    def interrupt(self) -> None:
        self._reset(interrupted=True)

    def reset_session(self) -> None:
        self._reset(interrupted=False)

    def stop(self) -> None:
        self._stop_event.set()
        self.interrupt()
        for thread in self._threads:
            if thread.is_alive():
                thread.join(timeout=3)
