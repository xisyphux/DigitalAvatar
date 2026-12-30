"""Control-channel event protocol (schema v1).

This module is the single source of truth. `packages/protocol/scripts/export_schema.py`
exports JSON Schema to `packages/protocol/schema/protocol.schema.json`, from which the
TypeScript types are generated.

Compatibility rules:
* Minor versions (``1.x``) only add optional fields or new event types; receivers ignore
  unknown fields and reply ``error{code=UNSUPPORTED_EVENT}`` for unknown event types.
* A major version change requires a new WebSocket path (``/v2/ws``).
"""

from __future__ import annotations

import json
import re
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, field_validator

SCHEMA_VERSION = "1.13"
AVATAR_TEXT_STREAM_KEY_PATTERN = r"^[A-Za-z0-9_-]{1,96}:stream_[0-9]+_[0-9]+$"
SCHEMA_MAJOR = 1
_SCHEMA_VERSION_RE = re.compile(r"^(\d+)\.(\d+)$")

# Text token the desktop client injects into OpenAvatarChat as "human text" to make the avatar
# react to a non-verbal trigger. It must survive OAC's text filter, which keeps only
# [a-zA-Z0-9], CJK and basic punctuation — hence no brackets/underscores.
TRIGGER_TOKEN_PREFIX = "DATRIGGER"
TRIGGER_TOKEN_RE = re.compile(rf"{TRIGGER_TOKEN_PREFIX}([0-9a-f]{{12}})")

MAX_FRAME_BASE64_CHARS = 700_000  # ~512 KiB of binary JPEG/WebP
MAX_SKILLS = 8
MAX_SKILL_BODY_CHARS = 16_000
MAX_DECK_SLIDES = 300
MAX_TALK_BUDGET_MS = 3 * 3600 * 1000
MAX_HISTORY_MESSAGES = 200
MAX_HISTORY_MESSAGE_CHARS = 4_000
# Since 1.10: what the client tells the LLM about the user the avatar stands in for, and what it may share.
MAX_PROFILE_CHARS = 4_000
MAX_SHARE_TARGETS = 8
MAX_SHARE_TARGET_NAME_CHARS = 64
# Since 1.11: tools the client runs for the LLM, and what they may return.
MAX_CLIENT_TOOLS = 16
MAX_CLIENT_TOOL_SCHEMA_CHARS = 4_000
MAX_CLIENT_TOOL_RESULT_CHARS = 8_000
# Since 1.12: a meeting.instruction's text.
MAX_MEETING_INSTRUCTION_CHARS = 1000
MAX_MEETING_ADDRESS_NAMES = 8
# Since 1.9: a client that can carry out ``client.action_request`` for an action announces it in
# ``session.hello.capabilities`` as this prefix plus the action name, e.g. ``action.end_call``.
ACTION_CAPABILITY_PREFIX = "action."
# Since 1.13: a client that can send a frame of the screen the other party shares with it announces this.
SHARED_SCREEN_CAPABILITY = "vision.shared_screen"

Identifier = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_\-]+$")]
# Preset avatar motion id, e.g. ``raise_hand`` (the avatar engine publishes the available set per session).
MotionId = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,31}$")]
# Agent Skills naming rule (agentskills.io): lowercase letters, digits and hyphens.
SkillName = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")]
SlideNumber = Annotated[int, Field(ge=1, le=MAX_DECK_SLIDES)]
# Since 1.11: an LLM function name, e.g. ``send_message``.
ToolName = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")]
Confidence = Annotated[float, Field(ge=0.0, le=1.0)]
EpochMs = Annotated[int, Field(ge=0)]


def is_supported_schema_version(version: str) -> bool:
    match = _SCHEMA_VERSION_RE.match(version)
    return match is not None and int(match.group(1)) == SCHEMA_MAJOR


class _Model(BaseModel):
    # Forward compatibility: unknown fields from newer minor versions are ignored.
    model_config = ConfigDict(extra="ignore", frozen=True)


class EventSource(StrEnum):
    DESKTOP_CLIENT = "desktop-client"
    MEDIAPIPE_LOCAL = "mediapipe-local"
    ORCHESTRATOR = "orchestrator"
    AVATAR_ADAPTER = "avatar-adapter"


class ErrorCode(StrEnum):
    AUTH_INVALID = "AUTH_INVALID"
    AUTH_EXPIRED = "AUTH_EXPIRED"
    SESSION_NOT_FOUND = "SESSION_NOT_FOUND"
    SESSION_LIMIT = "SESSION_LIMIT"
    SCHEMA_INVALID = "SCHEMA_INVALID"
    UNSUPPORTED_VERSION = "UNSUPPORTED_VERSION"
    UNSUPPORTED_EVENT = "UNSUPPORTED_EVENT"
    SESSION_MISMATCH = "SESSION_MISMATCH"
    CONSENT_REQUIRED = "CONSENT_REQUIRED"
    RATE_LIMITED = "RATE_LIMITED"
    PAYLOAD_TOO_LARGE = "PAYLOAD_TOO_LARGE"
    STALE_EVENT = "STALE_EVENT"
    UPSTREAM_TIMEOUT = "UPSTREAM_TIMEOUT"
    UPSTREAM_ERROR = "UPSTREAM_ERROR"
    INTERNAL = "INTERNAL"


class Gesture(StrEnum):
    WAVE_HAND = "wave_hand"
    THUMBS_UP = "thumbs_up"
    THUMBS_DOWN = "thumbs_down"
    OPEN_PALM = "open_palm"
    VICTORY = "victory"
    POINTING_UP = "pointing_up"
    CLOSED_FIST = "closed_fist"
    I_LOVE_YOU = "i_love_you"
    NOD = "nod"
    HEAD_SHAKE = "head_shake"


class Pose(StrEnum):
    HAND_RAISED = "hand_raised"
    LEANING_IN = "leaning_in"


class Handedness(StrEnum):
    LEFT = "left"
    RIGHT = "right"


class InterruptReason(StrEnum):
    USER_BUTTON = "user_button"
    BARGE_IN = "barge_in"
    GESTURE = "gesture"


class CloseReason(StrEnum):
    DELETED = "deleted"
    EXPIRED = "expired"
    IDLE_TIMEOUT = "idle_timeout"
    REPLACED = "replaced"
    SERVER_SHUTDOWN = "server_shutdown"


class TurnPhase(StrEnum):
    STARTED = "started"
    VISION_LOOKUP = "vision_lookup"
    FIRST_TOKEN = "first_token"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    FAILED = "failed"


class PlaybackPhase(StrEnum):
    """Lifecycle of one avatar reply as played to the client (OAC ``client_playback`` stream)."""

    STARTED = "started"
    ENDED = "ended"
    CANCELLED = "cancelled"


class PresentationStatus(StrEnum):
    IDLE = "idle"
    LOADING = "loading"
    READY = "ready"
    PRESENTING = "presenting"
    PAUSED = "paused"
    FINISHED = "finished"
    ERROR = "error"


class PresentationAction(StrEnum):
    NEXT = "next"
    PREVIOUS = "previous"
    GOTO = "goto"
    PAUSE = "pause"
    RESUME = "resume"
    STOP = "stop"


class PresentationFileStatus(StrEnum):
    UPLOADING = "uploading"
    DENIED = "denied"
    NOT_FOUND = "not_found"
    TOO_LARGE = "too_large"
    UNSUPPORTED = "unsupported"
    ERROR = "error"


class SlideImages(StrEnum):
    PENDING = "pending"
    READY = "ready"
    UNAVAILABLE = "unavailable"


class FrameSource(StrEnum):
    """Since 1.13: what a vision frame shows."""

    CAMERA = "camera"
    # What the other party of the call shares on screen (a PPT, a window).
    SHARED_SCREEN = "shared_screen"


class ClientAction(StrEnum):
    """Since 1.9: things the LLM may ask the client to do (only if the client announced the capability)."""

    END_CALL = "end_call"
    # Since 1.10: share one of the client's CreateSessionRequest.share_targets on screen, and stop sharing.
    SHARE = "share"
    STOP_SHARE = "stop_share"


class MeetingRole(StrEnum):
    """Since 1.11: the avatar's role in a meeting session."""

    HOST = "host"
    COHOST = "cohost"
    PARTICIPANT = "participant"


class ClientActionStatus(StrEnum):
    DONE = "done"
    DENIED = "denied"
    FAILED = "failed"
    UNSUPPORTED = "unsupported"


# --------------------------------------------------------------------------- envelope


class EventBase(_Model):
    schema_version: Annotated[str, Field(pattern=r"^\d+\.\d+$")] = SCHEMA_VERSION
    event_id: Identifier = Field(description="Idempotency key; duplicates are acknowledged but ignored.")
    session_id: Identifier
    seq: Annotated[int, Field(ge=1, description="Per-sender, per-session monotonically increasing.")]
    timestamp_ms: EpochMs = Field(description="Sender wall-clock (Unix epoch, ms).")
    source: EventSource
    ack: Annotated[int | None, Field(ge=0)] = Field(
        default=None, description="Highest contiguous seq received from the peer (piggy-backed ack)."
    )


# --------------------------------------------------------------------------- client -> server payloads


class ClientInfo(_Model):
    platform: Annotated[str, Field(max_length=32)]
    app_version: Annotated[str, Field(max_length=32)]


class HelloPayload(_Model):
    client: ClientInfo
    resume_from_server_seq: Annotated[int | None, Field(ge=0)] = Field(
        default=None, description="Last server seq the client processed; enables replay after reconnect."
    )
    capabilities: list[Annotated[str, Field(max_length=32)]] = Field(default_factory=list, max_length=32)


class PingPayload(_Model):
    nonce: Annotated[str, Field(max_length=64)] = ""


class ConsentPayload(_Model):
    camera_upload: bool = Field(description="User allows sampled camera frames to be uploaded for VLM.")
    microphone: bool = True
    shared_screen: bool = Field(
        default=False, description="Since 1.13: the avatar's owner allows it to look at what the other party shares, "
                                   "one frame per question.")


class GesturePayload(_Model):
    gesture: Gesture
    confidence: Confidence
    hand: Handedness | None = None
    started_at_ms: EpochMs
    duration_ms: Annotated[int, Field(ge=0, le=60_000)]
    detector: Annotated[str, Field(max_length=32)] = Field(description="Detector id + version, e.g. wave-v1.")


class PosePayload(_Model):
    pose: Pose
    state: Literal["start", "end"]
    confidence: Confidence


class PresencePayload(_Model):
    present: bool
    people_count: Annotated[int, Field(ge=0, le=16)]


class FramePayload(_Model):
    request_id: Identifier | None = Field(default=None, description="Echo of vision.frame_request.request_id.")
    mime: Literal["image/jpeg", "image/webp"]
    width: Annotated[int, Field(ge=16, le=1920)]
    height: Annotated[int, Field(ge=16, le=1920)]
    captured_at_ms: EpochMs
    data_b64: Annotated[str, Field(min_length=4, max_length=MAX_FRAME_BASE64_CHARS)]
    source: FrameSource = Field(default=FrameSource.CAMERA, description="Since 1.13; echo of the request's source.")


class ScreenSharePayload(_Model):
    active: bool = Field(description="Whether the other party is sharing its screen right now.")


class InterruptPayload(_Model):
    reason: InterruptReason


class AckPayload(_Model):
    pass


class AvatarMotionPayload(_Model):
    motion: MotionId = Field(description="One of the avatar_motions ids returned with the avatar SDP answer.")


class SkillDocument(_Model):
    """An Agent Skills style document (``SKILL.md``): front-matter name/description plus Markdown body."""

    name: SkillName
    description: Annotated[str, Field(min_length=1, max_length=1024)]
    body: Annotated[str, Field(max_length=MAX_SKILL_BODY_CHARS)] = ""


class SkillSyncPayload(_Model):
    skills: list[SkillDocument] = Field(
        default_factory=list, max_length=MAX_SKILLS,
        description="The complete set of skills the user enabled; replaces any earlier set.",
    )


class PlaybackPayload(_Model):
    phase: PlaybackPhase
    stream_key: Annotated[str, Field(min_length=1, max_length=128)] = Field(
        description="OAC client_playback stream key from the avatar DataChannel ChatSignal.")
    avatar_text_stream_key: str | None = Field(
        default=None, max_length=128, pattern=AVATAR_TEXT_STREAM_KEY_PATTERN,
        description="Since 1.8: OAC session ID and the avatar_text ancestor of this playback, joined by a colon.",
    )


class PresentationControlPayload(_Model):
    action: PresentationAction
    slide: SlideNumber | None = Field(default=None, description="1-based slide number, required for goto.")


class PresentationFileStatusPayload(_Model):
    request_id: Identifier = Field(description="Echo of presentation.file_request.request_id.")
    status: PresentationFileStatus
    message: Annotated[str, Field(max_length=256)] = ""


class PresentationVideoStatusPayload(_Model):
    video_id: Identifier = Field(description="Echo of the active presentation.state.video_id.")
    status: Literal["ended", "error"]


class ClientToolResultPayload(_Model):
    call_id: Identifier = Field(description="Echo of client.tool_call.call_id.")
    ok: bool
    content: Annotated[str, Field(max_length=MAX_CLIENT_TOOL_RESULT_CHARS)] = Field(
        default="", description="What the tool found or did (or why it failed); given to the LLM as the tool result.")


class MeetingUpdatePayload(_Model):
    role: MeetingRole


class MeetingInstructionPayload(_Model):
    text: Annotated[str, Field(min_length=1, max_length=MAX_MEETING_INSTRUCTION_CHARS)] = Field(
        description="What the avatar should do now as host (open, move to the next agenda item, remind...).")
    closing: bool = Field(default=False, description="The agenda is over: in this turn the avatar may end_call.")


class ClientActionResultPayload(_Model):
    request_id: Identifier = Field(description="Echo of client.action_request.request_id.")
    status: ClientActionStatus
    message: Annotated[str, Field(max_length=256)] = ""


class PresentationWebsiteSection(_Model):
    title: Annotated[str, Field(min_length=1, max_length=160)]
    text: Annotated[str, Field(min_length=1, max_length=1000)]


class PresentationWebsiteContentPayload(_Model):
    website_id: Identifier = Field(description="Echo of the active presentation.state.website.id.")
    sections: list[PresentationWebsiteSection] = Field(
        max_length=3, description="Plain text in DOM order; empty if the page or its content is unavailable.")


WebsiteSectionIndex = Annotated[int, Field(strict=True, ge=0, le=2)]


class PresentationWebsitePositionPayload(_Model):
    website_id: Identifier = Field(description="Echo of the active presentation.state.website.id.")
    section: WebsiteSectionIndex
    status: Literal["located", "unavailable"]


# --------------------------------------------------------------------------- server -> client payloads


class SessionLimits(_Model):
    max_events_per_second: float
    max_frames_per_minute: int
    max_frame_bytes: int
    frame_max_width: int
    stale_event_ms: int


class ConsentState(_Model):
    camera_upload: bool
    microphone: bool
    shared_screen: bool = Field(default=False, description="Since 1.13; false if the server cannot use it.")
    updated_at_ms: EpochMs


class WelcomePayload(_Model):
    resumed: bool
    server_seq: Annotated[int, Field(ge=0)]
    last_client_seq: Annotated[int, Field(ge=0)]
    heartbeat_interval_ms: int
    limits: SessionLimits
    consent: ConsentState


class PongPayload(_Model):
    nonce: str = ""
    client_timestamp_ms: EpochMs
    server_timestamp_ms: EpochMs


class FrameRequestPayload(_Model):
    request_id: Identifier
    reason: Annotated[str, Field(max_length=128)]
    max_width: Annotated[int, Field(ge=64, le=1920)]
    jpeg_quality: Annotated[float, Field(gt=0.0, le=1.0)]
    timeout_ms: Annotated[int, Field(ge=100, le=10_000)]
    source: FrameSource = Field(
        default=FrameSource.CAMERA, description="Since 1.13; shared_screen only for clients with that capability.")


class TriggerPayload(_Model):
    trigger_id: Identifier
    token: Annotated[str, Field(pattern=TRIGGER_TOKEN_RE.pattern)]
    reason: Annotated[str, Field(max_length=64)]
    expires_at_ms: EpochMs


class InterruptAckPayload(_Model):
    cancelled_turns: Annotated[int, Field(ge=0)]
    epoch: Annotated[int, Field(ge=0)]


class TurnPayload(_Model):
    turn_id: Identifier
    phase: TurnPhase
    elapsed_ms: Annotated[int, Field(ge=0)]
    used_vision: bool = False
    detail: Annotated[str, Field(max_length=256)] = ""


class FusionStatePayload(_Model):
    summary: Annotated[str, Field(max_length=1024)]
    recent_gestures: list[Gesture] = Field(default_factory=list, max_length=16)
    present: bool | None = None


class AvatarMotionStatePayload(_Model):
    motion: MotionId
    accepted: bool = Field(description="The avatar engine queued the motion for its next rendered chunk.")
    origin: Literal["client", "voice"] = Field(description="Requested by the client UI or recognised in speech.")
    reason: Annotated[str, Field(max_length=128)] = ""
    ref_event_id: Identifier | None = None


class PresentationFileRequestPayload(_Model):
    request_id: Identifier
    path: Annotated[str, Field(min_length=1, max_length=1024)] = Field(
        description="Path the LLM asked to open; the client only reads paths written in the user's own skills.")
    max_bytes: Annotated[int, Field(ge=1)]
    upload_url: str = Field(description="PUT the file bytes here with the session token.")
    timeout_ms: Annotated[int, Field(ge=1000, le=600_000)]


class ClientToolCallPayload(_Model):
    call_id: Identifier
    name: ToolName
    arguments: dict[str, Any] = Field(default_factory=dict, description="Arguments the LLM gave, as JSON.")


class ClientActionRequestPayload(_Model):
    request_id: Identifier
    action: ClientAction
    reason: Annotated[str, Field(max_length=256)] = Field(default="", description="Why the LLM asked, for logs.")
    after_speech: bool = Field(
        default=True, description="Carry the action out once the avatar has finished speaking its current reply.")
    target: Annotated[str, Field(max_length=MAX_SHARE_TARGET_NAME_CHARS)] | None = Field(
        default=None, description="Since 1.10, for share: the name of one of the session's share_targets.")


class SlideSummary(_Model):
    number: SlideNumber
    title: Annotated[str, Field(max_length=200)] = ""
    text: Annotated[str, Field(max_length=600)] = Field(default="", description="Excerpt for a text-only fallback.")
    hidden: bool = False


class PresentationWebsiteCue(_Model):
    id: Identifier
    site: Literal["akool-live-camera"]
    section: WebsiteSectionIndex | None = Field(
        default=None, description="Absent or null requests content; a zero-based index cues scrolling.")


class PresentationStatePayload(_Model):
    status: PresentationStatus
    deck_id: Identifier | None = None
    source_request_id: Identifier | None = Field(
        default=None, description="Upload request that supplied this deck (1.5).")
    title: Annotated[str, Field(max_length=256)] = ""
    file_name: Annotated[str, Field(max_length=256)] = ""
    slide_count: Annotated[int, Field(ge=0, le=MAX_DECK_SLIDES)] = 0
    current_slide: SlideNumber | None = None
    video_id: Identifier | None = Field(
        default=None, description="Local slide video segment currently playing after narration (1.7).")
    website: PresentationWebsiteCue | None = Field(
        default=None, description="Current live website narration cue (1.7).")
    plan: list[SlideNumber] = Field(default_factory=list, max_length=MAX_DECK_SLIDES,
                                    description="Slides the avatar will present, in order.")
    images: SlideImages = SlideImages.PENDING
    ready_slides: list[SlideNumber] = Field(
        default_factory=list, max_length=MAX_DECK_SLIDES,
        description="Slides whose image can already be fetched while images is still pending.")
    image_url_template: str = Field(
        default="", description="GET with the session token; replace {n} with the slide number (PNG).")
    slides: list[SlideSummary] | None = Field(
        default=None, max_length=MAX_DECK_SLIDES, description="Sent when a deck is (re)loaded; cache by deck_id.")
    message: Annotated[str, Field(max_length=512)] = ""
    budget_ms: Annotated[int, Field(ge=0, le=MAX_TALK_BUDGET_MS)] | None = Field(
        default=None, description="Requested length of the talk (1.4); null = no time limit.")
    elapsed_ms: Annotated[int, Field(ge=0)] = Field(
        default=0, description="Talk time used so far (1.4). It only runs while presenting; questions and pauses "
                               "are not counted, so clients advance it locally only in that status.")


class ErrorPayload(_Model):
    code: ErrorCode
    message: Annotated[str, Field(max_length=512)]
    retryable: bool = False
    ref_event_id: Identifier | None = None


class ClosingPayload(_Model):
    reason: CloseReason


# --------------------------------------------------------------------------- events

class SessionHello(EventBase):
    type: Literal["session.hello"] = "session.hello"
    payload: HelloPayload


class SessionPing(EventBase):
    type: Literal["session.ping"] = "session.ping"
    payload: PingPayload = PingPayload()


class SessionAck(EventBase):
    type: Literal["session.ack"] = "session.ack"
    payload: AckPayload = AckPayload()


class ConsentUpdate(EventBase):
    type: Literal["consent.update"] = "consent.update"
    payload: ConsentPayload


class PerceptionGesture(EventBase):
    type: Literal["perception.gesture"] = "perception.gesture"
    payload: GesturePayload


class PerceptionPose(EventBase):
    type: Literal["perception.pose"] = "perception.pose"
    payload: PosePayload


class PerceptionPresence(EventBase):
    type: Literal["perception.presence"] = "perception.presence"
    payload: PresencePayload


class VisionFrame(EventBase):
    type: Literal["vision.frame"] = "vision.frame"
    payload: FramePayload


class ScreenShareState(EventBase):
    """Since 1.13: the other party started or stopped sharing its screen."""

    type: Literal["screen_share.state"] = "screen_share.state"
    payload: ScreenSharePayload


class ControlInterrupt(EventBase):
    type: Literal["control.interrupt"] = "control.interrupt"
    payload: InterruptPayload


class AvatarMotion(EventBase):
    """Since 1.1: ask the avatar to play a preset motion (whole-photo Realita sessions)."""

    type: Literal["avatar.motion"] = "avatar.motion"
    payload: AvatarMotionPayload


class SkillSync(EventBase):
    """Since 1.2: the user's skill documents (e.g. "present this PPT"); offered to the LLM with its tools."""

    type: Literal["skill.sync"] = "skill.sync"
    payload: SkillSyncPayload


class AvatarPlayback(EventBase):
    """Since 1.2: the avatar reply started / finished / was cut off on the client (paces presentations)."""

    type: Literal["avatar.playback"] = "avatar.playback"
    payload: PlaybackPayload


class PresentationControl(EventBase):
    """Since 1.2: presenter buttons (next / previous / goto / pause / resume / stop)."""

    type: Literal["presentation.control"] = "presentation.control"
    payload: PresentationControlPayload


class PresentationFileStatusEvent(EventBase):
    """Since 1.2: the client refused or failed a presentation.file_request (success is the REST upload)."""

    type: Literal["presentation.file_status"] = "presentation.file_status"
    payload: PresentationFileStatusPayload


class PresentationVideoStatusEvent(EventBase):
    """Since 1.7: end or failure of a local presentation video segment."""

    type: Literal["presentation.video_status"] = "presentation.video_status"
    payload: PresentationVideoStatusPayload


class PresentationWebsiteContentEvent(EventBase):
    """Since 1.7: plain text captured from the current presentation website."""

    type: Literal["presentation.website_content"] = "presentation.website_content"
    payload: PresentationWebsiteContentPayload


class PresentationWebsitePositionEvent(EventBase):
    """Since 1.7: completion or failure of scrolling to the current website section."""

    type: Literal["presentation.website_position"] = "presentation.website_position"
    payload: PresentationWebsitePositionPayload


class ClientToolResult(EventBase):
    """Since 1.11: the outcome of a client.tool_call; the LLM continues with it."""

    type: Literal["client.tool_result"] = "client.tool_result"
    payload: ClientToolResultPayload


class MeetingUpdate(EventBase):
    """Since 1.11: the avatar's role in the meeting changed (e.g. it was made cohost)."""

    type: Literal["meeting.update"] = "meeting.update"
    payload: MeetingUpdatePayload


class MeetingInstruction(EventBase):
    """Since 1.12: the client's hosting instruction (agenda transition); only while the avatar is host or cohost.

    The orchestrator answers with avatar.trigger; the client injects its token like any trigger. Instructions never
    travel as human text, which OpenAvatarChat filters and any participant could imitate."""

    type: Literal["meeting.instruction"] = "meeting.instruction"
    payload: MeetingInstructionPayload


class ClientActionResult(EventBase):
    """Since 1.9: outcome of a client.action_request."""

    type: Literal["client.action_result"] = "client.action_result"
    payload: ClientActionResultPayload


class SessionWelcome(EventBase):
    type: Literal["session.welcome"] = "session.welcome"
    payload: WelcomePayload


class SessionPong(EventBase):
    type: Literal["session.pong"] = "session.pong"
    payload: PongPayload


class ConsentStateEvent(EventBase):
    type: Literal["consent.state"] = "consent.state"
    payload: ConsentState


class VisionFrameRequest(EventBase):
    type: Literal["vision.frame_request"] = "vision.frame_request"
    payload: FrameRequestPayload


class AvatarTrigger(EventBase):
    type: Literal["avatar.trigger"] = "avatar.trigger"
    payload: TriggerPayload


class ControlInterruptAck(EventBase):
    type: Literal["control.interrupt_ack"] = "control.interrupt_ack"
    payload: InterruptAckPayload


class AssistantTurn(EventBase):
    type: Literal["assistant.turn"] = "assistant.turn"
    payload: TurnPayload


class FusionState(EventBase):
    type: Literal["fusion.state"] = "fusion.state"
    payload: FusionStatePayload


class AvatarMotionState(EventBase):
    """Since 1.1: outcome of a motion request, including motions recognised in the user's speech."""

    type: Literal["avatar.motion_state"] = "avatar.motion_state"
    payload: AvatarMotionStatePayload


class PresentationFileRequest(EventBase):
    """Since 1.2: the LLM asked to open a deck; the client uploads it if the path is in the user's skills."""

    type: Literal["presentation.file_request"] = "presentation.file_request"
    payload: PresentationFileRequestPayload


class PresentationState(EventBase):
    """Since 1.2: deck, current slide and presenter status."""

    type: Literal["presentation.state"] = "presentation.state"
    payload: PresentationStatePayload


class ClientToolCall(EventBase):
    """Since 1.11: the LLM called one of the session's client_tools; answer with client.tool_result."""

    type: Literal["client.tool_call"] = "client.tool_call"
    payload: ClientToolCallPayload


class ClientActionRequest(EventBase):
    """Since 1.9: the LLM asked the client to act (e.g. hang up the phone call it is answering)."""

    type: Literal["client.action_request"] = "client.action_request"
    payload: ClientActionRequestPayload


class ErrorEvent(EventBase):
    type: Literal["error"] = "error"
    payload: ErrorPayload


class SessionClosing(EventBase):
    type: Literal["session.closing"] = "session.closing"
    payload: ClosingPayload


ClientEvent = Annotated[
    SessionHello
    | SessionPing
    | SessionAck
    | ConsentUpdate
    | PerceptionGesture
    | PerceptionPose
    | PerceptionPresence
    | VisionFrame
    | ScreenShareState
    | ControlInterrupt
    | AvatarMotion
    | SkillSync
    | AvatarPlayback
    | PresentationControl
    | PresentationFileStatusEvent
    | PresentationVideoStatusEvent
    | PresentationWebsiteContentEvent
    | PresentationWebsitePositionEvent
    | ClientActionResult
    | ClientToolResult
    | MeetingUpdate
    | MeetingInstruction,
    Field(discriminator="type"),
]

ServerEvent = Annotated[
    SessionWelcome
    | SessionPong
    | SessionAck
    | ConsentStateEvent
    | VisionFrameRequest
    | AvatarTrigger
    | ControlInterruptAck
    | AssistantTurn
    | FusionState
    | AvatarMotionState
    | PresentationFileRequest
    | PresentationState
    | ClientActionRequest
    | ClientToolCall
    | ErrorEvent
    | SessionClosing,
    Field(discriminator="type"),
]

CLIENT_EVENT_TYPES: frozenset[str] = frozenset(
    m.model_fields["type"].default
    for m in (
        SessionHello,
        SessionPing,
        SessionAck,
        ConsentUpdate,
        PerceptionGesture,
        PerceptionPose,
        PerceptionPresence,
        VisionFrame,
        ScreenShareState,
        ControlInterrupt,
        AvatarMotion,
        SkillSync,
        AvatarPlayback,
        PresentationControl,
        PresentationFileStatusEvent,
        PresentationVideoStatusEvent,
        PresentationWebsiteContentEvent,
        PresentationWebsitePositionEvent,
        ClientActionResult,
        ClientToolResult,
        MeetingUpdate,
        MeetingInstruction,
    )
)
SERVER_EVENT_TYPES: frozenset[str] = frozenset(
    m.model_fields["type"].default
    for m in (
        SessionWelcome,
        SessionPong,
        SessionAck,
        ConsentStateEvent,
        VisionFrameRequest,
        AvatarTrigger,
        ControlInterruptAck,
        AssistantTurn,
        FusionState,
        AvatarMotionState,
        PresentationFileRequest,
        PresentationState,
        ClientActionRequest,
        ClientToolCall,
        ErrorEvent,
        SessionClosing,
    )
)

client_event_adapter: TypeAdapter[ClientEvent] = TypeAdapter(ClientEvent)
server_event_adapter: TypeAdapter[ServerEvent] = TypeAdapter(ServerEvent)


# --------------------------------------------------------------------------- REST


class HistoryMessage(_Model):
    """Since 1.3: one earlier turn of a conversation the client saved and now resumes."""

    role: Literal["user", "assistant"]
    text: Annotated[str, Field(min_length=1, max_length=MAX_HISTORY_MESSAGE_CHARS)]


class ShareTarget(_Model):
    """Since 1.10: something the client can put on screen when asked (a web page or an app it opens and shares).

    Only the name and when to use it reach the server; what is opened stays on the client.
    """

    name: Annotated[str, Field(min_length=1, max_length=MAX_SHARE_TARGET_NAME_CHARS)] = Field(
        description="Trimmed; the LLM's share_screen target must match it exactly.")
    description: Annotated[str, Field(max_length=256)] = Field(default="", description="When to share it.")

    @field_validator("name")
    @classmethod
    def _trimmed_name(cls, name: str) -> str:
        if not name.strip():
            raise ValueError("share target name is blank")
        return name.strip()


class ClientTool(_Model):
    """Since 1.11: a tool the client runs for the LLM (send a chat message, look up a calendar, search files...).

    The orchestrator offers it to the LLM like its own tools; a call becomes client.tool_call, and the LLM continues
    with the client.tool_result content (or a timeout error).
    """

    name: ToolName
    description: Annotated[str, Field(min_length=1, max_length=1024)]
    parameters: dict[str, Any] = Field(
        default_factory=lambda: {"type": "object", "properties": {}},
        description="JSON Schema of the arguments; must be an object schema.")
    preamble: Annotated[str, Field(max_length=64)] = Field(
        default="", description="Said before the tool runs if nothing was said yet this turn, e.g. 我查一下。")
    timeout_ms: Annotated[int, Field(ge=1000, le=60_000)] = 20_000

    @field_validator("parameters")
    @classmethod
    def _object_schema(cls, schema: dict[str, Any]) -> dict[str, Any]:
        if schema.get("type") != "object":
            raise ValueError("parameters must be a JSON Schema with type object")
        if len(json.dumps(schema, ensure_ascii=False)) > MAX_CLIENT_TOOL_SCHEMA_CHARS:
            raise ValueError(f"parameters schema is longer than {MAX_CLIENT_TOOL_SCHEMA_CHARS} characters")
        return schema


class MeetingContext(_Model):
    """Since 1.11: the session is a multi-party meeting rather than a two-person conversation.

    The avatar replies only to utterances that address it by one of ``address_names`` and to the client's own
    instructions (human text starting with ``[主持]``, e.g. agenda transitions); as host or cohost it runs the meeting.
    """

    role: MeetingRole = MeetingRole.PARTICIPANT
    address_names: list[Annotated[str, Field(min_length=1, max_length=32)]] = Field(
        default_factory=list, max_length=MAX_MEETING_ADDRESS_NAMES)


class CreateSessionRequest(_Model):
    client: ClientInfo
    consent: ConsentPayload = ConsentPayload(camera_upload=False, microphone=True)
    presentation_auto_resume: bool = Field(
        default=False, strict=True,
        description="Since 1.8: resume PPT narration after an interrupting question's answer finishes playing.",
    )
    history: list[HistoryMessage] = Field(
        default_factory=list, max_length=MAX_HISTORY_MESSAGES,
        description="Since 1.3: earlier turns of a conversation saved on the client, oldest first. The orchestrator "
        "puts the newest of them (DA_HISTORY_CONTEXT_CHARS) before the live dialogue in every LLM request.",
    )
    profile: Annotated[str, Field(max_length=MAX_PROFILE_CHARS)] = Field(
        default="", description="Since 1.10: the user the avatar stands in for, written by that user (name, role, "
        "what callers may be told, rules). Added to every LLM request of the session.")
    share_targets: list[ShareTarget] = Field(
        default_factory=list, max_length=MAX_SHARE_TARGETS,
        description="Since 1.10: what a client that announced action.share can put on screen; names are unique.")

    client_tools: list[ClientTool] = Field(
        default_factory=list, max_length=MAX_CLIENT_TOOLS,
        description="Since 1.11: tools this client runs for the LLM; names are unique. A client with client_tools "
        "handles its skills itself (the PPT presenter is not used).")
    meeting: MeetingContext | None = Field(default=None, description="Since 1.11: set for a meeting session.")

    @field_validator("client_tools")
    @classmethod
    def _unique_tool_names(cls, tools: list[ClientTool]) -> list[ClientTool]:
        names = [t.name for t in tools]
        if len(set(names)) != len(names):
            raise ValueError("client_tools names must be unique")
        return tools

    @field_validator("share_targets")
    @classmethod
    def _unique_share_names(cls, targets: list[ShareTarget]) -> list[ShareTarget]:
        names = [t.name for t in targets]
        if len(set(names)) != len(names):
            raise ValueError("share_targets names must be unique")
        return targets


class IceServer(_Model):
    urls: list[str]
    username: str | None = None
    credential: str | None = None


class AvatarConnection(_Model):
    kind: Literal["openavatarchat-rtc"] = "openavatarchat-rtc"
    offer_url: str = Field(description="fastrtc signaling endpoint (POST SDP offer / ICE candidates).")
    webrtc_id: Identifier = Field(
        description="fastrtc webrtc_id (== OAC session id). Reconnects may use '<webrtc_id>-<1..16 alnum>'."
    )
    ice_servers: list[IceServer] = Field(default_factory=list)
    send_camera_video: bool = Field(
        default=False,
        description="Send the real camera track to the avatar engine. When false the client must still send a "
        "synthetic placeholder video track (fastrtc only returns avatar video for an incoming video track).",
    )


class CreateSessionResponse(_Model):
    session_id: Identifier
    session_token: str
    expires_at_ms: EpochMs
    ws_url: str
    avatar: AvatarConnection
    limits: SessionLimits


class SessionStatus(_Model):
    session_id: Identifier
    created_at_ms: EpochMs
    expires_at_ms: EpochMs
    connected: bool
    consent: ConsentState
    turns_total: int
    events_received: int
