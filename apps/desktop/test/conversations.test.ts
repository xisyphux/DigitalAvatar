import { MAX_HISTORY_MESSAGE_CHARS } from "@da/protocol";
import { describe, expect, it } from "vitest";
import {
  contextHistory,
  conversationChanges,
  conversationsReducer,
  EMPTY_CONVERSATIONS,
  conversationPreview,
  groupConversations,
  matchSnippet,
  parseConversation,
  searchConversations,
  transcriptMessages,
  type Conversation,
  type ConversationMessage,
  type ConversationsState,
} from "../src/lib/conversations.js";
import type { TranscriptEntry } from "../src/lib/transcript.js";

const msg = (id: string, role: ConversationMessage["role"], text: string, atMs = 1): ConversationMessage => ({ id, role, text, atMs });
const record = (state: ConversationsState, messages: ConversationMessage[], newId = "c1") =>
  conversationsReducer(state, { type: "record", messages, newId, nowMs: 0 });

describe("transcriptMessages", () => {
  const entries: TranscriptEntry[] = [
    { id: "t1", speaker: "system", text: "会话已创建", pending: false, atMs: 1 },
    { id: "t2", speaker: "user", text: " 你好 ", pending: false, atMs: 2 },
    { id: "t3", speaker: "assistant", text: "你好呀，我", pending: true, atMs: 3 },
    { id: "t4", speaker: "user", text: "  ", pending: false, atMs: 4 },
  ];

  it("keeps finished user/assistant turns during a call and the interrupted rest afterwards", () => {
    expect(transcriptMessages(entries, "s1", false)).toEqual([msg("s1:t2", "user", "你好", 2)]);
    expect(transcriptMessages(entries, "s1", true).map((m) => m.id)).toEqual(["s1:t2", "s1:t3"]);
  });

  it("saves an interrupted reply in place as soon as a newer turn starts", () => {
    const turns: TranscriptEntry[] = [
      { id: "t1", speaker: "user", text: "问题一", pending: false, atMs: 1 },
      { id: "t2", speaker: "assistant", text: "回答一的前半段", pending: true, atMs: 2 },
      { id: "t3", speaker: "user", text: "问题二", pending: false, atMs: 3 },
      { id: "t4", speaker: "assistant", text: "回答二", pending: true, atMs: 4 },
    ];
    const during = transcriptMessages(turns, "s", false);
    expect(during.map((m) => m.text)).toEqual(["问题一", "回答一的前半段", "问题二"]);

    // Even when the interrupted reply only arrives at the end of the call it is stored where it was said.
    let state = record(EMPTY_CONVERSATIONS, [during[0]!, during[2]!]);
    state = record(state, [{ ...msg("s:t4", "assistant", "回答二", 4) }]);
    state = record(state, transcriptMessages(turns, "s", true));
    expect(contextHistory(state.list[0]!.messages).map((h) => h.text)).toEqual(["问题一", "回答一的前半段", "问题二", "回答二"]);
  });
});

describe("conversationsReducer", () => {
  it("creates and selects a conversation with the first message, then upserts by id", () => {
    const first = record(EMPTY_CONVERSATIONS, [msg("s:t1", "user", "帮我  规划一次去杭州的三天两晚旅行行程好吗", 5)]);
    expect(first.activeId).toBe("c1");
    expect(first.list[0]).toMatchObject({ title: "帮我 规划一次去杭州的三天两晚旅行行程好吗", updatedAtMs: 5 });

    const same = record(first, [msg("s:t1", "user", "帮我  规划一次去杭州的三天两晚旅行行程好吗", 5)], "c2");
    expect(same).toBe(first);

    const next = record(first, [msg("s:t1", "user", "帮我规划杭州三日游行程，预算三千元以内，喜欢安静的地方", 5),
      msg("s:t2", "assistant", "好的", 9)], "c2");
    expect(next.list).toHaveLength(1);
    expect(next.list[0]!.messages.map((m) => m.text)).toEqual(["帮我规划杭州三日游行程，预算三千元以内，喜欢安静的地方", "好的"]);
    expect(next.list[0]!.title).toBe("帮我规划杭州三日游行程，预算三千元以内，喜欢安静…");
    expect(next.list[0]!.updatedAtMs).toBe(9);
  });

  it("keeps a custom title, pins, and leaves the new-chat state when the active one is deleted", () => {
    let state = record(EMPTY_CONVERSATIONS, [msg("a", "user", "第一句")]);
    state = conversationsReducer(state, { type: "rename", id: "c1", title: "  旅行  计划 " });
    state = record(state, [msg("b", "user", "第二句")]);
    expect(state.list[0]).toMatchObject({ title: "旅行 计划", titleEdited: true });
    state = conversationsReducer(state, { type: "rename", id: "c1", title: " " });
    expect(state.list[0]).toMatchObject({ title: "第一句", titleEdited: false });
    state = conversationsReducer(state, { type: "pin", id: "c1", pinned: true });
    expect(state.list[0]!.pinned).toBe(true);
    state = conversationsReducer(state, { type: "remove", id: "c1" });
    expect(state).toMatchObject({ list: [], activeId: null });
  });

  it("does not overwrite conversations recorded before storage answered", () => {
    const early = record(EMPTY_CONVERSATIONS, [msg("a", "user", "新的")]);
    const stored = { ...early.list[0]!, title: "旧的" };
    const other = { ...stored, id: "c9" };
    const loaded = conversationsReducer(early, { type: "loaded", list: [stored, other] });
    expect(loaded.list.map((c) => [c.id, c.title])).toEqual([["c1", "新的"], ["c9", "旧的"]]);
  });
});

describe("contextHistory", () => {
  it("sends the newest turns that fit, oldest first, each within the protocol limit", () => {
    const long = "长".repeat(MAX_HISTORY_MESSAGE_CHARS + 10);
    const messages = [msg("1", "user", "旧"), msg("2", "assistant", long), msg("3", "user", "问"), msg("4", "assistant", "答")];
    expect(contextHistory(messages, 10)).toEqual([{ role: "user", text: "问" }, { role: "assistant", text: "答" }]);
    const all = contextHistory(messages, 100_000);
    expect(all).toHaveLength(4);
    expect(all[1]!.text).toHaveLength(MAX_HISTORY_MESSAGE_CHARS);
    expect(contextHistory(messages, 100_000, 1)).toEqual([{ role: "assistant", text: "答" }]);
  });
});

describe("sidebar list", () => {
  const conversation = (id: string, updatedAtMs: number, extra: Partial<Conversation> = {}): Conversation => ({
    id, title: id, titleEdited: false, pinned: false, createdAtMs: 0, updatedAtMs, messages: [], ...extra,
  });

  it("groups like ChatGPT: pinned, today, yesterday, last 7 / 30 days, month, year", () => {
    const now = new Date(2026, 11, 18, 15).getTime();
    const at = (month: number, day: number, year = 2026) => new Date(year, month, day, 12).getTime();
    const groups = groupConversations([
      conversation("old", at(0, 3, 2025)),
      conversation("today", at(11, 18)),
      conversation("pinned", at(1, 1), { pinned: true }),
      conversation("yesterday", at(11, 17)),
      conversation("week", at(11, 13)),
      conversation("month", at(10, 25)),
      conversation("march", at(2, 2)),
    ], now);
    expect(groups.map((g) => [g.label, g.items.map((c) => c.id)])).toEqual([
      ["已置顶", ["pinned"]], ["今天", ["today"]], ["昨天", ["yesterday"]], ["前 7 天", ["week"]],
      ["前 30 天", ["month"]], ["3 月", ["march"]], ["2025 年", ["old"]],
    ]);
  });

  it("searches titles and message text case-insensitively", () => {
    const list = [
      conversation("a", 1, { title: "Trip to Hangzhou" }),
      conversation("b", 1, { messages: [msg("m", "assistant", "西湖很美")] }),
    ];
    expect(searchConversations(list, "hangzhou").map((c) => c.id)).toEqual(["a"]);
    expect(searchConversations(list, "西湖").map((c) => c.id)).toEqual(["b"]);
  });

  it("shows the text around the first match, or the latest turn when not searching", () => {
    const c = conversation("c", 1, {
      title: "Hangzhou",
      messages: [msg("1", "user", "第一天去哪里？"), msg("2", "assistant", `${"很".repeat(30)}推荐西湖\n断桥${"好".repeat(30)}`)],
    });
    expect(matchSnippet(c, "西湖 ", 4)).toBe("…很很推荐西湖 断桥好…");
    expect(matchSnippet(c, "第一天", 4)).toBe("第一天去哪里？");
    expect(matchSnippet(c, "hangzhou")).toBeNull();
    expect(conversationPreview(c, 6)).toBe("很很很很很很…");
  });
});

describe("persistence helpers", () => {
  it("writes only replaced conversations and deletes missing ones", () => {
    const a = parseConversation({ id: "a", messages: [] })!;
    const b = parseConversation({ id: "b", messages: [] })!;
    const a2 = { ...a, pinned: true };
    expect(conversationChanges([a, b], [a2])).toEqual({ put: [a2], remove: ["b"] });
  });

  it("skips unreadable records and messages", () => {
    expect(parseConversation(null)).toBeNull();
    expect(parseConversation({ id: "", messages: [] })).toBeNull();
    const parsed = parseConversation({
      id: "x", title: "", titleEdited: true, updatedAtMs: "soon",
      messages: [{ id: "1", role: "system", text: "x", atMs: 1 }, { id: "2", role: "user", text: "你好", atMs: 7 }],
    });
    expect(parsed).toMatchObject({ title: "你好", titleEdited: false, createdAtMs: 7, updatedAtMs: 7 });
    expect(parsed!.messages).toHaveLength(1);
  });
});
