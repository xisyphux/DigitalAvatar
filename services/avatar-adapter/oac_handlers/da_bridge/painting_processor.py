"""Use the existing OAC avatar callbacks with a CPU portrait and streaming TTS."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from queue import Empty, Queue

import numpy as np
from handlers.avatar.flashhead.flashhead_processor import FlashHeadProcessor, FlashHeadProcessorCallbacks

from da_bridge.painting_portrait import PaintingPortrait, WaveformMouth


@dataclass(frozen=True)
class _SpeechFrame:
    original: np.ndarray
    waveform: np.ndarray
    speech_id: str | None
    generation: int
    end_of_speech: bool


class PaintingProcessor(FlashHeadProcessor):
    """Pair original audio samples with local texture motion at the output frame rate."""

    def __init__(self, portrait: PaintingPortrait, *, fps: int, sample_rate: int,
                 output_audio_sample_rate: int) -> None:
        # The context needs the same playback methods as FlashHead. The CPU renderer has no model
        # latents, inference worker, or reference tensors.
        self.portrait = portrait
        self.callbacks: FlashHeadProcessorCallbacks | None = None
        self.tgt_fps = fps
        self.sample_rate = sample_rate
        self._output_sr = output_audio_sample_rate
        self._output_queue: Queue[_SpeechFrame] = Queue()
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._collector_thread: threading.Thread | None = None
        self._interrupted = False
        self._generation = 0
        self._waveform = WaveformMouth(sample_rate)
        self._speech_id: str | None = None
        self._frame_index = 0
        self._pending_audio = np.empty(0, dtype=np.float32)
        self._pending_original_audio = np.empty(0, dtype=np.float32)

    def start(self) -> None:
        if self._collector_thread is not None and self._collector_thread.is_alive():
            return
        self._stop_event.clear()
        self._collector_thread = threading.Thread(
            target=self._frame_collector_worker, name="Painting-FrameCollector", daemon=True,
        )
        self._collector_thread.start()

    def _discard_pending(self) -> None:
        self._pending_audio = np.empty(0, dtype=np.float32)
        self._pending_original_audio = np.empty(0, dtype=np.float32)
        self._frame_index = 0
        self._speech_id = None

    def _samples_per_frame(self, sample_rate: int, index: int) -> int:
        return (index + 1) * sample_rate // self.tgt_fps - index * sample_rate // self.tgt_fps

    def add_audio(self, audio_data_16k: np.ndarray, original_audio: np.ndarray,
                  speech_id: str | None, end_of_speech: bool) -> None:
        with self._lock:
            if self._interrupted or self._stop_event.is_set():
                return
            if self._speech_id != speech_id:
                self._discard_pending()
                self._speech_id = speech_id
            self._pending_audio = np.concatenate((self._pending_audio, np.asarray(audio_data_16k).reshape(-1)))
            self._pending_original_audio = np.concatenate((
                self._pending_original_audio, np.asarray(original_audio).reshape(-1),
            ))
            while True:
                samples = self._samples_per_frame(self._output_sr, self._frame_index)
                available = len(self._pending_original_audio)
                if available < samples and not end_of_speech:
                    break
                original = self._pending_original_audio[:samples]
                wave_samples = self._samples_per_frame(self.sample_rate, self._frame_index)
                waveform = self._pending_audio[:wave_samples]
                if available < samples:
                    original = np.pad(original, (0, samples - available))
                last = end_of_speech and available <= samples
                self._output_queue.put(_SpeechFrame(original, waveform, speech_id, self._generation, last))
                if last:
                    self._discard_pending()
                    break
                self._pending_original_audio = self._pending_original_audio[samples:]
                self._pending_audio = self._pending_audio[wave_samples:]
                self._frame_index += 1

    def _frame_collector_worker(self) -> None:
        origin = time.monotonic()
        frame_index = 0
        current_turn: tuple[int, str | None] | None = None
        neutral = np.zeros(3)
        while not self._stop_event.wait(max(0, origin + frame_index / self.tgt_fps - time.monotonic())):
            try:
                item = self._output_queue.get_nowait()
            except Empty:
                item = None
            if item is not None and item.generation != self._generation:
                item = None
            turn = (item.generation, item.speech_id) if item is not None else None
            if turn != current_turn:
                self._waveform.reset()
                current_turn = turn
            motion = self._waveform.update(item.waveform) if item is not None and item.waveform.size else neutral
            frame = self.portrait.render(motion, frame_index / self.tgt_fps)
            if item is not None and item.generation != self._generation:
                item = None
                frame = self.portrait.render(neutral, frame_index / self.tgt_fps)
            callbacks = self.callbacks
            if callbacks is not None:
                if callbacks.on_video_frame is not None:
                    callbacks.on_video_frame(frame)
                if callbacks.on_audio_frame is not None:
                    samples = self._samples_per_frame(self._output_sr, frame_index)
                    audio = item.original if item is not None else np.zeros(samples, dtype=np.float32)
                    callbacks.on_audio_frame(audio)
                if item is not None and item.end_of_speech:
                    current_turn = None
                    if callbacks.on_speech_end is not None:
                        callbacks.on_speech_end(item.speech_id)
            frame_index += 1

    def _reset(self, interrupted: bool) -> None:
        with self._lock:
            self._interrupted = interrupted
            self._generation += 1
            self._discard_pending()
            while True:
                try:
                    self._output_queue.get_nowait()
                except Empty:
                    break

    def interrupt(self) -> None:
        self._reset(interrupted=True)

    def reset_session(self) -> None:
        self._reset(interrupted=False)

    def stop(self) -> None:
        self._stop_event.set()
        self.interrupt()
        if self._collector_thread is not None and self._collector_thread.is_alive():
            self._collector_thread.join(timeout=3)
