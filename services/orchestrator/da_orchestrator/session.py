"""Per-session state and the session manager.

Ordering / reliability semantics (see docs/architecture/protocol.md):
* Inbound events are de-duplicated by ``event_id`` (bounded LRU) and acked with the highest
  *contiguous* client seq. Out-of-order events are processed on arrival; perception events
  carry their own timestamps and stale ones are dropped.
* ``consent.update`` is applied only if its seq is newer than the last applied consent seq,
  so a delayed/replayed "allow camera" can never override a newer "deny".
* Outbound events get a per-session server seq and are kept in a bounded outbox so a
  reconnecting client can resume with ``resume_from_server_seq``.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import secrets
import time
import uuid
from collections import OrderedDict, deque
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from da_avatar_adapter.signaling import AvatarMotion, AvatarPortrait
from da_protocol import models as m
from pydantic import BaseModel

from da_orchestrator.config import Settings
from da_orchestrator.fusion import TRIGGER_INSTRUCTIONS, PerceptionState
from da_orchestrator.metrics import Metrics
from da_orchestrator.ratelimit import TokenBucket

log = logging.getLogger(__name__)

SendFn = Callable[[str], Awaitable[None]]
CloseFn = Callable[[int, str], Awaitable[None]]


def now_ms() -> int:
    return int(time.time() * 1000)


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:20]}"


class SessionLimitError(Exception):
    pass


@dataclass
class Connection:
    connection_id: str
    send: SendFn
    close: CloseFn


@dataclass
class Trigger:
    trigger_id: str
    token: str
    reason: str
    instruction: str
    expires_at_ms: int


@dataclass
class Turn:
    turn_id: str
    epoch: int
    started_mono: float
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    used_vision: bool = False

    def elapsed_ms(self) -> int:
        return int((time.monotonic() - self.started_mono) * 1000)


@dataclass
class CachedFrame:
    payload: m.FramePayload
    received_mono: float


def resumed_history(history: Sequence[m.HistoryMessage], max_chars: int) -> list[dict[str, str]]:
    """Chat messages for a resumed conversation: the newest turns within ``max_chars``, trigger tokens scrubbed."""
    kept: list[dict[str, str]] = []
    total = 0
    for item in reversed(history):
        text = m.TRIGGER_TOKEN_RE.sub("[触发事件]", item.text).strip()
        if not text:
            continue
        if total + len(text) > max_chars:
            break
        kept.append({"role": item.role, "content": text})
        total += len(text)
    kept.reverse()
    return kept


class Session:
    def __init__(self, session_id: str, settings: Settings, metrics: Metrics,
                 consent: m.ConsentPayload, client: m.ClientInfo,
                 history: Sequence[m.HistoryMessage] = (), *, presentation_auto_resume: bool = False,
                 profile: str = "", share_targets: Sequence[m.ShareTarget] = (),
                 client_tools: Sequence[m.ClientTool] = (), meeting: m.MeetingContext | None = None) -> None:
        self.id = session_id
        self.settings = settings
        self.metrics = metrics
        self.client = client
        self.created_at_ms = now_ms()
        self.expires_at_ms = self.created_at_ms + settings.session_ttl_s * 1000
        self.last_activity_mono = time.monotonic()
        self.closed = False

        # A portrait belongs to this conversation and is reused on WebRTC reconnects.
        self.avatar_portrait: AvatarPortrait | None = None
        # Speech-service id of the caller's cloned voice; replaces the portrait's Edge TTS voice when staged.
        self.voice_clone: str | None = None
        self.avatar_offer_started = False
        self.avatar_lock = asyncio.Lock()
        # Set from the avatar engine's SDP answer: the peer that receives motion commands and its presets.
        self.avatar_webrtc_id: str | None = None
        self.avatar_motions: dict[str, AvatarMotion] = {}
        self.last_motion_mono = float("-inf")

        self.consent = m.ConsentState(
            camera_upload=consent.camera_upload, microphone=consent.microphone,
            shared_screen=consent.shared_screen and settings.shared_screen_enabled, updated_at_ms=self.created_at_ms
        )
        self._consent_seq = 0

        # inbound reliability
        self._seen_event_ids: OrderedDict[str, None] = OrderedDict()
        self.client_contiguous_seq = 0
        self._client_pending: set[int] = set()
        self.clock_offset_ms = 0
        self.event_bucket = TokenBucket(settings.max_events_per_second, settings.event_burst)
        frame_rate = settings.max_frames_per_minute / 60.0
        self.frame_bucket = TokenBucket(frame_rate, max(1.0, min(5.0, float(settings.max_frames_per_minute))))
        self.events_received = 0

        # outbound reliability
        self.server_seq = 0
        self._outbox: deque[tuple[int, str]] = deque(maxlen=settings.outbox_size)
        self.connection: Connection | None = None
        self._send_lock = asyncio.Lock()

        # perception / vision
        self.perception = PerceptionState(window_ms=int(settings.perception_window_s * 1000))
        self.latest_frame: CachedFrame | None = None
        self._frame_waiters: dict[str, tuple[m.FrameSource, asyncio.Future[m.FramePayload | None]]] = {}
        # Since 1.13: whether the other party shares its screen right now (never set without consent.shared_screen).
        self.remote_share_active = False

        # triggers
        self._triggers: dict[str, Trigger] = {}
        self._last_trigger_mono: dict[str, float] = {}

        # Earlier turns of the conversation the client resumed; prepended to every LLM request.
        self.prior_history = resumed_history(history, settings.history_context_chars)

        # skills / PPT presenter (da_orchestrator.presentation.Presenter, created on first use)
        self.skills: list[m.SkillDocument] = []
        self.presentation_auto_resume = presentation_auto_resume
        self.presenter: Any = None

        # Since 1.9: session.hello capabilities (e.g. "action.end_call") and client actions already requested.
        self.capabilities: frozenset[str] = frozenset()
        self.requested_actions: dict[m.ClientAction, str] = {}
        # Every client.action_request sent (request_id -> action), to match the client's results.
        self.action_requests: dict[str, m.ClientAction] = {}
        self.action_waiters: dict[str, asyncio.Future[m.ClientActionResultPayload]] = {}
        # When each tool last succeeded (monotonic), to tell "已经发给您了" from a claim nothing backs.
        self.succeeded_tools: dict[str, float] = {}

        # Since 1.10: the user's own profile (an LLM system note) and what the client can share on screen.
        self.profile = profile.strip()
        self.share_targets: list[m.ShareTarget] = list(share_targets)
        # Since 1.11: tools the client runs for the LLM (waiting calls by call_id), and the meeting it is in.
        self.client_tools: dict[str, m.ClientTool] = {tool.name: tool for tool in client_tools}
        self.tool_waiters: dict[str, asyncio.Future[m.ClientToolResultPayload]] = {}
        # Calls nobody waits for any more (turn interrupted or timed out) and what the late ones did, for the next turn.
        self.abandoned_tools: dict[str, str] = {}
        self.late_tool_results: list[str] = []
        self.meeting = meeting

        # turns
        self.epoch = 0
        self._active_turns: dict[str, Turn] = {}
        self.turns_total = 0

    # ------------------------------------------------------------------ status

    @property
    def connected(self) -> bool:
        return self.connection is not None

    def supports(self, capability: str) -> bool:
        return capability in self.capabilities

    def touch(self) -> None:
        self.last_activity_mono = time.monotonic()

    def limits(self) -> m.SessionLimits:
        s = self.settings
        return m.SessionLimits(
            max_events_per_second=s.max_events_per_second,
            max_frames_per_minute=s.max_frames_per_minute,
            max_frame_bytes=s.max_frame_bytes,
            frame_max_width=s.frame_max_width,
            stale_event_ms=s.stale_event_ms,
        )

    def status(self) -> m.SessionStatus:
        return m.SessionStatus(
            session_id=self.id,
            created_at_ms=self.created_at_ms,
            expires_at_ms=self.expires_at_ms,
            connected=self.connected,
            consent=self.consent,
            turns_total=self.turns_total,
            events_received=self.events_received,
        )

    # ------------------------------------------------------------------ inbound bookkeeping

    def register_inbound(self, event_id: str, seq: int) -> bool:
        """Record an inbound event. Returns False if it is a duplicate."""
        if event_id in self._seen_event_ids:
            self._seen_event_ids.move_to_end(event_id)
            return False
        self._seen_event_ids[event_id] = None
        while len(self._seen_event_ids) > 1024:
            self._seen_event_ids.popitem(last=False)
        if seq > self.client_contiguous_seq:
            self._client_pending.add(seq)
            while self.client_contiguous_seq + 1 in self._client_pending:
                self.client_contiguous_seq += 1
                self._client_pending.discard(self.client_contiguous_seq)
            if len(self._client_pending) > 4096:  # pathological gap; reset the window
                self.client_contiguous_seq = max(self._client_pending)
                self._client_pending.clear()
        self.events_received += 1
        return True

    def reset_client_sequence(self) -> None:
        """A fresh (non-resume) hello restarts the client's seq space."""
        self.client_contiguous_seq = 0
        self._client_pending.clear()
        self._consent_seq = 0

    def server_time_of(self, client_timestamp_ms: int) -> int:
        return client_timestamp_ms + self.clock_offset_ms

    def is_stale(self, client_timestamp_ms: int) -> bool:
        return now_ms() - self.server_time_of(client_timestamp_ms) > self.settings.stale_event_ms

    def apply_consent(self, seq: int, consent: m.ConsentPayload) -> bool:
        if seq <= self._consent_seq:
            return False
        self._consent_seq = seq
        self.consent = m.ConsentState(
            camera_upload=consent.camera_upload, microphone=consent.microphone,
            shared_screen=consent.shared_screen and self.settings.shared_screen_enabled, updated_at_ms=now_ms()
        )
        if not self.consent.camera_upload:
            self.drop_visual_data()
        if not self.consent.shared_screen:
            self.set_remote_share(False)
        return True

    def drop_visual_data(self, source: m.FrameSource = m.FrameSource.CAMERA) -> None:
        if source == m.FrameSource.CAMERA:
            self.latest_frame = None
        for request_id, (wanted, fut) in list(self._frame_waiters.items()):
            if wanted == source:
                self._frame_waiters.pop(request_id)
                if not fut.done():
                    fut.set_result(None)

    def set_remote_share(self, active: bool) -> None:
        """The other party started or stopped sharing; nothing of a share that ended may still be looked at."""
        self.remote_share_active = active and self.consent.shared_screen
        if not self.remote_share_active:
            self.drop_visual_data(m.FrameSource.SHARED_SCREEN)

    # ------------------------------------------------------------------ outbound

    async def emit(self, event_cls: type[m.EventBase], payload: BaseModel) -> int:
        async with self._send_lock:
            self.server_seq += 1
            event = event_cls(
                event_id=new_id("srv"),
                session_id=self.id,
                seq=self.server_seq,
                timestamp_ms=now_ms(),
                source=m.EventSource.ORCHESTRATOR,
                ack=self.client_contiguous_seq,
                payload=payload,
            )
            raw = event.model_dump_json(exclude_none=True)
            self._outbox.append((self.server_seq, raw))
            await self._send_raw(raw)
            return self.server_seq

    async def _send_raw(self, raw: str) -> None:
        conn = self.connection
        if conn is None:
            return
        try:
            await conn.send(raw)
        except Exception:  # connection dropped; event remains in outbox for resume
            log.info("ws send failed; will be replayed on resume", extra={"session_id": self.id})

    def replay_from(self, server_seq: int) -> list[str] | None:
        """Events after ``server_seq``; None if they are no longer fully available."""
        if server_seq >= self.server_seq:
            return []
        if not self._outbox or self._outbox[0][0] > server_seq + 1:
            return None
        return [raw for seq, raw in self._outbox if seq > server_seq]

    async def send_replay(self, raws: list[str]) -> None:
        async with self._send_lock:
            for raw in raws:
                await self._send_raw(raw)

    async def attach(self, connection: Connection) -> None:
        previous, self.connection = self.connection, connection
        self.touch()
        if previous is not None and previous.connection_id != connection.connection_id:
            if self.presentation_auto_resume and self.presenter is not None:
                self.presenter.on_connection_lost()
            with contextlib.suppress(Exception):
                closing = m.SessionClosing(
                    event_id=new_id("srv"), session_id=self.id, seq=max(1, self.server_seq),
                    timestamp_ms=now_ms(), source=m.EventSource.ORCHESTRATOR,
                    payload=m.ClosingPayload(reason=m.CloseReason.REPLACED),
                )
                await previous.send(closing.model_dump_json(exclude_none=True))
                await previous.close(4001, "replaced")

    def detach(self, connection_id: str) -> None:
        if self.connection is not None and self.connection.connection_id == connection_id:
            self.connection = None
            if self.presentation_auto_resume and self.presenter is not None:
                self.presenter.on_connection_lost()
            self.touch()

    # ------------------------------------------------------------------ vision

    def accept_frame(self, frame: m.FramePayload) -> bool:
        """False for a frame of the shared screen nobody asked for (or not any more): it is not kept."""
        waiting = self._frame_waiters.get(frame.request_id) if frame.request_id is not None else None
        if frame.source == m.FrameSource.CAMERA:
            self.latest_frame = CachedFrame(frame, time.monotonic())
        elif waiting is None or waiting[0] != frame.source:
            return False
        if waiting is not None and waiting[0] == frame.source:
            self._frame_waiters.pop(str(frame.request_id), None)
            if not waiting[1].done():
                waiting[1].set_result(frame)
        return True

    def fresh_frame(self) -> m.FramePayload | None:
        cached = self.latest_frame
        if cached is None:
            return None
        if time.monotonic() - cached.received_mono > self.settings.frame_cache_ttl_s:
            self.latest_frame = None
            return None
        return cached.payload

    async def request_frame(self, reason: str) -> m.FramePayload | None:
        if not self.consent.camera_upload:
            return None
        cached = self.fresh_frame()
        if cached is not None:
            return cached
        return await self._request_frame(
            m.FrameSource.CAMERA, reason, max_width=self.settings.frame_max_width,
            jpeg_quality=self.settings.frame_jpeg_quality, timeout_ms=self.settings.vision_frame_timeout_ms)

    async def request_shared_screen(self, reason: str) -> m.FramePayload | None:
        """The current page of what the other party shares. Always a new frame: they may have turned the page."""
        if not self.remote_share_active:
            return None
        return await self._request_frame(
            m.FrameSource.SHARED_SCREEN, reason, max_width=self.settings.shared_screen_max_width,
            jpeg_quality=self.settings.shared_screen_jpeg_quality, timeout_ms=self.settings.shared_screen_timeout_ms)

    async def _request_frame(self, source: m.FrameSource, reason: str, *, max_width: int, jpeg_quality: float,
                             timeout_ms: int) -> m.FramePayload | None:
        if not self.connected:
            return None
        request_id = new_id("frq")
        fut: asyncio.Future[m.FramePayload | None] = asyncio.get_running_loop().create_future()
        self._frame_waiters[request_id] = (source, fut)
        await self.emit(
            m.VisionFrameRequest,
            m.FrameRequestPayload(
                request_id=request_id, reason=reason[:128], max_width=max_width, jpeg_quality=jpeg_quality,
                timeout_ms=timeout_ms, source=source,
            ),
        )
        try:
            return await asyncio.wait_for(fut, timeout_ms / 1000)
        except TimeoutError:
            return None
        finally:
            self._frame_waiters.pop(request_id, None)

    # ------------------------------------------------------------------ client tools

    def remember_abandoned_tool(self, call_id: str, name: str) -> None:
        self.abandoned_tools[call_id] = name
        while len(self.abandoned_tools) > 16:
            self.abandoned_tools.pop(next(iter(self.abandoned_tools)))

    def note_late_tool_result(self, call_id: str, ok: bool, content: str) -> bool:
        """A result for an abandoned call: kept (if it succeeded) for the next turn's context. False if unknown."""
        name = self.abandoned_tools.pop(call_id, None)
        if name is None:
            return False
        if ok:
            self.late_tool_results = [*self.late_tool_results, f"{name}：{content.strip()[:300]}"][-4:]
        return True

    # ------------------------------------------------------------------ triggers

    def create_trigger(self, reason: str) -> Trigger | None:
        instruction = TRIGGER_INSTRUCTIONS.get(reason)
        if instruction is None:
            return None
        mono = time.monotonic()
        last = self._last_trigger_mono.get(reason)
        if last is not None and mono - last < self.settings.trigger_cooldown_s:
            return None
        if self._active_turns:
            return None  # never talk over an in-flight answer
        self._last_trigger_mono[reason] = mono
        self._prune_triggers()
        trigger = Trigger(
            trigger_id=new_id("trg"),
            token=f"{m.TRIGGER_TOKEN_PREFIX}{secrets.token_hex(6)}",
            reason=reason,
            instruction=instruction,
            expires_at_ms=now_ms() + int(self.settings.trigger_ttl_s * 1000),
        )
        self._triggers[trigger.token] = trigger
        return trigger

    def consume_trigger(self, token: str) -> Trigger | None:
        self._prune_triggers()
        return self._triggers.pop(token, None)

    def create_directed_trigger(self, reason: str, instruction: str) -> Trigger:
        """A trigger the orchestrator itself paces (presentation narration): no cooldown or busy check."""
        self._prune_triggers()
        trigger = Trigger(
            trigger_id=new_id("trg"),
            token=f"{m.TRIGGER_TOKEN_PREFIX}{secrets.token_hex(6)}",
            reason=reason,
            instruction=instruction,
            expires_at_ms=now_ms() + int(self.settings.trigger_ttl_s * 1000),
        )
        self._triggers[trigger.token] = trigger
        return trigger

    def _prune_triggers(self) -> None:
        current = now_ms()
        for token in [t for t, trg in self._triggers.items() if trg.expires_at_ms < current]:
            del self._triggers[token]

    # ------------------------------------------------------------------ turns / interrupt

    def begin_turn(self) -> Turn:
        # A new user turn supersedes any older in-flight answer.
        for turn in self._active_turns.values():
            turn.cancel_event.set()
        self._active_turns.clear()
        turn = Turn(turn_id=new_id("turn"), epoch=self.epoch, started_mono=time.monotonic())
        self._active_turns[turn.turn_id] = turn
        self.turns_total += 1
        self.touch()
        return turn

    def end_turn(self, turn: Turn) -> None:
        self._active_turns.pop(turn.turn_id, None)

    def is_turn_current(self, turn: Turn) -> bool:
        return not self.closed and turn.epoch == self.epoch and not turn.cancel_event.is_set()

    def interrupt(self) -> int:
        self.epoch += 1
        cancelled = 0
        for turn in self._active_turns.values():
            if not turn.cancel_event.is_set():
                turn.cancel_event.set()
                cancelled += 1
        return cancelled

    @property
    def active_turn_count(self) -> int:
        return len(self._active_turns)

    # ------------------------------------------------------------------ teardown

    async def close(self, reason: m.CloseReason) -> None:
        if self.closed:
            return
        self.avatar_portrait = None
        self.voice_clone = None
        self.avatar_motions = {}
        self.avatar_webrtc_id = None
        self.interrupt()
        conn = self.connection
        if conn is not None:
            with contextlib.suppress(Exception):
                await self.emit(m.SessionClosing, m.ClosingPayload(reason=reason))
                await conn.close(4000, reason.value)
        self.closed = True
        self.connection = None
        self.drop_visual_data()
        self.perception.clear()
        self._triggers.clear()
        self._outbox.clear()
        presenter, self.presenter = self.presenter, None
        self.skills = []
        if presenter is not None:
            with contextlib.suppress(Exception):
                await presenter.close()


class SessionManager:
    def __init__(self, settings: Settings, metrics: Metrics) -> None:
        self.settings = settings
        self.metrics = metrics
        self._sessions: dict[str, Session] = {}
        self._lock = asyncio.Lock()
        self._cleanup_task: asyncio.Task[None] | None = None

    def __len__(self) -> int:
        return len(self._sessions)

    def sessions(self) -> list[Session]:
        return list(self._sessions.values())

    async def create(self, client: m.ClientInfo, consent: m.ConsentPayload,
                     history: Sequence[m.HistoryMessage] = (), *, presentation_auto_resume: bool = False,
                     profile: str = "", share_targets: Sequence[m.ShareTarget] = (),
                     client_tools: Sequence[m.ClientTool] = (), meeting: m.MeetingContext | None = None) -> Session:
        async with self._lock:
            if len(self._sessions) >= self.settings.max_sessions:
                raise SessionLimitError(f"session limit {self.settings.max_sessions} reached")
            session = Session(new_id("s"), self.settings, self.metrics, consent, client, history,
                              presentation_auto_resume=presentation_auto_resume, profile=profile,
                              share_targets=share_targets, client_tools=client_tools, meeting=meeting)
            self._sessions[session.id] = session
            self.metrics.set_gauge("sessions_active", len(self._sessions))
            log.info("session created", extra={"session_id": session.id, "platform": client.platform,
                                               "history_messages": len(session.prior_history),
                                               "profile_chars": len(session.profile),
                                               "share_targets": len(session.share_targets),
                                               "client_tools": sorted(session.client_tools),
                                               "meeting_role": session.meeting.role.value if session.meeting else None})
            return session

    def get(self, session_id: str) -> Session | None:
        return self._sessions.get(session_id)

    def resolve_for_avatar(self, avatar_session_id: str | None) -> Session | None:
        """Map an OpenAvatarChat session id back to an orchestrator session.

        OAC uses the client's webrtc_id (== orchestrator session id) but appends ``-xxxxxxxx`` on
        id conflicts. Without a header, fall back to the only active session (single-route PoC).
        """
        if avatar_session_id:
            # Strip up to two suffixes: the client's reconnect suffix and OAC's conflict suffix.
            candidate = avatar_session_id
            for _ in range(3):
                session = self._sessions.get(candidate)
                if session is not None or "-" not in candidate:
                    return session
                candidate = candidate.rsplit("-", 1)[0]
            return None
        if len(self._sessions) == 1:
            return next(iter(self._sessions.values()))
        return None

    async def delete(self, session_id: str, reason: m.CloseReason) -> bool:
        async with self._lock:
            session = self._sessions.pop(session_id, None)
            self.metrics.set_gauge("sessions_active", len(self._sessions))
        if session is None:
            return False
        await session.close(reason)
        self.metrics.inc("sessions_closed_total", reason=reason.value)
        log.info("session closed", extra={"session_id": session_id, "reason": reason.value})
        return True

    async def sweep(self) -> list[str]:
        current_ms = now_ms()
        mono = time.monotonic()
        expired: list[tuple[str, m.CloseReason]] = []
        for session in list(self._sessions.values()):
            if current_ms >= session.expires_at_ms:
                expired.append((session.id, m.CloseReason.EXPIRED))
            elif not session.connected and mono - session.last_activity_mono > self.settings.idle_timeout_s:
                expired.append((session.id, m.CloseReason.IDLE_TIMEOUT))
        for session_id, reason in expired:
            await self.delete(session_id, reason)
        return [sid for sid, _ in expired]

    async def _cleanup_loop(self, interval_s: float) -> None:
        while True:
            await asyncio.sleep(interval_s)
            try:
                await self.sweep()
            except Exception:
                log.exception("session sweep failed")

    def start(self, interval_s: float = 5.0) -> None:
        if self._cleanup_task is None:
            self._cleanup_task = asyncio.create_task(self._cleanup_loop(interval_s))

    async def shutdown(self) -> None:
        if self._cleanup_task is not None:
            self._cleanup_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._cleanup_task
            self._cleanup_task = None
        for session_id in list(self._sessions):
            await self.delete(session_id, m.CloseReason.SERVER_SHUTDOWN)


def event_type_of(raw: dict[str, Any]) -> str:
    value = raw.get("type")
    return value if isinstance(value, str) else ""
