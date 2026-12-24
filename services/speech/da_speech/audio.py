"""Audio helpers for the speech service: request PCM, reference WAV validation and resampling."""

from __future__ import annotations

import io
import struct
import wave

import numpy as np

ASR_RATE = 16000
MIN_VOICE_S = 3.0
MAX_VOICE_S = 30.0
MAX_VOICE_BYTES = 6 * 1024 * 1024


class AudioError(ValueError):
    pass


def pcm_f32(body: bytes) -> np.ndarray:
    """Mono float32 little-endian PCM, as the OAC handlers send it."""
    if len(body) % 4:
        raise AudioError("body must be float32 samples")
    audio = np.frombuffer(body, "<f4")
    if not np.all(np.isfinite(audio)):
        raise AudioError("non-finite samples")
    return audio


_PCM, _FLOAT, _EXTENSIBLE = 1, 3, 0xFFFE


def _wav_samples(data: bytes) -> tuple[np.ndarray, int, int]:
    """Samples (frames x channels, float32), rate and channel count of a PCM or IEEE-float RIFF/WAVE file."""
    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise AudioError("not a PCM WAV file")
    pos, fmt, body = 12, None, None
    while pos + 8 <= len(data):
        chunk_id, size = data[pos:pos + 4], struct.unpack_from("<I", data, pos + 4)[0]
        content = data[pos + 8:pos + 8 + size]
        if chunk_id == b"fmt " and len(content) >= 16:
            fmt = content
        elif chunk_id == b"data":
            body = content
        pos += 8 + size + (size & 1)
    if fmt is None or body is None:
        raise AudioError("not a PCM WAV file")
    code, channels, rate, _, _, bits = struct.unpack_from("<HHIIHH", fmt)
    if code == _EXTENSIBLE and len(fmt) >= 26:
        code = struct.unpack_from("<H", fmt, 24)[0]  # first two bytes of the SubFormat GUID
    width = bits // 8
    if channels < 1 or (code, width) not in ((_PCM, 2), (_PCM, 3), (_PCM, 4), (_FLOAT, 4)):
        raise AudioError("need 16-, 24- or 32-bit PCM or 32-bit float WAV")
    body = body[: len(body) // (width * channels) * width * channels]
    if code == _FLOAT:
        samples = np.frombuffer(body, "<f4").astype(np.float32)
    elif width == 3:
        b = np.frombuffer(body, np.uint8).reshape(-1, 3).astype(np.int32)
        ints = b[:, 0] | b[:, 1] << 8 | b[:, 2] << 16
        samples = np.where(ints & 0x800000, ints - (1 << 24), ints).astype(np.float32) / float(1 << 23)
    else:
        ints = np.frombuffer(body, "<i2" if width == 2 else "<i4")
        samples = ints.astype(np.float32) / float(1 << (8 * width - 1))
    return samples.reshape(-1, channels), rate, channels


def read_voice_wav(data: bytes) -> tuple[np.ndarray, int]:
    """A reference sample: PCM or float WAV at 16 kHz or more, 3-30 s; returns mono float32 and its rate."""
    if len(data) > MAX_VOICE_BYTES:
        raise AudioError("sample too large")
    frames, rate, _ = _wav_samples(data)
    if rate < 16000:
        raise AudioError("need a sample rate of 16 kHz or more")
    audio = frames.mean(axis=1)
    if not np.all(np.isfinite(audio)):
        raise AudioError("non-finite samples")
    seconds = len(audio) / rate
    if not MIN_VOICE_S <= seconds <= MAX_VOICE_S:
        raise AudioError(f"sample must be {MIN_VOICE_S:.0f}-{MAX_VOICE_S:.0f} s long, got {seconds:.1f} s")
    if float(np.sqrt(np.mean(audio**2))) < 1e-3:
        raise AudioError("sample is silent")
    return audio, rate


def wav_bytes(audio: np.ndarray, rate: int) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes())
    return out.getvalue()
