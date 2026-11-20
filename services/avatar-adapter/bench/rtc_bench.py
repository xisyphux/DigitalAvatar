"""End-to-end benchmark client for the DigitalAvatar P1 route (orchestrator + OpenAvatarChat).

Acts like the desktop client without a UI: creates a session, opens the control WebSocket, connects
WebRTC through the orchestrator's signaling proxy (silent mic + black placeholder video), then runs
scripted turns via OAC's ``SendHumanText`` and records client-side receive timings.

Measured on the receiving side, before any playout buffer:
* connect_ms                  offer POST -> first decoded avatar video frame
* first_audio_ms              SendHumanText sent -> first avatar audio frame above the RMS threshold
* first_text_ms               SendHumanText sent -> first EchoAvatarText on the data channel
* orchestrator_first_token_ms assistant.turn(first_token).elapsed_ms reported by the orchestrator
* speech_fps                  decoded avatar video frames / s while the avatar is speaking
* interrupt_to_silence_ms     interrupt sent -> start of >=100 ms of avatar audio below threshold
* av_onset_offset_ms          first mouth movement - first loud audio (positive: video late), corrected
                              for aiortc's receive-side skew (RECEIVER_SKEW_MS); needs --mouth-box
* av_xcorr_lag_ms             lag maximising the correlation of mouth motion and audio RMS envelopes
By default text is injected after ASR (VAD/ASR not exercised). ``--voice-rounds N --speech-wav a.wav``
plays real speech through the microphone track instead, which exercises VAD/ASR and multi-turn voice
(speech_end_to_first_audio_ms: end of the clip -> first loud avatar audio). Run with OAC's venv:
    third_party/OpenAvatarChat/.venv/bin/python services/avatar-adapter/bench/rtc_bench.py --help
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import fractions
import io
import itertools
import json
import os
import statistics
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

import httpx
import numpy as np
from aiortc import RTCPeerConnection, RTCSessionDescription
from aiortc.mediastreams import AudioStreamTrack, MediaStreamError, VideoStreamTrack
from av import AudioFrame, VideoFrame
from websockets.asyncio.client import connect as ws_connect

SILENCE_RUN_FRAMES = 5  # 5 x 20 ms = 100 ms
MIC_RATE = 48000
MIC_FRAME = 960  # 20 ms
AIORTC_AUDIO_PREFETCH_MS = 80.0  # aiortc RTCRtpReceiver: JitterBuffer(capacity=16, prefetch=4) for audio
# aiortc releases a video frame only when the first packet of the next frame arrives: one frame at 25 fps.
AIORTC_VIDEO_HOLD_MS = 40.0
RECEIVER_SKEW_MS = AIORTC_AUDIO_PREFETCH_MS - AIORTC_VIDEO_HOLD_MS  # added to (video - audio) receive times
DEFAULT_MOUTH_BOX = "320,440,480,560"  # x0,y0,x1,y1 for the default LiteAvatar avatar (890x1920)
ENV_STEP_S = 0.02


def now() -> float:
    return time.perf_counter()


def pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, round(q * (len(ordered) - 1)))], 1)


def summarize(values: list[Any]) -> dict[str, Any]:
    clean = [float(v) for v in values if v is not None]
    if not clean:
        return {"n": 0}
    return {"n": len(clean), "p50": pct(clean, 0.5), "p95": pct(clean, 0.95), "min": round(min(clean), 1),
            "max": round(max(clean), 1), "mean": round(statistics.fmean(clean), 1)}


class BlackVideoTrack(VideoStreamTrack):
    """Placeholder video so fastrtc attaches the avatar video track; carries no camera data."""

    def __init__(self, fps: int = 2, size: int = 64) -> None:
        super().__init__()
        self._frame = np.zeros((size, size, 3), dtype=np.uint8)
        self._period = 1 / fps
        self._next: float | None = None
        self._pts = 0

    async def recv(self) -> VideoFrame:
        if self._next is None:
            self._next = time.time()
        self._next += self._period
        await asyncio.sleep(max(0.0, self._next - time.time()))
        frame = VideoFrame.from_ndarray(self._frame, format="bgr24")
        frame.pts = self._pts
        frame.time_base = fractions.Fraction(1, 90000)
        self._pts += int(90000 * self._period)
        return frame


class SpeechMicTrack(AudioStreamTrack):
    """Microphone stand-in: 48 kHz mono silence, or queued speech clips once ``play`` is called."""

    def __init__(self) -> None:
        super().__init__()
        self._pending = np.zeros(0, dtype=np.int16)
        self._lock = threading.Lock()
        self._start: float | None = None
        self._pts = 0
        self.played_until: float | None = None  # now() when the last queued sample was sent

    def play(self, samples: np.ndarray) -> None:
        with self._lock:
            self._pending = np.concatenate([self._pending, samples.astype(np.int16)])
            self.played_until = None

    async def recv(self) -> AudioFrame:
        if self.readyState != "live":
            raise MediaStreamError
        if self._start is None:
            self._start = time.time()
        await asyncio.sleep(max(0.0, self._start + self._pts / MIC_RATE - time.time()))
        buf = np.zeros(MIC_FRAME, dtype=np.int16)
        with self._lock:
            chunk, self._pending = self._pending[:MIC_FRAME], self._pending[MIC_FRAME:]
            if chunk.size and not self._pending.size:
                self.played_until = now()
        buf[:chunk.size] = chunk
        frame = AudioFrame.from_ndarray(buf.reshape(1, -1), format="s16", layout="mono")
        frame.sample_rate = MIC_RATE
        frame.pts = self._pts
        frame.time_base = fractions.Fraction(1, MIC_RATE)
        self._pts += MIC_FRAME
        return frame


def load_wav(path: str) -> np.ndarray:
    """Mono int16 samples at MIC_RATE (16-bit PCM WAV, resampled linearly if needed)."""
    import wave

    with wave.open(path, "rb") as wav:
        if wav.getsampwidth() != 2:
            raise ValueError(f"{path}: 16-bit PCM WAV required")
        raw = np.frombuffer(wav.readframes(wav.getnframes()), dtype=np.int16)
        samples = raw.reshape(-1, wav.getnchannels()).mean(axis=1)
        rate = wav.getframerate()
    if rate != MIC_RATE:
        n = round(len(samples) * MIC_RATE / rate)
        samples = np.interp(np.linspace(0, len(samples) - 1, n), np.arange(len(samples)), samples)
    return samples.astype(np.int16)


def _envelope(samples: list[tuple[float, float]], start: float, bins: int) -> np.ndarray:
    """Sample-and-hold ``(t, value)`` series onto a ENV_STEP_S grid starting at ``start``."""
    env = np.full(bins, np.nan)
    for t, v in samples:
        i = int((t - start) / ENV_STEP_S)
        if 0 <= i < bins:
            env[i] = v if np.isnan(env[i]) else max(env[i], v)
    last = np.nanmin(env) if not np.all(np.isnan(env)) else 0.0
    for i in range(bins):
        if np.isnan(env[i]):
            env[i] = last
        last = env[i]
    return env


def av_xcorr_lag_ms(audio: list[tuple[float, float]], mouth: list[tuple[float, float]], t0: float, t1: float,
                    max_lag_s: float = 0.6) -> tuple[float, float] | None:
    """Lag (ms, positive = video later) maximising corr(audio RMS, mouth motion), and the peak value."""
    bins = int((t1 - t0) / ENV_STEP_S)
    max_lag = int(max_lag_s / ENV_STEP_S)
    if bins < 4 * max_lag or not audio or not mouth:
        return None
    a = _envelope(audio, t0, bins)
    v = _envelope(mouth, t0, bins)
    if a.std() == 0 or v.std() == 0:
        return None
    a = (a - a.mean()) / a.std()
    v = (v - v.mean()) / v.std()
    best: tuple[float, float] | None = None
    for lag in range(-max_lag, max_lag + 1):
        x, y = (a[:bins - lag], v[lag:]) if lag >= 0 else (a[-lag:], v[:bins + lag])
        corr = float(np.mean(x * y))
        if best is None or corr > best[1]:
            best = (lag * ENV_STEP_S * 1000 + RECEIVER_SKEW_MS, corr)
    return (round(best[0], 1), round(best[1], 3)) if best else None


@dataclass
class MediaStats:
    rms_threshold: float
    mouth_box: tuple[int, int, int, int] | None = None
    video_frames: list[float] = field(default_factory=list)
    audio: list[tuple[float, float]] = field(default_factory=list)  # (t, rms)
    mouth: list[tuple[float, float]] = field(default_factory=list)  # (t, mean abs frame diff in mouth box)
    first_video_t: float | None = None
    video_size: tuple[int, int] | None = None
    lock: threading.Lock = field(default_factory=threading.Lock)

    def mouth_onset_after(self, t0: float, idle_t0: float, t1: float) -> float | None:
        """First time after t0 the mouth moves clearly more than during [idle_t0, t0) (2 frames in a row)."""
        with self.lock:
            idle = [m for t, m in self.mouth if idle_t0 <= t < t0]
            after = [(t, m) for t, m in self.mouth if t0 <= t <= t1]
        if len(idle) < 10:
            return None
        med = float(np.median(idle))
        mad = float(np.median(np.abs(np.array(idle) - med))) or 0.1
        threshold = max(med + 8 * mad, med * 2.0)
        for (t, m), (_, m2) in itertools.pairwise(after):
            if m > threshold and m2 > threshold:
                return t
        return None

    def series_between(self, t0: float, t1: float) -> tuple[list[tuple[float, float]], list[tuple[float, float]]]:
        with self.lock:
            return ([(t, r) for t, r in self.audio if t0 <= t <= t1],
                    [(t, m) for t, m in self.mouth if t0 <= t <= t1])

    def first_loud_after(self, t0: float) -> float | None:
        with self.lock:
            for t, rms in self.audio:
                if t >= t0 and rms > self.rms_threshold:
                    return t
        return None

    def silence_start_after(self, t0: float) -> float | None:
        run_start, run = 0.0, 0
        with self.lock:
            samples = [(t, r) for t, r in self.audio if t >= t0]
        for t, rms in samples:
            if rms <= self.rms_threshold:
                if run == 0:
                    run_start = t
                run += 1
                if run >= SILENCE_RUN_FRAMES:
                    return run_start
            else:
                run = 0
        return None

    def last_loud_between(self, t0: float, t1: float) -> float | None:
        with self.lock:
            loud = [t for t, r in self.audio if t0 <= t <= t1 and r > self.rms_threshold]
        return loud[-1] if loud else None

    def loud_frames_between(self, t0: float, t1: float) -> int:
        with self.lock:
            return sum(1 for t, r in self.audio if t0 <= t <= t1 and r > self.rms_threshold)

    def loud_segments(self, t0: float, t1: float, gap_s: float = 0.3) -> list[list[float]]:
        """Loud audio spans relative to t0 (ms), merging gaps shorter than ``gap_s``."""
        with self.lock:
            loud = [t for t, r in self.audio if t0 <= t <= t1 and r > self.rms_threshold]
        segments: list[list[float]] = []
        for t in loud:
            if segments and t - segments[-1][1] <= gap_s:
                segments[-1][1] = t
            else:
                segments.append([t, t])
        return [[round((a - t0) * 1000), round((b - t0) * 1000)] for a, b in segments[:12]]

    def fps_between(self, t0: float, t1: float) -> float | None:
        if t1 - t0 < 0.5:
            return None
        with self.lock:
            n = sum(1 for t in self.video_frames if t0 <= t <= t1)
        return round(n / (t1 - t0), 1)


async def consume_video(track: Any, stats: MediaStats) -> None:
    prev: np.ndarray | None = None
    while True:
        try:
            frame = await track.recv()
        except MediaStreamError:
            return
        t = now()
        motion: float | None = None
        if stats.mouth_box is not None:
            x0, y0, x1, y1 = stats.mouth_box
            crop = frame.to_ndarray(format="gray")[y0:y1, x0:x1].astype(np.int16)
            if prev is not None and prev.shape == crop.shape and crop.size:
                motion = float(np.abs(crop - prev).mean())
            prev = crop
        with stats.lock:
            stats.video_frames.append(t)
            if motion is not None:
                stats.mouth.append((t, motion))
            if stats.first_video_t is None:
                stats.first_video_t = t
                stats.video_size = (frame.width, frame.height)


async def consume_audio(track: Any, stats: MediaStats) -> None:
    while True:
        try:
            frame = await track.recv()
        except MediaStreamError:
            return
        samples = frame.to_ndarray().astype(np.float32)
        rms = float(np.sqrt(np.mean(samples * samples))) if samples.size else 0.0
        with stats.lock:
            stats.audio.append((now(), rms))


class GpuSampler(threading.Thread):
    def __init__(self, gpu: str, interval_s: float = 1.0) -> None:
        super().__init__(daemon=True)
        self.gpu, self.interval_s = gpu, interval_s
        self.samples: list[tuple[float, float]] = []  # (mem_mib, util_pct)
        self._halt = threading.Event()

    def run(self) -> None:
        while not self._halt.is_set():
            try:
                out = subprocess.run(
                    ["nvidia-smi", "-i", self.gpu, "--query-gpu=memory.used,utilization.gpu",
                     "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=5,
                ).stdout.strip()
                mem, util = (float(x) for x in out.split(","))
                self.samples.append((mem, util))
            except Exception:
                pass
            self._halt.wait(self.interval_s)

    def stop(self) -> dict[str, Any]:
        self._halt.set()
        if not self.samples:
            return {}
        mems = [m for m, _ in self.samples]
        utils = [u for _, u in self.samples]
        return {"gpu": self.gpu, "mem_used_mib_max": max(mems), "mem_used_mib_min": min(mems),
                "util_pct_mean": round(statistics.fmean(utils), 1), "util_pct_max": max(utils),
                "samples": len(self.samples), "note": "whole-GPU usage, includes other processes"}


def tiny_jpeg_b64() -> str:
    from PIL import Image

    img = Image.new("RGB", (320, 240), (40, 120, 200))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=70)
    return base64.b64encode(buf.getvalue()).decode()


class ControlClient:
    """Minimal control-channel client (hello, event log, frame replies)."""

    def __init__(self, ws_url: str, token: str, session_id: str, camera: bool) -> None:
        self.url = f"{ws_url}?token={token}"
        self.session_id = session_id
        self.seq = 0
        self.camera = camera
        self.events: list[tuple[float, dict[str, Any]]] = []
        self.ws: Any = None
        self._reader: asyncio.Task[None] | None = None
        self._pinger: asyncio.Task[None] | None = None

    def _event(self, type_: str, payload: dict[str, Any]) -> dict[str, Any]:
        self.seq += 1
        return {"schema_version": "1.0", "type": type_, "event_id": uuid.uuid4().hex, "session_id": self.session_id,
                "seq": self.seq, "timestamp_ms": int(time.time() * 1000), "source": "desktop-client",
                "payload": payload}

    async def send(self, type_: str, payload: dict[str, Any]) -> None:
        await self.ws.send(json.dumps(self._event(type_, payload)))

    async def start(self) -> None:
        self.ws = await ws_connect(self.url, max_size=2**21)
        await self.send("session.hello", {"client": {"platform": "bench", "app_version": "0.1.0"}})
        self._reader = asyncio.create_task(self._read())
        welcome = await self.wait_for("session.welcome", 0, 5)
        if not welcome:
            raise RuntimeError(f"no session.welcome; got {[m['type'] for _, m in self.events]}")
        self._pinger = asyncio.create_task(self._ping(welcome[1]["payload"]["heartbeat_interval_ms"] / 1000))

    async def _ping(self, interval_s: float) -> None:
        while True:
            await asyncio.sleep(interval_s)
            await self.send("session.ping", {"nonce": uuid.uuid4().hex[:8]})

    async def _read(self) -> None:
        async for raw in self.ws:
            msg = json.loads(raw)
            self.events.append((now(), msg))
            if msg["type"] == "vision.frame_request" and self.camera:
                await self.send("vision.frame", {
                    "request_id": msg["payload"]["request_id"], "mime": "image/jpeg", "width": 320, "height": 240,
                    "captured_at_ms": int(time.time() * 1000), "data_b64": tiny_jpeg_b64(),
                })

    def find(self, type_: str, after: float, pred: Any = None) -> tuple[float, dict[str, Any]] | None:
        for t, msg in list(self.events):
            if t >= after and msg["type"] == type_ and (pred is None or pred(msg)):
                return t, msg
        return None

    async def wait_for(self, type_: str, after: float, timeout: float, pred: Any = None
                       ) -> tuple[float, dict[str, Any]] | None:
        deadline = now() + timeout
        while now() < deadline:
            hit = self.find(type_, after, pred)
            if hit:
                return hit
            await asyncio.sleep(0.01)
        return None

    async def close(self) -> None:
        for task in (self._reader, self._pinger):
            if task:
                task.cancel()
        if self.ws:
            await self.ws.close()


class DataChannelLog:
    def __init__(self) -> None:
        self.messages: list[tuple[float, Any]] = []

    def on_message(self, message: Any) -> None:
        try:
            self.messages.append((now(), json.loads(message)))
        except (TypeError, ValueError):
            self.messages.append((now(), message))

    def first(self, name: str, after: float) -> float | None:
        for t, msg in self.messages:
            if t >= after and isinstance(msg, dict) and msg.get("header", {}).get("name") == name:
                return t
        return None

    def avatar_text_after(self, after: float) -> str:
        return self._text_after("EchoAvatarText", after)

    def human_text_after(self, after: float) -> str:
        return self._text_after("EchoHumanText", after)

    def _text_after(self, name: str, after: float) -> str:
        return "".join(
            msg.get("payload", {}).get("text", "") or "" for t, msg in self.messages
            if t >= after and isinstance(msg, dict) and msg.get("header", {}).get("name") == name
        )


def dc_message(name: str, payload: dict[str, Any]) -> str:
    return json.dumps({"header": {"name": name, "request_id": uuid.uuid4().hex}, "payload": payload})


def send_text_msg(text: str) -> str:
    return dc_message("SendHumanText", {"request_id": uuid.uuid4().hex, "stream_key": uuid.uuid4().hex,
                                        "mode": "full_text", "text": text, "end_of_speech": True})


async def wait_until(predicate: Any, timeout: float, step: float = 0.01) -> Any:
    deadline = now() + timeout
    while now() < deadline:
        value = predicate()
        if value:
            return value
        await asyncio.sleep(step)
    return None


async def wait_quiet(stats: MediaStats, quiet_s: float = 1.0, timeout: float = 60) -> bool:
    """Block until there was no loud avatar audio for ``quiet_s`` so turns do not overlap."""
    deadline = now() + timeout
    while now() < deadline:
        if stats.last_loud_between(now() - quiet_s, now()) is None:
            return True
        await asyncio.sleep(0.1)
    return False


def _av_metrics(stats: MediaStats, first_audio: float, last: float) -> dict[str, Any]:
    if stats.mouth_box is None:
        return {}
    onset = stats.mouth_onset_after(first_audio - 0.6, first_audio - 1.6, first_audio + 2.0)
    out: dict[str, Any] = {
        "av_onset_offset_ms": round((onset - first_audio) * 1000 + RECEIVER_SKEW_MS, 1) if onset else None}
    audio, mouth = stats.series_between(first_audio - 1.0, last + 1.0)
    xc = av_xcorr_lag_ms(audio, mouth, first_audio - 0.3, last + 0.3)
    if xc is not None:
        out["av_xcorr_lag_ms"], out["av_xcorr_peak"] = xc
    return out


async def run_turn(dc: Any, dclog: DataChannelLog, ctrl: ControlClient, stats: MediaStats, text: str | None,
                   timeout: float, interrupt_after_s: float | None, mic: SpeechMicTrack | None = None,
                   clip: np.ndarray | None = None) -> dict[str, Any]:
    """One turn: ``text`` via SendHumanText, or ``clip`` (speech samples) played through ``mic``."""
    result: dict[str, Any] = {"prompt": text} if clip is None else {"mode": "voice"}
    if not await wait_quiet(stats):
        result["warning"] = "avatar audio did not go quiet before the turn"
    t_send = now()
    if clip is None:
        dc.send(send_text_msg(text or ""))
        t0 = t_send
    else:
        assert mic is not None
        mic.play(clip)
        t0 = await wait_until(lambda: mic.played_until, len(clip) / MIC_RATE + 5) or now()
    first_audio = await wait_until(lambda: stats.first_loud_after(t0), timeout)
    if clip is not None:
        result["asr_text"] = dclog.human_text_after(t_send)[:200]
    if first_audio is None:
        result["error"] = "no avatar audio within timeout" + (
            " (speech not picked up by VAD/ASR?)" if clip is not None else "")
        return result
    result["first_audio_ms" if clip is None else "speech_end_to_first_audio_ms"] = round(
        (first_audio - t0) * 1000, 1)

    if interrupt_after_s is not None:
        await asyncio.sleep(interrupt_after_s)
        t_int = now()
        dc.send(dc_message("Interrupt", {}))
        await ctrl.send("control.interrupt", {"reason": "user_button"})
        silent = await wait_until(lambda: stats.silence_start_after(t_int), 10)
        result["interrupt_to_silence_ms"] = round((silent - t_int) * 1000, 1) if silent else None
        ack = await ctrl.wait_for("control.interrupt_ack", t_int, 2)
        result["interrupt_ack_ms"] = round((ack[0] - t_int) * 1000, 1) if ack else None
        result["speech_fps"] = stats.fps_between(first_audio, t_int)
        result.update(_av_metrics(stats, first_audio, t_int))
        await asyncio.sleep(3.0)
        if silent:
            # Interrupted output must not resume: count loud audio after silence began.
            result["resumed_loud_ms_after_interrupt"] = 20 * stats.loud_frames_between(silent, now())
    else:
        async def finished() -> float:
            # Speech is over once 1.5 s of silence follows the last loud frame.
            while True:
                last = stats.last_loud_between(first_audio, now())
                if last and now() - last > 1.5:
                    return last
                await asyncio.sleep(0.05)

        try:
            last_loud: float | None = await asyncio.wait_for(finished(), timeout + 60)
        except TimeoutError:
            last_loud = None
        if last_loud:
            result["speech_duration_s"] = round(last_loud - first_audio, 2)
            result["speech_fps"] = stats.fps_between(first_audio, last_loud)
            result.update(_av_metrics(stats, first_audio, last_loud))
    first_text = dclog.first("EchoAvatarText", t0)
    result["first_text_ms"] = round((first_text - t0) * 1000, 1) if first_text else None
    hit = ctrl.find("assistant.turn", t0, lambda m: m["payload"].get("phase") == "first_token")
    result["orchestrator_first_token_ms"] = hit[1]["payload"].get("elapsed_ms") if hit else None
    result["loud_segments_ms"] = stats.loud_segments(t0, now())
    result["avatar_text"] = dclog.avatar_text_after(t0)[:200]
    return result


async def main_async(args: argparse.Namespace) -> dict[str, Any]:
    report: dict[str, Any] = {"started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "config": vars(args).copy()}
    report["config"].pop("token", None)
    gpu = GpuSampler(args.gpu)
    gpu.start()
    async with httpx.AsyncClient(timeout=30) as http:
        t = now()
        resp = await http.post(f"{args.orchestrator}/v1/sessions", headers={"Authorization": f"Bearer {args.token}"},
                               json={"client": {"platform": "bench", "app_version": "0.1.0"},
                                     "consent": {"camera_upload": args.camera_consent, "microphone": True}})
        resp.raise_for_status()
        sess = resp.json()
        report["create_session_ms"] = round((now() - t) * 1000, 1)
        sid, token = sess["session_id"], sess["session_token"]
        ctrl = ControlClient(sess["ws_url"], token, sid, camera=args.camera_consent)
        pc = RTCPeerConnection()
        tasks: list[asyncio.Task[None]] = []
        try:
            await run_session(args, http, sess, ctrl, pc, tasks, report)
        finally:
            await pc.close()
            for task in tasks:
                task.cancel()
            await ctrl.close()
            resp = await http.delete(f"{args.orchestrator}/v1/sessions/{sid}",
                                     headers={"Authorization": f"Bearer {token}"})
            report["session_deleted"] = resp.status_code in (200, 204)
            report["gpu"] = gpu.stop()
    return report


async def run_session(args: argparse.Namespace, http: httpx.AsyncClient, sess: dict[str, Any], ctrl: ControlClient,
                      pc: RTCPeerConnection, tasks: list[asyncio.Task[None]], report: dict[str, Any]) -> None:
    token = sess["session_token"]
    await ctrl.start()

    stats = MediaStats(rms_threshold=args.rms_threshold, mouth_box=args.mouth_box)
    dclog = DataChannelLog()
    mic = SpeechMicTrack()  # silence until a voice round plays a clip
    clips = [load_wav(path) for path in args.speech_wav]
    pc.addTrack(mic)
    pc.addTrack(BlackVideoTrack())
    dc = pc.createDataChannel("text")
    dc_open = asyncio.Event()

    @dc.on("open")
    def _on_open() -> None:
        dc.send("handshake")
        dc.send(json.dumps({"type": "init"}))
        dc_open.set()

    dc.on("message", dclog.on_message)

    @pc.on("track")
    def _on_track(track: Any) -> None:
        tasks.append(asyncio.create_task(
            consume_video(track, stats) if track.kind == "video" else consume_audio(track, stats)))

    await pc.setLocalDescription(await pc.createOffer())
    t_offer = now()
    resp = await http.post(sess["avatar"]["offer_url"], headers={"Authorization": f"Bearer {token}"},
                           json={"type": pc.localDescription.type, "sdp": pc.localDescription.sdp})
    if resp.status_code != 200:
        raise RuntimeError(f"offer failed: {resp.status_code} {resp.text[:300]}")
    answer = resp.json()
    report["signaling_ms"] = round((now() - t_offer) * 1000, 1)
    await pc.setRemoteDescription(RTCSessionDescription(sdp=answer["sdp"], type=answer["type"]))
    await asyncio.wait_for(dc_open.wait(), 30)
    first_video = await wait_until(lambda: stats.first_video_t, 60)
    report["connect_ms"] = round((first_video - t_offer) * 1000, 1) if first_video else None
    report["video_size"] = stats.video_size
    await asyncio.sleep(args.warmup_s)  # OAC ignores data-channel input during stream_start_delay
    t_idle0 = now()
    await asyncio.sleep(2)
    report["idle_video_fps"] = stats.fps_between(t_idle0, now())

    turns: list[dict[str, Any]] = []
    for _ in range(args.rounds):
        turns.append(await run_turn(dc, dclog, ctrl, stats, args.prompt, args.timeout, None))
        print(json.dumps(turns[-1], ensure_ascii=False), file=sys.stderr)
        await asyncio.sleep(1)
    interrupts: list[dict[str, Any]] = []
    for _ in range(args.interrupt_rounds):
        interrupts.append(await run_turn(dc, dclog, ctrl, stats, args.long_prompt, args.timeout,
                                         args.interrupt_after_s))
        print(json.dumps(interrupts[-1], ensure_ascii=False), file=sys.stderr)
        await asyncio.sleep(1)
    voice: list[dict[str, Any]] = []
    for i in range(args.voice_rounds):
        voice.append(await run_turn(dc, dclog, ctrl, stats, None, args.timeout, None, mic=mic,
                                    clip=clips[i % len(clips)]))
        print(json.dumps(voice[-1], ensure_ascii=False), file=sys.stderr)
        await asyncio.sleep(1)

    trigger: dict[str, Any] = {}
    if args.trigger:
        t_g = now()
        await ctrl.send("perception.gesture", {
            "gesture": "wave_hand", "confidence": 0.9, "started_at_ms": int(time.time() * 1000) - 600,
            "duration_ms": 600, "detector": "bench-v1"})
        hit = await ctrl.wait_for("avatar.trigger", t_g, 3)
        if hit:
            trigger = await run_turn(dc, dclog, ctrl, stats, hit[1]["payload"]["token"], args.timeout, None)
            trigger["gesture_to_trigger_ms"] = round((hit[0] - t_g) * 1000, 1)
            if trigger.get("first_audio_ms") is not None:
                trigger["gesture_to_first_audio_ms"] = round(
                    trigger["gesture_to_trigger_ms"] + trigger["first_audio_ms"], 1)
            trigger.pop("prompt", None)
        else:
            trigger = {"error": "no avatar.trigger",
                       "events": [m["type"] for t, m in ctrl.events if t >= t_g]}
        print(json.dumps(trigger, ensure_ascii=False), file=sys.stderr)

    vision: dict[str, Any] = {}
    if args.vision:
        await ctrl.send("consent.update", {"camera_upload": True, "microphone": True})
        ctrl.camera = True
        await asyncio.sleep(0.3)
        t_v = now()
        vision = await run_turn(dc, dclog, ctrl, stats, args.vision_prompt, args.timeout, None)
        req = ctrl.find("vision.frame_request", t_v)
        vision["frame_requested"] = req is not None
        print(json.dumps(vision, ensure_ascii=False), file=sys.stderr)

    t_end = now()
    report["overall_video_fps"] = stats.fps_between(first_video, t_end) if first_video else None
    frames = stats.video_frames
    intervals = [(b - a) * 1000 for a, b in itertools.pairwise(frames)]
    report["video_frame_interval_ms"] = summarize(intervals)
    report["turns"] = turns
    report["interrupts"] = interrupts
    report["voice"] = voice
    report["trigger"] = trigger
    report["vision"] = vision
    report["summary"] = {
        "first_audio_ms": summarize([x.get("first_audio_ms") for x in turns]),
        "first_text_ms": summarize([x.get("first_text_ms") for x in turns]),
        "orchestrator_first_token_ms": summarize([x.get("orchestrator_first_token_ms") for x in turns + voice]),
        "speech_end_to_first_audio_ms": summarize([x.get("speech_end_to_first_audio_ms") for x in voice]),
        "speech_fps": summarize([x.get("speech_fps") for x in turns + interrupts + voice]),
        "av_onset_offset_ms": summarize([x.get("av_onset_offset_ms") for x in turns + interrupts + voice]),
        "av_xcorr_lag_ms": summarize([x.get("av_xcorr_lag_ms") for x in turns + interrupts + voice]),
        "interrupt_to_silence_ms": summarize([x.get("interrupt_to_silence_ms") for x in interrupts]),
        "interrupt_ack_ms": summarize([x.get("interrupt_ack_ms") for x in interrupts]),
        "failed_turns": sum(1 for x in turns + interrupts + voice if "error" in x),
    }
    if args.dump_av:
        with stats.lock:
            report["_av_series"] = {"audio": list(stats.audio), "mouth": list(stats.mouth)}
    report["orchestrator_metrics"] = (await http.get(f"{args.orchestrator}/metrics.json")).json()


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--orchestrator", default="http://127.0.0.1:8100")
    p.add_argument("--token", default=(os.environ.get("DA_CLIENT_ACCESS_TOKENS", "").split(",")[0] or None),
                   help="client access token (default: first of $DA_CLIENT_ACCESS_TOKENS)")
    p.add_argument("--rounds", type=int, default=5)
    p.add_argument("--interrupt-rounds", type=int, default=3)
    p.add_argument("--interrupt-after-s", type=float, default=1.0)
    p.add_argument("--prompt", default="你好，请简单介绍一下你自己。")
    p.add_argument("--long-prompt", default="请详细讲一个关于星空的长故事，至少说一分钟。")
    p.add_argument("--vision-prompt", default="你看看我手里拿的是什么？")
    p.add_argument("--timeout", type=float, default=30)
    p.add_argument("--warmup-s", type=float, default=3)
    p.add_argument("--rms-threshold", type=float, default=200.0)
    p.add_argument("--gpu", default="0")
    p.add_argument("--camera-consent", action="store_true")
    p.add_argument("--no-trigger", dest="trigger", action="store_false")
    p.add_argument("--no-vision", dest="vision", action="store_false")
    p.add_argument("--out", default=None, help="write JSON report here")
    p.add_argument("--voice-rounds", type=int, default=0,
                   help="voice turns: play --speech-wav clips through the mic track (exercises VAD/ASR)")
    p.add_argument("--speech-wav", action="append", default=[],
                   help="16-bit PCM WAV with a spoken question; repeat to cycle several clips")
    p.add_argument("--mouth-box", default=DEFAULT_MOUTH_BOX,
                   help="x0,y0,x1,y1 of the avatar mouth in video pixels for A/V sync metrics; 'none' disables")
    p.add_argument("--dump-av", default=None, help="write raw (t, audio rms) / (t, mouth motion) series here")
    args = p.parse_args()
    if not args.token:
        p.error("--token or DA_CLIENT_ACCESS_TOKENS is required")
    if args.voice_rounds and not args.speech_wav:
        p.error("--voice-rounds needs at least one --speech-wav")
    args.mouth_box = None if args.mouth_box.lower() == "none" else tuple(int(v) for v in args.mouth_box.split(","))
    report = asyncio.run(main_async(args))
    series = report.pop("_av_series", None)
    if args.dump_av and series is not None:
        with open(args.dump_av, "w", encoding="utf-8") as fh:
            json.dump(series, fh)
    text = json.dumps(report, ensure_ascii=False, indent=1)
    if args.out:
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(text)
    print(text)


if __name__ == "__main__":
    main()
