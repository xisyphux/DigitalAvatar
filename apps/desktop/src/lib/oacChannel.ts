/**
 * Messages exchanged with OpenAvatarChat over the WebRTC data channel `text`
 * (see OAC `ws_message_protocol.py` / `client_handler_rtc.py`).
 */

export const OAC_DATA_CHANNEL_LABEL = "text";

/** Sent in this order once the data channel opens (fastrtc handshake, then OAC session init). */
export const OAC_OPEN_MESSAGES: readonly string[] = ["handshake", JSON.stringify({ type: "init" })];

export interface SendHumanTextIds {
  requestId: string;
  streamKey: string;
}

export function buildSendHumanText(text: string, ids: SendHumanTextIds): string {
  return JSON.stringify({
    header: { name: "SendHumanText", request_id: ids.requestId },
    payload: {
      request_id: ids.requestId,
      stream_key: ids.streamKey,
      mode: "full_text",
      text,
      end_of_speech: true,
    },
  });
}

export function buildInterrupt(requestId: string): string {
  return JSON.stringify({ header: { name: "Interrupt", request_id: requestId }, payload: {} });
}

export type TextMode = "increment" | "full_text";

export type OacMessage =
  | { kind: "human_text"; streamKey: string | null; text: string; mode: TextMode; endOfSpeech: boolean }
  | { kind: "avatar_text"; streamKey: string | null; text: string; mode: TextMode; endOfSpeech: boolean }
  | { kind: "chat_signal"; signalType: string; streamKey: string | null; payload: Record<string, unknown> }
  | { kind: "error"; message: string }
  | { kind: "log" }
  | { kind: "other"; name: string | null }
  | { kind: "invalid"; raw: string };

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function str(value: unknown): string | null {
  return typeof value === "string" ? value : null;
}

function parseText(payload: Record<string, unknown>) {
  return {
    streamKey: str(payload.stream_key),
    text: str(payload.text) ?? "",
    mode: (payload.mode === "full_text" ? "full_text" : "increment") as TextMode,
    endOfSpeech: payload.end_of_speech === true,
  };
}

export function parseOacMessage(raw: string): OacMessage {
  let data: unknown;
  try {
    data = JSON.parse(raw);
  } catch {
    return { kind: "invalid", raw };
  }
  if (!isRecord(data)) return { kind: "invalid", raw };
  // fastrtc's own channel messages: {"type": "log" | "warning" | "error" | ..., "data": ...}
  if (typeof data.type === "string" && !("header" in data)) {
    if (data.type === "error") return { kind: "error", message: String(data.data ?? data.message ?? "fastrtc error") };
    return data.type === "log" ? { kind: "log" } : { kind: "other", name: data.type };
  }
  const header = isRecord(data.header) ? data.header : null;
  const payload = isRecord(data.payload) ? data.payload : {};
  const name = header ? str(header.name) : null;
  switch (name) {
    case "EchoHumanText":
      return { kind: "human_text", ...parseText(payload) };
    case "EchoAvatarText":
      return { kind: "avatar_text", ...parseText(payload) };
    case "ChatSignal":
      return {
        kind: "chat_signal",
        signalType: str(payload.type) ?? "unknown",
        streamKey: str(payload.stream_key),
        payload,
      };
    case "Error":
      return { kind: "error", message: str(payload.message) ?? str(payload.code) ?? "OAC error" };
    default:
      return { kind: "other", name };
  }
}
