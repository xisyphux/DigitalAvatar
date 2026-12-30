"""WebSocket control channel (`/v1/ws`). Media never flows here — only control/perception events."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
import uuid
from typing import Any

from da_protocol import models as m
from fastapi import WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ValidationError

from da_orchestrator.auth import Authenticator, AuthError
from da_orchestrator.client_actions import MEETING_CLOSING_TRIGGER, MEETING_TRIGGER, is_hosting
from da_orchestrator.config import Settings
from da_orchestrator.metrics import Metrics
from da_orchestrator.motions import MotionRouter
from da_orchestrator.presentation import PresentationService
from da_orchestrator.session import Connection, Session, SessionManager, new_id, now_ms

log = logging.getLogger(__name__)

HELLO_TIMEOUT_S = 10.0


class ControlChannel:
    def __init__(self, settings: Settings, manager: SessionManager, auth: Authenticator,
                 metrics: Metrics, motions: MotionRouter | None = None,
                 presentations: PresentationService | None = None) -> None:
        self.settings = settings
        self.manager = manager
        self.auth = auth
        self.metrics = metrics
        self.motions = motions
        self.presentations = presentations

    # ------------------------------------------------------------------ connection lifecycle

    async def handle(self, websocket: WebSocket, token: str | None) -> None:
        try:
            claims = self.auth.verify_session_token(token)
        except AuthError as exc:
            await websocket.close(code=4401, reason=exc.code)
            return
        session = self.manager.get(claims.session_id)
        if session is None:
            await websocket.close(code=4404, reason="SESSION_NOT_FOUND")
            return
        await websocket.accept()

        connection = Connection(
            connection_id=uuid.uuid4().hex,
            send=websocket.send_text,
            close=lambda code, reason: websocket.close(code=code, reason=reason),
        )
        try:
            hello = await self._await_hello(websocket, session)
            if hello is None:
                return
            await session.attach(connection)
            await self._on_hello(session, hello)
            await self._receive_loop(websocket, session, connection)
        except WebSocketDisconnect:
            pass
        except Exception:
            log.exception("control channel failure", extra={"session_id": session.id})
            with contextlib.suppress(Exception):
                await websocket.close(code=1011)
        finally:
            session.detach(connection.connection_id)

    async def _await_hello(self, websocket: WebSocket, session: Session) -> m.SessionHello | None:
        try:
            raw = await asyncio.wait_for(websocket.receive_text(), HELLO_TIMEOUT_S)
        except TimeoutError:
            await websocket.close(code=4408, reason="hello timeout")
            return None
        event, error = self.parse(raw, session)
        if not isinstance(event, m.SessionHello):
            code = error.code if error else m.ErrorCode.SCHEMA_INVALID
            await websocket.send_text(self._standalone_error(session, code, "first event must be session.hello"))
            await websocket.close(code=4400, reason="expected hello")
            return None
        return event

    async def _on_hello(self, session: Session, hello: m.SessionHello) -> None:
        session.clock_offset_ms = now_ms() - hello.timestamp_ms
        session.capabilities = frozenset(hello.payload.capabilities)
        resume_from = hello.payload.resume_from_server_seq
        replay: list[str] | None = None
        if resume_from is not None:
            replay = session.replay_from(resume_from)
        else:
            session.reset_client_sequence()
            session.set_remote_share(False)  # the client reports a running share again
        session.register_inbound(hello.event_id, hello.seq)
        await session.emit(
            m.SessionWelcome,
            m.WelcomePayload(
                resumed=replay is not None,
                server_seq=session.server_seq + 1,
                last_client_seq=session.client_contiguous_seq,
                heartbeat_interval_ms=self.settings.heartbeat_interval_ms,
                limits=session.limits(),
                consent=session.consent,
            ),
        )
        if replay:
            await session.send_replay(replay)
            self.metrics.inc("ws_replayed_events_total", len(replay))
        self.metrics.inc("ws_connections_total", resumed=str(replay is not None).lower())

    async def _receive_loop(self, websocket: WebSocket, session: Session, connection: Connection) -> None:
        idle_timeout = 3 * self.settings.heartbeat_interval_ms / 1000
        while not session.closed:
            try:
                raw = await asyncio.wait_for(websocket.receive_text(), idle_timeout)
            except TimeoutError:
                await websocket.close(code=4408, reason="heartbeat timeout")
                return
            if session.connection is not connection:
                return
            session.touch()
            await self.process_raw(session, raw)

    # ------------------------------------------------------------------ parsing / dispatch

    def parse(self, raw: str, session: Session) -> tuple[Any, m.ErrorPayload | None]:
        if len(raw.encode()) > self.settings.max_ws_message_bytes:
            return None, m.ErrorPayload(code=m.ErrorCode.PAYLOAD_TOO_LARGE, message="message too large")
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return None, m.ErrorPayload(code=m.ErrorCode.SCHEMA_INVALID, message="invalid JSON")
        if not isinstance(data, dict):
            return None, m.ErrorPayload(code=m.ErrorCode.SCHEMA_INVALID, message="event must be an object")
        ref = data.get("event_id") if isinstance(data.get("event_id"), str) else None
        ref = ref if ref and len(ref) <= 64 and ref.replace("-", "").replace("_", "").isalnum() else None
        version = data.get("schema_version")
        if isinstance(version, str) and not m.is_supported_schema_version(version):
            return None, m.ErrorPayload(
                code=m.ErrorCode.UNSUPPORTED_VERSION, message=f"unsupported schema_version {version}",
                ref_event_id=ref,
            )
        event_type = data.get("type")
        if event_type not in m.CLIENT_EVENT_TYPES:
            return None, m.ErrorPayload(
                code=m.ErrorCode.UNSUPPORTED_EVENT, message=f"unsupported event type {event_type!r}"[:512],
                ref_event_id=ref,
            )
        try:
            event = m.client_event_adapter.validate_python(data)
        except ValidationError as exc:
            errors = exc.errors()
            loc = ".".join(str(p) for p in errors[0]["loc"]) if errors else ""
            msg = errors[0]["msg"] if errors else "invalid"
            return None, m.ErrorPayload(
                code=m.ErrorCode.SCHEMA_INVALID, message=f"{loc}: {msg}"[:512],
                ref_event_id=ref,
            )
        if event.session_id != session.id:
            return None, m.ErrorPayload(
                code=m.ErrorCode.SESSION_MISMATCH, message="session_id does not match token", ref_event_id=ref
            )
        return event, None

    async def process_raw(self, session: Session, raw: str) -> None:
        event, error = self.parse(raw, session)
        if error is not None:
            self.metrics.inc("events_rejected_total", code=error.code.value)
            await session.emit(m.ErrorEvent, error)
            return
        await self.process_event(session, event)

    async def process_event(self, session: Session, event: Any) -> None:
        if not session.event_bucket.allow():
            self.metrics.inc("events_rejected_total", code=m.ErrorCode.RATE_LIMITED.value)
            await session.emit(m.ErrorEvent, m.ErrorPayload(
                code=m.ErrorCode.RATE_LIMITED, message="event rate exceeded", retryable=True,
                ref_event_id=event.event_id,
            ))
            return
        is_new = session.register_inbound(event.event_id, event.seq)
        self.metrics.inc("events_received_total", type=event.type, duplicate=str(not is_new).lower())
        if is_new:
            handler = getattr(self, "_on_" + event.type.replace(".", "_"), None)
            if handler is not None:
                await handler(session, event)
        if not isinstance(event, (m.SessionPing, m.SessionAck)):
            await self._send_ephemeral(session, m.SessionAck, m.AckPayload())

    async def _send_ephemeral(self, session: Session, event_cls: type[m.EventBase], payload: BaseModel) -> None:
        """Acks/pongs are not replayable: they reuse the latest server seq and skip the outbox."""
        if session.connection is None:
            return
        event = event_cls(
            event_id=new_id("srv"), session_id=session.id, seq=max(1, session.server_seq),
            timestamp_ms=now_ms(), source=m.EventSource.ORCHESTRATOR, ack=session.client_contiguous_seq,
            payload=payload,
        )
        with contextlib.suppress(Exception):
            await session.connection.send(event.model_dump_json(exclude_none=True))

    def _standalone_error(self, session: Session, code: m.ErrorCode, message: str) -> str:
        return m.ErrorEvent(
            event_id=new_id("srv"), session_id=session.id, seq=max(1, session.server_seq),
            timestamp_ms=now_ms(), source=m.EventSource.ORCHESTRATOR,
            payload=m.ErrorPayload(code=code, message=message),
        ).model_dump_json(exclude_none=True)

    # ------------------------------------------------------------------ event handlers

    async def _on_session_hello(self, session: Session, event: m.SessionHello) -> None:
        log.info("duplicate hello on open connection ignored", extra={"session_id": session.id})

    async def _on_session_ping(self, session: Session, event: m.SessionPing) -> None:
        server_now = now_ms()
        # Lower bound of the client→server offset; network delay only ever increases it.
        session.clock_offset_ms = min(session.clock_offset_ms, server_now - event.timestamp_ms)
        await self._send_ephemeral(session, m.SessionPong, m.PongPayload(
            nonce=event.payload.nonce, client_timestamp_ms=event.timestamp_ms, server_timestamp_ms=server_now,
        ))

    async def _on_consent_update(self, session: Session, event: m.ConsentUpdate) -> None:
        applied = session.apply_consent(event.seq, event.payload)
        if applied:
            log.info("consent updated", extra={
                "session_id": session.id, "camera_upload": event.payload.camera_upload,
                "microphone": event.payload.microphone, "shared_screen": session.consent.shared_screen,
            })
        else:
            self.metrics.inc("consent_stale_ignored_total")
        await session.emit(m.ConsentStateEvent, session.consent)

    async def _on_perception_gesture(self, session: Session, event: m.PerceptionGesture) -> None:
        if session.is_stale(event.timestamp_ms):
            self.metrics.inc("perception_stale_dropped_total", type=event.type)
            return
        at = session.server_time_of(event.timestamp_ms)
        session.perception.add_gesture(event.payload.gesture, event.payload.confidence, at)
        self.metrics.inc("gestures_total", gesture=event.payload.gesture.value)
        await self._maybe_trigger(session, f"gesture:{event.payload.gesture.value}")
        await self._emit_fusion_state(session)

    async def _on_perception_pose(self, session: Session, event: m.PerceptionPose) -> None:
        if session.is_stale(event.timestamp_ms):
            self.metrics.inc("perception_stale_dropped_total", type=event.type)
            return
        active = event.payload.state == "start"
        session.perception.set_pose(event.payload.pose, active, session.server_time_of(event.timestamp_ms))
        if active:
            await self._maybe_trigger(session, f"pose:{event.payload.pose.value}")
        await self._emit_fusion_state(session)

    async def _on_perception_presence(self, session: Session, event: m.PerceptionPresence) -> None:
        if session.is_stale(event.timestamp_ms):
            self.metrics.inc("perception_stale_dropped_total", type=event.type)
            return
        session.perception.set_presence(
            event.payload.present, event.payload.people_count, session.server_time_of(event.timestamp_ms)
        )
        await self._emit_fusion_state(session)

    async def _on_vision_frame(self, session: Session, event: m.VisionFrame) -> None:
        frame = event.payload
        shared = frame.source == m.FrameSource.SHARED_SCREEN
        max_width = self.settings.shared_screen_max_width if shared else self.settings.frame_max_width
        if not (session.consent.shared_screen if shared else session.consent.camera_upload):
            self.metrics.inc("vision_frames_rejected_total", code=m.ErrorCode.CONSENT_REQUIRED.value)
            await session.emit(m.ErrorEvent, m.ErrorPayload(
                code=m.ErrorCode.CONSENT_REQUIRED, message=f"{frame.source.value} upload not permitted",
                ref_event_id=event.event_id,
            ))
            return
        approx_bytes = len(frame.data_b64) * 3 // 4
        if approx_bytes > self.settings.max_frame_bytes or frame.width > max_width:
            self.metrics.inc("vision_frames_rejected_total", code=m.ErrorCode.PAYLOAD_TOO_LARGE.value)
            await session.emit(m.ErrorEvent, m.ErrorPayload(
                code=m.ErrorCode.PAYLOAD_TOO_LARGE,
                message=f"frame exceeds {self.settings.max_frame_bytes} bytes or width {max_width}",
                ref_event_id=event.event_id,
            ))
            return
        if not shared and not session.frame_bucket.allow():  # the shared screen is limited per request instead
            self.metrics.inc("vision_frames_rejected_total", code=m.ErrorCode.RATE_LIMITED.value)
            await session.emit(m.ErrorEvent, m.ErrorPayload(
                code=m.ErrorCode.RATE_LIMITED, message="frame rate exceeded", retryable=True,
                ref_event_id=event.event_id,
            ))
            return
        if session.accept_frame(frame):
            self.metrics.inc("vision_frames_accepted_total")
        else:
            self.metrics.inc("vision_frames_rejected_total", code="UNREQUESTED")

    async def _on_screen_share_state(self, session: Session, event: m.ScreenShareState) -> None:
        session.set_remote_share(event.payload.active)
        log.info("caller's screen share", extra={"session_id": session.id, "active": event.payload.active,
                                                 "allowed": session.consent.shared_screen})

    async def _on_control_interrupt(self, session: Session, event: m.ControlInterrupt) -> None:
        started = time.perf_counter()
        cancelled = session.interrupt()
        self.metrics.inc("interrupts_total", reason=event.payload.reason.value)
        await session.emit(m.ControlInterruptAck, m.InterruptAckPayload(cancelled_turns=cancelled,
                                                                        epoch=session.epoch))
        self.metrics.observe("interrupt_ack_ms", (time.perf_counter() - started) * 1000)
        if session.presenter is not None:
            await session.presenter.on_interrupt()

    # ------------------------------------------------------------------ skills / presenter

    async def _on_skill_sync(self, session: Session, event: m.SkillSync) -> None:
        session.skills = list(event.payload.skills)
        log.info("skills updated", extra={"session_id": session.id, "skills": [s.name for s in session.skills]})
        self.metrics.inc("skill_syncs_total")
        if session.presenter is not None:
            await session.presenter.emit_state(include_slides=True)

    async def _on_avatar_playback(self, session: Session, event: m.AvatarPlayback) -> None:
        if session.presenter is not None:
            await session.presenter.on_playback(
                event.payload.phase, event.payload.stream_key, event.payload.avatar_text_stream_key,
            )

    async def _on_presentation_control(self, session: Session, event: m.PresentationControl) -> None:
        if self.presentations is None or not self.settings.presentation_enabled:
            await session.emit(m.ErrorEvent, m.ErrorPayload(
                code=m.ErrorCode.UNSUPPORTED_EVENT, message="presentations are disabled", ref_event_id=event.event_id,
            ))
            return
        presenter = self.presentations.presenter(session)
        result = await presenter.control(event.payload.action, event.payload.slide, via="client")
        self.metrics.inc("presentation_controls_total", action=event.payload.action.value)
        log.info("presentation control", extra={"session_id": session.id, "action": event.payload.action.value,
                                                "result": result[:200]})

    async def _on_presentation_file_status(self, session: Session, event: m.PresentationFileStatusEvent) -> None:
        if self.presentations is not None:
            self.presentations.reject(session.id, event.payload)
        log.info("presentation file status", extra={"session_id": session.id,
                                                    "status": event.payload.status.value})

    async def _on_presentation_video_status(self, session: Session, event: m.PresentationVideoStatusEvent) -> None:
        if session.presenter is not None:
            session.presenter.on_video_status(event.payload)

    async def _on_presentation_website_content(self, session: Session,
                                               event: m.PresentationWebsiteContentEvent) -> None:
        if session.presenter is not None:
            session.presenter.on_website_content(event.payload)

    async def _on_presentation_website_position(self, session: Session,
                                                event: m.PresentationWebsitePositionEvent) -> None:
        if session.presenter is not None:
            session.presenter.on_website_position(event.payload)

    async def _on_client_tool_result(self, session: Session, event: m.ClientToolResult) -> None:
        waiter = session.tool_waiters.get(event.payload.call_id)
        if waiter is None or waiter.done():
            if session.note_late_tool_result(event.payload.call_id, event.payload.ok, event.payload.content):
                log.info("late client tool result kept for the next turn", extra={"session_id": session.id})
            else:
                log.info("unknown client tool result ignored", extra={"session_id": session.id})
            return
        waiter.set_result(event.payload)

    async def _on_meeting_update(self, session: Session, event: m.MeetingUpdate) -> None:
        if session.meeting is None:
            log.info("meeting.update for a session that is not a meeting ignored", extra={"session_id": session.id})
            return
        session.meeting = session.meeting.model_copy(update={"role": event.payload.role})
        log.info("meeting role changed", extra={"session_id": session.id, "role": event.payload.role.value})

    async def _on_meeting_instruction(self, session: Session, event: m.MeetingInstruction) -> None:
        if not is_hosting(session):
            self.metrics.inc("meeting_instructions_total", outcome="not_hosting")
            log.info("meeting.instruction while the avatar does not host ignored", extra={"session_id": session.id})
            return
        reason = MEETING_CLOSING_TRIGGER if event.payload.closing else MEETING_TRIGGER
        trigger = session.create_directed_trigger(reason, event.payload.text)
        self.metrics.inc("meeting_instructions_total", outcome="accepted")
        await session.emit(m.AvatarTrigger, m.TriggerPayload(
            trigger_id=trigger.trigger_id, token=trigger.token, reason=reason, expires_at_ms=trigger.expires_at_ms,
        ))

    async def _on_client_action_result(self, session: Session, event: m.ClientActionResult) -> None:
        payload = event.payload
        action = session.action_requests.get(payload.request_id)
        if action is None:
            log.info("result for an unknown client action ignored", extra={"session_id": session.id})
            return
        self.metrics.inc("client_actions_total", action=action.value, outcome=payload.status.value)
        log.info("client action result", extra={"session_id": session.id, "action": action.value,
                                                "status": payload.status.value, "detail": payload.message[:200]})
        waiter = session.action_waiters.get(payload.request_id)
        if waiter is not None and not waiter.done():
            waiter.set_result(payload)
        else:
            session.note_late_tool_result(payload.request_id, payload.status == m.ClientActionStatus.DONE, "已完成")

    async def _on_avatar_motion(self, session: Session, event: m.AvatarMotion) -> None:
        if session.is_stale(event.timestamp_ms):
            self.metrics.inc("perception_stale_dropped_total", type=event.type)
            return
        if self.motions is None:
            await session.emit(m.AvatarMotionState, m.AvatarMotionStatePayload(
                motion=event.payload.motion, accepted=False, origin="client", reason="motions are not available",
                ref_event_id=event.event_id,
            ))
            return
        await self.motions.apply(session, event.payload.motion, "client", ref_event_id=event.event_id)

    # ------------------------------------------------------------------ fusion side effects

    async def _maybe_trigger(self, session: Session, reason: str) -> None:
        presenter = session.presenter
        if presenter is not None and presenter.active:
            return  # a wave or raised hand must not talk over a slide being presented
        trigger = session.create_trigger(reason)
        if trigger is None:
            return
        self.metrics.inc("triggers_total", reason=reason)
        await session.emit(m.AvatarTrigger, m.TriggerPayload(
            trigger_id=trigger.trigger_id, token=trigger.token, reason=reason[:64],
            expires_at_ms=trigger.expires_at_ms,
        ))

    async def _emit_fusion_state(self, session: Session) -> None:
        now = now_ms()
        recent = session.perception.recent_gestures(now)
        await session.emit(m.FusionState, m.FusionStatePayload(
            summary=session.perception.summary(now)[:1024],
            recent_gestures=[g.gesture for g in recent[-16:]],
            present=session.perception.present,
        ))
