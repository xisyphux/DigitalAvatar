import { describe, expect, it } from "vitest";
import { WaveDetector } from "../src/index.js";
import { hand, T0, ticks } from "./synth.js";

function wave(detector: WaveDetector, opts: { durationMs?: number; amplitude?: number; hz?: number; open?: boolean; category?: string } = {}) {
  const { durationMs = 1400, amplitude = 0.07, hz = 2, open = true, category } = opts;
  return ticks(durationMs)
    .map((t) => {
      const x = 0.5 + amplitude * Math.sin(((t - T0) / 1000) * 2 * Math.PI * hz);
      return detector.update(t, [hand(x, 0.4, { open, category, score: 0.8 })]);
    })
    .filter((p) => p !== null);
}

describe("WaveDetector", () => {
  it("detects an open palm oscillating horizontally", () => {
    const events = wave(new WaveDetector());
    expect(events).toHaveLength(1);
    const [e] = events;
    expect(e).toMatchObject({ gesture: "wave_hand", hand: "right", detector: "wave-v1" });
    expect(e?.started_at_ms).toBeGreaterThanOrEqual(T0);
    expect(e?.duration_ms).toBeGreaterThan(200);
    expect(e?.confidence).toBeGreaterThanOrEqual(0.5);
    expect(e?.confidence).toBeLessThanOrEqual(1);
  });

  it("accepts the classifier's Open_Palm even if the landmark heuristic disagrees", () => {
    expect(wave(new WaveDetector(), { open: false, category: "Open_Palm" })).toHaveLength(1);
  });

  it("ignores a moving closed fist", () => {
    expect(wave(new WaveDetector(), { open: false, category: "Closed_Fist" })).toHaveLength(0);
  });

  it("ignores small jitter", () => {
    expect(wave(new WaveDetector(), { amplitude: 0.01, durationMs: 3000 })).toHaveLength(0);
  });

  it("ignores a single sweep across the frame", () => {
    const detector = new WaveDetector();
    const events = ticks(1000)
      .map((t) => detector.update(t, [hand(0.2 + ((t - T0) / 1000) * 0.6, 0.4)]))
      .filter((p) => p !== null);
    expect(events).toHaveLength(0);
  });

  it("applies a cooldown while the user keeps waving", () => {
    const events = wave(new WaveDetector({ cooldownMs: 2500 }), { durationMs: 4500 });
    expect(events).toHaveLength(2);
    const [a, b] = events;
    expect((b?.started_at_ms ?? 0) + (b?.duration_ms ?? 0) - ((a?.started_at_ms ?? 0) + (a?.duration_ms ?? 0)))
      .toBeGreaterThanOrEqual(2500);
  });

  it("resets on tracking gaps so fragments do not add up", () => {
    const detector = new WaveDetector();
    const xs = [0.4, 0.55, 0.4];
    const events = xs.map((x, i) => detector.update(T0 + i * 600, [hand(x, 0.4)])).filter((p) => p !== null);
    expect(events).toHaveLength(0);
  });
});
