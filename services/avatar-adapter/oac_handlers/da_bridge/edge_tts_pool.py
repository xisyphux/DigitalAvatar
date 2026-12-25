"""Persistent Edge TTS websocket pool (DigitalAvatar adapter).

``edge_tts.Communicate`` opens a new websocket for every sentence. Measured from the OAC container, the
DNS/TLS/websocket handshake alone takes 0.4-0.95 s, while a request on an already open connection
returns all audio of a sentence in 0.2-0.4 s (docs/benchmarks/latency-analysis.md). One connection can
serve many sequential requests, but the service drops connections idle for more than ~20-30 s; WebSocket
pings do not count as activity, a repeated ``speech.config`` message does.

The pool therefore keeps a few connections open, keeps one warm (with ``speech.config`` keep-alives)
while at least one session is active, and retries once on a fresh connection when a reused one turns
out to be dead. All network I/O runs on one private event loop thread; ``synthesize`` is a blocking,
thread-safe call for the TTS worker threads.

Connections use IPv4 unless ``DA_EDGE_TTS_IP_FAMILY`` says otherwise ("auto" or "ipv6"). The service name
resolves to IPv6 first, and from the GPU host (2026-12-25) the TLS handshake over IPv6 took 2.6-2.7 s against
0.14 s over IPv4; a call then opened 29 connections at ~2.85 s each and the median first audio was 0.9 s.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import os
import socket
import ssl
import threading
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, List, Optional, Protocol, Set, Tuple

import aiohttp
import certifi
from edge_tts import communicate as _comm
from edge_tts.constants import SEC_MS_GEC_VERSION, WSS_HEADERS, WSS_URL
from edge_tts.data_classes import TTSConfig
from edge_tts.drm import DRM
from loguru import logger

_OUTPUT_FORMAT = "audio-24khz-48kbitrate-mono-mp3"
_IP_FAMILIES = {"auto": 0, "ipv4": socket.AF_INET, "ipv6": socket.AF_INET6}


def ip_family(value: Optional[str] = None) -> int:
    """Address family for the Edge TTS connections: ``DA_EDGE_TTS_IP_FAMILY`` (ipv4 by default)."""
    name = (value if value is not None else os.environ.get("DA_EDGE_TTS_IP_FAMILY", "ipv4")).strip().lower()
    if name not in _IP_FAMILIES:
        logger.warning(f"DigitalAvatar TTS: unknown DA_EDGE_TTS_IP_FAMILY {name!r}, using ipv4")
        name = "ipv4"
    return _IP_FAMILIES[name]
_MAX_SSML_BYTES = 4096
_CLOSED_TYPES = (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSING, aiohttp.WSMsgType.CLOSED,
                 aiohttp.WSMsgType.ERROR)


class EdgeSocket(Protocol):
    """The part of ``aiohttp.ClientWebSocketResponse`` the pool uses (fakes implement it in tests)."""

    @property
    def closed(self) -> bool: ...

    async def send_str(self, data: str) -> None: ...

    async def receive(self) -> aiohttp.WSMessage: ...

    async def close(self) -> Any: ...


Connect = Callable[[], Awaitable[EdgeSocket]]


class EdgeTTSError(RuntimeError):
    pass


@dataclass
class _Conn:
    ws: EdgeSocket
    opened_at: float
    last_activity: float


def _headers(block: bytes) -> Dict[bytes, bytes]:
    out: Dict[bytes, bytes] = {}
    for line in block.split(b"\r\n"):
        key, sep, value = line.partition(b":")
        if sep:
            out[key] = value
    return out


def parse_binary(data: bytes) -> Tuple[Dict[bytes, bytes], bytes]:
    """Binary frames: 2-byte big-endian header length, headers, then the payload."""
    if len(data) < 2:
        raise EdgeTTSError("binary message without header length")
    length = int.from_bytes(data[:2], "big")
    if length + 2 > len(data):
        raise EdgeTTSError("binary message header length exceeds the message")
    return _headers(data[2:2 + length]), data[2 + length:]


def text_path(data: str) -> bytes:
    head, _, _ = data.encode("utf-8").partition(b"\r\n\r\n")
    return _headers(head).get(b"Path", b"")


def config_message() -> str:
    return (f"X-Timestamp:{_comm.date_to_string()}\r\n"
            "Content-Type:application/json; charset=utf-8\r\n"
            "Path:speech.config\r\n\r\n"
            '{"context":{"synthesis":{"audio":{"metadataoptions":{'
            '"sentenceBoundaryEnabled":"true","wordBoundaryEnabled":"false"},'
            f'"outputFormat":"{_OUTPUT_FORMAT}"}}}}}}}}\r\n')


class EdgeTTSPool:
    def __init__(self, voice: str, *, rate: str = "+0%", pitch: str = "+0Hz", connect: Optional[Connect] = None,
                 max_idle: int = 3, warm: int = 1,
                 keepalive_s: float = 8.0, stale_s: float = 15.0, max_age_s: float = 300.0,
                 request_timeout_s: float = 20.0, tick_s: float = 2.0, warm_retry_s: float = 10.0,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._config = TTSConfig(voice, rate, "+0%", pitch, "SentenceBoundary")
        self._voice, self._rate, self._pitch = voice, rate, pitch
        self._connect_impl = connect
        self._max_idle = max_idle
        self._warm = warm
        self._keepalive_s = keepalive_s
        self._stale_s = stale_s
        self._max_age_s = max_age_s
        self._request_timeout_s = request_timeout_s
        self._tick_s = tick_s
        self._warm_retry_s = warm_retry_s
        self._clock = clock
        # Everything below is only touched on the pool's loop thread.
        self._idle: List[_Conn] = []
        self._connecting = 0
        self._sessions = 0
        self._next_warm_at = 0.0
        self._http: Optional[aiohttp.ClientSession] = None
        self._tasks: Set["asyncio.Task[None]"] = set()
        self._ssl = ssl.create_default_context(cafile=certifi.where())
        self._family = ip_family()
        self.connects = 0  # diagnostics/tests: websocket handshakes so far
        self.hedges = 0  # repeated requests, and how many of them delivered first
        self.hedge_wins = 0

        self._closed = False
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, name="da-edge-tts", daemon=True)
        self._thread.start()
        self._maintainer = asyncio.run_coroutine_threadsafe(self._maintain(), self._loop)

    # ------------------------------------------------------------------ thread-safe API

    def synthesize(self, text: str, *, voice: Optional[str] = None, rate: Optional[str] = None,
                   pitch: Optional[str] = None) -> bytes:
        """MP3 audio of ``text`` (24 kHz mono); blocks the calling thread."""
        audio = bytearray()
        self.synthesize_stream(text, audio.extend, voice=voice, rate=rate, pitch=pitch)
        return bytes(audio)

    def synthesize_stream(self, text: str, on_audio: Callable[[bytes], None], *, voice: Optional[str] = None,
                          rate: Optional[str] = None, pitch: Optional[str] = None,
                          hedge_after_s: Optional[float] = None) -> None:
        """Calls ``on_audio`` with each MP3 fragment as it arrives (on the pool thread); blocks until done.

        ``voice``, ``rate`` and ``pitch`` override the pool's defaults for this request only; connections are
        voice-independent, so one pool serves every session's voice. With ``hedge_after_s``, a request that has
        produced no audio by then is repeated on another connection and the first to deliver audio is kept.
        """
        if self._closed:
            raise EdgeTTSError("edge tts pool is closed")
        config = self._config
        if voice is not None or rate is not None or pitch is not None:
            config = TTSConfig(voice or self._voice, rate or self._rate, "+0%", pitch or self._pitch,
                               "SentenceBoundary")
        work = (self._synthesize(text, on_audio, config) if hedge_after_s is None
                else self._hedged(text, on_audio, config, hedge_after_s))
        future = asyncio.run_coroutine_threadsafe(work, self._loop)
        try:
            future.result(timeout=self._request_timeout_s * 2 + 15)
        except concurrent.futures.TimeoutError:
            future.cancel()
            raise EdgeTTSError("edge tts request timed out") from None

    def open_session(self) -> None:
        """A session started: keep a warm connection from now on."""
        self._call(self._add_sessions, 1)

    def close_session(self) -> None:
        self._call(self._add_sessions, -1)

    def idle_count(self) -> int:
        return asyncio.run_coroutine_threadsafe(self._count_idle(), self._loop).result(5)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._maintainer.cancel()
        with contextlib.suppress(Exception):
            asyncio.run_coroutine_threadsafe(self._shutdown(), self._loop).result(5)
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(5)

    def _call(self, fn: Callable[..., None], *args: Any) -> None:
        if not self._closed:
            self._loop.call_soon_threadsafe(fn, *args)

    # ------------------------------------------------------------------ loop thread

    def _add_sessions(self, delta: int) -> None:
        self._sessions = max(0, self._sessions + delta)
        if delta > 0:
            self._next_warm_at = 0.0
            self._ensure_warm()

    async def _count_idle(self) -> int:
        return len(self._idle)

    async def _synthesize(self, text: str, on_audio: Callable[[bytes], None], config: TTSConfig) -> None:
        chunks = list(_comm.split_text_by_byte_length(
            _comm.escape(_comm.remove_incompatible_characters(text)), _MAX_SSML_BYTES))
        conn = self._take_idle()
        reused = conn is not None
        delivered = False

        def deliver(payload: bytes) -> None:
            nonlocal delivered
            delivered = True
            on_audio(payload)

        while True:
            if conn is None:
                conn = await self._open()
            try:
                for chunk in chunks:
                    await self._request(conn, chunk, deliver, config)
            except asyncio.CancelledError:
                self._spawn_discard(conn)
                raise
            except Exception as exc:
                self._spawn_discard(conn)
                conn = None
                # Audio already handed out cannot be taken back, so only a request that produced nothing is retried.
                if reused and not delivered:
                    logger.info(f"DigitalAvatar TTS: pooled connection failed ({type(exc).__name__}), reconnecting")
                    reused = False
                    continue
                raise
            self._give_back(conn)
            self._ensure_warm()
            return

    async def _hedged(self, text: str, on_audio: Callable[[bytes], None], config: TTSConfig, delay_s: float) -> None:
        winner: Optional[int] = None
        attempts: List["asyncio.Task[None]"] = []

        def deliver_from(index: int) -> Callable[[bytes], None]:
            def deliver(payload: bytes) -> None:
                nonlocal winner
                if winner is None:
                    winner = index
                    for other, attempt in enumerate(attempts):
                        if other != index:
                            attempt.cancel()  # its connection is mid-request, so it is discarded
                    if index:
                        self.hedge_wins += 1
                        logger.info("DigitalAvatar TTS: hedged edge tts request delivered first")
                if winner == index:
                    on_audio(payload)
            return deliver

        attempts.append(self._loop.create_task(self._synthesize(text, deliver_from(0), config)))
        try:
            await asyncio.wait({attempts[0]}, timeout=delay_s)
            if winner is None and not attempts[0].done():
                self.hedges += 1
                attempts.append(self._loop.create_task(self._synthesize(text, deliver_from(1), config)))
            pending = set(attempts)
            failure: Optional[BaseException] = None
            while pending:
                done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
                for attempt in done:
                    if attempt.cancelled():
                        continue
                    error = attempt.exception()
                    if error is None or attempts.index(attempt) == winner:
                        if error is not None:
                            raise error  # audio already handed out cannot switch to the other attempt
                        return
                    failure = failure or error
            raise failure or EdgeTTSError("hedged synthesis produced no audio")
        finally:
            for attempt in attempts:
                attempt.cancel()

    async def _request(self, conn: _Conn, escaped: bytes, on_audio: Callable[[bytes], None],
                       config: TTSConfig) -> None:
        ssml = _comm.mkssml(config, escaped)
        await conn.ws.send_str(_comm.ssml_headers_plus_data(_comm.connect_id(), _comm.date_to_string(), ssml))
        conn.last_activity = self._clock()
        received = False

        async def receive_turn() -> None:
            nonlocal received
            while True:
                message = await conn.ws.receive()
                if message.type == aiohttp.WSMsgType.TEXT:
                    if text_path(message.data) == b"turn.end":
                        return
                elif message.type == aiohttp.WSMsgType.BINARY:
                    headers, payload = parse_binary(message.data)
                    if headers.get(b"Path") == b"audio" and payload:
                        received = True
                        on_audio(payload)
                elif message.type in _CLOSED_TYPES:
                    raise EdgeTTSError(f"websocket {message.type.name.lower()} during synthesis")

        await asyncio.wait_for(receive_turn(), self._request_timeout_s)
        conn.last_activity = self._clock()
        if not received:
            raise EdgeTTSError("no audio received")

    def _usable(self, conn: _Conn, now: float) -> bool:
        return (not conn.ws.closed and now - conn.opened_at < self._max_age_s
                and now - conn.last_activity < self._stale_s)

    def _take_idle(self) -> Optional[_Conn]:
        now = self._clock()
        while self._idle:
            conn = self._idle.pop()  # most recently used first
            if self._usable(conn, now):
                return conn
            self._spawn_discard(conn)
        return None

    def _give_back(self, conn: _Conn) -> None:
        if self._closed or conn.ws.closed or len(self._idle) >= self._max_idle:
            self._spawn_discard(conn)
        else:
            self._idle.append(conn)

    async def _open(self) -> _Conn:
        self._connecting += 1
        started = self._clock()
        try:
            ws = await (self._connect_impl or self._connect_edge)()
            self.connects += 1
            try:
                await ws.send_str(config_message())
            except BaseException:
                self._spawn_discard(_Conn(ws, started, started))
                raise
        finally:
            self._connecting -= 1
        now = self._clock()
        logger.info(f"DigitalAvatar TTS: edge tts connected in {(now - started) * 1000:.0f} ms")
        return _Conn(ws, opened_at=now, last_activity=now)

    async def _connect_edge(self) -> EdgeSocket:
        if self._http is None or self._http.closed:
            self._http = aiohttp.ClientSession(
                connector=aiohttp.TCPConnector(family=self._family), trust_env=True,
                timeout=aiohttp.ClientTimeout(total=None, sock_connect=10, sock_read=None))

        def url() -> str:
            return (f"{WSS_URL}&ConnectionId={_comm.connect_id()}&Sec-MS-GEC={DRM.generate_sec_ms_gec()}"
                    f"&Sec-MS-GEC-Version={SEC_MS_GEC_VERSION}")

        async def attempt() -> EdgeSocket:
            assert self._http is not None
            return await self._http.ws_connect(url(), compress=15, headers=DRM.headers_with_muid(WSS_HEADERS),
                                               ssl=self._ssl)

        try:
            return await attempt()
        except aiohttp.ClientResponseError as exc:
            if exc.status != 403:
                raise
            DRM.handle_client_response_error(exc)  # clock skew: adjust and retry once, like edge_tts
            return await attempt()

    async def _discard(self, conn: _Conn) -> None:
        with contextlib.suppress(Exception):
            await conn.ws.close()

    def _spawn(self, coro: Awaitable[None]) -> None:
        task = self._loop.create_task(coro)  # type: ignore[arg-type]
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _spawn_discard(self, conn: _Conn) -> None:
        self._spawn(self._discard(conn))

    def _ensure_warm(self) -> None:
        now = self._clock()
        if (self._closed or self._sessions == 0 or now < self._next_warm_at
                or len(self._idle) + self._connecting >= self._warm):
            return
        self._spawn(self._prewarm())

    async def _prewarm(self) -> None:
        try:
            conn = await self._open()
        except Exception as exc:
            self._next_warm_at = self._clock() + self._warm_retry_s
            logger.warning(f"DigitalAvatar TTS: edge tts prewarm failed: {type(exc).__name__}: {exc}")
            return
        self._give_back(conn)

    async def _maintain(self) -> None:
        while True:
            await asyncio.sleep(self._tick_s)
            try:
                await self._maintain_once()
            except Exception as exc:
                logger.opt(exception=exc).warning("DigitalAvatar TTS: edge tts pool maintenance failed")

    async def _maintain_once(self) -> None:
        now = self._clock()
        for conn in list(self._idle):
            if conn not in self._idle:  # lent to a request while an earlier keep-alive was being sent
                continue
            if not self._usable(conn, now):
                self._idle.remove(conn)
                self._spawn_discard(conn)
            elif self._sessions and now - conn.last_activity >= self._keepalive_s:
                self._idle.remove(conn)  # not lent to a request while the keep-alive is in flight
                try:
                    await conn.ws.send_str(config_message())
                except Exception:
                    self._spawn_discard(conn)
                else:
                    conn.last_activity = self._clock()
                    self._give_back(conn)
        self._ensure_warm()

    async def _shutdown(self) -> None:
        idle, self._idle = self._idle, []
        for conn in idle:
            await self._discard(conn)
        if self._tasks:
            await asyncio.wait(set(self._tasks), timeout=2)
        if self._http is not None:
            await self._http.close()
