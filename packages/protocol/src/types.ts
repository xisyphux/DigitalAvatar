/**
 * Hand-written TypeScript mirror of `da_protocol.models` (schema v1).
 *
 * Fields with a default on the Python side are optional here because peers may omit them.
 * `test/schema-sync.test.ts` checks event type lists and enums against the generated JSON Schema.
 */

// --------------------------------------------------------------------------- enums

export const EVENT_SOURCES = ["desktop-client", "mediapipe-local", "orchestrator", "avatar-adapter"] as const;
export type EventSource = (typeof EVENT_SOURCES)[number];

export const ERROR_CODES = [
  "AUTH_INVALID",
  "AUTH_EXPIRED",
  "SESSION_NOT_FOUND",
  "SESSION_LIMIT",
  "SCHEMA_INVALID",
  "UNSUPPORTED_VERSION",
  "UNSUPPORTED_EVENT",
  "SESSION_MISMATCH",
  "CONSENT_REQUIRED",
  "RATE_LIMITED",
  "PAYLOAD_TOO_LARGE",
  "STALE_EVENT",
  "UPSTREAM_TIMEOUT",
  "UPSTREAM_ERROR",
  "INTERNAL",
] as const;
export type ErrorCode = (typeof ERROR_CODES)[number];

export const GESTURES = [
  "wave_hand",
  "thumbs_up",
  "thumbs_down",
  "open_palm",
  "victory",
  "pointing_up",
  "closed_fist",
  "i_love_you",
  "nod",
  "head_shake",
] as const;
export type Gesture = (typeof GESTURES)[number];

export const POSES = ["hand_raised", "leaning_in"] as const;
export type Pose = (typeof POSES)[number];

export const HANDEDNESS = ["left", "right"] as const;
export type Handedness = (typeof HANDEDNESS)[number];

export const INTERRUPT_REASONS = ["user_button", "barge_in", "gesture"] as const;
export type InterruptReason = (typeof INTERRUPT_REASONS)[number];

export const CLOSE_REASONS = ["deleted", "expired", "idle_timeout", "replaced", "server_shutdown"] as const;
export type CloseReason = (typeof CLOSE_REASONS)[number];

export const TURN_PHASES = ["started", "vision_lookup", "first_token", "completed", "cancelled", "failed"] as const;
export type TurnPhase = (typeof TURN_PHASES)[number];

export const PLAYBACK_PHASES = ["started", "ended", "cancelled"] as const;
export type PlaybackPhase = (typeof PLAYBACK_PHASES)[number];

export const PRESENTATION_STATUSES = [
  "idle",
  "loading",
  "ready",
  "presenting",
  "paused",
  "finished",
  "error",
] as const;
export type PresentationStatus = (typeof PRESENTATION_STATUSES)[number];

export const PRESENTATION_ACTIONS = ["next", "previous", "goto", "pause", "resume", "stop"] as const;
export type PresentationAction = (typeof PRESENTATION_ACTIONS)[number];

export const PRESENTATION_FILE_STATUSES = [
  "uploading",
  "denied",
  "not_found",
  "too_large",
  "unsupported",
  "error",
] as const;
export type PresentationFileStatus = (typeof PRESENTATION_FILE_STATUSES)[number];

export const SLIDE_IMAGES = ["pending", "ready", "unavailable"] as const;
export type SlideImages = (typeof SLIDE_IMAGES)[number];

/** Since 1.9. Actions the LLM may ask a client to carry out (see ACTION_CAPABILITY_PREFIX). */
/** share / stop_share since 1.10. */
export const CLIENT_ACTIONS = ["end_call", "share", "stop_share"] as const;
export type ClientAction = (typeof CLIENT_ACTIONS)[number];

export const CLIENT_ACTION_STATUSES = ["done", "denied", "failed", "unsupported"] as const;
export type ClientActionStatus = (typeof CLIENT_ACTION_STATUSES)[number];

// --------------------------------------------------------------------------- envelope

export interface EventEnvelope {
  schema_version?: string;
  /** Idempotency key; duplicates are acknowledged but ignored. */
  event_id: string;
  session_id: string;
  /** Per-sender, per-session monotonically increasing (>= 1). */
  seq: number;
  /** Sender wall-clock (Unix epoch, ms). */
  timestamp_ms: number;
  source: EventSource;
  /** Highest contiguous seq received from the peer (piggy-backed ack). */
  ack?: number | null;
}

export interface Event<T extends string, P> extends EventEnvelope {
  type: T;
  payload: P;
}

// --------------------------------------------------------------------------- client -> server payloads

export interface ClientInfo {
  platform: string;
  app_version: string;
}

export interface HelloPayload {
  client: ClientInfo;
  /** Last server seq the client processed; enables replay after reconnect. */
  resume_from_server_seq?: number | null;
  capabilities?: string[];
}

export interface PingPayload {
  nonce?: string;
}

export interface ConsentPayload {
  /** User allows sampled camera frames to be uploaded for VLM. */
  camera_upload: boolean;
  microphone?: boolean;
  /** Since 1.13. The avatar may look at what the other party shares, one frame per question. */
  shared_screen?: boolean;
}

export interface GesturePayload {
  gesture: Gesture;
  confidence: number;
  hand?: Handedness | null;
  started_at_ms: number;
  duration_ms: number;
  /** Detector id + version, e.g. `wave-v1`. */
  detector: string;
}

export interface PosePayload {
  pose: Pose;
  state: "start" | "end";
  confidence: number;
}

export interface PresencePayload {
  present: boolean;
  people_count: number;
}

/** Since 1.13. `shared_screen`: what the other party of the call shares on screen. */
export const FRAME_SOURCES = ["camera", "shared_screen"] as const;
export type FrameSource = (typeof FRAME_SOURCES)[number];

export type FrameMime = "image/jpeg" | "image/webp";

export interface FramePayload {
  /** Echo of `vision.frame_request.request_id`. */
  request_id?: string | null;
  mime: FrameMime;
  width: number;
  height: number;
  captured_at_ms: number;
  /** Raw base64 (no `data:` prefix). */
  data_b64: string;
  /** Since 1.13. Echo of the request's source. */
  source?: FrameSource;
}

/** Since 1.13. Whether the other party is sharing its screen right now. */
export interface ScreenSharePayload {
  active: boolean;
}

export interface InterruptPayload {
  reason: InterruptReason;
}

export type AckPayload = Record<string, never>;

/** Since 1.1. `motion` is one of the `avatar_motions` ids returned with the avatar SDP answer. */
export interface AvatarMotionPayload {
  motion: string;
}

/** Since 1.2. Agent Skills style document: front-matter `name` / `description` plus Markdown body. */
export interface SkillDocument {
  /** Lowercase letters, digits and hyphens (max 64). */
  name: string;
  description: string;
  body?: string;
}

/** Since 1.2. The complete set of enabled skills; replaces any earlier set. */
export interface SkillSyncPayload {
  skills?: SkillDocument[];
}

/** Since 1.2. Lifecycle of one avatar reply as played to the client (OAC `client_playback` stream). */
export interface PlaybackPayload {
  phase: PlaybackPhase;
  stream_key: string;
  /** Since 1.8. OAC session ID and the ancestor avatar_text stream key, joined by a colon. */
  avatar_text_stream_key?: string | null;
}

/** Since 1.2. Presenter buttons. `slide` (1-based) is required for `goto`. */
export interface PresentationControlPayload {
  action: PresentationAction;
  slide?: number | null;
}

/** Since 1.2. The client refused or failed a file request (success is the REST upload). */
export interface PresentationFileStatusPayload {
  request_id: string;
  status: PresentationFileStatus;
  message?: string;
}

/** Since 1.11. Outcome of a client.tool_call; the LLM continues with `content`. */
export interface ClientToolResultPayload {
  call_id: string;
  ok: boolean;
  /** ≤ MAX_CLIENT_TOOL_RESULT_CHARS characters. */
  content?: string;
}

/** Since 1.11. The avatar's role in the meeting changed. */
export interface MeetingUpdatePayload {
  role: MeetingRole;
}

/**
 * Since 1.12. A hosting instruction (agenda transition), accepted while the avatar is host or cohost; the
 * orchestrator answers with avatar.trigger. `closing`: the agenda is over and the avatar may leave (end_call).
 */
export interface MeetingInstructionPayload {
  /** 1–MAX_MEETING_INSTRUCTION_CHARS characters. */
  text: string;
  closing?: boolean;
}

/** Since 1.9. Outcome of a client.action_request. */
export interface ClientActionResultPayload {
  request_id: string;
  status: ClientActionStatus;
  /** ≤ 256 characters. */
  message?: string;
}

/** Since 1.7. End or failure of the active local slide video. */
export interface PresentationVideoStatusPayload {
  video_id: string;
  status: "ended" | "error";
}

export interface PresentationWebsiteSection {
  title: string;
  text: string;
}

/** Since 1.7. Plain text from the active presentation page. */
export interface PresentationWebsiteContentPayload {
  website_id: string;
  /** Up to three sections in DOM order, or empty when the page cannot be read. */
  sections: PresentationWebsiteSection[];
}

/** Since 1.7. Confirms whether the active website section is visible. */
export interface PresentationWebsitePositionPayload {
  website_id: string;
  section: number;
  status: "located" | "unavailable";
}

// --------------------------------------------------------------------------- server -> client payloads

export interface SessionLimits {
  max_events_per_second: number;
  max_frames_per_minute: number;
  max_frame_bytes: number;
  frame_max_width: number;
  stale_event_ms: number;
}

export interface ConsentState {
  camera_upload: boolean;
  microphone: boolean;
  /** Since 1.13. False if the server cannot use it. */
  shared_screen?: boolean;
  updated_at_ms: number;
}

export interface WelcomePayload {
  resumed: boolean;
  server_seq: number;
  last_client_seq: number;
  heartbeat_interval_ms: number;
  limits: SessionLimits;
  consent: ConsentState;
}

export interface PongPayload {
  nonce?: string;
  client_timestamp_ms: number;
  server_timestamp_ms: number;
}

export interface FrameRequestPayload {
  request_id: string;
  reason: string;
  max_width: number;
  jpeg_quality: number;
  timeout_ms: number;
  /** Since 1.13. `shared_screen` only for clients that announced SHARED_SCREEN_CAPABILITY. */
  source?: FrameSource;
}

export interface TriggerPayload {
  trigger_id: string;
  token: string;
  reason: string;
  expires_at_ms: number;
}

export interface AvatarMotionStatePayload {
  motion: string;
  accepted: boolean;
  origin: "client" | "voice";
  reason?: string;
  ref_event_id?: string | null;
}

/** Since 1.2. The LLM asked to open a deck; upload it only if `path` is written in the user's skills. */
/**
 * Since 1.9. Sent only to clients whose session.hello announced `${ACTION_CAPABILITY_PREFIX}${action}`.
 */
export interface ClientActionRequestPayload {
  request_id: string;
  action: ClientAction;
  /** Why the LLM asked (for logs), ≤ 256 characters. */
  reason?: string;
  /** Carry the action out once the avatar has finished speaking its current reply (default true). */
  after_speech?: boolean;
  /** Since 1.10, for `share`: the name of one of the session's share_targets (≤ MAX_SHARE_TARGET_NAME_CHARS). */
  target?: string | null;
}

/** Since 1.11. The LLM called one of the session's client_tools. */
export interface ClientToolCallPayload {
  call_id: string;
  name: string;
  arguments?: Record<string, unknown>;
}

export interface PresentationFileRequestPayload {
  request_id: string;
  path: string;
  max_bytes: number;
  /** PUT the file bytes here with the session token. */
  upload_url: string;
  timeout_ms: number;
}

export interface SlideSummary {
  number: number;
  title?: string;
  /** Excerpt for a text-only fallback. */
  text?: string;
  hidden?: boolean;
}

export interface PresentationWebsiteCue {
  id: string;
  site: "akool-live-camera";
  /** Absent or null requests content; a zero-based index cues scrolling to that section. */
  section?: number | null;
}

/** Since 1.2. Deck, current slide and presenter status. */
export interface PresentationStatePayload {
  status: PresentationStatus;
  deck_id?: string | null;
  /** Upload request that supplied this deck (1.5). */
  source_request_id?: string | null;
  title?: string;
  file_name?: string;
  slide_count?: number;
  current_slide?: number | null;
  /** Local slide video segment currently playing after narration (1.7). */
  video_id?: string | null;
  /** Current live website narration cue (1.7). */
  website?: PresentationWebsiteCue | null;
  /** Slides the avatar will present, in order. */
  plan?: number[];
  images?: SlideImages;
  /** Slides whose image can already be fetched while `images` is still `pending`. */
  ready_slides?: number[];
  /** GET with the session token; replace `{n}` with the slide number (PNG). */
  image_url_template?: string;
  /** Sent when a deck is (re)loaded; cache by `deck_id`. */
  slides?: SlideSummary[] | null;
  message?: string;
  /** Requested length of the talk in ms (1.4); null/absent = no time limit. */
  budget_ms?: number | null;
  /** Talk time used so far (1.4). Runs only while `presenting`; questions and pauses are not counted. */
  elapsed_ms?: number;
}

export interface InterruptAckPayload {
  cancelled_turns: number;
  epoch: number;
}

export interface TurnPayload {
  turn_id: string;
  phase: TurnPhase;
  elapsed_ms: number;
  used_vision?: boolean;
  detail?: string;
}

export interface FusionStatePayload {
  summary: string;
  recent_gestures?: Gesture[];
  present?: boolean | null;
}

export interface ErrorPayload {
  code: ErrorCode;
  message: string;
  retryable?: boolean;
  ref_event_id?: string | null;
}

export interface ClosingPayload {
  reason: CloseReason;
}

// --------------------------------------------------------------------------- events

export type SessionHello = Event<"session.hello", HelloPayload>;
export type SessionPing = Event<"session.ping", PingPayload>;
export type SessionAck = Event<"session.ack", AckPayload>;
export type ConsentUpdate = Event<"consent.update", ConsentPayload>;
export type PerceptionGesture = Event<"perception.gesture", GesturePayload>;
export type PerceptionPose = Event<"perception.pose", PosePayload>;
export type PerceptionPresence = Event<"perception.presence", PresencePayload>;
export type VisionFrame = Event<"vision.frame", FramePayload>;
export type ScreenShareState = Event<"screen_share.state", ScreenSharePayload>;
export type ControlInterrupt = Event<"control.interrupt", InterruptPayload>;
export type AvatarMotion = Event<"avatar.motion", AvatarMotionPayload>;
export type SkillSync = Event<"skill.sync", SkillSyncPayload>;
export type AvatarPlayback = Event<"avatar.playback", PlaybackPayload>;
export type PresentationControl = Event<"presentation.control", PresentationControlPayload>;
export type PresentationFileStatusEvent = Event<"presentation.file_status", PresentationFileStatusPayload>;
export type PresentationVideoStatusEvent = Event<"presentation.video_status", PresentationVideoStatusPayload>;
export type PresentationWebsiteContentEvent = Event<"presentation.website_content", PresentationWebsiteContentPayload>;
export type PresentationWebsitePositionEvent = Event<"presentation.website_position", PresentationWebsitePositionPayload>;
export type ClientActionResult = Event<"client.action_result", ClientActionResultPayload>;
export type ClientToolResult = Event<"client.tool_result", ClientToolResultPayload>;
export type MeetingUpdate = Event<"meeting.update", MeetingUpdatePayload>;
export type MeetingInstruction = Event<"meeting.instruction", MeetingInstructionPayload>;

export type SessionWelcome = Event<"session.welcome", WelcomePayload>;
export type SessionPong = Event<"session.pong", PongPayload>;
export type ConsentStateEvent = Event<"consent.state", ConsentState>;
export type VisionFrameRequest = Event<"vision.frame_request", FrameRequestPayload>;
export type AvatarTrigger = Event<"avatar.trigger", TriggerPayload>;
export type ControlInterruptAck = Event<"control.interrupt_ack", InterruptAckPayload>;
export type AssistantTurn = Event<"assistant.turn", TurnPayload>;
export type FusionState = Event<"fusion.state", FusionStatePayload>;
export type AvatarMotionState = Event<"avatar.motion_state", AvatarMotionStatePayload>;
export type PresentationFileRequest = Event<"presentation.file_request", PresentationFileRequestPayload>;
export type PresentationState = Event<"presentation.state", PresentationStatePayload>;
export type ClientActionRequest = Event<"client.action_request", ClientActionRequestPayload>;
export type ClientToolCall = Event<"client.tool_call", ClientToolCallPayload>;
export type ErrorEvent = Event<"error", ErrorPayload>;
export type SessionClosing = Event<"session.closing", ClosingPayload>;

export type ClientEvent =
  | SessionHello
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
  | MeetingInstruction;

export type ServerEvent =
  | SessionWelcome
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
  | SessionClosing;

export const CLIENT_EVENT_TYPES = [
  "session.hello",
  "session.ping",
  "session.ack",
  "consent.update",
  "perception.gesture",
  "perception.pose",
  "perception.presence",
  "vision.frame",
  "screen_share.state",
  "control.interrupt",
  "avatar.motion",
  "skill.sync",
  "avatar.playback",
  "presentation.control",
  "presentation.file_status",
  "presentation.video_status",
  "presentation.website_content",
  "presentation.website_position",
  "client.action_result",
  "client.tool_result",
  "meeting.update",
  "meeting.instruction",
] as const satisfies readonly ClientEvent["type"][];

export const SERVER_EVENT_TYPES = [
  "session.welcome",
  "session.pong",
  "session.ack",
  "consent.state",
  "vision.frame_request",
  "avatar.trigger",
  "control.interrupt_ack",
  "assistant.turn",
  "fusion.state",
  "avatar.motion_state",
  "presentation.file_request",
  "presentation.state",
  "client.action_request",
  "client.tool_call",
  "error",
  "session.closing",
] as const satisfies readonly ServerEvent["type"][];

export type ClientEventType = (typeof CLIENT_EVENT_TYPES)[number];
export type ServerEventType = (typeof SERVER_EVENT_TYPES)[number];

export type ClientEventOf<T extends ClientEventType> = Extract<ClientEvent, { type: T }>;
export type ServerEventOf<T extends ServerEventType> = Extract<ServerEvent, { type: T }>;
export type ClientPayloadOf<T extends ClientEventType> = ClientEventOf<T>["payload"];
export type ServerPayloadOf<T extends ServerEventType> = ServerEventOf<T>["payload"];

/** Perception events as produced by `@da/perception-client` (payload only, no envelope). */
export type PerceptionEmission =
  | { type: "perception.gesture"; payload: GesturePayload }
  | { type: "perception.pose"; payload: PosePayload }
  | { type: "perception.presence"; payload: PresencePayload };

// --------------------------------------------------------------------------- REST

/** Since 1.3: one earlier turn of a conversation the client saved and now resumes. */
export interface HistoryMessage {
  role: "user" | "assistant";
  /** 1..MAX_HISTORY_MESSAGE_CHARS characters. */
  text: string;
}

/** Since 1.11. The avatar's role in a meeting session. */
export const MEETING_ROLES = ["host", "cohost", "participant"] as const;
export type MeetingRole = (typeof MEETING_ROLES)[number];

/** Since 1.11. A tool the client runs for the LLM; a call arrives as client.tool_call. */
export interface ClientTool {
  /** `^[a-z][a-z0-9_]{0,63}$`, unique within the request. */
  name: string;
  /** ≤ 1024 characters. */
  description: string;
  /** JSON Schema of the arguments, `type: "object"` (≤ MAX_CLIENT_TOOL_SCHEMA_CHARS when serialized). */
  parameters?: Record<string, unknown>;
  /** Said before the tool runs if nothing was said yet this turn (≤ 64 characters). */
  preamble?: string;
  /** How long the orchestrator waits for client.tool_result (1000–60000, default 20000). */
  timeout_ms?: number;
}

/** Since 1.11. A multi-party meeting: the avatar answers only when addressed or instructed by its client. */
export interface MeetingContext {
  role?: MeetingRole;
  /** Names that address the avatar (≤ MAX_MEETING_ADDRESS_NAMES, 1–32 characters each). */
  address_names?: string[];
}

/** Since 1.10. Something the client can open and share on screen; only its name and use reach the server. */
export interface ShareTarget {
  /** 1..MAX_SHARE_TARGET_NAME_CHARS characters, unique within the request; trimmed by the server, blank is invalid. */
  name: string;
  /** When to share it, ≤ 256 characters. */
  description?: string;
}

export interface CreateSessionRequest {
  /** Since 1.8. Resume PPT narration once an interrupting question's answer plays out. */
  presentation_auto_resume?: boolean;
  client: ClientInfo;
  consent?: ConsentPayload;
  /**
   * Since 1.3: earlier turns of a conversation saved on the client, oldest first (≤ MAX_HISTORY_MESSAGES).
   * The orchestrator puts the newest of them before the live dialogue in every LLM request.
   */
  history?: HistoryMessage[];
  /**
   * Since 1.10: the user the avatar stands in for, written by that user (≤ MAX_PROFILE_CHARS). Added to every LLM
   * request of the session.
   */
  profile?: string;
  /** Since 1.10: what a client announcing `action.share` can put on screen (≤ MAX_SHARE_TARGETS). */
  share_targets?: ShareTarget[];
  /** Since 1.11: tools this client runs for the LLM (≤ MAX_CLIENT_TOOLS); such a client handles its skills itself. */
  client_tools?: ClientTool[];
  /** Since 1.11: set for a meeting session. */
  meeting?: MeetingContext | null;
}

export interface IceServer {
  urls: string[];
  username?: string | null;
  credential?: string | null;
}

export interface AvatarConnection {
  kind?: "openavatarchat-rtc";
  /** fastrtc signaling endpoint (POST SDP offer / ICE candidates). */
  offer_url: string;
  /** fastrtc webrtc_id (== OAC session id). Reconnects may use `<webrtc_id>-<1..16 alnum>`. */
  webrtc_id: string;
  ice_servers?: IceServer[];
  /**
   * Send the real camera track to the avatar engine. When false the client must still send a
   * synthetic placeholder video track (fastrtc only returns avatar video for an incoming video track).
   */
  send_camera_video?: boolean;
}

export interface CreateSessionResponse {
  session_id: string;
  session_token: string;
  expires_at_ms: number;
  ws_url: string;
  avatar: AvatarConnection;
  limits: SessionLimits;
}

export interface SessionStatus {
  session_id: string;
  created_at_ms: number;
  expires_at_ms: number;
  connected: boolean;
  consent: ConsentState;
  turns_total: number;
  events_received: number;
}

// Compile-time guards: the runtime type lists must cover the unions exactly.
type Equals<A, B> = [A] extends [B] ? ([B] extends [A] ? true : false) : false;
const clientTypesComplete: Equals<ClientEventType, ClientEvent["type"]> = true;
const serverTypesComplete: Equals<ServerEventType, ServerEvent["type"]> = true;
void clientTypesComplete;
void serverTypesComplete;
