"""HTTP API of the speech service (loopback only; OAC and the orchestrator call it with a shared token).

    GET  /healthz                         engine names, no auth
    POST /v1/asr                          body: mono float32 LE PCM at 16 kHz -> {"text", "ms"}
    POST /v1/voices?text=<transcript>     body: reference WAV (3-30 s) -> {"id"}; idempotent, cached in memory (LRU)
    HEAD /v1/voices/{id}                  200 while the voice is cached, else 404
    POST /v1/tts {"voice","text","language"?}
                                          -> streamed mono float32 LE PCM, rate in X-Sample-Rate; 404 unknown voice

Voices live only in memory: clients send their sample with every session (it stays on the client), so a restart
or an eviction just means the next session registers it again.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import threading
import time
from collections import OrderedDict
from collections.abc import AsyncIterator
from typing import Any

import numpy as np
from fastapi import FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from .audio import AudioError, pcm_f32, read_voice_wav
from .engines import AsrEngine, TtsEngine

logger = logging.getLogger("da_speech")
MAX_ASR_S = 60
MAX_TEXT_CHARS = 600
MAX_TRANSCRIPT_CHARS = 400


class TtsRequest(BaseModel):
    voice: str = Field(min_length=1, max_length=64)
    text: str = Field(min_length=1, max_length=MAX_TEXT_CHARS)
    language: str | None = Field(default=None, pattern=r"^(zh|en)$")


def voice_id(wav: bytes, text: str) -> str:
    return hashlib.sha256(wav + b"\0" + text.encode()).hexdigest()[:32]


class Voices:
    """Registered voice ids, least recently used first; evicted ones are dropped from the engine."""

    def __init__(self, engine: TtsEngine, capacity: int) -> None:
        self.engine, self.capacity = engine, capacity
        self._ids: OrderedDict[str, None] = OrderedDict()

    def __contains__(self, vid: str) -> bool:
        return vid in self._ids

    def touch(self, vid: str) -> None:
        self._ids.move_to_end(vid)

    def add(self, vid: str, audio: np.ndarray, rate: int, text: str) -> None:
        self.engine.add_voice(vid, audio, rate, text)
        self._ids[vid] = None
        while len(self._ids) > self.capacity:
            old, _ = self._ids.popitem(last=False)
            self.engine.drop_voice(old)


def create_app(token: str, asr: AsrEngine | None = None, tts: TtsEngine | None = None,
               voice_capacity: int = 16) -> FastAPI:
    if not token:
        raise ValueError("a token is required")
    app = FastAPI(title="DigitalAvatar speech", docs_url=None, redoc_url=None, openapi_url=None)
    asr_lock, tts_lock = threading.Lock(), threading.Lock()
    voices = Voices(tts, voice_capacity) if tts is not None else None
    expected = f"Bearer {token}".encode()

    def authorize(authorization: str | None) -> None:
        if not hmac.compare_digest((authorization or "").encode(), expected):
            raise HTTPException(status_code=401, detail="UNAUTHORIZED")

    @app.get("/healthz")
    async def healthz() -> dict[str, Any]:
        return {"ok": True, "asr": getattr(asr, "name", None), "tts": getattr(tts, "name", None)}

    @app.post("/v1/asr")
    async def transcribe(request: Request, authorization: str | None = Header(default=None)) -> dict[str, Any]:
        authorize(authorization)
        if asr is None:
            raise HTTPException(status_code=404, detail="ASR_DISABLED")
        body = await request.body()
        if len(body) > MAX_ASR_S * 16000 * 4:
            raise HTTPException(status_code=413, detail="AUDIO_TOO_LONG")
        try:
            audio = pcm_f32(body)
        except AudioError as exc:
            raise HTTPException(status_code=422, detail="INVALID_AUDIO") from exc

        def run() -> tuple[str, float]:
            with asr_lock:
                started = time.perf_counter()
                text = asr.transcribe(audio) if audio.size else ""
                return text, (time.perf_counter() - started) * 1000

        text, ms = await asyncio.to_thread(run)
        return {"text": text, "ms": round(ms, 1)}

    def require_tts() -> tuple[TtsEngine, Voices]:
        if tts is None or voices is None:
            raise HTTPException(status_code=404, detail="TTS_DISABLED")
        return tts, voices

    @app.post("/v1/voices")
    async def add_voice(request: Request, text: str, authorization: str | None = Header(default=None)
                        ) -> dict[str, str]:
        authorize(authorization)
        _, registry = require_tts()
        text = text.strip()
        if not 0 < len(text) <= MAX_TRANSCRIPT_CHARS:
            raise HTTPException(status_code=422, detail="INVALID_VOICE_TEXT")
        body = await request.body()
        try:
            audio, rate = read_voice_wav(body)
        except AudioError as exc:
            raise HTTPException(status_code=422, detail=f"INVALID_VOICE_SAMPLE: {exc}") from exc
        vid = voice_id(body, text)

        def register() -> None:
            with tts_lock:
                if vid in registry:
                    registry.touch(vid)
                    return
                started = time.perf_counter()
                registry.add(vid, audio, rate, text)
                logger.info(f"voice {vid}: registered {len(audio) / rate:.1f} s sample in "
                            f"{(time.perf_counter() - started) * 1000:.0f} ms")

        await asyncio.to_thread(register)
        return {"id": vid}

    @app.head("/v1/voices/{vid}")
    async def has_voice(vid: str, authorization: str | None = Header(default=None)) -> Response:
        authorize(authorization)
        _, registry = require_tts()
        return Response(status_code=200 if vid in registry else 404)

    @app.post("/v1/tts")
    async def synthesize(body: TtsRequest, authorization: str | None = Header(default=None)) -> StreamingResponse:
        authorize(authorization)
        engine, registry = require_tts()
        if body.voice not in registry:
            raise HTTPException(status_code=404, detail="VOICE_NOT_FOUND")
        registry.touch(body.voice)
        return StreamingResponse(_stream(engine, tts_lock, body), media_type="application/octet-stream",
                                 headers={"X-Sample-Rate": str(engine.sample_rate)})

    return app


async def _stream(engine: TtsEngine, lock: threading.Lock, request: TtsRequest) -> AsyncIterator[bytes]:
    """Synthesizes on a worker thread; a client that goes away (an interrupted reply) stops it at the next chunk."""
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[bytes | BaseException | None] = asyncio.Queue()
    stop = threading.Event()

    def produce() -> None:
        with lock:
            started = time.perf_counter()
            first: float | None = None
            samples = 0
            chunks = engine.stream(request.voice, request.text, request.language)
            try:
                for chunk in chunks:
                    if stop.is_set():
                        break
                    first = first if first is not None else time.perf_counter() - started
                    samples += len(chunk)
                    loop.call_soon_threadsafe(queue.put_nowait, np.asarray(chunk, "<f4").tobytes())
            except Exception as exc:
                loop.call_soon_threadsafe(queue.put_nowait, exc)
            finally:
                close = getattr(chunks, "close", None)
                if close is not None:
                    close()
                loop.call_soon_threadsafe(queue.put_nowait, None)
            logger.info(f"tts {len(request.text)} chars: first audio {(first or 0) * 1000:.0f} ms, "
                        f"{samples / engine.sample_rate:.1f} s in {(time.perf_counter() - started) * 1000:.0f} ms"
                        + (" (stopped)" if stop.is_set() else ""))

    loop.run_in_executor(None, produce)
    try:
        while True:
            item = await queue.get()
            if item is None:
                break
            if isinstance(item, BaseException):
                logger.error("tts failed", exc_info=item)
                break
            yield item
    finally:
        stop.set()  # the worker ends at its next chunk and releases the engine
