import { describe, expect, it } from "vitest";
import type { PosePayload } from "@da/protocol";
import { HandRaisedDetector, type PoseObservation } from "../src/index.js";
import { person, T0, ticks } from "./synth.js";

function feed(d: HandRaisedDetector, start: number, durationMs: number, poses: (t: number) => PoseObservation[]) {
  const out: Array<PosePayload & { t: number }> = [];
  for (const t of ticks(durationMs, start)) {
    const e = d.update(t, poses(t));
    if (e !== null) out.push({ ...e, t: t - T0 });
  }
  return out;
}

const RAISED = 0.2; // above nose (0.3)
const BETWEEN = 0.4; // between nose and shoulder line (0.45)
const LOWERED = 0.7;

describe("HandRaisedDetector", () => {
  it("emits start after the hold time and end after lowering", () => {
    const d = new HandRaisedDetector();
    const events = feed(d, T0, 3000, (t) => [person(t - T0 < 1500 ? RAISED : LOWERED)]);
    expect(events.map((e) => e.state)).toEqual(["start", "end"]);
    expect(events[0]?.t).toBeGreaterThanOrEqual(300);
    expect(events[0]?.t).toBeLessThan(400);
    expect(events[1]?.t).toBeGreaterThanOrEqual(2000);
    expect(events[0]).toMatchObject({ pose: "hand_raised", confidence: 0.95 });
  });

  it("ignores a brief raise", () => {
    const d = new HandRaisedDetector();
    expect(feed(d, T0, 1500, (t) => [person(t - T0 < 200 ? RAISED : LOWERED)])).toHaveLength(0);
  });

  it("keeps the pose active inside the hysteresis band", () => {
    const d = new HandRaisedDetector();
    const events = feed(d, T0, 3000, (t) => [person(t - T0 < 800 ? RAISED : BETWEEN)]);
    expect(events.map((e) => e.state)).toEqual(["start"]);
    expect(d.isActive).toBe(true);
  });

  it("ends the pose when the person is lost", () => {
    const d = new HandRaisedDetector();
    const events = feed(d, T0, 3000, (t) => (t - T0 < 800 ? [person(RAISED)] : []));
    expect(events.map((e) => e.state)).toEqual(["start", "end"]);
    // Last tracked frame is at ~750 ms; the pose ends lostTimeoutMs (1 s) later.
    expect(events[1]?.t).toBeGreaterThanOrEqual(1700);
    expect(events[1]?.t).toBeLessThan(1900);
  });

  it("ignores low-visibility landmarks", () => {
    const d = new HandRaisedDetector();
    expect(feed(d, T0, 1500, () => [person(RAISED, 0.2)])).toHaveLength(0);
  });
});
