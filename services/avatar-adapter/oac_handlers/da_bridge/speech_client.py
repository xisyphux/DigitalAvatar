"""Client for the DigitalAvatar speech service (services/speech): remote ASR and cloned-voice TTS.

Stdlib only, so it runs in OAC's environment without new packages. The service listens on loopback and expects
the internal key OAC already holds (``DA_INTERNAL_LLM_KEY``).
"""

from __future__ import annotations

import http.client
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable, Optional

import numpy as np

# Streamed TTS audio is handed on in pieces of at least this many bytes (0.1 s of 24 kHz float32).
_PIECE_BYTES = 2400 * 4


class SpeechServiceError(RuntimeError):
    pass


class VoiceNotFound(SpeechServiceError):
    pass


class SpeechClient:
    def __init__(self, url: str, token: str, timeout_s: float = 4.0) -> None:
        self.url = url.rstrip("/")
        self.timeout_s = timeout_s
        self._headers = {"Authorization": f"Bearer {token}"}

    @classmethod
    def from_config(cls, url: str, token_env: str, timeout_s: float) -> Optional["SpeechClient"]:
        token = os.environ.get(token_env, "")
        if not url or not token:
            return None
        return cls(url, token, timeout_s)

    def _open(self, path: str, body: bytes, content_type: str, timeout_s: Optional[float] = None):
        request = urllib.request.Request(self.url + path, data=body, method="POST",
                                         headers={**self._headers, "Content-Type": content_type})
        try:
            return urllib.request.urlopen(request, timeout=timeout_s or self.timeout_s)
        except urllib.error.HTTPError as exc:
            if exc.code == 404 and path == "/v1/tts":
                raise VoiceNotFound(exc.read().decode(errors="replace")) from exc
            raise SpeechServiceError(f"HTTP {exc.code} from {path}") from exc
        except (urllib.error.URLError, OSError) as exc:
            raise SpeechServiceError(f"{path}: {exc}") from exc

    def transcribe(self, audio: np.ndarray) -> str:
        """16 kHz mono float32 in, text out."""
        with self._open("/v1/asr", np.asarray(audio, "<f4").tobytes(), "application/octet-stream") as response:
            return str(json.loads(response.read())["text"]).strip()

    def synthesize(self, voice: str, text: str, emit: Callable[[np.ndarray, int], None],
                   language: Optional[str] = None, cancelled: Optional[Callable[[], bool]] = None) -> None:
        """Streams the voice speaking ``text`` to ``emit(float32 piece, sample rate)``.

        Raises ``SpeechServiceError`` when the service fails or sends no audio. Once ``cancelled()`` is true it stops
        and closes the connection, which also stops the service's synthesis.
        """
        body = json.dumps({"voice": voice, "text": text, "language": language}).encode()
        received = 0
        with self._open("/v1/tts", body, "application/json", timeout_s=max(self.timeout_s, 30.0)) as response:
            rate = int(response.headers.get("X-Sample-Rate", "24000"))
            pending = b""
            while True:
                if cancelled is not None and cancelled():
                    return
                try:
                    data = response.read1(_PIECE_BYTES) if hasattr(response, "read1") else response.read(_PIECE_BYTES)
                except (OSError, http.client.HTTPException) as exc:
                    raise SpeechServiceError(f"/v1/tts: {exc!r}") from exc
                received += len(data)
                if data:
                    pending += data
                if pending and (not data or len(pending) >= _PIECE_BYTES):
                    usable = len(pending) // 4 * 4
                    emit(np.frombuffer(pending[:usable], "<f4").copy(), rate)
                    pending = pending[usable:]
                if not data:
                    if received < 4:
                        raise SpeechServiceError("/v1/tts: no audio")
                    return

    def add_voice(self, wav: bytes, text: str) -> str:
        query = urllib.parse.urlencode({"text": text})
        with self._open(f"/v1/voices?{query}", wav, "audio/wav", timeout_s=max(self.timeout_s, 30.0)) as response:
            return str(json.loads(response.read())["id"])
