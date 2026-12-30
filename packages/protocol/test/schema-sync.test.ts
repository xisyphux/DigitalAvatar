import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { generateValidatorSource, OUTPUT_PATH } from "../scripts/gen-validators.mjs";
import {
  AVATAR_TEXT_STREAM_KEY_RE,
  CLIENT_ACTION_STATUSES,
  CLIENT_ACTIONS,
  CLIENT_EVENT_TYPES,
  MAX_CLIENT_TOOL_RESULT_CHARS,
  MAX_CLIENT_TOOLS,
  MAX_MEETING_INSTRUCTION_CHARS,
  FRAME_SOURCES,
  MEETING_ROLES,
  CLOSE_REASONS,
  ERROR_CODES,
  EVENT_SOURCES,
  GESTURES,
  HANDEDNESS,
  INTERRUPT_REASONS,
  MAX_HISTORY_MESSAGE_CHARS,
  MAX_HISTORY_MESSAGES,
  MAX_PROFILE_CHARS,
  MAX_SHARE_TARGET_NAME_CHARS,
  MAX_SHARE_TARGETS,
  PLAYBACK_PHASES,
  POSES,
  PRESENTATION_ACTIONS,
  PRESENTATION_FILE_STATUSES,
  PRESENTATION_STATUSES,
  SCHEMA_VERSION,
  SERVER_EVENT_TYPES,
  SLIDE_IMAGES,
  TRIGGER_TOKEN_PATTERN,
  TRIGGER_TOKEN_PREFIX,
  TURN_PHASES,
  isSupportedSchemaVersion,
  stripTriggerTokens,
} from "../src/index.js";
import { loadSchema } from "./helpers.js";

const schema = loadSchema();

function discriminatorTypes(root: string): string[] {
  const def = schema.$defs[root] as { discriminator: { mapping: Record<string, string> } };
  return Object.keys(def.discriminator.mapping).sort();
}

function schemaEnum(name: string): string[] {
  return [...((schema.$defs[name] as { enum: string[] }).enum ?? [])].sort();
}

describe("hand-written types stay in sync with the JSON Schema", () => {
  it("client and server event type lists equal the schema discriminator sets", () => {
    expect([...CLIENT_EVENT_TYPES].sort()).toEqual(discriminatorTypes("ClientEvent"));
    expect([...SERVER_EVENT_TYPES].sort()).toEqual(discriminatorTypes("ServerEvent"));
  });

  it.each([
    ["EventSource", EVENT_SOURCES],
    ["ErrorCode", ERROR_CODES],
    ["Gesture", GESTURES],
    ["Pose", POSES],
    ["Handedness", HANDEDNESS],
    ["InterruptReason", INTERRUPT_REASONS],
    ["CloseReason", CLOSE_REASONS],
    ["TurnPhase", TURN_PHASES],
    ["PlaybackPhase", PLAYBACK_PHASES],
    ["PresentationStatus", PRESENTATION_STATUSES],
    ["PresentationAction", PRESENTATION_ACTIONS],
    ["PresentationFileStatus", PRESENTATION_FILE_STATUSES],
    ["SlideImages", SLIDE_IMAGES],
    ["ClientAction", CLIENT_ACTIONS],
    ["ClientActionStatus", CLIENT_ACTION_STATUSES],
    ["MeetingRole", MEETING_ROLES],
    ["FrameSource", FRAME_SOURCES],
  ] as const)("enum %s matches", (name, values) => {
    expect([...values].sort()).toEqual(schemaEnum(name));
  });

  it("schema version and trigger token pattern match the schema", () => {
    expect(SCHEMA_VERSION).toBe(schema["x-schema-version"]);
    expect(TRIGGER_TOKEN_PREFIX).toBe(schema["x-trigger-token-prefix"]);
    const token = (schema.$defs.TriggerPayload as { properties: { token: { pattern: string } } }).properties.token;
    expect(TRIGGER_TOKEN_PATTERN).toBe(token.pattern);
  });

  it("conversation history limits match the schema", () => {
    const defs = schema.$defs as Record<string, { properties: Record<string, { maxItems?: number; maxLength?: number }> }>;
    expect(MAX_HISTORY_MESSAGES).toBe(defs.CreateSessionRequest!.properties.history!.maxItems);
    expect(MAX_HISTORY_MESSAGE_CHARS).toBe(defs.HistoryMessage!.properties.text!.maxLength);
  });

  it("client tool limits match the schema", () => {
    const defs = schema.$defs as Record<string, { properties: Record<string, { maxItems?: number; maxLength?: number }> }>;
    expect(MAX_CLIENT_TOOLS).toBe(defs.CreateSessionRequest!.properties.client_tools!.maxItems);
    expect(MAX_CLIENT_TOOL_RESULT_CHARS).toBe(defs.ClientToolResultPayload!.properties.content!.maxLength);
    expect(MAX_MEETING_INSTRUCTION_CHARS).toBe(defs.MeetingInstructionPayload!.properties.text!.maxLength);
  });

  it("profile and share target limits match the schema", () => {
    const defs = schema.$defs as Record<string, { properties: Record<string, { maxItems?: number; maxLength?: number }> }>;
    expect(MAX_PROFILE_CHARS).toBe(defs.CreateSessionRequest!.properties.profile!.maxLength);
    expect(MAX_SHARE_TARGETS).toBe(defs.CreateSessionRequest!.properties.share_targets!.maxItems);
    expect(MAX_SHARE_TARGET_NAME_CHARS).toBe(defs.ShareTarget!.properties.name!.maxLength);
  });

  it("matches the avatar text correlation key pattern", () => {
    const playback = schema.$defs.PlaybackPayload as {
      properties: { avatar_text_stream_key: { anyOf: { pattern?: string }[] } };
    };
    expect(playback.properties.avatar_text_stream_key.anyOf[0]?.pattern).toBe(AVATAR_TEXT_STREAM_KEY_RE.source);
  });

  it("checked-in generated validators are up to date (run `npm run gen:validators`)", () => {
    expect(readFileSync(OUTPUT_PATH, "utf8")).toBe(generateValidatorSource());
  });
});

describe("helpers", () => {
  it("accepts any 1.x schema version and rejects other majors", () => {
    expect(isSupportedSchemaVersion("1.7")).toBe(true);
    expect(isSupportedSchemaVersion("1.8")).toBe(true);
    expect(isSupportedSchemaVersion("1.9")).toBe(true);
    expect(isSupportedSchemaVersion("2.0")).toBe(false);
    expect(isSupportedSchemaVersion("v1")).toBe(false);
  });

  it("strips every trigger token from text", () => {
    const text = `（DATRIGGER0123456789ab）hi DATRIGGERabcdefabcdef`;
    expect(stripTriggerTokens(text)).toBe("（）hi ");
  });
});
