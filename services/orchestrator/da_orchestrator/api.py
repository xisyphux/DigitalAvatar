"""REST API: session lifecycle, WebRTC signaling proxy, health and metrics."""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import re
import time
from typing import Annotated, Any

from da_avatar_adapter import AvatarEngineError, OacSignalingClient, SignalingRequest
from da_avatar_adapter.signaling import (
    MAX_PORTRAIT_BYTES,
    PORTRAIT_CONTENT_TYPES,
    VOICE_PATTERN,
    VOICE_PITCH_PATTERN,
    VOICE_RATE_PATTERN,
    AvatarMotion,
    AvatarPortrait,
    PortraitFraming,
    PortraitLayout,
    PortraitRenderer,
    SpeechVoice,
    parse_face_region,
)
from da_protocol import models as m
from fastapi import APIRouter, Header, HTTPException, Query, Request, WebSocket
from fastapi.responses import FileResponse, PlainTextResponse, Response

from da_orchestrator.auth import Authenticator, AuthError, SessionClaims, bearer_token
from da_orchestrator.config import Settings
from da_orchestrator.metrics import Metrics
from da_orchestrator.presentation import PresentationService, UploadRejected
from da_orchestrator.session import SessionLimitError, SessionManager
from da_orchestrator.speech import MAX_VOICE_SAMPLE_BYTES, MAX_VOICE_TEXT_CHARS, SpeechServiceClient, SpeechServiceError
from da_orchestrator.ws import ControlChannel

log = logging.getLogger(__name__)

# What a cloned-voice preview says: both languages, since a caller may speak either.
VOICE_PREVIEW_TEXT = "你好，我是你的数字人替身。Hello, I'm your digital twin, nice to meet you."
VOICE_PREVIEW_INTERVAL_S = 1.0

# fastrtc refuses a webrtc_id that is still registered, so reconnects use "<session_id>-<suffix>".
_WEBRTC_SUFFIX_RE = re.compile(r"[A-Za-z0-9]{1,16}")


def authorize_webrtc_id(session_id: str, requested: str | None) -> str:
    if requested is None or requested == session_id:
        return session_id
    prefix = session_id + "-"
    if requested.startswith(prefix) and _WEBRTC_SUFFIX_RE.fullmatch(requested[len(prefix):]):
        return requested
    raise HTTPException(status_code=403, detail="WEBRTC_ID_NOT_ALLOWED")


def speech_voice(voice: str | None, rate: str | None, pitch: str | None) -> SpeechVoice:
    for value, pattern in ((voice, VOICE_PATTERN), (rate, VOICE_RATE_PATTERN), (pitch, VOICE_PITCH_PATTERN)):
        if value is not None and re.fullmatch(pattern, value) is None:
            raise HTTPException(status_code=422, detail="INVALID_VOICE")
    return SpeechVoice(voice, rate, pitch)


def _ws_base(public_base_url: str) -> str:
    if public_base_url.startswith("https://"):
        return "wss://" + public_base_url[len("https://"):]
    if public_base_url.startswith("http://"):
        return "ws://" + public_base_url[len("http://"):]
    return public_base_url


def parse_ice_servers(raw: str) -> list[m.IceServer]:
    try:
        data = json.loads(raw or "[]")
        return [m.IceServer.model_validate(item) for item in data]
    except (ValueError, TypeError) as exc:
        raise ValueError(f"DA_ICE_SERVERS_JSON is invalid: {exc}") from exc


class Api:
    def __init__(self, settings: Settings, manager: SessionManager, auth: Authenticator, metrics: Metrics,
                 control: ControlChannel, signaling: OacSignalingClient,
                 presentations: PresentationService | None = None,
                 speech: SpeechServiceClient | None = None) -> None:
        self.settings = settings
        self.manager = manager
        self.auth = auth
        self.metrics = metrics
        self.control = control
        self.signaling = signaling
        self.presentations = presentations
        self.speech = speech
        self._preview_lock = asyncio.Lock()
        self._last_preview = 0.0
        self.ice_servers = parse_ice_servers(settings.ice_servers_json)

    def _session_claims(self, authorization: str | None, session_id: str) -> SessionClaims:
        try:
            claims = self.auth.verify_session_token(bearer_token(authorization))
        except AuthError as exc:
            raise HTTPException(status_code=401, detail=exc.code) from exc
        if claims.session_id != session_id:
            raise HTTPException(status_code=403, detail="SESSION_MISMATCH")
        return claims

    @staticmethod
    def _voice_consent(consent: str | None) -> None:
        # Cloning needs the speaker's own authorization (AGENTS.md): clients assert the sample is the owner's voice.
        if consent != "owner":
            raise HTTPException(status_code=422, detail="VOICE_CONSENT_REQUIRED")

    def _voice_text(self, text: str) -> str:
        text = text.strip()
        if not 0 < len(text) <= MAX_VOICE_TEXT_CHARS:
            raise HTTPException(status_code=422, detail="INVALID_VOICE_TEXT")
        return text

    async def _voice_sample(self, request: Request) -> bytes:
        if self.speech is None:
            raise HTTPException(status_code=404, detail="VOICE_CLONING_UNAVAILABLE")
        if request.headers.get("content-type", "").lower() not in ("audio/wav", "audio/x-wav", "audio/wave"):
            raise HTTPException(status_code=415, detail="INVALID_VOICE_SAMPLE")
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > MAX_VOICE_SAMPLE_BYTES:
                raise HTTPException(status_code=413, detail="VOICE_SAMPLE_TOO_LARGE")
            body.extend(chunk)
        return bytes(body)

    def router(self) -> APIRouter:
        router = APIRouter()

        @router.post("/v1/sessions", response_model=m.CreateSessionResponse, status_code=201)
        async def create_session(body: m.CreateSessionRequest,
                                 authorization: str | None = Header(default=None)) -> m.CreateSessionResponse:
            try:
                self.auth.verify_client_token(authorization)
            except AuthError as exc:
                self.metrics.inc("auth_failures_total", kind="client")
                raise HTTPException(status_code=401, detail=exc.code) from exc
            try:
                session = await self.manager.create(
                    body.client, body.consent, body.history, presentation_auto_resume=body.presentation_auto_resume,
                    profile=body.profile, share_targets=body.share_targets, client_tools=body.client_tools,
                    meeting=body.meeting,
                )
            except SessionLimitError as exc:
                self.metrics.inc("sessions_rejected_total", reason="limit")
                raise HTTPException(status_code=429, detail="SESSION_LIMIT") from exc
            token, _ = self.auth.issue_session_token(session.id)
            base = self.settings.public_base_url.rstrip("/")
            self.metrics.inc("sessions_created_total")
            return m.CreateSessionResponse(
                session_id=session.id,
                session_token=token,
                expires_at_ms=session.expires_at_ms,
                ws_url=f"{_ws_base(base)}/v1/ws",
                avatar=m.AvatarConnection(
                    offer_url=f"{base}/v1/sessions/{session.id}/avatar/offer",
                    webrtc_id=session.id,
                    ice_servers=self.ice_servers,
                    send_camera_video=self.settings.avatar_send_camera_video,
                ),
                limits=session.limits(),
            )

        @router.get("/v1/sessions/{session_id}", response_model=m.SessionStatus)
        async def get_session(session_id: str,
                              authorization: str | None = Header(default=None)) -> m.SessionStatus:
            self._session_claims(authorization, session_id)
            session = self.manager.get(session_id)
            if session is None:
                raise HTTPException(status_code=404, detail="SESSION_NOT_FOUND")
            return session.status()

        @router.delete("/v1/sessions/{session_id}", status_code=204)
        async def delete_session(session_id: str, authorization: str | None = Header(default=None)) -> None:
            self._session_claims(authorization, session_id)
            if not await self.manager.delete(session_id, m.CloseReason.DELETED):
                raise HTTPException(status_code=404, detail="SESSION_NOT_FOUND")

        @router.put("/v1/sessions/{session_id}/avatar/portrait", status_code=204)
        async def set_avatar_portrait(
            session_id: str, request: Request, framing: PortraitFraming = "auto",
            layout: PortraitLayout = "full", face_region: str | None = None,
            renderer: PortraitRenderer = "flashhead", voice: str | None = None, rate: str | None = None,
            pitch: str | None = None, authorization: str | None = Header(default=None),
        ) -> None:
            self._session_claims(authorization, session_id)
            session = self.manager.get(session_id)
            if session is None:
                raise HTTPException(status_code=404, detail="SESSION_NOT_FOUND")
            speech = speech_voice(voice, rate, pitch)
            content_type = request.headers.get("content-type", "").lower()
            if content_type not in PORTRAIT_CONTENT_TYPES:
                raise HTTPException(status_code=415, detail="INVALID_AVATAR_PORTRAIT")
            if layout in {"scene", "whole_scene"} and framing == "manual":
                raise HTTPException(status_code=422, detail="INVALID_AVATAR_PORTRAIT")
            if renderer != "flashhead" and layout != "scene":
                raise HTTPException(status_code=422, detail="INVALID_PORTRAIT_RENDERER")
            region = None
            if face_region is not None:
                if layout != "scene":
                    raise HTTPException(status_code=422, detail="INVALID_PORTRAIT_FACE_REGION")
                try:
                    region = parse_face_region(face_region)
                except ValueError as exc:
                    raise HTTPException(status_code=422, detail="INVALID_PORTRAIT_FACE_REGION") from exc
            async with session.avatar_lock:
                if session.avatar_offer_started:
                    raise HTTPException(status_code=409, detail="AVATAR_OFFER_ALREADY_STARTED")
                body = bytearray()
                async for chunk in request.stream():
                    if len(body) + len(chunk) > MAX_PORTRAIT_BYTES:
                        raise HTTPException(status_code=413, detail="AVATAR_PORTRAIT_TOO_LARGE")
                    body.extend(chunk)
                expected = b"\x89PNG\r\n\x1a\n" if content_type == "image/png" else b"\xff\xd8\xff"
                if not body.startswith(expected):
                    raise HTTPException(status_code=422, detail="INVALID_AVATAR_PORTRAIT")
                if self.manager.get(session_id) is not session:
                    raise HTTPException(status_code=404, detail="SESSION_NOT_FOUND")
                session.avatar_portrait = AvatarPortrait(content_type, bytes(body), framing=framing, layout=layout,
                                                        face_region=region, renderer=renderer, voice=speech)
                session.touch()

        @router.put("/v1/sessions/{session_id}/avatar/voice-sample", status_code=204)
        async def set_voice_sample(session_id: str, request: Request, text: str = Query(),
                                   consent: str | None = Query(default=None),
                                   authorization: str | None = Header(default=None)) -> None:
            """The owner's ~10 s voice sample and its transcript: the avatar speaks in that voice this session.

            ``consent=owner`` asserts the sample is the voice of the account owner, who agrees to its use.
            """
            self._session_claims(authorization, session_id)
            self._voice_consent(consent)
            session = self.manager.get(session_id)
            if session is None:
                raise HTTPException(status_code=404, detail="SESSION_NOT_FOUND")
            transcript = self._voice_text(text)
            sample = await self._voice_sample(request)
            if session.avatar_offer_started:
                raise HTTPException(status_code=409, detail="AVATAR_OFFER_ALREADY_STARTED")
            assert self.speech is not None
            try:
                voice = await self.speech.add_voice(sample, transcript)
            except SpeechServiceError as exc:
                self.metrics.inc("voice_sample_failures_total")
                raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
            async with session.avatar_lock:
                if session.avatar_offer_started or self.manager.get(session_id) is not session:
                    raise HTTPException(status_code=409, detail="AVATAR_OFFER_ALREADY_STARTED")
                session.voice_clone = voice
                session.touch()
            self.metrics.inc("voice_samples_total")
            log.info("cloned voice registered with owner consent", extra={"session_id": session.id})

        @router.post("/v1/voices/preview", response_class=Response, responses={200: {"content": {"audio/wav": {}}}})
        async def preview_cloned_voice(request: Request, text: str = Query(), consent: str | None = Query(default=None),
                                       authorization: str | None = Header(default=None)) -> Response:
            """A fixed bilingual sentence in the voice of the uploaded sample, so the client can judge the clone."""
            try:
                self.auth.verify_client_token(authorization)
            except AuthError as exc:
                self.metrics.inc("auth_failures_total", kind="client")
                raise HTTPException(status_code=401, detail=exc.code) from exc
            self._voice_consent(consent)
            transcript = self._voice_text(text)
            sample = await self._voice_sample(request)
            assert self.speech is not None
            if self._preview_lock.locked() or time.monotonic() - self._last_preview < VOICE_PREVIEW_INTERVAL_S:
                raise HTTPException(status_code=429, detail="VOICE_PREVIEW_BUSY")
            async with self._preview_lock:
                self._last_preview = time.monotonic()
                try:
                    audio = await self.speech.speak(await self.speech.add_voice(sample, transcript),
                                                    VOICE_PREVIEW_TEXT)
                except SpeechServiceError as exc:
                    self.metrics.inc("voice_preview_failures_total")
                    raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
            self.metrics.inc("voice_previews_total")
            return Response(audio, media_type="audio/wav")

        @router.post("/v1/tts/preview", response_class=Response,
                     responses={200: {"content": {"audio/mpeg": {}}}})
        async def preview_voice(voice: str | None = None, rate: str | None = None, pitch: str | None = None,
                                authorization: str | None = Header(default=None)) -> Response:
            try:
                self.auth.verify_client_token(authorization)
            except AuthError as exc:
                self.metrics.inc("auth_failures_total", kind="client")
                raise HTTPException(status_code=401, detail=exc.code) from exc
            try:
                audio = await self.signaling.preview_voice(speech_voice(voice, rate, pitch))
            except AvatarEngineError as exc:
                self.metrics.inc("voice_preview_failures_total")
                raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
            self.metrics.inc("voice_previews_total")
            return Response(audio, media_type="audio/mpeg", headers={"Cache-Control": "private, max-age=86400"})

        @router.post("/v1/sessions/{session_id}/avatar/offer")
        async def avatar_signaling(session_id: str, request: Request,
                                   authorization: str | None = Header(default=None)) -> dict[str, Any]:
            self._session_claims(authorization, session_id)
            session = self.manager.get(session_id)
            if session is None:
                raise HTTPException(status_code=404, detail="SESSION_NOT_FOUND")
            raw = await request.body()
            if len(raw) > 256 * 1024:
                raise HTTPException(status_code=413, detail="PAYLOAD_TOO_LARGE")
            try:
                parsed = SignalingRequest.parse(json.loads(raw))
            except json.JSONDecodeError as exc:
                raise HTTPException(status_code=400, detail="invalid JSON") from exc
            except AvatarEngineError as exc:
                raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
            webrtc_id = authorize_webrtc_id(session.id, parsed.webrtc_id)
            session.touch()
            try:
                if parsed.kind == "offer":
                    async with session.avatar_lock:
                        if self.manager.get(session_id) is not session:
                            raise HTTPException(status_code=404, detail="SESSION_NOT_FOUND")
                        session.avatar_offer_started = True
                        portrait = session.avatar_portrait
                        if portrait is not None and session.voice_clone is not None:
                            voice = dataclasses.replace(portrait.voice, voice=f"clone:{session.voice_clone}")
                            portrait = dataclasses.replace(portrait, voice=voice)
                        if portrait is not None:
                            result = await self.signaling.forward_portrait_offer(webrtc_id, parsed, portrait)
                        else:
                            result = await self.signaling.forward(webrtc_id, parsed)
                        session.avatar_webrtc_id = webrtc_id
                        motions: list[AvatarMotion] = result.pop("avatar_motions", None) or []
                        session.avatar_motions = {motion.id: motion for motion in motions}
                        if motions:
                            # Keywords stay here (speech commands); the client only needs ids and labels.
                            result["avatar_motions"] = [{"id": motion.id, "label": motion.label}
                                                        for motion in motions]
                else:
                    result = await self.signaling.forward(webrtc_id, parsed)
            except AvatarEngineError as exc:
                self.metrics.inc("avatar_signaling_failures_total")
                log.warning("avatar signaling failed", extra={"session_id": session.id, "error": str(exc)})
                raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
            self.metrics.inc("avatar_signaling_total", kind=parsed.kind)
            return result

        @router.put("/v1/sessions/{session_id}/presentation/file", status_code=204)
        async def upload_presentation(session_id: str, request: Request, request_id: str = Query(max_length=64),
                                      authorization: str | None = Header(default=None), *,
                                      video_slides: Annotated[list[m.SlideNumber] | None,
                                                              Query(max_length=m.MAX_DECK_SLIDES)] = None,
                                      website_slide: Annotated[m.SlideNumber | None, Query()] = None) -> None:
            """Answer to a presentation.file_request: the raw .pptx bytes."""
            self._session_claims(authorization, session_id)
            if self.manager.get(session_id) is None:
                raise HTTPException(status_code=404, detail="SESSION_NOT_FOUND")
            if self.presentations is None:
                raise HTTPException(status_code=404, detail="PRESENTATIONS_DISABLED")
            declared = request.headers.get("content-length")
            if declared and declared.isdigit() and int(declared) > self.settings.presentation_max_bytes:
                raise HTTPException(status_code=413, detail="PRESENTATION_TOO_LARGE")
            try:
                await self.presentations.accept_upload(
                    session_id, request_id, request.stream(), frozenset(video_slides or ()), website_slide)
            except UploadRejected as exc:
                raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

        @router.get("/v1/sessions/{session_id}/presentation/{deck_id}/slides/{number}.png",
                    response_class=FileResponse, responses={200: {"content": {"image/png": {}}}})
        async def slide_image(session_id: str, deck_id: str, number: int,
                              authorization: str | None = Header(default=None)) -> FileResponse:
            self._session_claims(authorization, session_id)
            session = self.manager.get(session_id)
            if session is None:
                raise HTTPException(status_code=404, detail="SESSION_NOT_FOUND")
            presenter = session.presenter
            path = presenter.image_path(deck_id, number) if presenter is not None else None
            if path is None or not path.exists():
                raise HTTPException(status_code=404, detail="SLIDE_NOT_FOUND")
            return FileResponse(path, media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})

        @router.websocket("/v1/ws")
        async def control_ws(websocket: WebSocket, token: str | None = Query(default=None)) -> None:
            # Browsers cannot set Authorization on WebSocket; accept a subprotocol-free query token
            # (short-lived session JWT, never the long-lived client access token).
            await self.control.handle(websocket, token)

        @router.get("/healthz")
        async def healthz() -> dict[str, str]:
            return {"status": "ok"}

        @router.get("/readyz")
        async def readyz() -> dict[str, Any]:
            avatar = await self.signaling.health()
            return {"status": "ok" if avatar.get("ok") else "degraded", "avatar_engine": avatar,
                    "sessions": len(self.manager), "max_sessions": self.settings.max_sessions}

        @router.get("/metrics", response_class=PlainTextResponse)
        async def metrics_prom() -> str:
            self.metrics.set_gauge("sessions_active", len(self.manager))
            return self.metrics.prometheus()

        @router.get("/metrics.json")
        async def metrics_json() -> dict[str, object]:
            return self.metrics.snapshot()

        return router
