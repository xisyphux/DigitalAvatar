import { describe, expect, it } from "vitest";
import type { OacMessage } from "../src/lib/oacChannel.js";
import { EMPTY_TRANSCRIPT, transcriptReducer, type TranscriptState } from "../src/lib/transcript.js";
import { isTriggerExpired, TriggerTracker, triggerNote } from "../src/lib/triggers.js";

const TOKEN = "DATRIGGER0123456789ab";

function apply(messages: OacMessage[], state: TranscriptState = EMPTY_TRANSCRIPT) {
  return messages.reduce((s, message, i) => transcriptReducer(s, { type: "oac", message, atMs: i }), state);
}
const human = (text: string, streamKey = "h1", endOfSpeech = true): OacMessage => ({
  kind: "human_text",
  streamKey,
  text,
  mode: "full_text",
  endOfSpeech,
});
const avatar = (text: string, endOfSpeech = false, streamKey = "a1"): OacMessage => ({
  kind: "avatar_text",
  streamKey,
  text,
  mode: "increment",
  endOfSpeech,
});

describe("transcriptReducer", () => {
  it("replaces partial ASR per stream and appends assistant increments", () => {
    const s = apply([human("你", "h1", false), human("你好", "h1", true), avatar("你"), avatar("好！"), avatar("", true)]);
    expect(s.entries.map((e) => [e.speaker, e.text, e.pending])).toEqual([
      ["user", "你好", false],
      ["assistant", "你好！", false],
    ]);
  });

  it("hides trigger token echoes but keeps any surrounding speech", () => {
    const s = apply([human(TOKEN, "h1"), human(`好的 ${TOKEN}`, "h2"), avatar("你好呀", true)]);
    expect(s.entries.map((e) => e.text)).toEqual(["好的", "你好呀"]);
    expect(s.entries.some((e) => e.text.includes("DATRIGGER"))).toBe(false);
  });

  it("merges the echo of locally typed text instead of duplicating it", () => {
    let s = transcriptReducer(EMPTY_TRANSCRIPT, { type: "local_user", text: "测试", streamKey: "mine", atMs: 0 });
    s = apply([human("测试", "oac_stream_1")], s);
    expect(s.entries).toHaveLength(1);
    s = apply([human("测试", "oac_stream_2")], s);
    expect(s.entries).toHaveLength(2);
  });

  it("adds system notes and ignores non-text messages", () => {
    let s = transcriptReducer(EMPTY_TRANSCRIPT, { type: "system", text: "检测到挥手", atMs: 0 });
    s = apply([{ kind: "log" }, { kind: "chat_signal", signalType: "x", streamKey: null, payload: {} }], s);
    expect(s.entries.map((e) => [e.speaker, e.text])).toEqual([["system", "检测到挥手"]]);
  });
});

describe("triggers", () => {
  const trigger = { trigger_id: "trg_1", token: TOKEN, reason: "gesture:wave_hand", expires_at_ms: 10_000 };

  it("labels reasons in Chinese", () => {
    expect(triggerNote("gesture:wave_hand")).toBe("检测到挥手");
    expect(triggerNote("pose:hand_raised")).toBe("检测到举手");
    expect(triggerNote("presentation:slide:3")).toBe("讲解第 3 页");
    expect(triggerNote("presentation:closing")).toBe("讲解收尾");
    expect(triggerNote("custom")).toContain("custom");
  });

  it("checks expiry on the server clock", () => {
    expect(isTriggerExpired(trigger, 9_000)).toBe(false);
    expect(isTriggerExpired(trigger, 9_000, 1_500)).toBe(true);
  });

  it("forwards each fresh token once", () => {
    const tracker = new TriggerTracker();
    expect(tracker.accept(trigger, 9_000)).toBe(true);
    expect(tracker.accept(trigger, 9_100)).toBe(false);
    expect(tracker.accept({ ...trigger, token: "DATRIGGERffffffffffff" }, 10_000)).toBe(false);
    expect(tracker.isTriggerEcho(`  ${TOKEN} `)).toBe(true);
    expect(tracker.isTriggerEcho("DATRIGGER123")).toBe(false);
  });
});
