"""One-use portrait staging for the trusted orchestrator on the OAC host."""

from __future__ import annotations

import io
import math
import re
import secrets
import threading
from collections.abc import Callable
from dataclasses import dataclass
from ipaddress import ip_address
from typing import TYPE_CHECKING, Any, Generic, Literal, TypeVar

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from loguru import logger
from PIL import Image, ImageOps
from starlette.concurrency import run_in_threadpool

if TYPE_CHECKING:
    from da_bridge.flashhead_portrait_framing import FaceRegion, PortraitOverlay, PortraitScene, WholeScene

    OverlayFramer = Callable[[Image.Image, bool], tuple[Image.Image, PortraitOverlay] | None]
    SceneFramer = Callable[[Image.Image, FaceRegion | None], tuple[Image.Image, PortraitScene] | None]
    WholeSceneFramer = Callable[[Image.Image], tuple[Image.Image, WholeScene]]

MAX_PORTRAIT_BYTES = 5 * 1024 * 1024
_MAX_INPUT_SIDE = 4096
_PORTRAIT_SIDE = 1024
_FORMATS = {"image/jpeg": "JPEG", "image/png": "PNG"}
_RTC_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
_PORTRAIT_PATH = "/internal/v1/portraits/{webrtc_id}"
_MOTION_PATH = "/internal/v1/sessions/{webrtc_id}/motion"
_MOTION_ID = re.compile(r"[a-z][a-z0-9_]{0,31}")
_VOICE_PREVIEW_PATH = "/internal/v1/tts/preview"
Portrait = TypeVar("Portrait")


class VoicePreviewBusy(RuntimeError):
    """A preview was requested before the rate limit allows another synthesis."""


@dataclass
class _StagedPortrait(Generic[Portrait]):
    prepared: Portrait | None
    timeout: threading.Timer


class PendingPortraits(Generic[Portrait]):
    def __init__(self, *, ttl_s: float = 120, capacity: int = 4) -> None:
        self._ttl_s = ttl_s
        self._capacity = capacity
        self._entries: dict[str, _StagedPortrait[Portrait]] = {}
        self._lock = threading.Lock()

    def put(self, webrtc_id: str, prepared: Portrait | None) -> bool:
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


def _decode_portrait(content: bytes, format_name: str, *, require_square: bool) -> Image.Image:
    try:
        with Image.open(io.BytesIO(content), formats=(format_name,)) as image:
            if (min(image.size) < 1 or max(image.size) > _MAX_INPUT_SIDE
                    or getattr(image, "n_frames", 1) != 1):
                raise ValueError("expected a single JPEG or PNG with dimensions up to 4096 pixels")
            rgb = ImageOps.exif_transpose(image).convert("RGB")
            if require_square and rgb.width != rgb.height:
                raise ValueError("expected a square image for manual framing")
            return rgb
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise ValueError("invalid or unsupported portrait image") from exc


def _encode_portrait(rgb: Image.Image) -> bytes:
    rgb.thumbnail((_PORTRAIT_SIDE, _PORTRAIT_SIDE), Image.Resampling.LANCZOS)
    # Save pixel data alone so the in-memory portrait does not retain EXIF or other source data.
    clean = Image.new("RGB", rgb.size)
    clean.paste(rgb)
    output = io.BytesIO()
    clean.save(output, format="JPEG", quality=90)
    return output.getvalue()


def _normalize_portrait(content: bytes, format_name: str,
                        frame_image: Callable[[Image.Image], Image.Image] | None = None, *,
                        require_square: bool = False) -> bytes:
    rgb = _decode_portrait(content, format_name, require_square=require_square)
    return _encode_portrait(frame_image(rgb) if frame_image is not None else rgb)


def _normalize_composite(content: bytes, format_name: str,
                         frame: Callable[[Image.Image], tuple[Image.Image, PortraitOverlay | PortraitScene] | None], *,
                         require_square: bool = False) -> tuple[bytes | None, PortraitOverlay | PortraitScene | None]:
    result = frame(_decode_portrait(content, format_name, require_square=require_square))
    if result is None:
        return None, None
    cropped, overlay = result
    return _encode_portrait(cropped), overlay


def _normalize_whole_scene(content: bytes, format_name: str, frame: WholeSceneFramer) -> tuple[bytes, WholeScene]:
    canvas, mapping = frame(_decode_portrait(content, format_name, require_square=False))
    # The framer already returns the exact model canvas, with EXIF orientation applied.
    output = io.BytesIO()
    canvas.save(output, format="PNG")
    return output.getvalue(), mapping


def _render_whole_scene(content: bytes, format_name: str,
                        prepare: Callable[[Image.Image], tuple[Portrait, WholeScene] | None],
                        ) -> tuple[Portrait, WholeScene] | None:
    image = _decode_portrait(content, format_name, require_square=False)
    try:
        return prepare(image)
    except Exception as exc:
        # The FlashHead canvas path still serves the photo, so a renderer fault is not a client error.
        logger.opt(exception=exc).warning("Whole-scene renderer failed; using the FlashHead canvas")
        return None


def _parse_face_region(value: str | None) -> FaceRegion | None:
    if value is None:
        return None
    try:
        x, y, width, height = map(float, value.split(","))
    except ValueError as exc:
        raise ValueError("face region must have four normalized coordinates") from exc
    if (not all(math.isfinite(coordinate) and 0 <= coordinate <= 1 for coordinate in (x, y, width, height))
            or width <= 0 or height <= 0 or x + width > 1 or y + height > 1):
        raise ValueError("face region must fit within the normalized image")
    return x, y, width, height


def mount_portrait_routes(app: FastAPI, token: str, *, store: PendingPortraits[Portrait],
                         prepare: Callable[[bytes], Portrait],
                         frame_image: Callable[[Image.Image], Image.Image] | None = None,
                         frame_overlay: OverlayFramer | None = None,
                         frame_scene: SceneFramer | None = None,
                         frame_whole_scene: WholeSceneFramer | None = None,
                         prepare_painting: Callable[
                             [Image.Image, FaceRegion | None], tuple[Portrait, PortraitScene | None],
                         ] | None = None,
                         prepare_layered_painting: Callable[
                             [Image.Image, FaceRegion | None], tuple[Portrait, PortraitScene | None],
                         ] | None = None,
                         prepare_whole_scene: Callable[
                             [Image.Image], tuple[Portrait, WholeScene] | None,
                         ] | None = None,
                         parse_voice: Callable[[str | None, str | None, str | None], Any] | None = None,
                         stage_voice: Callable[[str, Any, Portrait | None], None] | None = None,
                         preview_voice: Callable[[Any], bytes] | None = None,
                         whole_scene_motions: Callable[[], list[dict[str, Any]] | None] | None = None,
                         request_motion: Callable[[str, str], bool] | None = None) -> None:
    if not token:
        raise ValueError("DA_INTERNAL_LLM_KEY is required for session portraits")
    authorization = f"Bearer {token}".encode()

    def authorize_peer(request: Request) -> None:
        peer = request.client
        try:
            local = peer is not None and ip_address(peer.host).is_loopback
        except ValueError:
            local = False
        if not local:
            raise HTTPException(status_code=404)
        if not secrets.compare_digest(request.headers.get("authorization", "").encode(), authorization):
            raise HTTPException(status_code=401)

    def authorize(request: Request, webrtc_id: str) -> None:
        authorize_peer(request)
        if _RTC_ID.fullmatch(webrtc_id) is None:
            raise HTTPException(status_code=422, detail="invalid WebRTC ID")

    if preview_voice is not None and parse_voice is not None:
        @app.post(_VOICE_PREVIEW_PATH, include_in_schema=False)
        async def voice_preview(request: Request, voice: str | None = None, rate: str | None = None,
                                pitch: str | None = None) -> Response:
            authorize_peer(request)
            try:
                choice = parse_voice(voice, rate, pitch)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            try:
                audio = await run_in_threadpool(preview_voice, choice)
            except VoicePreviewBusy as exc:
                raise HTTPException(status_code=429, detail="voice preview rate limited") from exc
            except Exception as exc:
                logger.opt(exception=exc).warning("Voice preview failed")
                raise HTTPException(status_code=502, detail="could not synthesize the preview") from exc
            return Response(audio, media_type="audio/mpeg")

    @app.put(_PORTRAIT_PATH, status_code=204, include_in_schema=False)
    async def put_portrait(webrtc_id: str, request: Request, framing: Literal["auto", "manual"] = "auto",
                           layout: Literal["full", "overlay", "scene", "whole_scene"] = "full",
                           face_region: str | None = None,
                           renderer: Literal["flashhead", "painting", "painting_layers"] = "flashhead",
                           voice: str | None = None, rate: str | None = None, pitch: str | None = None) -> Response:
        authorize(request, webrtc_id)
        voice_choice = None
        if parse_voice is not None and stage_voice is not None:
            try:
                voice_choice = parse_voice(voice, rate, pitch)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        if renderer != "flashhead" and layout != "scene":
            raise HTTPException(status_code=422, detail="painting renderer requires scene layout")
        painting = (prepare_layered_painting or prepare_painting) if renderer == "painting_layers" else prepare_painting
        if ((layout == "overlay" and frame_overlay is None)
                or (layout == "scene" and renderer == "flashhead" and frame_scene is None)
                or (layout == "whole_scene" and frame_whole_scene is None and prepare_whole_scene is None)
                or (renderer != "flashhead" and painting is None)):
            raise HTTPException(status_code=404)
        manual = framing == "manual"
        if layout == "scene" and manual:
            raise HTTPException(status_code=422, detail="scene layout accepts a face region on the complete image")
        if layout == "whole_scene" and manual:
            raise HTTPException(status_code=422, detail="whole scene layout requires automatic fitting")
        if face_region is not None and layout != "scene":
            raise HTTPException(status_code=422, detail="face region requires scene layout")
        try:
            region = _parse_face_region(face_region)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        mime_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        format_name = _FORMATS.get(mime_type)
        if format_name is None:
            raise HTTPException(status_code=422, detail="expected JPEG or PNG")
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > MAX_PORTRAIT_BYTES:
                raise HTTPException(status_code=413, detail="portrait is larger than 5 MiB")
            data.extend(chunk)
        overlay: PortraitOverlay | PortraitScene | WholeScene | None = None
        normalized: bytes | None = None
        prepared: Portrait | None = None
        try:
            if renderer != "flashhead" and painting is not None:
                def decode_painting() -> tuple[Portrait, PortraitScene | None]:
                    return painting(_decode_portrait(bytes(data), format_name, require_square=False), region)

                prepared, overlay = await run_in_threadpool(decode_painting)
            elif layout == "whole_scene":
                rendered = None if prepare_whole_scene is None else await run_in_threadpool(
                    _render_whole_scene, bytes(data), format_name, prepare_whole_scene)
                if rendered is not None:
                    prepared, overlay = rendered
                elif frame_whole_scene is not None:
                    normalized, overlay = await run_in_threadpool(_normalize_whole_scene, bytes(data), format_name,
                                                                  frame_whole_scene)
                else:
                    raise ValueError("no face found for the whole-scene renderer")
            elif layout == "scene" and frame_scene is not None:
                normalized, overlay = await run_in_threadpool(_normalize_composite, bytes(data), format_name,
                                                              lambda image: frame_scene(image, region))
            elif layout == "overlay" and frame_overlay is not None:
                normalized, overlay = await run_in_threadpool(_normalize_composite, bytes(data), format_name,
                                                              lambda image: frame_overlay(image, manual),
                                                              require_square=manual)
            else:
                normalized = await run_in_threadpool(_normalize_portrait, bytes(data), format_name,
                                                     None if manual else frame_image, require_square=manual)
                if manual:
                    logger.info("FlashHead portrait framing status=manual")
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        try:
            # A missing face still reserves the RTC ID. On session start it uses the default stream for audio.
            if normalized is not None:
                prepared = await run_in_threadpool(prepare, normalized)
        except Exception as exc:
            logger.opt(exception=exc).warning("FlashHead portrait preparation failed")
            raise HTTPException(status_code=502, detail="could not prepare portrait") from exc
        if not store.put(webrtc_id, prepared):
            raise HTTPException(status_code=409, detail="portrait registration is busy")
        if stage_voice is not None and voice_choice is not None:
            stage_voice(webrtc_id, voice_choice, prepared)
        if renderer != "flashhead":
            has_layers = renderer == "painting_layers" and overlay is not None and "layers" in overlay
            actual_renderer = "painting_layers" if has_layers else "painting"
            return JSONResponse({"portrait_overlay": overlay, "portrait_renderer": actual_renderer})
        if layout == "whole_scene":
            body: dict[str, Any] = {"portrait_overlay": overlay, "portrait_renderer": "whole_scene"}
            motions = None
            if prepared is not None and whole_scene_motions is not None:
                motions = await run_in_threadpool(whole_scene_motions)
            if motions:
                body["avatar_motions"] = motions
            return JSONResponse(body)
        if layout in {"overlay", "scene"}:
            return JSONResponse({"portrait_overlay": overlay})
        return Response(status_code=204)

    if request_motion is not None:
        @app.post(_MOTION_PATH, status_code=202, include_in_schema=False)
        async def post_motion(webrtc_id: str, request: Request) -> Response:
            authorize(request, webrtc_id)
            try:
                body = await request.json()
            except ValueError as exc:
                raise HTTPException(status_code=422, detail="expected a JSON body") from exc
            motion = body.get("motion") if isinstance(body, dict) else None
            if not isinstance(motion, str) or _MOTION_ID.fullmatch(motion) is None:
                raise HTTPException(status_code=422, detail="invalid motion id")
            if not await run_in_threadpool(request_motion, webrtc_id, motion):
                raise HTTPException(status_code=404, detail="no live session accepts motions")
            return Response(status_code=202)

    @app.delete(_PORTRAIT_PATH, status_code=204, include_in_schema=False)
    async def delete_portrait(webrtc_id: str, request: Request) -> Response:
        authorize(request, webrtc_id)
        store.take(webrtc_id)
        return Response(status_code=204)
