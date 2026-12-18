import { describe, expect, it } from "vitest";
import type { DesktopApi } from "../electron/api.js";
import { captionText, currentCaption } from "../src/lib/captions.js";
import { macWindowButtons } from "../src/lib/desktopBridge.js";
import { adjacentMode, planModeChange } from "../src/lib/modes.js";
import { DEFAULT_PREFERENCES, parsePreferences } from "../src/lib/preferences.js";
import { formatElapsed, formatMs, perceptionLabel, sessionStatus } from "../src/lib/status.js";
import type { TranscriptEntry } from "../src/lib/transcript.js";

describe("modes", () => {
  it("asks for consent before the first switch to vision", () => {
    expect(planModeChange("gesture", "vision", false)).toEqual({ kind: "confirm", mode: "vision" });
    expect(planModeChange("gesture", "vision", true)).toEqual({ kind: "apply", mode: "vision" });
    expect(planModeChange("vision", "voice", false)).toEqual({ kind: "apply", mode: "voice" });
    expect(planModeChange("voice", "voice", false)).toEqual({ kind: "none" });
  });

  it("steps through the strip without wrapping", () => {
    expect(adjacentMode("voice", -1)).toBe("voice");
    expect(adjacentMode("voice", 1)).toBe("gesture");
    expect(adjacentMode("gesture", 1)).toBe("vision");
    expect(adjacentMode("vision", 1)).toBe("vision");
  });
});

describe("preferences", () => {
  it("falls back per field and never restores vision", () => {
    expect(parsePreferences(null)).toEqual(DEFAULT_PREFERENCES);
    expect(parsePreferences("{oops")).toEqual(DEFAULT_PREFERENCES);
    expect(parsePreferences("[1]")).toEqual(DEFAULT_PREFERENCES);
    expect(parsePreferences(JSON.stringify({ mode: "voice", hud: true, captions: "yes" }))).toEqual({
      ...DEFAULT_PREFERENCES,
      mode: "voice",
      hud: true,
    });
    expect(parsePreferences(JSON.stringify({ mode: "vision" })).mode).toBe("gesture");
    expect(parsePreferences(JSON.stringify({ mode: "selfie" })).mode).toBe(DEFAULT_PREFERENCES.mode);
  });
});

describe("captions", () => {
  const entry = (id: string, speaker: TranscriptEntry["speaker"], text: string, pending = false): TranscriptEntry => ({
    id,
    speaker,
    text,
    pending,
    atMs: 0,
  });

  it("shows the latest spoken line and skips system notes", () => {
    const entries = [entry("t1", "user", "你好"), entry("t2", "assistant", "你好呀", true), entry("t3", "system", "已打断")];
    expect(currentCaption(entries)).toEqual({ key: "t2", speaker: "assistant", text: "你好呀", pending: true });
    expect(currentCaption([entry("t1", "system", "会话已创建")])).toBeNull();
    expect(currentCaption([entry("t1", "assistant", "  ")])).toBeNull();
  });

  it("keeps the tail of long lines, starting after a sentence break", () => {
    const text = `${"前".repeat(30)}。这是最后一句话，应该完整显示。`;
    expect(captionText(text, 20)).toBe("…这是最后一句话，应该完整显示。");
    expect(captionText("a  b\n c", 20)).toBe("a b c");
    expect(captionText("x".repeat(30), 10)).toBe(`…${"x".repeat(10)}`);
  });
});

describe("status", () => {
  const base = { error: null, control: "open", avatar: "connected" } as const;

  it("summarises the session for the status capsule", () => {
    expect(sessionStatus({ ...base, phase: "idle" })).toEqual({ tone: "idle", label: "就绪" });
    expect(sessionStatus({ ...base, phase: "starting" }).tone).toBe("busy");
    expect(sessionStatus({ ...base, phase: "running" })).toEqual({ tone: "live", label: "通话中" });
    expect(sessionStatus({ ...base, phase: "running", control: "reconnecting" }).tone).toBe("warn");
    expect(sessionStatus({ ...base, phase: "running", avatar: "signaling" }).label).toBe("数字人连接中");
    expect(sessionStatus({ ...base, phase: "running", avatar: "failed" }).tone).toBe("warn");
    expect(sessionStatus({ ...base, phase: "ended", error: "控制通道已断开" }).tone).toBe("error");
    expect(sessionStatus({ ...base, phase: "error", error: "x" }).tone).toBe("error");
  });

  it("shows the MediaPipe delegate so a CPU fallback is visible", () => {
    expect(perceptionLabel({ state: "running", message: null, lastDetection: "点赞", delegate: "CPU" })).toBe(
      "运行中（CPU） · 最近：点赞",
    );
    expect(perceptionLabel({ state: "running", message: null, lastDetection: null })).toBe("运行中");
  });

  it("formats durations", () => {
    expect(formatElapsed(0)).toBe("00:00");
    expect(formatElapsed(65_400)).toBe("01:05");
    expect(formatElapsed(3_723_000)).toBe("1:02:03");
    expect(formatElapsed(-5)).toBe("00:00");
    expect(formatMs(null)).toBe("—");
    expect(formatMs(640.4)).toBe("640 ms");
    expect(formatMs(2140)).toBe("2.1 s");
  });
});

describe("macWindowButtons", () => {
  const api = (platform: string, systemVersion: string) => ({ platform, systemVersion }) as DesktopApi;

  it("sizes the sidebar for the larger macOS 26 window buttons, also when reported as 16.x", () => {
    expect(macWindowButtons(api("darwin", "26.1"))).toBe("large");
    expect(macWindowButtons(api("darwin", "16.0"))).toBe("large");
    expect(macWindowButtons(api("darwin", "15.6.1"))).toBe("small");
    expect(macWindowButtons(api("win32", "10.0.26100"))).toBeNull();
    expect(macWindowButtons(null)).toBeNull();
  });
});
