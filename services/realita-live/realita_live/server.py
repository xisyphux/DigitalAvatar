"""TCP service: one live Realita session at a time, driven chunk by chunk by OAC's Realita processor.

Messages (see wire.py for framing):
  ping                         -> pong {ready, busy, error}
  hello                        -> hello {version, ready, fps, frames_per_chunk, max_pixels, motions}
  start {token, width, height, seed, max_seconds} + PNG -> ready {next_audio_samples, num_chunks, open_ms}
  chunk {index, motion?} + float32 16 kHz PCM    -> frames {index, first_frame, count, width, height,
                                                    next_audio_samples, motion, step_ms, ended} + RGB24 frames
                                                    (24 fps frames [first_frame, first_frame + count))
  stop                         -> stopped
Errors reply ``error {code, message}``; a failed start or chunk ends the session.
"""

from __future__ import annotations

import asyncio
import hmac
import logging
import math
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Protocol

import numpy as np

from realita_live import wire
from realita_live.library import Library, Motion

log = logging.getLogger("realita_live.server")

MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_SESSION_SECONDS = 1800


class EngineSession(Protocol):
    index: int
    num_chunks: int
    emitted_frames: int
    open_seconds: float

    def next_audio_samples(self) -> int: ...

    def step(self, samples: np.ndarray, motion: str | None) -> tuple[np.ndarray | None, dict[str, float]]: ...

    def close(self) -> None: ...


class Engine(Protocol):
    fps: int
    frames_per_chunk: int

    def open(self, image: bytes, *, width: int, height: int, seed: int, max_seconds: float, global_prompt: str,
             motion: str) -> EngineSession: ...


@dataclass
class _Cue:
    motion: Motion | None = None
    revert_at: int | None = None

    def text_for(self, index: int, request: Motion | None, base: str) -> str | None:
        """Motion text to switch to before generating chunk ``index``; None keeps the current one."""
        if request is not None:
            self.motion, self.revert_at = request, index + request.chunks
            return request.text
        if self.revert_at is not None and index >= self.revert_at:
            self.motion, self.revert_at = None, None
            return base
        return None


class _Session:
    def __init__(self, owner: object, engine_session: EngineSession) -> None:
        self.owner = owner
        self.engine = engine_session
        self.cue = _Cue()
        self.steps = 0
        self.step_ms_total = 0.0
        self.slow_steps = 0


class ProtocolError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class RealitaServer:
    def __init__(self, engine_factory: Callable[[], Engine], library: Library, *, max_pixels: int,
                 token: str = "", executor: ThreadPoolExecutor | None = None) -> None:
        self._factory = engine_factory
        self._token = token.encode()
        self._library = library
        self._max_pixels = max_pixels
        # All CUDA work runs on this one thread.
        self._executor = executor or ThreadPoolExecutor(max_workers=1, thread_name_prefix="realita-gpu")
        self._engine: Engine | None = None
        self._load_error: str | None = None
        self._session: _Session | None = None
        self._lock = asyncio.Lock()

    @property
    def ready(self) -> bool:
        return self._engine is not None

    async def load(self) -> None:
        loop = asyncio.get_running_loop()
        try:
            self._engine = await loop.run_in_executor(self._executor, self._factory)
        except Exception as exc:
            self._load_error = f"{type(exc).__name__}: {exc}"
            log.exception("Realita engine failed to load")
            raise
        log.info("Realita engine ready")

    async def _gpu(self, fn: Callable[..., Any], *args: Any) -> Any:
        return await asyncio.get_running_loop().run_in_executor(self._executor, fn, *args)

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        owner = object()
        try:
            while True:
                try:
                    header, payload = await wire.read_message(reader)
                except asyncio.IncompleteReadError:
                    return
                try:
                    reply, body = await self._dispatch(owner, header, payload)
                except ProtocolError as exc:
                    reply, body = {"type": "error", "code": exc.code, "message": str(exc)}, b""
                writer.write(wire.encode(reply, body))
                await writer.drain()
        except (wire.WireError, ConnectionError) as exc:
            log.warning("closing connection: %s", exc)
        finally:
            await self._end(owner)
            writer.close()

    async def _end(self, owner: object) -> None:
        async with self._lock:
            session = self._session
            if session is None or session.owner is not owner:
                return
            self._session = None
        await self._gpu(session.engine.close)
        mean = session.step_ms_total / session.steps if session.steps else 0.0
        log.info("session closed after %d chunks, mean step %.0f ms, %d over budget", session.steps, mean,
                 session.slow_steps)

    async def _dispatch(self, owner: object, header: dict[str, Any], payload: bytes) -> tuple[dict[str, Any], bytes]:
        kind = header["type"]
        if kind == "ping":
            return {"type": "pong", "ready": self.ready, "busy": self._session is not None,
                    "error": self._load_error}, b""
        if kind == "hello":
            engine = self._engine
            return {"type": "hello", "version": wire.PROTOCOL_VERSION, "ready": engine is not None,
                    "fps": engine.fps if engine else None,
                    "frames_per_chunk": engine.frames_per_chunk if engine else None,
                    "max_pixels": self._max_pixels, "motions": self._library.describe()}, b""
        if kind == "start":
            return await self._start(owner, header, payload)
        if kind == "chunk":
            return await self._chunk(owner, header, payload)
        if kind == "stop":
            await self._end(owner)
            return {"type": "stopped"}, b""
        raise ProtocolError("UNSUPPORTED", f"unknown message type {kind!r}")

    async def _start(self, owner: object, header: dict[str, Any], image: bytes) -> tuple[dict[str, Any], bytes]:
        token = header.get("token", "")
        if self._token and not (isinstance(token, str) and hmac.compare_digest(token.encode(), self._token)):
            raise ProtocolError("UNAUTHORIZED", "invalid service token")
        engine = self._engine
        if engine is None:
            raise ProtocolError("NOT_READY", self._load_error or "engine is loading")
        width, height, seed = header.get("width"), header.get("height"), header.get("seed", 42)
        max_seconds = header.get("max_seconds", 900)
        if not all(type(v) is int for v in (width, height, seed)) or not isinstance(max_seconds, int | float):
            raise ProtocolError("INVALID", "width, height and seed must be integers")
        assert isinstance(width, int) and isinstance(height, int) and isinstance(seed, int)
        if (width % 32 or height % 32 or not 256 <= width <= 1024 or not 256 <= height <= 1024
                or width * height > self._max_pixels):
            raise ProtocolError("INVALID", f"canvas must be multiples of 32, 256-1024 px, <= {self._max_pixels} px")
        if not 1 <= max_seconds <= MAX_SESSION_SECONDS or not 0 < len(image) <= MAX_IMAGE_BYTES:
            raise ProtocolError("INVALID", "invalid max_seconds or image size")
        if not image.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ProtocolError("INVALID", "reference image must be a PNG of exactly the canvas size")
        async with self._lock:
            if self._session is not None:
                raise ProtocolError("BUSY", "another session is active")
            # Reserve the GPU before the (slow) open so a second client sees BUSY.
            self._session = _Session(owner, _Pending())
        library = self._library
        try:
            session = await self._gpu(lambda: engine.open(
                image, width=width, height=height, seed=seed, max_seconds=float(max_seconds),
                global_prompt=library.global_prompt, motion=library.base))
        except Exception as exc:
            async with self._lock:
                self._session = None
            log.exception("session start failed")
            raise ProtocolError("START_FAILED", f"{type(exc).__name__}: {exc}") from exc
        async with self._lock:
            reserved = self._session
            if reserved is None or reserved.owner is not owner:
                await self._gpu(session.close)
                raise ProtocolError("CANCELLED", "session was released while starting")
            reserved.engine = session
        log.info("session started %dx%d in %.1f s, %d chunks", width, height, session.open_seconds,
                 session.num_chunks)
        return {"type": "ready", "fps": engine.fps, "frames_per_chunk": engine.frames_per_chunk,
                "next_audio_samples": session.next_audio_samples(), "num_chunks": session.num_chunks,
                "open_ms": round(1000 * session.open_seconds)}, b""

    async def _chunk(self, owner: object, header: dict[str, Any], payload: bytes) -> tuple[dict[str, Any], bytes]:
        state = self._session
        if state is None or state.owner is not owner or isinstance(state.engine, _Pending):
            raise ProtocolError("NO_SESSION", "start a session first")
        session = state.engine
        if header.get("index") != session.index:
            raise ProtocolError("OUT_OF_ORDER", f"expected chunk {session.index}")
        if session.index >= session.num_chunks:
            raise ProtocolError("ENDED", "session reached its maximum length")
        expected = session.next_audio_samples()
        if len(payload) != 4 * expected:
            raise ProtocolError("INVALID", f"chunk {session.index} needs {expected} float32 samples")
        samples = np.frombuffer(payload, dtype="<f4").astype(np.float32)
        if not np.isfinite(samples).all():
            raise ProtocolError("INVALID", "audio must be finite")
        motion_id = header.get("motion")
        request = None
        if motion_id is not None:
            request = self._library.motions.get(motion_id) if isinstance(motion_id, str) else None
            if request is None:
                raise ProtocolError("UNKNOWN_MOTION", f"unknown motion {motion_id!r}")
        index = session.index
        text = state.cue.text_for(index, request, self._library.base)
        start = time.perf_counter()
        try:
            frames, timing = await self._gpu(session.step, np.clip(samples, -1.0, 1.0), text)
        except Exception as exc:
            log.exception("chunk %d failed", index)
            await self._end(owner)
            raise ProtocolError("STEP_FAILED", f"{type(exc).__name__}: {exc}") from exc
        elapsed = 1000 * (time.perf_counter() - start)
        state.steps += 1
        state.step_ms_total += elapsed
        engine = self._engine
        budget_ms = 1000 * engine.frames_per_chunk / engine.fps if engine else math.inf
        if elapsed > budget_ms:
            state.slow_steps += 1
        if state.steps % 50 == 0:
            log.info("chunk %d: mean step %.0f ms over %d chunks, %d over the %.0f ms budget", index,
                     state.step_ms_total / state.steps, state.steps, state.slow_steps, budget_ms)
        ended = session.index >= session.num_chunks
        count = 0 if frames is None else int(frames.shape[0])
        height, width = (0, 0) if frames is None else (int(frames.shape[1]), int(frames.shape[2]))
        reply = {"type": "frames", "index": index, "first_frame": session.emitted_frames - count, "count": count,
                 "width": width, "height": height,
                 "next_audio_samples": None if ended else session.next_audio_samples(),
                 "motion": state.cue.motion.id if state.cue.motion else None,
                 "step_ms": round(elapsed, 1), "motion_ms": round(timing.get("motion_ms", 0.0), 1), "ended": ended}
        return reply, b"" if frames is None else np.ascontiguousarray(frames, dtype=np.uint8).tobytes()


class _Pending:
    """Placeholder session while the engine encodes the reference image."""

    index = 0
    num_chunks = 0
    emitted_frames = 0
    open_seconds = 0.0

    def next_audio_samples(self) -> int:
        return 0

    def step(self, samples: np.ndarray, motion: str | None) -> tuple[np.ndarray | None, dict[str, float]]:
        raise RuntimeError("session is starting")

    def close(self) -> None:
        pass
