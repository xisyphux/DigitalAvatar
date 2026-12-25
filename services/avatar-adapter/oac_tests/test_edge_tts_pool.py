"""EdgeTTSPool against a fake Edge TTS websocket (no network)."""

from __future__ import annotations

import asyncio
import json
import re
import threading
import time

import aiohttp
import pytest
from da_bridge.edge_tts_pool import EdgeTTSError, EdgeTTSPool, config_message, parse_binary


class FakeSocket:
    def __init__(self, delay_s: float = 0.0, config_delay_s: float = 0.0) -> None:
        self.sent: list[str] = []
        self.inbox: asyncio.Queue = asyncio.Queue()
        self.delay_s = delay_s
        self.config_delay_s = config_delay_s
        self.dead = False
        self._closed = False

    @property
    def closed(self) -> bool:
        return self._closed

    async def send_str(self, data: str) -> None:
        if self.dead or self._closed:
            raise ConnectionResetError("Cannot write to closing transport")
        self.sent.append(data)
        if "Path:speech.config" in data and self.config_delay_s:
            await asyncio.sleep(self.config_delay_s)
        if "Path:ssml" in data:
            text = re.search(r"<prosody[^>]*>(.*)</prosody>", data).group(1)
            asyncio.get_running_loop().call_later(self.delay_s, self._reply, text)

    def _reply(self, text: str) -> None:
        header = b"X-RequestId:r\r\nContent-Type:audio/mpeg\r\nPath:audio"
        frame = len(header).to_bytes(2, "big") + header + text.encode()
        text_type, binary_type = aiohttp.WSMsgType.TEXT, aiohttp.WSMsgType.BINARY
        self.inbox.put_nowait(aiohttp.WSMessage(text_type, "X-RequestId:r\r\nPath:turn.start\r\n\r\n{}", None))
        self.inbox.put_nowait(aiohttp.WSMessage(binary_type, frame, None))
        self.inbox.put_nowait(aiohttp.WSMessage(text_type, "X-RequestId:r\r\nPath:turn.end\r\n\r\n{}", None))

    async def receive(self) -> aiohttp.WSMessage:
        return await self.inbox.get()

    async def close(self) -> None:
        self._closed = True

    def configs(self) -> int:
        return sum("Path:speech.config" in m for m in self.sent)


class FakeService:
    def __init__(self, delay_s: float = 0.0, config_delay_s: float = 0.0) -> None:
        self.sockets: list[FakeSocket] = []
        self.delay_s = delay_s
        self.config_delay_s = config_delay_s

    async def connect(self) -> FakeSocket:
        socket = FakeSocket(self.delay_s, self.config_delay_s)
        self.sockets.append(socket)
        return socket


def _wait_for(predicate, timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


@pytest.fixture
def make_pool():
    pools: list[EdgeTTSPool] = []

    def make(service: FakeService, **kwargs) -> EdgeTTSPool:
        pool = EdgeTTSPool("zh-CN-XiaoxiaoNeural", connect=service.connect, **kwargs)
        pools.append(pool)
        return pool

    yield make
    for pool in pools:
        pool.close()


def test_parse_binary_splits_headers_and_payload() -> None:
    header = b"X-RequestId:r\r\nPath:audio"
    headers, payload = parse_binary(len(header).to_bytes(2, "big") + header + b"mp3")
    assert headers[b"Path"] == b"audio" and payload == b"mp3"


def test_config_message_carries_valid_json() -> None:
    head, _, body = config_message().partition("\r\n\r\n")
    assert "Path:speech.config" in head
    assert json.loads(body)["context"]["synthesis"]["audio"]["outputFormat"] == "audio-24khz-48kbitrate-mono-mp3"


def test_pool_reuses_one_connection_for_sequential_requests(make_pool) -> None:
    service = FakeService()
    pool = make_pool(service)
    assert pool.synthesize("你好！") == "你好！".encode()
    assert pool.synthesize("a<b") == b"a&lt;b"
    assert len(service.sockets) == 1
    socket = service.sockets[0]
    assert "Path:speech.config" in socket.sent[0]
    assert sum("Path:ssml" in m for m in socket.sent) == 2


def test_pool_sends_configured_rate_and_pitch(make_pool) -> None:
    service = FakeService()
    pool = make_pool(service, rate="+15%", pitch="-10Hz")
    assert pool.synthesize("你好！") == "你好！".encode()
    ssml = next(message for message in service.sockets[0].sent if "Path:ssml" in message)
    assert "rate='+15%'" in ssml
    assert "pitch='-10Hz'" in ssml


def test_hedged_request_keeps_only_the_first_connection_to_deliver_audio(make_pool) -> None:
    class SlowFirstService(FakeService):
        async def connect(self) -> FakeSocket:
            socket = FakeSocket(delay_s=1.5 if not self.sockets else 0.0)
            self.sockets.append(socket)
            return socket

    service = SlowFirstService()
    pool = make_pool(service)
    started = time.monotonic()
    assert pool.synthesize_stream("你好！", (audio := bytearray()).extend, hedge_after_s=0.1) is None
    assert bytes(audio) == "你好！".encode()  # one copy: the slow attempt was cancelled before it delivered
    assert time.monotonic() - started < 1.0
    assert (pool.hedges, pool.hedge_wins) == (1, 1)
    assert _wait_for(lambda: service.sockets[0].closed)  # cancelled mid-request, so not reused

    fast = FakeService()
    quick = make_pool(fast)
    assert quick.synthesize("你好！") == "你好！".encode()
    quick.synthesize_stream("再见。", (audio := bytearray()).extend, hedge_after_s=0.2)
    assert bytes(audio) == "再见。".encode() and quick.hedges == 0 and len(fast.sockets) == 1


def test_hedged_request_fails_only_when_every_attempt_fails(make_pool) -> None:
    class DeadOnSsml(FakeService):
        async def connect(self) -> FakeSocket:
            socket = await super().connect()
            socket.dead = True
            return socket

    pool = make_pool(DeadOnSsml())
    with pytest.raises((ConnectionResetError, EdgeTTSError)):
        pool.synthesize_stream("你好！", lambda _audio: None, hedge_after_s=0.05)


def test_pool_overrides_voice_per_request_on_a_shared_connection(make_pool) -> None:
    service = FakeService()
    pool = make_pool(service, rate="+15%")
    assert pool.synthesize("你好！", voice="zh-CN-YunxiNeural", pitch="+5Hz") == "你好！".encode()
    assert pool.synthesize("再见。") == "再见。".encode()
    assert len(service.sockets) == 1
    first, second = (message for message in service.sockets[0].sent if "Path:ssml" in message)
    assert "(zh-CN, YunxiNeural)" in first and "rate='+15%'" in first and "pitch='+5Hz'" in first
    assert "(zh-CN, XiaoxiaoNeural)" in second and "rate='+15%'" in second and "pitch='+0Hz'" in second


def test_pool_retries_a_dead_pooled_connection_once(make_pool) -> None:
    service = FakeService()
    pool = make_pool(service)
    pool.synthesize("一")
    service.sockets[0].dead = True  # the service dropped it while idle
    assert pool.synthesize("二") == "二".encode()
    assert len(service.sockets) == 2


def test_pool_streams_fragments_and_never_replays_audio_already_delivered(make_pool) -> None:
    class DiesMidSentence(FakeSocket):
        def _reply(self, text: str) -> None:
            super()._reply(text)
            if text == "二":
                start, audio, _end = (self.inbox.get_nowait() for _ in range(3))
                for message in (start, audio, aiohttp.WSMessage(aiohttp.WSMsgType.CLOSED, None, None)):
                    self.inbox.put_nowait(message)  # the connection drops after the first audio fragment

    class Service(FakeService):
        async def connect(self) -> FakeSocket:
            socket = DiesMidSentence(self.delay_s)
            self.sockets.append(socket)
            return socket

    service = Service()
    pool = make_pool(service)
    pieces: list[bytes] = []
    pool.synthesize_stream("一", pieces.append)
    assert pieces == ["一".encode()]
    with pytest.raises(Exception, match="closed during synthesis"):
        pool.synthesize_stream("二", pieces.append)
    assert pieces == ["一".encode(), "二".encode()]
    assert len(service.sockets) == 1


def test_pool_does_not_retry_a_failing_fresh_connection(make_pool) -> None:
    class DeadOnSsml(FakeService):
        async def connect(self) -> FakeSocket:
            socket = await super().connect()
            original = socket.send_str

            async def send_str(data: str) -> None:
                if "Path:ssml" in data:
                    raise ConnectionResetError("boom")
                await original(data)

            socket.send_str = send_str
            return socket

    service = DeadOnSsml()
    pool = make_pool(service)
    with pytest.raises(ConnectionResetError):
        pool.synthesize("你好")
    assert len(service.sockets) == 1
    assert pool.idle_count() == 0


def test_pool_prewarms_and_keeps_alive_only_while_a_session_is_active(make_pool) -> None:
    service = FakeService()
    pool = make_pool(service, keepalive_s=0.05, tick_s=0.02, stale_s=0.3)
    assert pool.idle_count() == 0
    pool.open_session()
    assert _wait_for(lambda: pool.idle_count() == 1)
    socket = service.sockets[0]
    assert _wait_for(lambda: socket.configs() >= 3), "speech.config keep-alives while the session is open"
    pool.synthesize("你好")
    assert sum("Path:ssml" in m for m in socket.sent) == 1, "the warm connection serves the first sentence"

    pool.close_session()
    assert _wait_for(lambda: all(s.closed for s in service.sockets)), "idle connections expire without a session"
    assert pool.idle_count() == 0
    opened = len(service.sockets)
    time.sleep(0.1)
    assert len(service.sockets) == opened, "no re-warming without a session"


def test_pool_maintenance_survives_a_request_discarding_a_connection_during_a_keepalive(make_pool) -> None:
    service = FakeService(config_delay_s=0.15)
    pool = make_pool(service, warm=2, keepalive_s=0.05, tick_s=0.02, stale_s=5)
    pool.open_session()
    assert _wait_for(lambda: pool.idle_count() == 2)
    assert _wait_for(lambda: pool.idle_count() == 1), "a keep-alive is in flight"
    for socket in service.sockets:
        socket.dead = True  # the in-flight keep-alive already passed its send
    # Takes and discards the other connection while it is still in the keep-alive loop's snapshot.
    assert pool.synthesize("你好") == "你好".encode()
    assert len(service.sockets) == 3, "retried on a fresh connection"
    sent = sum(s.configs() for s in service.sockets)
    assert _wait_for(lambda: sum(s.configs() for s in service.sockets) >= sent + 2), "maintenance keeps running"


def test_pool_serves_concurrent_requests_on_separate_connections(make_pool) -> None:
    service = FakeService(delay_s=0.1)
    pool = make_pool(service, max_idle=2)
    results: list[bytes] = []
    threads = [threading.Thread(target=lambda i=i: results.append(pool.synthesize(f"句{i}"))) for i in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5)
    assert sorted(results) == sorted(f"句{i}".encode() for i in range(3))
    assert len(service.sockets) == 3
    assert pool.idle_count() == 2
    assert _wait_for(lambda: sum(s.closed for s in service.sockets) == 1), "surplus connection closed"


def test_connections_use_ipv4_unless_configured(monkeypatch) -> None:
    import socket

    from da_bridge.edge_tts_pool import ip_family

    monkeypatch.delenv("DA_EDGE_TTS_IP_FAMILY", raising=False)
    assert ip_family() == socket.AF_INET
    assert ip_family("auto") == 0 and ip_family("IPv6") == socket.AF_INET6 and ip_family("bogus") == socket.AF_INET
