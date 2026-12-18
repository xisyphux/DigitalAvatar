import { MAX_HISTORY_MESSAGE_CHARS, MAX_HISTORY_MESSAGES, type HistoryMessage } from "@da/protocol";
import type { TranscriptEntry } from "./transcript.js";

/**
 * Saved conversations (ChatGPT-style sidebar history), kept only on this device.
 *
 * A conversation spans any number of calls: its user/assistant turns are copied from the live
 * transcript, and starting a call while it is selected sends its recent turns to the server as context.
 */

export type ConversationRole = HistoryMessage["role"];

export interface ConversationMessage {
  /** `<server session id>:<transcript entry id>`: stable while an entry is still being updated. */
  id: string;
  role: ConversationRole;
  text: string;
  atMs: number;
}

export interface Conversation {
  id: string;
  title: string;
  /** Renamed by the user: the automatic title no longer follows the first message. */
  titleEdited: boolean;
  pinned: boolean;
  createdAtMs: number;
  updatedAtMs: number;
  messages: ConversationMessage[];
}

export const NEW_CONVERSATION_TITLE = "新对话";
export const MAX_TITLE_CHARS = 24;
export const MAX_SAVED_MESSAGES = 1000;
/** Context sent when a saved conversation is continued; the server trims it further. */
export const CONTEXT_CHARS = 16_000;

function clip(text: string, max: number): string {
  const chars = Array.from(text);
  return chars.length > max ? `${chars.slice(0, max).join("")}…` : text;
}

/** First user line (else the first reply), whitespace collapsed and shortened. */
export function autoTitle(messages: readonly ConversationMessage[]): string {
  const source = messages.find((m) => m.role === "user") ?? messages[0];
  const text = source?.text.replace(/\s+/g, " ").trim();
  return text ? clip(text, MAX_TITLE_CHARS) : NEW_CONVERSATION_TITLE;
}

export function cleanTitle(title: string): string {
  return clip(title.replace(/\s+/g, " ").trim(), 60);
}

/**
 * User/assistant turns of the live transcript. While a call is running only finished entries are taken.
 * An interrupted reply never finishes (OAC sends no end for it): it counts as done once a newer turn
 * exists, and when the call is over (`final`) everything is kept as it is.
 */
export function transcriptMessages(
  entries: readonly TranscriptEntry[],
  runKey: string,
  final: boolean,
): ConversationMessage[] {
  const messages: ConversationMessage[] = [];
  let newerTurn = false;
  for (let i = entries.length - 1; i >= 0; i--) {
    const entry = entries[i]!;
    if (entry.speaker === "system") continue;
    const text = entry.text.trim();
    if (!text) continue;
    if (final || !entry.pending || newerTurn) {
      messages.push({ id: `${runKey}:${entry.id}`, role: entry.speaker, text, atMs: entry.atMs });
    }
    newerTurn = true;
  }
  return messages.reverse();
}

export function createConversation(id: string, nowMs: number): Conversation {
  return {
    id, title: NEW_CONVERSATION_TITLE, titleEdited: false, pinned: false, createdAtMs: nowMs, updatedAtMs: nowMs, messages: [],
  };
}

/** Upserts messages by id. Returns the same object when nothing changed (no write needed). */
export function mergeMessages(conversation: Conversation, incoming: readonly ConversationMessage[]): Conversation {
  const messages = conversation.messages.slice();
  const index = new Map(messages.map((m, i) => [m.id, i]));
  let changed = false;
  for (const message of incoming) {
    const at = index.get(message.id);
    const existing = at === undefined ? undefined : messages[at];
    if (at === undefined || !existing) {
      index.set(message.id, messages.push(message) - 1);
      changed = true;
    } else if (existing.text !== message.text || existing.role !== message.role) {
      messages[at] = { ...existing, text: message.text, role: message.role };
      changed = true;
    }
  }
  if (!changed) return conversation;
  // A late entry (e.g. kept at the end of a call) goes back to where it was said; the sort is stable.
  messages.sort((a, b) => a.atMs - b.atMs);
  const kept = messages.slice(-MAX_SAVED_MESSAGES);
  return {
    ...conversation,
    messages: kept,
    title: conversation.titleEdited ? conversation.title : autoTitle(kept),
    updatedAtMs: Math.max(conversation.updatedAtMs, ...incoming.map((m) => m.atMs)),
  };
}

/** Newest turns within the budget, oldest first, in the shape `POST /v1/sessions` accepts. */
export function contextHistory(
  messages: readonly ConversationMessage[],
  maxChars = CONTEXT_CHARS,
  maxMessages = MAX_HISTORY_MESSAGES,
): HistoryMessage[] {
  const history: HistoryMessage[] = [];
  let total = 0;
  for (let i = messages.length - 1; i >= 0 && history.length < maxMessages; i--) {
    const message = messages[i]!;
    const text = Array.from(message.text.trim()).slice(0, MAX_HISTORY_MESSAGE_CHARS).join("");
    if (!text) continue;
    if (total + text.length > maxChars) break;
    history.push({ role: message.role, text });
    total += text.length;
  }
  return history.reverse();
}

/** Pinned first, then most recently updated. */
export function sortConversations(list: readonly Conversation[]): Conversation[] {
  return [...list].sort((a, b) => Number(b.pinned) - Number(a.pinned) || b.updatedAtMs - a.updatedAtMs);
}

export function searchConversations(list: readonly Conversation[], query: string): Conversation[] {
  const needle = query.trim().toLocaleLowerCase();
  if (!needle) return [...list];
  return list.filter((c) =>
    c.title.toLocaleLowerCase().includes(needle) || c.messages.some((m) => m.text.toLocaleLowerCase().includes(needle)));
}

/** Text around the first message that contains `query`, or `null` (e.g. only the title matched). */
export function matchSnippet(conversation: Conversation, query: string, radius = 24): string | null {
  const needle = query.trim().toLocaleLowerCase();
  if (!needle) return null;
  for (const message of conversation.messages) {
    const text = message.text.replace(/\s+/g, " ");
    const at = text.toLocaleLowerCase().indexOf(needle);
    if (at < 0) continue;
    const start = Math.max(0, at - radius);
    const end = Math.min(text.length, at + needle.length + radius);
    return `${start > 0 ? "…" : ""}${text.slice(start, end)}${end < text.length ? "…" : ""}`;
  }
  return null;
}

/** The latest turn, shortened, for result lists. */
export function conversationPreview(conversation: Conversation, max = 40): string {
  const last = conversation.messages[conversation.messages.length - 1];
  return last ? clip(last.text.replace(/\s+/g, " ").trim(), max) : "";
}

export interface ConversationGroup {
  label: string;
  items: Conversation[];
}

function startOfDay(ms: number): number {
  const day = new Date(ms);
  day.setHours(0, 0, 0, 0);
  return day.getTime();
}

/** Sidebar sections in ChatGPT's order: pinned, today, yesterday, last 7 / 30 days, then by month and year. */
export function groupConversations(list: readonly Conversation[], nowMs: number): ConversationGroup[] {
  const today = startOfDay(nowMs);
  const DAY = 86_400_000;
  const thisYear = new Date(nowMs).getFullYear();
  const groups: ConversationGroup[] = [];
  const add = (label: string, conversation: Conversation) => {
    const last = groups[groups.length - 1];
    if (last?.label === label) last.items.push(conversation);
    else groups.push({ label, items: [conversation] });
  };
  for (const conversation of sortConversations(list)) {
    const at = conversation.updatedAtMs;
    const date = new Date(at);
    if (conversation.pinned) add("已置顶", conversation);
    else if (at >= today) add("今天", conversation);
    else if (at >= today - DAY) add("昨天", conversation);
    else if (at >= today - 7 * DAY) add("前 7 天", conversation);
    else if (at >= today - 30 * DAY) add("前 30 天", conversation);
    else if (date.getFullYear() === thisYear) add(`${date.getMonth() + 1} 月`, conversation);
    else add(`${date.getFullYear()} 年`, conversation);
  }
  return groups;
}

/** Validates a record read back from storage (older or corrupt entries are skipped). */
export function parseConversation(raw: unknown): Conversation | null {
  if (!raw || typeof raw !== "object") return null;
  const data = raw as Record<string, unknown>;
  if (typeof data.id !== "string" || !data.id || !Array.isArray(data.messages)) return null;
  const messages: ConversationMessage[] = [];
  for (const item of data.messages as unknown[]) {
    const m = item as Record<string, unknown> | null;
    if (m && typeof m.id === "string" && (m.role === "user" || m.role === "assistant") && typeof m.text === "string"
      && typeof m.atMs === "number") {
      messages.push({ id: m.id, role: m.role, text: m.text, atMs: m.atMs });
    }
  }
  const num = (value: unknown, fallback: number) => (typeof value === "number" && Number.isFinite(value) ? value : fallback);
  const createdAtMs = num(data.createdAtMs, messages[0]?.atMs ?? 0);
  const titleEdited = data.titleEdited === true && typeof data.title === "string" && data.title.trim() !== "";
  return {
    id: data.id,
    title: titleEdited ? cleanTitle(data.title as string) : autoTitle(messages),
    titleEdited,
    pinned: data.pinned === true,
    createdAtMs,
    updatedAtMs: num(data.updatedAtMs, createdAtMs),
    messages,
  };
}

// ------------------------------------------------------------------------------------------ state

export interface ConversationsState {
  loaded: boolean;
  list: Conversation[];
  /** `null`: a new conversation that is created by its first message. */
  activeId: string | null;
}

export const EMPTY_CONVERSATIONS: ConversationsState = { loaded: false, list: [], activeId: null };

export type ConversationsAction =
  | { type: "loaded"; list: Conversation[] }
  | { type: "record"; messages: ConversationMessage[]; newId: string; nowMs: number }
  | { type: "select"; id: string | null }
  | { type: "rename"; id: string; title: string }
  | { type: "pin"; id: string; pinned: boolean }
  | { type: "remove"; id: string }
  | { type: "clear" };

function replace(state: ConversationsState, next: Conversation): ConversationsState {
  return { ...state, list: state.list.map((c) => (c.id === next.id ? next : c)) };
}

export function conversationsReducer(state: ConversationsState, action: ConversationsAction): ConversationsState {
  switch (action.type) {
    case "loaded": {
      // Anything recorded before storage answered wins over the stored copy.
      const known = new Set(state.list.map((c) => c.id));
      return { ...state, loaded: true, list: [...state.list, ...action.list.filter((c) => !known.has(c.id))] };
    }
    case "record": {
      if (action.messages.length === 0) return state;
      const current = state.list.find((c) => c.id === state.activeId);
      if (!current) {
        const created = mergeMessages(createConversation(action.newId, action.nowMs), action.messages);
        return { ...state, list: [created, ...state.list], activeId: created.id };
      }
      const next = mergeMessages(current, action.messages);
      return next === current ? state : replace(state, next);
    }
    case "select":
      return state.activeId === action.id ? state : { ...state, activeId: action.id };
    case "rename": {
      const current = state.list.find((c) => c.id === action.id);
      const title = cleanTitle(action.title);
      if (!current) return state;
      if (!title) return replace(state, { ...current, title: autoTitle(current.messages), titleEdited: false });
      return current.title === title && current.titleEdited ? state : replace(state, { ...current, title, titleEdited: true });
    }
    case "pin": {
      const current = state.list.find((c) => c.id === action.id);
      return !current || current.pinned === action.pinned ? state : replace(state, { ...current, pinned: action.pinned });
    }
    case "remove":
      return {
        ...state,
        list: state.list.filter((c) => c.id !== action.id),
        activeId: state.activeId === action.id ? null : state.activeId,
      };
    case "clear":
      return { ...state, list: [], activeId: null };
  }
}

/** Records to write and ids to delete after a state change (objects are replaced, never mutated). */
export function conversationChanges(
  before: readonly Conversation[],
  after: readonly Conversation[],
): { put: Conversation[]; remove: string[] } {
  const previous = new Map(before.map((c) => [c.id, c]));
  const put: Conversation[] = [];
  for (const conversation of after) {
    if (previous.get(conversation.id) !== conversation) put.push(conversation);
    previous.delete(conversation.id);
  }
  return { put, remove: [...previous.keys()] };
}

// ------------------------------------------------------------------------------------------ storage

export interface ConversationRepository {
  list(): Promise<Conversation[]>;
  apply(changes: { put: readonly Conversation[]; remove: readonly string[] }): Promise<void>;
  clear(): Promise<void>;
}

const DATABASE = "da-conversations";
const STORE = "conversations";

function openDatabase(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open(DATABASE, 1);
    request.onupgradeneeded = () => {
      request.result.createObjectStore(STORE, { keyPath: "id" });
    };
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
    request.onblocked = () => {
      request.onsuccess = () => request.result.close();
      reject(new Error("对话存储正在由另一个窗口初始化"));
    };
  });
}

async function transact<T>(mode: IDBTransactionMode, run: (store: IDBObjectStore) => IDBRequest<T> | void): Promise<T | undefined> {
  const db = await openDatabase();
  try {
    return await new Promise<T | undefined>((resolve, reject) => {
      const tx = db.transaction(STORE, mode);
      const request = run(tx.objectStore(STORE));
      tx.oncomplete = () => resolve(request ? request.result : undefined);
      tx.onabort = () => reject(tx.error ?? new Error("对话存储事务已中止"));
    });
  } finally {
    db.close();
  }
}

/** IndexedDB in the renderer profile (Electron: the app's userData folder). `null` when unavailable. */
export function indexedDbConversations(): ConversationRepository | null {
  if (typeof indexedDB === "undefined") return null;
  return {
    async list() {
      const rows = (await transact<unknown[]>("readonly", (store) => store.getAll())) ?? [];
      return rows.map(parseConversation).filter((c): c is Conversation => c !== null);
    },
    async apply({ put, remove }) {
      if (put.length === 0 && remove.length === 0) return;
      await transact("readwrite", (store) => {
        for (const conversation of put) store.put(conversation);
        for (const id of remove) store.delete(id);
      });
    },
    async clear() {
      await transact("readwrite", (store) => {
        store.clear();
      });
    },
  };
}
