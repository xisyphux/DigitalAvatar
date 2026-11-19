import { describe, expect, it } from "vitest";
import type { GesturePayload } from "@da/protocol";
import { StaticGestureDebouncer } from "../src/index.js";
import { hand, T0, ticks } from "./synth.js";

type Step = { category?: string; score?: number; x?: number; present?: boolean };

function feed(d: StaticGestureDebouncer, start: number, durationMs: number, step: Step | ((t: number) => Step)) {
  const out: GesturePayload[] = [];
  for (const t of ticks(durationMs, start)) {
    const s = typeof step === "function" ? step(t) : step;
    const hands = s.present === false ? [] : [hand(s.x ?? 0.5, 0.4, { category: s.category, score: s.score })];
    out.push(...d.update(t, hands));
  }
  return out;
}

describe("StaticGestureDebouncer", () => {
  it("reports a held Thumb_Up once, after the minimum hold time", () => {
    const d = new StaticGestureDebouncer();
    const events = feed(d, T0, 1500, { category: "Thumb_Up", score: 0.9 });
    expect(events).toHaveLength(1);
    expect(events[0]).toMatchObject({
      gesture: "thumbs_up",
      hand: "right",
      started_at_ms: T0,
      detector: "static-gesture-v1",
      confidence: 0.9,
    });
    expect(events[0]?.duration_ms).toBeGreaterThanOrEqual(400);
    expect(events[0]?.duration_ms).toBeLessThan(500);
  });

  it.each([
    ["Victory", "victory"],
    ["ILoveYou", "i_love_you"],
    ["Pointing_Up", "pointing_up"],
  ])("maps %s to %s", (category, gesture) => {
    const events = feed(new StaticGestureDebouncer(), T0, 600, { category });
    expect(events.map((e) => e.gesture)).toEqual([gesture]);
  });

  it("ignores holds shorter than the minimum", () => {
    const d = new StaticGestureDebouncer();
    const events = feed(d, T0, 1000, (t) => (t - T0 < 300 ? { category: "Thumb_Up" } : { category: "None" }));
    expect(events).toHaveLength(0);
  });

  it("ignores low-confidence and unmapped categories", () => {
    expect(feed(new StaticGestureDebouncer(), T0, 1000, { category: "Thumb_Up", score: 0.4 })).toHaveLength(0);
    expect(feed(new StaticGestureDebouncer(), T0, 1000, { category: "None", score: 0.99 })).toHaveLength(0);
  });

  it("tolerates a brief dropout but restarts the hold after a long one", () => {
    const brief = feed(new StaticGestureDebouncer(), T0, 600, (t) =>
      t - T0 > 150 && t - T0 < 260 ? { present: false } : { category: "Victory" },
    );
    expect(brief).toHaveLength(1);
    expect(brief[0]?.started_at_ms).toBe(T0);

    const long = feed(new StaticGestureDebouncer(), T0, 600, (t) =>
      t - T0 > 150 && t - T0 < 450 ? { category: "None" } : { category: "Victory" },
    );
    expect(long).toHaveLength(0);
  });

  it("enforces a per-gesture cooldown across separate holds", () => {
    const d = new StaticGestureDebouncer({ cooldownMs: 3000 });
    const pattern = (t: number): Step => ((t - T0) % 1500 < 1000 ? { category: "Thumb_Up" } : { category: "None" });
    const events = feed(d, T0, 4500, pattern);
    // Holds start at 0, 1.5 s, 3 s: only the first and third are outside the cooldown.
    expect(events.map((e) => e.started_at_ms - T0)).toEqual([0, expect.closeTo(3000, -2)]);
  });

  it("does not report Open_Palm while the hand is moving (waving)", () => {
    const d = new StaticGestureDebouncer();
    const events = feed(d, T0, 1500, (t) => ({
      category: "Open_Palm",
      x: 0.5 + 0.08 * Math.sin(((t - T0) / 1000) * 4 * Math.PI),
    }));
    expect(events).toHaveLength(0);
  });
});
