"""Blocking client for the Realita live service (``services/realita-live``), stdlib + numpy only.

Framing matches ``realita_live/wire.py``: 4-byte big-endian header length, JSON header, ``header["bytes"]`` payload.
"""

from __future__ import annotations

import json
import socket
import struct
from typing import Any

import numpy as np

MAX_HEADER_BYTES = 64 * 1024
MAX_PAYLOAD_BYTES = 64 * 1024 * 1024
_LENGTH = struct.Struct(">I")


class RealitaServiceError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


def encode(header: dict[str, Any], payload: bytes = b"") -> bytes:
    body = dict(header)
    body["bytes"] = len(payload)
    raw = json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode()
    if len(raw) > MAX_HEADER_BYTES or len(payload) > MAX_PAYLOAD_BYTES:
        raise ValueError("message too large")
    return _LENGTH.pack(len(raw)) + raw + payload


def _read_exactly(conn: socket.socket, size: int) -> bytes:
    data = bytearray()
    while len(data) < size:
        chunk = conn.recv(min(size - len(data), 1 << 20))
        if not chunk:
            raise ConnectionError("Realita service closed the connection")
        data.extend(chunk)
    return bytes(data)


def read_message(conn: socket.socket) -> tuple[dict[str, Any], bytes]:
    (length,) = _LENGTH.unpack(_read_exactly(conn, _LENGTH.size))
    if not 0 < length <= MAX_HEADER_BYTES:
        raise ConnectionError("invalid header size from Realita service")
    header = json.loads(_read_exactly(conn, length))
    size = header.get("bytes", 0) if isinstance(header, dict) else -1
    if not isinstance(header, dict) or type(size) is not int or not 0 <= size <= MAX_PAYLOAD_BYTES:
        raise ConnectionError("invalid header from Realita service")
    return header, _read_exactly(conn, size) if size else b""


class RealitaClient:
    """One TCP connection; at most one session on it. Not thread-safe: use from a single worker thread."""

    def __init__(self, host: str, port: int, *, token: str = "", connect_timeout_s: float = 3.0) -> None:
        self._token = token
        self._conn = socket.create_connection((host, port), timeout=connect_timeout_s)
        self._conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

    def request(self, header: dict[str, Any], payload: bytes = b"", *,
                timeout_s: float = 10.0) -> tuple[dict[str, Any], bytes]:
        self._conn.settimeout(timeout_s)
        self._conn.sendall(encode(header, payload))
        reply, body = read_message(self._conn)
        if reply.get("type") == "error":
            raise RealitaServiceError(str(reply.get("code")), str(reply.get("message")))
        return reply, body

    def hello(self) -> dict[str, Any]:
        return self.request({"type": "hello"})[0]

    def start(self, png: bytes, *, width: int, height: int, seed: int, max_seconds: float,
              timeout_s: float = 180.0) -> dict[str, Any]:
        header = {"type": "start", "token": self._token, "width": width, "height": height, "seed": seed,
                  "max_seconds": max_seconds}
        return self.request(header, png, timeout_s=timeout_s)[0]

    def chunk(self, index: int, samples: np.ndarray, motion: str | None, *,
              timeout_s: float = 30.0) -> tuple[dict[str, Any], np.ndarray | None]:
        pcm = np.ascontiguousarray(samples, dtype="<f4").tobytes()
        reply, body = self.request({"type": "chunk", "index": index, "motion": motion}, pcm, timeout_s=timeout_s)
        count, height, width = (int(reply.get(key, 0)) for key in ("count", "height", "width"))
        if count == 0:
            return reply, None
        if len(body) != count * height * width * 3:
            raise ConnectionError("frame payload does not match its header")
        return reply, np.frombuffer(body, dtype=np.uint8).reshape(count, height, width, 3)

    def close(self) -> None:
        try:
            self._conn.close()
        except OSError:
            pass


def describe_motions(host: str, port: int, *, timeout_s: float = 2.0) -> list[dict[str, Any]] | None:
    """The service's preset motions, or None when it is unreachable or still loading."""
    try:
        client = RealitaClient(host, port, connect_timeout_s=timeout_s)
    except OSError:
        return None
    try:
        hello = client.request({"type": "hello"}, timeout_s=timeout_s)[0]
    except (OSError, ConnectionError, RealitaServiceError, ValueError):
        return None
    finally:
        client.close()
    motions = hello.get("motions")
    return motions if hello.get("ready") and isinstance(motions, list) else None
