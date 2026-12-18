"""Stream SenseNova-Realita frames through the FlashHead context callbacks at 25 fps.

The Realita service renders 17-frame chunks at 24 fps from 16 kHz audio and returns each chunk's frames one chunk
later (its VAE needs two latents of the next chunk). This processor

* assembles each chunk's audio from queued TTS speech, or silence while idle, and paces idle chunks so that only
  about one chunk of video waits ahead of playback;
* maps the 24 fps frames onto the 25 fps WebRTC clock (one repeated frame per second) and pairs every output frame
  with 40 ms of the original TTS audio at the same timeline position, so the generated lips stay in sync;
* shows the still canvas while the service encodes the photo, and keeps the conversation audible over the still
  picture when the service is unavailable or the session reaches its maximum length;
* on interrupt mutes the cancelled reply at once and holds the last frame rather than showing silent lip movement;
* applies a requested preset motion from the next chunk it sends.
"""

from __future__ import annotations

import math
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from queue import Empty, Queue
from typing import Any

import numpy as np
from handlers.avatar.flashhead.flashhead_processor import FlashHeadProcessor, FlashHeadProcessorCallbacks
from loguru import logger

from da_bridge.realita_client import RealitaClient, RealitaServiceError
from da_bridge.realita_portrait import RealitaPortrait

MODEL_RATE = 16000
SOURCE_FPS = 24
# Audio per chunk while the photo is being encoded or the service is unavailable (still frames).
_STATIC_CHUNK_SAMPLES = MODEL_RATE * 17 // 24
# Idle pacing: render the next silent chunk once fewer output frames than this wait for playback.
_IDLE_AHEAD_FRAMES = 22
# Upper bound on queued output frames, e.g. while a long reply renders faster than real time.
_MAX_AHEAD_FRAMES = 25 * 4
# Streamed TTS audio arrives faster than real time; wait this long for a full chunk before padding with silence.
_SPEECH_WAIT_S = 0.25
# When a reply starts, silent idle frames queued before it are skipped (the reply starts sooner), keeping the
# first few for continuity and enough frames overall to cover the next chunk's render time plus this margin.
_IDLE_KEEP = 3
_REFILL_MARGIN_S = 0.2
# The service may still be loading (minutes) or closing a previous peer of the same call (seconds).
_OPEN_RETRY_S = 600.0
_OPEN_RETRY_INTERVAL_S = 3.0
_SERVICE_ERRORS = (OSError, ConnectionError, RealitaServiceError, ValueError, KeyError, TypeError)


@dataclass
class _Segment:
    """One TTS reply's audio, consumed chunk by chunk."""

    speech_id: str | None
    generation: int
    model: np.ndarray = field(default_factory=lambda: np.empty(0, np.float32))
    playback: np.ndarray = field(default_factory=lambda: np.empty(0, np.float32))
    ended: bool = False
    updated: float = field(default_factory=time.monotonic)


@dataclass(frozen=True)
class _Span:
    """Output-rate audio for one chunk: timeline samples [start, start + len(audio))."""

    start: int
    audio: np.ndarray
    speech_id: str | None
    generation: int

    @property
    def end(self) -> int:
        return self.start + len(self.audio)


@dataclass(frozen=True)
class _Frame:
    image: np.ndarray
    audio: np.ndarray
    speech_id: str | None
    generation: int
    # Set on the frame that plays the last sample of this reply.
    ended: tuple[str | None, int] | None


class RealitaProcessor(FlashHeadProcessor):
    def __init__(self, portrait: RealitaPortrait, *, connect: Callable[[], RealitaClient], fps: int,
                 sample_rate: int, output_audio_sample_rate: int, seed: int = 42, max_seconds: float = 900.0) -> None:
        if fps != 25 or sample_rate != MODEL_RATE:
            raise ValueError("the Realita processor streams 16 kHz audio at 25 fps")
        self.portrait = portrait
        self.callbacks: FlashHeadProcessorCallbacks | None = None
        self.tgt_fps = fps
        self.sample_rate = sample_rate
        self._output_sr = output_audio_sample_rate
        # Live audio starts on an instant that is a whole number of 24 fps frames and of both sample clocks.
        self._align_hz = math.gcd(math.gcd(SOURCE_FPS, MODEL_RATE), output_audio_sample_rate)
        self._connect = connect
        self._seed = seed
        self._max_seconds = max_seconds
        self._lock = threading.Lock()
        self._wake = threading.Condition(self._lock)
        self._stop_event = threading.Event()
        self._interrupted = False
        self._generation = 0
        self._segments: deque[_Segment] = deque()
        self._spans: deque[_Span] = deque()
        self._ends: deque[tuple[int, str | None, int]] = deque()
        self._ready: Queue[_Frame] = Queue()
        self._pending_motion: str | None = None
        self._threads: list[threading.Thread] = []
        self._model_cursor = 0  # 16 kHz samples assigned to chunks
        self._next_output = 0  # next 25 fps frame to queue
        self._queued_speech: str | None = None  # reply of the last queued frame
        self._live_origin = 0  # 24 fps timeline index of live frame 0
        self._static = portrait.still_bgr
        self._last_image = self._static
        self.live = False
        self.motion: str | None = None
        self.underruns = 0
        self.step_ms: deque[float] = deque(maxlen=50)
        self._speech_arrived: tuple[str | None, float] | None = None

    # ------------------------------------------------------------------ lifecycle

    def start(self) -> None:
        if any(thread.is_alive() for thread in self._threads):
            return
        self._stop_event.clear()
        self._threads = [
            threading.Thread(target=self._guard(self._render_worker), name="Realita-Render", daemon=True),
            threading.Thread(target=self._guard(self._clock_worker), name="Realita-Clock", daemon=True),
        ]
        for thread in self._threads:
            thread.start()

    def _guard(self, target: Callable[[], None]) -> Callable[[], None]:
        def run() -> None:
            try:
                target()
            except Exception:
                logger.exception("Realita worker {} stopped", threading.current_thread().name)
                self._stop_event.set()
        return run

    def stop(self) -> None:
        self._stop_event.set()
        self.interrupt()
        for thread in self._threads:
            if thread.is_alive():
                thread.join(timeout=5)

    # ------------------------------------------------------------------ inputs

    def add_audio(self, audio_data_16k: np.ndarray, original_audio: np.ndarray,
                  speech_id: str | None, end_of_speech: bool) -> None:
        model = np.asarray(audio_data_16k, dtype=np.float32).reshape(-1)
        playback = np.asarray(original_audio, dtype=np.float32).reshape(-1)
        with self._wake:
            if self._interrupted or self._stop_event.is_set():
                return
            current = self._segments[-1] if self._segments else None
            if (current is None or current.speech_id != speech_id or current.ended
                    or current.generation != self._generation):
                current = _Segment(speech_id, self._generation)
                self._segments.append(current)
                self._speech_arrived = (speech_id, time.monotonic())
            current.model = np.concatenate((current.model, model))
            current.playback = np.concatenate((current.playback, playback))
            current.ended = current.ended or end_of_speech
            current.updated = time.monotonic()
            self._wake.notify_all()

    def request_motion(self, motion: str) -> None:
        """Apply a preset motion (validated by the caller) from the next chunk sent to the service."""
        with self._wake:
            self._pending_motion = motion
            self._wake.notify_all()

    def _reset(self, interrupted: bool) -> None:
        with self._wake:
            self._interrupted = interrupted
            self._generation += 1
            self._segments.clear()
            self._wake.notify_all()

    def interrupt(self) -> None:
        self._reset(interrupted=True)

    def reset_session(self) -> None:
        self._reset(interrupted=False)

    # ------------------------------------------------------------------ timeline (callers hold self._wake)

    def _playback_at(self, model_samples: int) -> int:
        return model_samples * self._output_sr // MODEL_RATE

    def _output_bounds(self, frame: int) -> tuple[int, int]:
        return frame * self._output_sr // self.tgt_fps, (frame + 1) * self._output_sr // self.tgt_fps

    def _wait_for_chunk(self, model_samples: int) -> bool:
        """Block until the next chunk should be assembled; False when stopping."""
        while not self._stop_event.is_set():
            while self._segments and self._segments[0].generation != self._generation:
                self._segments.popleft()
            ahead = self._ready.qsize()
            segment = self._segments[0] if self._segments else None
            if segment is None:
                if ahead < _IDLE_AHEAD_FRAMES:
                    return True
            elif ahead < _MAX_AHEAD_FRAMES and (
                    len(segment.model) >= model_samples or segment.ended
                    or time.monotonic() - segment.updated >= _SPEECH_WAIT_S or ahead < _IDLE_AHEAD_FRAMES // 2):
                return True
            self._wake.wait(0.02)
        return False

    def _take_chunk(self, model_samples: int, *, live: bool) -> tuple[np.ndarray, str | None] | None:
        """Next chunk's 16 kHz audio (speech or silence) and the motion to apply with it."""
        with self._wake:
            if not self._wait_for_chunk(model_samples):
                return None
            start = self._playback_at(self._model_cursor)
            self._model_cursor += model_samples
            playback = np.zeros(self._playback_at(self._model_cursor) - start, np.float32)
            model = np.zeros(model_samples, np.float32)
            speech_id, generation = None, self._generation
            segment = self._segments[0] if self._segments else None
            if segment is not None:
                used_model = min(model_samples, len(segment.model))
                used_playback = min(len(playback), len(segment.playback))
                model[:used_model] = segment.model[:used_model]
                playback[:used_playback] = segment.playback[:used_playback]
                segment.model = segment.model[used_model:]
                segment.playback = segment.playback[used_playback:]
                speech_id, generation = segment.speech_id, segment.generation
                if segment.ended and not len(segment.model):
                    # The reply's tail fits in this chunk; any rounding remainder of the other stream is dropped.
                    self._ends.append((start + used_playback, segment.speech_id, segment.generation))
                    self._segments.popleft()
            self._spans.append(_Span(start, playback, speech_id, generation))
            motion = None
            if live:
                motion, self._pending_motion = self._pending_motion, None
            return model, motion

    def _audio_between(self, start: int, stop: int) -> tuple[np.ndarray, _Span | None]:
        """Output-rate audio [start, stop) and the span it belongs to (a reply's span wins at a boundary)."""
        out = np.zeros(stop - start, np.float32)
        owner = None
        for span in self._spans:
            if span.end <= start or span.start >= stop:
                continue
            if owner is None or (owner.speech_id is None and span.speech_id is not None):
                owner = span
            lo, hi = max(start, span.start), min(stop, span.end)
            out[lo - start:hi - start] = span.audio[lo - span.start:hi - span.start]
        return out, owner

    def _drop_idle_ahead(self) -> None:
        """A reply's first frames are queued: skip silent idle frames before them, but keep enough queued
        frames to play until the next rendered chunk arrives."""
        steps = list(self.step_ms)
        step_s = (sum(steps) / len(steps) if steps else 650.0) / 1000
        needed = int((step_s + _REFILL_MARGIN_S) * self.tgt_fps) + 1
        items: list[_Frame] = []
        while True:
            try:
                items.append(self._ready.get_nowait())
            except Empty:
                break
        excess = len(items) - needed
        for position, item in enumerate(items):
            idle = item.speech_id is None and item.ended is None and not item.audio.any()
            if excess > 0 and idle and position >= _IDLE_KEEP:
                excess -= 1
                continue
            self._ready.put_nowait(item)

    def _emit(self, source_end: int, frames: np.ndarray | None = None, first_source: int = 0) -> None:
        """Queue 25 fps frames whose 24 fps timeline frame is before ``source_end``.

        ``frames`` are BGR images for timeline frames [first_source, first_source + len(frames)); without them the
        still canvas is shown.
        """
        with self._wake:
            playback_end = self._spans[-1].end if self._spans else 0
            reply_started = False
            while True:
                k = self._next_output
                source = k * SOURCE_FPS // self.tgt_fps
                lo, hi = self._output_bounds(k)
                if source >= source_end or hi > playback_end:
                    break
                image = self._static
                if frames is not None and first_source <= source < first_source + len(frames):
                    image = frames[source - first_source]
                audio, span = self._audio_between(lo, hi)
                if span is not None and span.speech_id is not None and self._queued_speech != span.speech_id:
                    reply_started = True
                self._queued_speech = span.speech_id if span is not None else None
                ended = None
                while self._ends and self._ends[0][0] <= hi:
                    _, speech_id, generation = self._ends.popleft()
                    ended = (speech_id, generation)
                self._ready.put(_Frame(image, audio, span.speech_id if span else None,
                                       span.generation if span else self._generation, ended))
                self._next_output += 1
            if reply_started:
                self._drop_idle_ahead()
            consumed = self._output_bounds(self._next_output)[0]
            while self._spans and self._spans[0].end <= consumed:
                self._spans.popleft()

    def _timeline_source_end(self) -> int:
        """24 fps frames covered by the audio assigned so far."""
        return self._model_cursor * SOURCE_FPS // MODEL_RATE

    def _align_for_live(self) -> None:
        """Pad the still timeline with silence up to an instant shared by every clock; live frame 0 starts there."""
        with self._wake:
            unit = MODEL_RATE // self._align_hz
            aligned = -(-self._model_cursor // unit) * unit
            if aligned > self._model_cursor:
                start = self._playback_at(self._model_cursor)
                self._spans.append(_Span(start, np.zeros(self._playback_at(aligned) - start, np.float32), None,
                                         self._generation))
                self._model_cursor = aligned
            self._live_origin = self._timeline_source_end()
        self._emit(self._live_origin)

    # ------------------------------------------------------------------ workers

    def _static_chunk(self) -> bool:
        if self._take_chunk(_STATIC_CHUNK_SAMPLES, live=False) is None:
            return False
        self._emit(self._timeline_source_end())
        return True

    def _speech_pending(self) -> bool:
        with self._lock:
            return any(segment.generation == self._generation for segment in self._segments)

    def _open_service(self) -> tuple[RealitaClient, dict[str, Any]] | None:
        """Connect and encode the photo on a helper thread; serve still frames (and any speech) meanwhile.

        A service that is still loading, or still closing this call's previous peer, is retried.
        """
        result: dict[str, Any] = {}

        def opener() -> None:
            deadline = time.monotonic() + _OPEN_RETRY_S
            while not self._stop_event.is_set():
                client = None
                try:
                    client = self._connect()
                    result["ready"] = client.start(self.portrait.png, width=self.portrait.width,
                                                   height=self.portrait.height, seed=self._seed,
                                                   max_seconds=self._max_seconds)
                    result["client"] = client
                    return
                except Exception as exc:
                    if client is not None:
                        client.close()
                    result["error"] = exc
                    retry = isinstance(exc, OSError) or (
                        isinstance(exc, RealitaServiceError) and exc.code in ("NOT_READY", "BUSY"))
                    if not retry or time.monotonic() > deadline:
                        return
                self._stop_event.wait(_OPEN_RETRY_INTERVAL_S)

        started = time.monotonic()
        thread = threading.Thread(target=opener, name="Realita-Open", daemon=True)
        thread.start()
        # Switch to live frames only between replies: the first live frames arrive one chunk late.
        while (thread.is_alive() or self._speech_pending()) and not self._stop_event.is_set():
            if not self._static_chunk():
                break
        thread.join(None if not self._stop_event.is_set() else 0.1)
        client = result.get("client")
        if self._stop_event.is_set() or client is None:
            if client is not None:
                client.close()
            elif not self._stop_event.is_set():
                logger.warning("Realita service unavailable ({}); serving the still photo", result.get("error"))
            return None
        logger.info("Realita session live after {:.1f} s (photo encode {} ms)", time.monotonic() - started,
                    result["ready"].get("open_ms"))
        return client, result["ready"]

    def _render_worker(self) -> None:
        opened = self._open_service()
        client, need, index = None, 0, 0
        if opened is not None:
            client, ready = opened
            self._align_for_live()
            self.live = True
            need = int(ready["next_audio_samples"])
        while not self._stop_event.is_set():
            if client is None:
                if not self._static_chunk():
                    break
                continue
            taken = self._take_chunk(need, live=True)
            if taken is None:
                break
            samples, motion = taken
            try:
                reply, frames = client.chunk(index, samples, motion)
                need = int(reply["next_audio_samples"]) if not reply.get("ended") else 0
                first = self._live_origin + int(reply["first_frame"])
            except _SERVICE_ERRORS as exc:
                logger.warning("Realita service failed at chunk {} ({}); continuing with the still photo", index, exc)
                client.close()
                client, self.live = None, False
                self._emit(self._timeline_source_end())
                continue
            index += 1
            self.step_ms.append(float(reply.get("step_ms", 0.0)))
            self.motion = reply.get("motion")
            if frames is not None:
                bgr = np.ascontiguousarray(frames[..., ::-1])
                self._emit(first + len(bgr), bgr, first)
            if index % 100 == 0:
                logger.info("Realita chunk {}: mean step {:.0f} ms, playback underruns {}", index,
                            sum(self.step_ms) / len(self.step_ms), self.underruns)
            if reply.get("ended"):
                logger.info("Realita session reached its maximum length; continuing with the still photo")
                client.close()
                client, self.live = None, False
                self._emit(self._timeline_source_end())
        if client is not None:
            client.close()

    def _clock_worker(self) -> None:
        origin = time.monotonic()
        frame_index = 0
        silence = np.zeros(self._output_sr // self.tgt_fps, dtype=np.float32)
        while not self._stop_event.wait(max(0.0, origin + frame_index / self.tgt_fps - time.monotonic())):
            with self._wake:
                # Under the lock: _drop_idle_ahead drains and refills the queue in order.
                try:
                    item: _Frame | None = self._ready.get_nowait()
                except Empty:
                    item = None
                    self.underruns += 1
                self._wake.notify_all()
                generation = self._generation
                fresh = item is not None and (item.speech_id is None or item.generation == generation)
                arrived = self._speech_arrived
                if fresh and item is not None and arrived is not None and item.speech_id == arrived[0]:
                    self._speech_arrived = None
                    logger.info("Realita speech start {:.0f} ms after its first audio (underruns so far {})",
                                1000 * (time.monotonic() - arrived[1]), self.underruns)
            if fresh and item is not None:
                self._last_image = item.image
            callbacks = self.callbacks
            if callbacks is not None:
                if callbacks.on_video_frame is not None:
                    callbacks.on_video_frame(self._last_image)
                if callbacks.on_audio_frame is not None:
                    callbacks.on_audio_frame(item.audio if fresh and item is not None else silence)
                if (item is not None and item.ended is not None and item.ended[1] == generation
                        and callbacks.on_speech_end is not None):
                    callbacks.on_speech_end(item.ended[0])
            frame_index += 1
