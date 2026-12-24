"""Client for the speech service (services/speech): registers cloned voices and renders voice previews."""

from __future__ import annotations

import io
import sys
import wave
from array import array

import httpx

MAX_VOICE_SAMPLE_BYTES = 6 * 1024 * 1024
MAX_VOICE_TEXT_CHARS = 400


class SpeechServiceError(Exception):
    def __init__(self, code: str, status_code: int = 502) -> None:
        super().__init__(code)
        self.status_code = status_code


class SpeechServiceClient:
    def __init__(self, base_url: str, *, token: str, timeout_s: float = 30.0,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._client = httpx.AsyncClient(base_url=base_url.rstrip("/"), timeout=timeout_s, transport=transport,
                                         headers={"Authorization": f"Bearer {token}"})

    async def aclose(self) -> None:
        await self._client.aclose()

    async def add_voice(self, wav: bytes, text: str) -> str:
        """Registers a reference sample; returns its voice id. 422 for a sample the service rejects."""
        try:
            response = await self._client.post("/v1/voices", params={"text": text}, content=wav,
                                               headers={"Content-Type": "audio/wav"})
        except httpx.HTTPError as exc:
            raise SpeechServiceError("SPEECH_SERVICE_UNREACHABLE") from exc
        if response.status_code == 422:
            raise SpeechServiceError("INVALID_VOICE_SAMPLE", 422)
        if response.status_code == 404:
            raise SpeechServiceError("VOICE_CLONING_UNAVAILABLE", 404)
        if not response.is_success:
            raise SpeechServiceError("SPEECH_SERVICE_UNREACHABLE")
        return str(response.json()["id"])

    async def speak(self, voice: str, text: str) -> bytes:
        """``text`` in a registered voice, as a 16-bit WAV file."""
        try:
            response = await self._client.post("/v1/tts", json={"voice": voice, "text": text})
        except httpx.HTTPError as exc:
            raise SpeechServiceError("SPEECH_SERVICE_UNREACHABLE") from exc
        if not response.is_success or len(response.content) < 4:
            raise SpeechServiceError("SPEECH_SERVICE_UNREACHABLE")
        rate = int(response.headers.get("X-Sample-Rate", "24000"))
        samples = array("f", response.content[: len(response.content) // 4 * 4])
        if sys.byteorder == "big":
            samples.byteswap()
        pcm = array("h", (int(max(-1.0, min(1.0, x)) * 32767) for x in samples))
        if sys.byteorder == "big":
            pcm.byteswap()
        out = io.BytesIO()
        with wave.open(out, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(pcm.tobytes())
        return out.getvalue()
