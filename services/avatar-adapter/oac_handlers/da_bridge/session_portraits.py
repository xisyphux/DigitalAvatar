"""One-use portrait staging for the trusted orchestrator on the OAC host."""

from __future__ import annotations

import io
import re
import secrets
import threading
from collections.abc import Callable
from dataclasses import dataclass
from ipaddress import ip_address
from typing import Generic, TypeVar

from fastapi import FastAPI, HTTPException, Request, Response
from loguru import logger
from PIL import Image, ImageOps
from starlette.concurrency import run_in_threadpool

MAX_PORTRAIT_BYTES = 5 * 1024 * 1024
_MAX_INPUT_SIDE = 4096
_PORTRAIT_SIDE = 1024
_FORMATS = {"image/jpeg": "JPEG", "image/png": "PNG"}
_RTC_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
_PORTRAIT_PATH = "/internal/v1/portraits/{webrtc_id}"
Portrait = TypeVar("Portrait")


@dataclass
class _StagedPortrait(Generic[Portrait]):
    prepared: Portrait
    timeout: threading.Timer


class PendingPortraits(Generic[Portrait]):
    def __init__(self, *, ttl_s: float = 120, capacity: int = 4) -> None:
        self._ttl_s = ttl_s
        self._capacity = capacity
        self._entries: dict[str, _StagedPortrait[Portrait]] = {}
        self._lock = threading.Lock()

    def put(self, webrtc_id: str, prepared: Portrait) -> bool:
        with self._lock:
            if webrtc_id in self._entries or len(self._entries) >= self._capacity:
                return False

            def expire() -> None:
                with self._lock:
                    entry = self._entries.get(webrtc_id)
                    if entry is not None and entry.timeout is timeout:
                        self._entries.pop(webrtc_id)

            timeout = threading.Timer(self._ttl_s, expire)
            timeout.daemon = True
            self._entries[webrtc_id] = _StagedPortrait(prepared, timeout)
            timeout.start()
            return True

    def take(self, webrtc_id: str) -> Portrait | None:
        with self._lock:
            entry = self._entries.pop(webrtc_id, None)
            if entry is None:
                return None
            entry.timeout.cancel()
            return entry.prepared


def _normalize_portrait(content: bytes, format_name: str) -> bytes:
    try:
        with Image.open(io.BytesIO(content), formats=(format_name,)) as image:
            if (min(image.size) < 1 or max(image.size) > _MAX_INPUT_SIDE
                    or getattr(image, "n_frames", 1) != 1):
                raise ValueError("expected a single JPEG or PNG with dimensions up to 4096 pixels")
            rgb = ImageOps.exif_transpose(image).convert("RGB")
            rgb.thumbnail((_PORTRAIT_SIDE, _PORTRAIT_SIDE), Image.Resampling.LANCZOS)
            # Save pixel data alone so the in-memory portrait does not retain EXIF or other source data.
            clean = Image.new("RGB", rgb.size)
            clean.paste(rgb)
            output = io.BytesIO()
            clean.save(output, format="JPEG", quality=90)
            return output.getvalue()
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise ValueError("invalid or unsupported portrait image") from exc


def mount_portrait_routes(app: FastAPI, token: str, *, store: PendingPortraits[Portrait],
                         prepare: Callable[[bytes], Portrait]) -> None:
    if not token:
        raise ValueError("DA_INTERNAL_LLM_KEY is required for session portraits")
    authorization = f"Bearer {token}".encode()

    def authorize(request: Request, webrtc_id: str) -> None:
        peer = request.client
        try:
            local = peer is not None and ip_address(peer.host).is_loopback
        except ValueError:
            local = False
        if not local:
            raise HTTPException(status_code=404)
        if not secrets.compare_digest(request.headers.get("authorization", "").encode(), authorization):
            raise HTTPException(status_code=401)
        if _RTC_ID.fullmatch(webrtc_id) is None:
            raise HTTPException(status_code=422, detail="invalid WebRTC ID")

    @app.put(_PORTRAIT_PATH, status_code=204, include_in_schema=False)
    async def put_portrait(webrtc_id: str, request: Request) -> Response:
        authorize(request, webrtc_id)
        mime_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        format_name = _FORMATS.get(mime_type)
        if format_name is None:
            raise HTTPException(status_code=422, detail="expected JPEG or PNG")
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > MAX_PORTRAIT_BYTES:
                raise HTTPException(status_code=413, detail="portrait is larger than 5 MiB")
            data.extend(chunk)
        try:
            normalized = await run_in_threadpool(_normalize_portrait, bytes(data), format_name)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        try:
            prepared = await run_in_threadpool(prepare, normalized)
        except Exception as exc:
            logger.opt(exception=exc).warning("FlashHead portrait preparation failed")
            raise HTTPException(status_code=502, detail="could not prepare portrait") from exc
        if not store.put(webrtc_id, prepared):
            raise HTTPException(status_code=409, detail="portrait registration is busy")
        return Response(status_code=204)

    @app.delete(_PORTRAIT_PATH, status_code=204, include_in_schema=False)
    async def delete_portrait(webrtc_id: str, request: Request) -> Response:
        authorize(request, webrtc_id)
        store.take(webrtc_id)
        return Response(status_code=204)
