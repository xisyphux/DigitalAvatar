import { containsTriggerToken, stripTriggerTokens } from "@da/protocol";
import type { OacMessage } from "./oacChannel.js";

export type Speaker = "user" | "assistant" | "system";

export interface TranscriptEntry {
  id: string;
  speaker: Speaker;
  text: string;
  /** Still streaming (partial ASR or incremental assistant text). */
  pending: boolean;
  /** Typed locally; the matching EchoHumanText (with OAC's own stream_key) is merged into it. */
  awaitingEcho?: boolean;
  atMs: number;
}

export interface TranscriptState {
  entries: TranscriptEntry[];
  /** stream_key -> entry id */
  streams: Record<string, string>;
  nextId: number;
}

export const EMPTY_TRANSCRIPT: TranscriptState = { entries: [], streams: {}, nextId: 1 };
const MAX_ENTRIES = 300;

export type TranscriptAction =
  | { type: "oac"; message: OacMessage; atMs: number }
  | { type: "system"; text: string; atMs: number }
  | { type: "local_user"; text: string; streamKey: string; atMs: number }
  | { type: "clear" };

function upsert(
  state: TranscriptState,
  speaker: Speaker,
  streamKey: string | null,
  update: (previous: string) => string,
  pending: boolean,
  atMs: number,
): TranscriptState {
  const key = streamKey ? `${speaker}:${streamKey}` : null;
  const existingId = key ? state.streams[key] : undefined;
  const index = existingId ? state.entries.findIndex((e) => e.id === existingId) : -1;
  if (index >= 0) {
    const entries = state.entries.slice();
    const previous = entries[index]!;
    entries[index] = { ...previous, text: update(previous.text), pending };
    return { ...state, entries };
  }
  const id = `t${state.nextId}`;
  const entry: TranscriptEntry = { id, speaker, text: update(""), pending, atMs };
  const entries = [...state.entries, entry].slice(-MAX_ENTRIES);
  const streams = key ? { ...state.streams, [key]: id } : state.streams;
  return { entries, streams, nextId: state.nextId + 1 };
}

/** Links the echo of locally typed text to the entry already shown instead of duplicating it. */
function mergeLocalEcho(state: TranscriptState, streamKey: string | null, text: string): TranscriptState | null {
  if (!streamKey || state.streams[`user:${streamKey}`] !== undefined) return null;
  const index = state.entries.findIndex((e) => e.awaitingEcho && e.text.trim() === text.trim());
  if (index < 0) return null;
  const entries = state.entries.slice();
  const entry = entries[index]!;
  entries[index] = { ...entry, awaitingEcho: false };
  return { ...state, entries, streams: { ...state.streams, [`user:${streamKey}`]: entry.id } };
}

/**
 * Pure transcript reducer.
 *
 * Echoes of avatar trigger tokens (`DATRIGGER…`) are hidden: a system note is added when the trigger
 * is sent (see `triggerNote`), so the token itself never appears as user speech.
 */
export function transcriptReducer(state: TranscriptState, action: TranscriptAction): TranscriptState {
  switch (action.type) {
    case "clear":
      return EMPTY_TRANSCRIPT;
    case "system":
      return upsert(state, "system", null, () => action.text, false, action.atMs);
    case "local_user": {
      const next = upsert(state, "user", action.streamKey, () => action.text, false, action.atMs);
      const entries = next.entries.slice();
      const last = entries[entries.length - 1]!;
      entries[entries.length - 1] = { ...last, awaitingEcho: true };
      return { ...next, entries };
    }
    case "oac": {
      const m = action.message;
      if (m.kind === "human_text") {
        if (containsTriggerToken(m.text)) {
          const rest = stripTriggerTokens(m.text).trim();
          if (!rest) return state;
          return upsert(state, "user", m.streamKey, () => rest, !m.endOfSpeech, action.atMs);
        }
        if (!m.text && !m.endOfSpeech) return state;
        const merged = mergeLocalEcho(state, m.streamKey, m.text);
        if (merged) return merged;
        const apply = (prev: string) => (m.mode === "full_text" ? m.text : prev + m.text);
        return upsert(state, "user", m.streamKey, apply, !m.endOfSpeech, action.atMs);
      }
      if (m.kind === "avatar_text") {
        const known = m.streamKey !== null && state.streams[`assistant:${m.streamKey}`] !== undefined;
        if (!m.text && !known) return state;
        const apply = (prev: string) => (m.mode === "full_text" ? m.text : prev + m.text);
        return upsert(state, "assistant", m.streamKey, apply, !m.endOfSpeech, action.atMs);
      }
      return state;
    }
  }
}
