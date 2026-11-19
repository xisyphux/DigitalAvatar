import { describe, expect, it } from "vitest";
import {
  base64Length,
  bytesToBase64,
  captureFrame,
  computeFrameSize,
  encodeAttempts,
  fitsFrameBudget,
  type EncodeAttempt,
} from "../src/lib/frameCapture.js";
import { LIMITS } from "./fakes.js";

describe("computeFrameSize", () => {
  it("caps width at min(request, limit) and keeps the aspect ratio", () => {
    expect(computeFrameSize(1280, 720, 800, 640)).toEqual({ width: 640, height: 360 });
    expect(computeFrameSize(1280, 720, 320, 640)).toEqual({ width: 320, height: 180 });
  });

  it("never upscales and respects the protocol's height range", () => {
    expect(computeFrameSize(320, 240, 640, 640)).toEqual({ width: 320, height: 240 });
    expect(computeFrameSize(100, 4000, 640, 640)).toEqual({ width: 48, height: 1920 });
    expect(computeFrameSize(0, 0, 640, 640)).toBeNull();
  });
});

describe("frame budget", () => {
  it("mirrors the server's base64-based size check", () => {
    // The orchestrator estimates len(b64) * 3 // 4, which includes padding overhead.
    expect(fitsFrameBudget(998, 1000)).toBe(true); // 1332 chars -> 999
    expect(fitsFrameBudget(1000, 1000)).toBe(false); // 1336 chars -> 1002
    expect(fitsFrameBudget(600_000, 10_000_000)).toBe(false); // schema maxLength 700000
  });

  it("computes base64 length", () => {
    expect(base64Length(3)).toBe(4);
    expect(base64Length(4)).toBe(8);
    expect(bytesToBase64(new Uint8Array([104, 105]))).toBe("aGk=");
  });

  it("lowers quality first, then shrinks", () => {
    const attempts = encodeAttempts({ width: 640, height: 360 }, 0.7, 6);
    expect(attempts.map((a) => [a.width, a.quality])).toEqual([
      [640, 0.7],
      [640, 0.55],
      [640, 0.4],
      [480, 0.7],
      [480, 0.55],
      [480, 0.4],
    ]);
  });
});

describe("captureFrame", () => {
  const request = { request_id: "req_1", reason: "user_asked", max_width: 640, jpeg_quality: 0.7, timeout_ms: 1500 };

  it("re-encodes until the frame fits max_frame_bytes and returns raw base64", async () => {
    const tried: EncodeAttempt[] = [];
    // Fake encoder: size proportional to pixels * quality.
    const encode = async (a: EncodeAttempt) => {
      tried.push(a);
      return new Uint8Array(Math.round(a.width * a.height * a.quality * 0.5));
    };
    const frame = await captureFrame(1280, 720, request, { ...LIMITS, max_frame_bytes: 40_000 }, encode, 1234.6);
    expect(frame).not.toBeNull();
    expect(frame!.width).toBeLessThan(640);
    expect(frame!.data_b64.startsWith("data:")).toBe(false);
    expect(Math.floor((frame!.data_b64.length * 3) / 4)).toBeLessThanOrEqual(40_000);
    expect(frame).toMatchObject({ request_id: "req_1", mime: "image/jpeg", captured_at_ms: 1235 });
    expect(tried[0]).toEqual({ width: 640, height: 360, quality: 0.7 });
  });

  it("gives up when nothing fits", async () => {
    const encode = async () => new Uint8Array(1_000_000);
    expect(await captureFrame(640, 480, request, LIMITS, encode, 0)).toBeNull();
  });
});
