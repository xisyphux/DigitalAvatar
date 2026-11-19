import { describe, expect, it } from "vitest";
import type { PresencePayload } from "@da/protocol";
import { PresenceDetector } from "../src/index.js";
import { T0, ticks } from "./synth.js";

function feed(d: PresenceDetector, durationMs: number, count: (ms: number) => number) {
  const out: Array<PresencePayload & { ms: number }> = [];
  for (const t of ticks(durationMs)) {
    const e = d.update(t, count(t - T0));
    if (e !== null) out.push({ ...e, ms: t - T0 });
  }
  return out;
}

describe("PresenceDetector", () => {
  it("reports appearance, ignores short dropouts, then reports absence", () => {
    const events = feed(new PresenceDetector(), 6000, (ms) => {
      if (ms < 2000) return 1;
      if (ms < 2300) return 0; // detector flicker
      if (ms < 3000) return 1;
      return 0;
    });
    expect(events.map(({ present, people_count }) => ({ present, people_count }))).toEqual([
      { present: true, people_count: 1 },
      { present: false, people_count: 0 },
    ]);
    expect(events[0]?.ms).toBeGreaterThanOrEqual(500);
    expect(events[1]?.ms).toBeGreaterThanOrEqual(5000);
  });

  it("reports stable count changes and clamps to the protocol maximum", () => {
    const events = feed(new PresenceDetector(), 3000, (ms) => (ms < 1000 ? 1 : 40));
    expect(events.map((e) => e.people_count)).toEqual([1, 16]);
  });
});
