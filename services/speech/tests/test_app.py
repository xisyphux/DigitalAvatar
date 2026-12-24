from __future__ import annotations

import io
import struct
import threading
import time
import wave
from collections.abc import Iterator
from types import SimpleNamespace

import numpy as np
import pytest
from da_speech.app import create_app
from da_speech.audio import AudioError, read_voice_wav
from da_speech.engines import speech_budget_s
from fastapi.testclient import TestClient

AUTH = {"Authorization": "Bearer secret"}


def wav(seconds: float, rate: int = 24000, width: int = 2, channels: int = 1, amplitude: float = 0.3) -> bytes:
    t = np.arange(int(seconds * rate)) / rate
    mono = amplitude * np.sin(2 * np.pi * 220 * t)
    ints = (np.repeat(mono[:, None], channels, axis=1) * (2 ** (8 * width - 1) - 1)).astype(np.int64)
    raw = b"".join(int(v).to_bytes(width, "little", signed=True) for v in ints.flatten()) if width == 3 else \
        ints.astype("<i2" if width == 2 else "<i4").tobytes()
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(width)
        w.setframerate(rate)
        w.writeframes(raw)
    return out.getvalue()


class FakeAsr:
    name = "fake-asr"

    def __init__(self) -> None:
        self.heard: list[int] = []

    def transcribe(self, audio: np.ndarray) -> str:
        self.heard.append(len(audio))
        return f"{len(audio)} samples"


class FakeTts:
    name = "fake-tts"
    sample_rate = 24000

    def __init__(self, chunks: int = 3, delay_s: float = 0.0, fail_after: int | None = None) -> None:
        self.voices: dict[str, tuple[int, str]] = {}
        self.dropped: list[str] = []
        self.chunks, self.delay_s, self.fail_after = chunks, delay_s, fail_after
        self.produced = 0
        self.closed = threading.Event()

    def add_voice(self, voice_id: str, audio: np.ndarray, rate: int, text: str) -> None:
        self.voices[voice_id] = (rate, text)

    def drop_voice(self, voice_id: str) -> None:
        self.voices.pop(voice_id)
        self.dropped.append(voice_id)

    def stream(self, voice_id: str, text: str, language: str | None) -> Iterator[np.ndarray]:
        try:
            for i in range(self.chunks):
                time.sleep(self.delay_s)
                if i == self.fail_after:
                    raise RuntimeError("CUDA out of memory")
                self.produced += 1
                yield np.full(240, i, np.float32)
        finally:
            self.closed.set()


def client(asr: FakeAsr | None = None, tts: FakeTts | None = None, capacity: int = 16) -> TestClient:
    return TestClient(create_app("secret", asr=asr, tts=tts, voice_capacity=capacity))


def register(c: TestClient, sample: bytes, text: str = "你好，这是我的声音。") -> str:
    response = c.post("/v1/voices", params={"text": text}, content=sample, headers=AUTH)
    assert response.status_code == 200, response.text
    return str(response.json()["id"])


def test_every_endpoint_but_health_needs_the_token() -> None:
    c = client(FakeAsr(), FakeTts())
    assert c.get("/healthz").json() == {"ok": True, "asr": "fake-asr", "tts": "fake-tts"}
    assert c.post("/v1/asr", content=b"").status_code == 401
    assert c.post("/v1/asr", content=b"", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert c.post("/v1/voices", params={"text": "x"}, content=wav(5)).status_code == 401
    assert c.post("/v1/tts", json={"voice": "v", "text": "hi"}).status_code == 401


def test_asr_takes_float32_pcm() -> None:
    asr = FakeAsr()
    c = client(asr=asr)
    response = c.post("/v1/asr", content=np.zeros(16000, "<f4").tobytes(), headers=AUTH)
    assert response.json()["text"] == "16000 samples"
    assert c.post("/v1/asr", content=b"\0\0\0", headers=AUTH).status_code == 422
    assert c.post("/v1/asr", content=np.array([np.nan], "<f4").tobytes(), headers=AUTH).status_code == 422
    assert client(tts=FakeTts()).post("/v1/asr", content=b"", headers=AUTH).status_code == 404


def test_voice_registration_is_idempotent_and_evicts_least_recent() -> None:
    tts = FakeTts()
    c = client(tts=tts, capacity=2)
    first = register(c, wav(5))
    assert register(c, wav(5)) == first and len(tts.voices) == 1
    assert register(c, wav(5), "another transcript") != first  # the transcript is part of the voice
    assert c.head(f"/v1/voices/{first}", headers=AUTH).status_code == 200
    c.post("/v1/tts", json={"voice": first, "text": "hi"}, headers=AUTH)  # used: now the most recent
    third = register(c, wav(6))
    assert first in tts.voices and third in tts.voices and len(tts.dropped) == 1
    assert c.head(f"/v1/voices/{tts.dropped[0]}", headers=AUTH).status_code == 404


@pytest.mark.parametrize(("sample", "problem"), [
    (wav(2), "3-30 s"),
    (wav(31, rate=16000), "3-30 s"),
    (wav(5, rate=8000), "16 kHz"),
    (wav(5, amplitude=0.0), "silent"),
    (b"RIFF....WAVEfmt nonsense", "PCM WAV"),
])
def test_bad_samples_are_rejected(sample: bytes, problem: str) -> None:
    with pytest.raises(AudioError, match=problem):
        read_voice_wav(sample)
    c = client(tts=FakeTts())
    assert c.post("/v1/voices", params={"text": "hi"}, content=sample, headers=AUTH).status_code == 422


@pytest.mark.parametrize(("width", "channels"), [(2, 1), (3, 2), (4, 1)])
def test_sample_formats_become_mono_float(width: int, channels: int) -> None:
    audio, rate = read_voice_wav(wav(4, rate=48000, width=width, channels=channels))
    assert rate == 48000 and audio.shape == (4 * 48000,)
    assert 0.29 < float(np.max(np.abs(audio))) < 0.31


@pytest.mark.parametrize("extensible", [False, True])
def test_float_wav_samples_are_read(extensible: bool) -> None:
    samples = (0.3 * np.sin(np.arange(4 * 24000) / 10)).astype("<f4").tobytes()
    if extensible:  # WAVE_FORMAT_EXTENSIBLE with the IEEE float sub-format GUID
        fmt = struct.pack("<HHIIHHHHI", 0xFFFE, 1, 24000, 96000, 4, 32, 22, 32, 4) + struct.pack("<H", 3) + b"\0" * 14
    else:
        fmt = struct.pack("<HHIIHH", 3, 1, 24000, 96000, 4, 32)
    body = b"WAVE" + b"fmt " + struct.pack("<I", len(fmt)) + fmt + b"data" + struct.pack("<I", len(samples)) + samples
    audio, rate = read_voice_wav(b"RIFF" + struct.pack("<I", len(body)) + body)
    assert rate == 24000 and audio.shape == (4 * 24000,) and 0.29 < float(np.max(audio)) < 0.31


def test_tts_streams_float32_and_rejects_unknown_voices() -> None:
    c = client(tts=FakeTts())
    vid = register(c, wav(5))
    response = c.post("/v1/tts", json={"voice": vid, "text": "你好"}, headers=AUTH)
    assert response.headers["x-sample-rate"] == "24000"
    audio = np.frombuffer(response.content, "<f4")
    assert audio.shape == (720,) and audio[-1] == 2
    assert c.post("/v1/tts", json={"voice": "unknown", "text": "hi"}, headers=AUTH).status_code == 404
    assert c.post("/v1/tts", json={"voice": vid, "text": "hi", "language": "fr"}, headers=AUTH).status_code == 422


def test_a_dropped_tts_request_stops_synthesis() -> None:
    tts = FakeTts(chunks=200, delay_s=0.01)
    c = client(tts=tts)
    vid = register(c, wav(5))
    with c.stream("POST", "/v1/tts", json={"voice": vid, "text": "a long reply"}, headers=AUTH) as response:
        next(response.iter_bytes())
    assert tts.closed.wait(2)
    assert tts.produced < 200


def test_speech_budget_leaves_room_for_slow_speakers() -> None:
    # measured CosyVoice3 durations of these sentences: 3.0-4.9 s and 3.6-5.8 s
    assert speech_budget_s("Hello, I'm Haidong's digital assistant.") > 5.5
    assert speech_budget_s("我是席海东的数字人助理，有什么可以帮您？") > 8
    assert speech_budget_s("您好，") < 3


@pytest.mark.parametrize(("engine", "detail"), [
    (FakeTts(fail_after=0), "TTS_FAILED"),  # e.g. out of GPU memory: a status, not an empty 200 read as silence
    (FakeTts(chunks=0), "TTS_NO_AUDIO"),
])
def test_synthesis_that_produces_nothing_is_an_error(engine: FakeTts, detail: str) -> None:
    c = client(tts=engine)
    vid = register(c, wav(5))
    response = c.post("/v1/tts", json={"voice": vid, "text": "hi"}, headers=AUTH)
    assert response.status_code == 500 and response.json()["detail"] == detail


def test_a_failure_after_the_first_audio_ends_the_stream() -> None:
    c = client(tts=FakeTts(chunks=5, fail_after=2))
    vid = register(c, wav(5))
    response = c.post("/v1/tts", json={"voice": vid, "text": "hi"}, headers=AUTH)
    assert response.status_code == 200 and len(response.content) == 2 * 240 * 4


def test_abandoned_cosyvoice_requests_stop_decoding_and_free_their_state() -> None:
    from da_speech import engines

    model = SimpleNamespace(lock=threading.Lock(), tts_speech_token_dict={"done": [1], "cut": [1, 2]},
                            llm_end_dict={"done": True, "cut": False}, hift_cache_dict={"done": None, "cut": {}})

    def decoding() -> None:  # stands in for _llm_job: runs until its request is cancelled
        while "cut" not in engines._CANCELLED:
            time.sleep(0.001)
        model.llm_end_dict["cut"] = True

    thread = threading.Thread(target=decoding)
    thread.start()
    engines._abandon(model, {"cut"}, timeout_s=2)
    thread.join(1)
    assert not thread.is_alive()
    assert model.tts_speech_token_dict == {"done": [1]} and model.llm_end_dict == {"done": True}
    assert "cut" not in model.hift_cache_dict and not engines._CANCELLED
