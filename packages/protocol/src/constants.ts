/**
 * Protocol constants mirrored from `da_protocol.models` (Python source of truth).
 * Tests check them against `schema/protocol.schema.json` so drift is caught in CI.
 */

export const SCHEMA_VERSION = "1.13";
export const AVATAR_TEXT_STREAM_KEY_RE = /^[A-Za-z0-9_-]{1,96}:stream_[0-9]+_[0-9]+$/;
export const SCHEMA_MAJOR = 1;

/**
 * Text token injected into OpenAvatarChat as "human text" so the avatar reacts to a non-verbal
 * trigger. Only `[a-zA-Z0-9]` survive OAC's text filter, hence no separators.
 */
export const TRIGGER_TOKEN_PREFIX = "DATRIGGER";
export const TRIGGER_TOKEN_PATTERN = `${TRIGGER_TOKEN_PREFIX}([0-9a-f]{12})`;

/** Non-global regex: safe to reuse with `.test()` / `.exec()`. */
export const TRIGGER_TOKEN_RE = new RegExp(TRIGGER_TOKEN_PATTERN);

export const MAX_FRAME_BASE64_CHARS = 700_000;
export const MAX_HISTORY_MESSAGES = 200;
export const MAX_HISTORY_MESSAGE_CHARS = 4_000;
/** Since 1.10. CreateSessionRequest.profile and share_targets limits. */
export const MAX_PROFILE_CHARS = 4_000;
export const MAX_SHARE_TARGETS = 8;
export const MAX_SHARE_TARGET_NAME_CHARS = 64;
/** Since 1.11. Client tools and meeting sessions. */
export const MAX_CLIENT_TOOLS = 16;
export const MAX_CLIENT_TOOL_SCHEMA_CHARS = 4_000;
export const MAX_CLIENT_TOOL_RESULT_CHARS = 8_000;
/** Since 1.12. meeting.instruction text. */
export const MAX_MEETING_INSTRUCTION_CHARS = 1_000;
export const MAX_MEETING_ADDRESS_NAMES = 8;
/** Since 1.11. Human text a meeting client sends as an instruction (always answered, e.g. agenda transitions). */
export const HOST_INSTRUCTION_PREFIX = "[主持]";

export const IDENTIFIER_RE = /^[A-Za-z0-9_-]{1,64}$/;

/** Since 1.9. `session.hello.capabilities` entry announcing a client action, e.g. `action.end_call`. */
export const ACTION_CAPABILITY_PREFIX = "action.";
/** Since 1.13. The client can send a frame of the screen the other party shares with it. */
export const SHARED_SCREEN_CAPABILITY = "vision.shared_screen";

const SCHEMA_VERSION_RE = /^(\d+)\.(\d+)$/;

export function isSupportedSchemaVersion(version: string): boolean {
  const match = SCHEMA_VERSION_RE.exec(version);
  return match !== null && Number(match[1]) === SCHEMA_MAJOR;
}

export function containsTriggerToken(text: string): boolean {
  return TRIGGER_TOKEN_RE.test(text);
}

/** Removes every trigger token from `text` (used to hide them from transcripts). */
export function stripTriggerTokens(text: string): string {
  return text.replace(new RegExp(TRIGGER_TOKEN_PATTERN, "g"), "");
}
