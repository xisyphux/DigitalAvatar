"""Signaling proxy for OAC's fastrtc endpoint (`POST /webrtc/offer`).

Why proxy instead of letting clients hit OAC directly?
* the orchestrator authenticates the client and *forces* ``webrtc_id`` to the caller's session id,
  so a client can never attach to someone else's avatar session;
* OAC does not send CORS headers, which the desktop (``app://desktop``) and web clients need;
* OAC's HTTP port stays private — only WebRTC media (UDP/TURN) must be reachable.
"""

from __future__ import annotations

import base64
import contextlib
import struct
from dataclasses import dataclass
from typing import Annotated, Any, Literal, Self

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

PORTRAIT_CONTENT_TYPES = frozenset({"image/jpeg", "image/png"})
MAX_PORTRAIT_BYTES = 5 * 1024 * 1024
PortraitFraming = Literal["auto", "manual"]
PortraitLayout = Literal["full", "overlay", "scene", "whole_scene"]
PortraitRenderer = Literal["flashhead", "painting", "painting_layers"]
# Shape checks only; the avatar engine owns the offered voice list and the rate/pitch ranges.
VOICE_PATTERN = r"^zh-[A-Z]{2}(-[a-z]+)?-[A-Za-z]{2,32}Neural$"
VOICE_RATE_PATTERN = r"^[+-]\d{1,3}%$"
VOICE_PITCH_PATTERN = r"^[+-]\d{1,2}Hz$"
MAX_VOICE_PREVIEW_BYTES = 512 * 1024


@dataclass(frozen=True)
class SpeechVoice:
    """Edge TTS voice settings; ``None`` keeps the engine default (or its animal default)."""

    voice: str | None = None
    rate: str | None = None
    pitch: str | None = None

    def params(self) -> dict[str, str]:
        return {name: value for name, value in (("voice", self.voice), ("rate", self.rate), ("pitch", self.pitch))
                if value is not None}


@dataclass(frozen=True)
class AvatarPortrait:
    content_type: str
    data: bytes
    framing: PortraitFraming = "auto"
    layout: PortraitLayout = "full"
    face_region: _NormalizedRect | None = None
    renderer: PortraitRenderer = "flashhead"
    voice: SpeechVoice = SpeechVoice()


class _NormalizedRect(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    x: float = Field(ge=0, lt=1)
    y: float = Field(ge=0, lt=1)
    width: float = Field(gt=0, le=1)
    height: float = Field(gt=0, le=1)

    @model_validator(mode="after")
    def check_bounds(self) -> Self:
        if self.x + self.width > 1 or self.y + self.height > 1:
            raise ValueError("portrait rectangle exceeds image bounds")
        return self


def parse_face_region(value: str) -> _NormalizedRect:
    x, y, width, height = (float(part) for part in value.split(","))
    return _NormalizedRect(x=x, y=y, width=width, height=height)


class _PortraitOverlay(BaseModel):
    model_config = ConfigDict(extra="forbid")
    crop: _NormalizedRect
    face: _NormalizedRect


class _PortraitOverlayResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    portrait_overlay: _PortraitOverlay | None


class _PortraitScene(_PortraitOverlay):
    source: _NormalizedRect

    @model_validator(mode="after")
    def check_full_crop(self) -> Self:
        if (self.crop.x, self.crop.y, self.crop.width, self.crop.height) != (0, 0, 1, 1):
            raise ValueError("portrait scene crop must cover the whole image")
        return self


class _PortraitSceneResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    portrait_overlay: _PortraitScene | None
    portrait_renderer: Literal["painting", "painting_layers"] | None = None


class _WholeScene(BaseModel):
    model_config = ConfigDict(extra="forbid")
    crop: _NormalizedRect
    source: _NormalizedRect

    @model_validator(mode="after")
    def check_fit(self) -> Self:
        if (self.crop.x, self.crop.y, self.crop.width, self.crop.height) != (0, 0, 1, 1):
            raise ValueError("whole scene crop must cover the whole image")
        if self.source.width != 1 and self.source.height != 1:
            raise ValueError("whole scene must use at least one complete axis of the model frame")
        return self


class AvatarMotion(BaseModel):
    """A preset motion the whole-scene renderer can play on request (Realita)."""

    model_config = ConfigDict(extra="ignore", frozen=True)
    id: str = Field(pattern=r"^[a-z][a-z0-9_]{0,31}$")
    label: str = Field(min_length=1, max_length=16)
    keywords: tuple[Annotated[str, Field(min_length=1, max_length=16)], ...] = Field(default=(), max_length=16)


class _WholeSceneResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    portrait_overlay: _WholeScene
    portrait_renderer: Literal["whole_scene"]
    avatar_motions: list[AvatarMotion] | None = Field(default=None, max_length=32)


class _PaintingLayers(BaseModel):
    model_config = ConfigDict(extra="forbid")
    atlas: str = Field(min_length=44, max_length=512 * 1024, pattern=r"^iVBORw0KGgo[A-Za-z0-9+/]*={0,2}$")
    width: int = Field(ge=32, le=768)
    height: int = Field(ge=32, le=768)
    pivot_x: float = Field(gt=0, lt=1)
    pivot_y: float = Field(gt=0, lt=1)
    shoulder_y: float = Field(gt=0, lt=1)

    @model_validator(mode="after")
    def check_atlas_header(self) -> Self:
        header = base64.b64decode(self.atlas[:44], validate=True)
        if (len(header) < 29 or header[12:16] != b"IHDR"
                or struct.unpack(">II", header[16:24]) != (2 * self.width, self.height)
                or header[24:26] != b"\x08\x02"):
            raise ValueError("invalid portrait layer atlas dimensions or pixel format")
        return self


class _PaintingPortraitScene(_PortraitScene):
    regions: list[_NormalizedRect] = Field(default_factory=list, min_length=1, max_length=3)
    layers: _PaintingLayers | None = None


class _PaintingSceneResponse(_PortraitSceneResponse):
    portrait_overlay: _PaintingPortraitScene | None

    @model_validator(mode="after")
    def require_renderer_for_regions(self) -> Self:
        overlay = self.portrait_overlay
        if overlay and overlay.regions and self.portrait_renderer is None:
            raise ValueError("portrait regions require painting renderer acknowledgment")
        has_layers = bool(overlay and overlay.layers)
        if ((self.portrait_renderer == "painting_layers") != has_layers
                or (overlay and overlay.layers and not overlay.regions)):
            raise ValueError("layered renderer requires motion patches and a matching atlas")
        return self


class AvatarEngineError(Exception):
    def __init__(self, message: str, *, status_code: int = 502) -> None:
        super().__init__(message)
        self.status_code = status_code


class _Offer(BaseModel):
    model_config = ConfigDict(extra="ignore")
    type: Literal["offer"]
    sdp: str = Field(min_length=10, max_length=200_000)


class _Candidate(BaseModel):
    model_config = ConfigDict(extra="ignore")
    type: Literal["ice-candidate"]
    candidate: dict[str, Any]


class SignalingRequest(BaseModel):
    """Validated client signaling message (an SDP offer or a trickled ICE candidate)."""

    kind: Literal["offer", "ice-candidate"]
    body: dict[str, Any]
    webrtc_id: str | None = None  # client-proposed id; the caller must authorize it

    @classmethod
    def parse(cls, data: Any) -> SignalingRequest:
        if not isinstance(data, dict):
            raise AvatarEngineError("signaling body must be an object", status_code=400)
        webrtc_id = data.get("webrtc_id")
        if webrtc_id is not None and not isinstance(webrtc_id, str):
            raise AvatarEngineError("webrtc_id must be a string", status_code=400)
        try:
            if data.get("type") == "offer":
                offer = _Offer.model_validate(data)
                return cls(kind="offer", body={"type": offer.type, "sdp": offer.sdp}, webrtc_id=webrtc_id)
            if data.get("type") == "ice-candidate":
                cand = _Candidate.model_validate(data)
                return cls(kind="ice-candidate", body={"type": cand.type, "candidate": cand.candidate},
                           webrtc_id=webrtc_id)
        except ValidationError as exc:
            raise AvatarEngineError(f"invalid signaling message: {exc.errors()[0]['msg']}", status_code=400) from exc
        raise AvatarEngineError("type must be 'offer' or 'ice-candidate'", status_code=400)


class OacSignalingClient:
    def __init__(self, base_url: str, *, verify_tls: bool = True, timeout_s: float = 10.0,
                 internal_key: str = "",
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"), verify=verify_tls, timeout=timeout_s, transport=transport
        )
        self._portrait_auth = {"Authorization": f"Bearer {internal_key}"}

    async def forward_portrait_offer(
        self, webrtc_id: str, request: SignalingRequest, portrait: AvatarPortrait,
    ) -> dict[str, Any]:
        """Stage the portrait for this exact peer before forwarding the offer."""
        path = f"/internal/v1/portraits/{webrtc_id}"
        params: dict[str, str] = {}
        if portrait.framing == "manual":
            params["framing"] = portrait.framing
        if portrait.layout != "full":
            params["layout"] = portrait.layout
        if portrait.layout == "scene" and portrait.face_region is not None:
            region = portrait.face_region
            params["face_region"] = f"{region.x},{region.y},{region.width},{region.height}"
        if portrait.renderer != "flashhead":
            params["renderer"] = portrait.renderer
        params.update(portrait.voice.params())
        try:
            response = await self._client.put(
                path, headers={**self._portrait_auth, "Content-Type": portrait.content_type},
                content=portrait.data, params=params or None,
            )
        except httpx.HTTPError as exc:
            # Each unconsumed stage has its own TTL, including when the PUT response is lost.
            raise AvatarEngineError("PORTRAIT_ENGINE_UNREACHABLE") from exc
        if response.status_code == 404:
            raise AvatarEngineError("PORTRAIT_AVATAR_UNAVAILABLE", status_code=409)
        if response.status_code in (400, 413, 415, 422):
            raise AvatarEngineError("INVALID_AVATAR_PORTRAIT", status_code=422)
        if response.status_code in (409, 429):
            raise AvatarEngineError("AVATAR_PORTRAIT_BUSY", status_code=409)
        if not response.is_success:
            raise AvatarEngineError("PORTRAIT_ENGINE_UNREACHABLE")

        forwarded = False
        try:
            overlay = None
            if response.status_code == 200 and portrait.layout != "full":
                response_model: type[_PortraitOverlayResponse | _PortraitSceneResponse | _WholeSceneResponse]
                if portrait.layout == "overlay":
                    response_model = _PortraitOverlayResponse
                elif portrait.layout == "whole_scene":
                    response_model = _WholeSceneResponse
                elif portrait.renderer != "flashhead":
                    response_model = _PaintingSceneResponse
                else:
                    response_model = _PortraitSceneResponse
                try:
                    overlay = response_model.model_validate_json(response.content, strict=True)
                except ValidationError as exc:
                    raise AvatarEngineError("INVALID_PORTRAIT_OVERLAY_RESPONSE") from exc
                if (isinstance(overlay, _PortraitSceneResponse) and overlay.portrait_renderer == "painting_layers"
                        and portrait.renderer != "painting_layers"):
                    raise AvatarEngineError("INVALID_PORTRAIT_OVERLAY_RESPONSE")
            elif portrait.layout == "whole_scene" and response.status_code == 204:
                raise AvatarEngineError("WHOLE_SCENE_UNAVAILABLE", status_code=409)
            elif response.status_code != 204:
                raise AvatarEngineError("PORTRAIT_ENGINE_UNREACHABLE")

            result = await self.forward(webrtc_id, request)
            result.pop("portrait_overlay", None)
            result.pop("portrait_renderer", None)
            if overlay is not None:
                sdp = result.get("sdp")
                if result.get("type") != "answer" or not isinstance(sdp, str) or not sdp:
                    raise AvatarEngineError("avatar engine returned invalid SDP answer")
                result.update(overlay.model_dump(exclude={"portrait_renderer"}, exclude_unset=True))
                if isinstance(overlay, _WholeSceneResponse):
                    result["portrait_renderer"] = overlay.portrait_renderer
                    result.pop("avatar_motions", None)
                    if overlay.avatar_motions:
                        result["avatar_motions"] = overlay.avatar_motions
                elif portrait.renderer != "flashhead" and isinstance(overlay, _PortraitSceneResponse):
                    if overlay.portrait_renderer is not None:
                        result["portrait_renderer"] = overlay.portrait_renderer
                    else:
                        # A scene-capable old engine may have ignored the renderer parameter.
                        result["portrait_overlay"] = None
            forwarded = True
            return result
        finally:
            if not forwarded:
                with contextlib.suppress(httpx.HTTPError):
                    await self._client.delete(path, headers=self._portrait_auth, timeout=2.0)

    async def request_motion(self, webrtc_id: str, motion: str) -> bool:
        """Ask the avatar engine to play a preset motion; False when that peer has no motion-capable session."""
        try:
            response = await self._client.post(f"/internal/v1/sessions/{webrtc_id}/motion",
                                               headers=self._portrait_auth, json={"motion": motion}, timeout=3.0)
        except httpx.HTTPError as exc:
            raise AvatarEngineError("AVATAR_ENGINE_UNREACHABLE") from exc
        if response.status_code == 202:
            return True
        if response.status_code in (404, 422):
            return False
        raise AvatarEngineError("AVATAR_ENGINE_UNREACHABLE")

    async def preview_voice(self, voice: SpeechVoice) -> bytes:
        """MP3 of the engine's fixed sample sentence in ``voice``."""
        try:
            response = await self._client.post("/internal/v1/tts/preview", headers=self._portrait_auth,
                                               params=voice.params() or None)
        except httpx.HTTPError as exc:
            raise AvatarEngineError("VOICE_PREVIEW_UNREACHABLE") from exc
        if response.status_code == 404:
            raise AvatarEngineError("VOICE_PREVIEW_UNAVAILABLE", status_code=409)
        if response.status_code == 422:
            raise AvatarEngineError("INVALID_VOICE", status_code=422)
        if response.status_code == 429:
            raise AvatarEngineError("VOICE_PREVIEW_BUSY", status_code=429)
        content_type = response.headers.get("content-type", "").split(";", 1)[0].strip()
        if (response.status_code != 200 or content_type != "audio/mpeg" or not response.content
                or len(response.content) > MAX_VOICE_PREVIEW_BYTES):
            raise AvatarEngineError("VOICE_PREVIEW_UNREACHABLE")
        return response.content

    async def forward(self, webrtc_id: str, request: SignalingRequest) -> dict[str, Any]:
        """Forward to OAC using ``webrtc_id`` (already authorized by the caller)."""
        body = {**request.body, "webrtc_id": webrtc_id}
        try:
            resp = await self._client.post("/webrtc/offer", json=body)
        except httpx.HTTPError as exc:
            raise AvatarEngineError(f"avatar engine unreachable: {exc.__class__.__name__}") from exc
        if resp.status_code >= 400:
            raise AvatarEngineError(f"avatar engine rejected signaling (HTTP {resp.status_code})",
                                    status_code=502 if resp.status_code >= 500 else 409)
        try:
            data = resp.json()
        except ValueError as exc:
            raise AvatarEngineError("avatar engine returned non-JSON signaling response") from exc
        if isinstance(data, dict) and data.get("status") == "failed":
            # fastrtc reports e.g. concurrency-limit rejections this way.
            meta = data.get("meta") or {}
            raise AvatarEngineError(f"avatar engine refused session: {meta.get('error', 'failed')}", status_code=409)
        return data if isinstance(data, dict) else {"result": data}

    async def health(self) -> dict[str, Any]:
        """Probe OAC. Uses the WebUI init-config route, which exists whenever the RTC client is loaded."""
        try:
            resp = await self._client.get("/openavatarchat/initconfig")
        except httpx.HTTPError as exc:
            return {"ok": False, "error": exc.__class__.__name__}
        return {"ok": resp.status_code == 200, "status_code": resp.status_code}

    async def aclose(self) -> None:
        await self._client.aclose()
