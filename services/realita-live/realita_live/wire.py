"""Length-prefixed messages between OAC's Realita processor and this service (stdlib only).

One message is a 4-byte big-endian header length, a UTF-8 JSON object, then ``header["bytes"]`` payload bytes.
``da_bridge/realita_client.py`` implements the same framing on the OAC side; tests check both against each other.
"""

from __future__ import annotations

import asyncio
import json
import struct
from typing import Any

PROTOCOL_VERSION = 1
MAX_HEADER_BYTES = 64 * 1024
# One 17-frame chunk of RGB at the largest accepted canvas, plus headroom.
MAX_PAYLOAD_BYTES = 64 * 1024 * 1024
_LENGTH = struct.Struct(">I")


class WireError(ValueError):
    """The peer sent a malformed or oversized message."""


def encode(header: dict[str, Any], payload: bytes = b"") -> bytes:
    body = dict(header)
    body["bytes"] = len(payload)
    raw = json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode()
    if len(raw) > MAX_HEADER_BYTES or len(payload) > MAX_PAYLOAD_BYTES:
        raise WireError("message too large")
    return _LENGTH.pack(len(raw)) + raw + payload


def decode_header(raw: bytes) -> dict[str, Any]:
    try:
        header = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise WireError("header is not JSON") from exc
    if not isinstance(header, dict) or not isinstance(header.get("type"), str):
        raise WireError("header must be an object with a string type")
    size = header.get("bytes", 0)
    if type(size) is not int or not 0 <= size <= MAX_PAYLOAD_BYTES:
        raise WireError("invalid payload size")
    return header


async def read_message(reader: asyncio.StreamReader) -> tuple[dict[str, Any], bytes]:
    (length,) = _LENGTH.unpack(await reader.readexactly(_LENGTH.size))
    if not 0 < length <= MAX_HEADER_BYTES:
        raise WireError("invalid header size")
    header = decode_header(await reader.readexactly(length))
    payload = await reader.readexactly(header.get("bytes", 0)) if header.get("bytes", 0) else b""
    return header, payload
