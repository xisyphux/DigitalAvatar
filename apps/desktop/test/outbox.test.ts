import { validateClientEvent, type PerceptionEmission } from "@da/protocol";
import { describe, expect, it } from "vitest";
import { EnvelopeFactory } from "../src/lib/envelope.js";
import { Outbox } from "../src/lib/outbox.js";
import { PerceptionThrottle } from "../src/lib/rateLimiter.js";

function factory() {
  let id = 0;
  return new EnvelopeFactory("sess_x", { now: () => 1000.4, newId: () => `e${++id}` });
}

describe("Outbox", () => {
  it("plans raw re-sends for live entries and gap fillers for expired ones", () => {
    const f = factory();
    const box = new Outbox();
    const a = f.build("consent.update", { camera_upload: true });
    const b = f.build("control.interrupt", { reason: "user_button" });
    const c = f.build("session.ping", {});
    box.add(a, JSON.stringify(a), Infinity);
    box.add(b, JSON.stringify(b), 500);
    box.add(c, JSON.stringify(c), 0);

    const plan = box.resendPlan(0, 1000, c.seq);
    expect(plan).toEqual([
      { seq: 1, eventId: "e1", raw: JSON.stringify(a) },
      { seq: 2, eventId: "e2", raw: null },
    ]);
    const filler = f.gapFiller(2, "e2");
    expect(validateClientEvent(filler).ok).toBe(true);
    expect(filler).toMatchObject({ type: "session.ack", seq: 2, event_id: "e2", payload: {} });

    box.ackUpTo(2);
    expect(box.resendPlan(0, 1000)).toEqual([{ seq: 3, eventId: "e3", raw: null }]);
  });

  it("drains live events for renumbering and rejects non-increasing seqs", () => {
    const f = factory();
    const box = new Outbox();
    const a = f.build("consent.update", { camera_upload: true });
    const b = f.build("session.ping", {});
    box.add(a, JSON.stringify(a), Infinity);
    box.add(b, JSON.stringify(b), 0);
    expect(() => box.add(a, "", 0)).toThrow();
    expect(box.drainLive(10).map((e) => e.type)).toEqual(["consent.update"]);
    expect(box.size).toBe(0);
  });

  it("sheds the oldest payloads instead of dropping seqs when full", () => {
    const f = factory();
    const box = new Outbox(2);
    for (let i = 0; i < 4; i++) {
      const e = f.build("consent.update", { camera_upload: i % 2 === 0 });
      box.add(e, JSON.stringify(e), Infinity);
    }
    expect(box.size).toBe(4);
    expect(box.resendPlan(0, 0).map((p) => p.raw === null)).toEqual([true, true, false, false]);
  });
});

describe("EnvelopeFactory", () => {
  it("numbers events monotonically and resets only on demand", () => {
    const f = factory();
    expect(f.build("session.ping", {}).seq).toBe(1);
    const e = f.build("perception.presence", { present: true, people_count: 1 }, 7);
    expect(e).toMatchObject({ seq: 2, ack: 7, timestamp_ms: 1000, source: "mediapipe-local" });
    f.reset();
    expect(f.build("session.ping", {}).seq).toBe(1);
  });
});

describe("PerceptionThrottle", () => {
  const pose = (state: "start" | "end"): PerceptionEmission => ({
    type: "perception.pose",
    payload: { pose: "hand_raised", state, confidence: 0.9 },
  });
  const presence = (n: number): PerceptionEmission => ({
    type: "perception.presence",
    payload: { present: n > 0, people_count: n },
  });

  it("coalesces pose/presence to the latest value and releases it when tokens refill", () => {
    const t = new PerceptionThrottle(4, 0, { budgetShare: 0.5, burst: 1 }); // 2 events/s
    expect(t.offer(presence(1), 0)).toEqual([presence(1)]);
    expect(t.offer(pose("start"), 10)).toEqual([]);
    expect(t.offer(presence(2), 20)).toEqual([]);
    expect(t.offer(pose("end"), 30)).toEqual([]);
    expect(t.pendingCount).toBe(2);
    expect(t.drain(400)).toEqual([]);
    expect(t.drain(600)).toEqual([pose("end")]);
    expect(t.drain(1200)).toEqual([presence(2)]);
  });

  it("drops gestures over budget and stale coalesced events", () => {
    const t = new PerceptionThrottle(2, 0, { budgetShare: 0.5, burst: 1, maxDelayMs: 500 });
    const g: PerceptionEmission = {
      type: "perception.gesture",
      payload: { gesture: "nod", confidence: 1, started_at_ms: 0, duration_ms: 1, detector: "nod-v1" },
    };
    expect(t.offer(g, 0)).toHaveLength(1);
    expect(t.offer(g, 1)).toHaveLength(0);
    t.offer(presence(0), 2);
    expect(t.drain(5000)).toEqual([]);
    expect(t.dropped).toBe(2);
  });
});
