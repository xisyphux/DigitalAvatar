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
Speech input (VAD/ASR) is NOT exercised: text is injected after ASR. Run with OAC's venv:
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
from av import VideoFrame
from websockets.asyncio.client import connect as ws_connect

SILENCE_RUN_FRAMES = 5  # 5 x 20 ms = 100 ms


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


@dataclass
class MediaStats:
    rms_threshold: float
    video_frames: list[float] = field(default_factory=list)
    audio: list[tuple[float, float]] = field(default_factory=list)  # (t, rms)
    first_video_t: float | None = None
    video_size: tuple[int, int] | None = None
    lock: threading.Lock = field(default_factory=threading.Lock)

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
    while True:
        try:
            frame = await track.recv()
        except MediaStreamError:
            return
        t = now()
        with stats.lock:
            stats.video_frames.append(t)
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
        return "".join(
            msg.get("payload", {}).get("text", "") or "" for t, msg in self.messages
            if t >= after and isinstance(msg, dict) and msg.get("header", {}).get("name") == "EchoAvatarText"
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


async def run_turn(dc: Any, dclog: DataChannelLog, ctrl: ControlClient, stats: MediaStats, text: str,
                   timeout: float, interrupt_after_s: float | None) -> dict[str, Any]:
    result: dict[str, Any] = {"prompt": text}
    if not await wait_quiet(stats):
        result["warning"] = "avatar audio did not go quiet before the turn"
    t0 = now()
    dc.send(send_text_msg(text))
    first_audio = await wait_until(lambda: stats.first_loud_after(t0), timeout)
    if first_audio is None:
        result["error"] = "no avatar audio within timeout"
        return result
    result["first_audio_ms"] = round((first_audio - t0) * 1000, 1)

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

    stats = MediaStats(rms_threshold=args.rms_threshold)
    dclog = DataChannelLog()
    pc.addTrack(AudioStreamTrack())  # silence: VAD/ASR are not exercised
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
    report["trigger"] = trigger
    report["vision"] = vision
    report["summary"] = {
        "first_audio_ms": summarize([x.get("first_audio_ms") for x in turns]),
        "first_text_ms": summarize([x.get("first_text_ms") for x in turns]),
        "orchestrator_first_token_ms": summarize([x.get("orchestrator_first_token_ms") for x in turns]),
        "speech_fps": summarize([x.get("speech_fps") for x in turns + interrupts]),
        "interrupt_to_silence_ms": summarize([x.get("interrupt_to_silence_ms") for x in interrupts]),
        "interrupt_ack_ms": summarize([x.get("interrupt_ack_ms") for x in interrupts]),
        "failed_turns": sum(1 for x in turns + interrupts if "error" in x),
    }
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
    args = p.parse_args()
    if not args.token:
        p.error("--token or DA_CLIENT_ACCESS_TOKENS is required")
    report = asyncio.run(main_async(args))
    text = json.dumps(report, ensure_ascii=False, indent=1)
    if args.out:
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(text)
    print(text)


if __name__ == "__main__":
    main()
