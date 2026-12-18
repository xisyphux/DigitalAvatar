"""Container health check: exit 0 when the service answers ``ping`` with ready=true."""

from __future__ import annotations

import os
import socket
import struct
import sys

from realita_live import wire


def main() -> int:
    port = int(os.environ.get("REALITA_PORT", "8390"))
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=3) as conn:
            conn.sendall(wire.encode({"type": "ping"}))
            data = b""
            while len(data) < 4:
                chunk = conn.recv(4 - len(data))
                if not chunk:
                    return 1
                data += chunk
            (length,) = struct.unpack(">I", data)
            raw = b""
            while len(raw) < length:
                chunk = conn.recv(length - len(raw))
                if not chunk:
                    return 1
                raw += chunk
            header = wire.decode_header(raw)
    except (OSError, wire.WireError):
        return 1
    return 0 if header.get("type") == "pong" and header.get("ready") else 1


if __name__ == "__main__":
    sys.exit(main())
