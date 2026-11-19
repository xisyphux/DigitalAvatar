import { describe, expect, it } from "vitest";
import { validateClientEvent, type PerceptionEmission } from "@da/protocol";
import { PerceptionAggregator, toPerceptionFrame } from "../src/index.js";
import { frame, hand, person, T0, ticks } from "./synth.js";

describe("PerceptionAggregator", () => {
  it("emits schema-valid perception payloads for a combined scene", () => {
    const agg = new PerceptionAggregator();
    const emissions: PerceptionEmission[] = [];
    for (const t of ticks(2000)) {
      const s = (t - T0) / 1000;
      const waving = hand(0.5 + 0.07 * Math.sin(2 * Math.PI * 2 * s), 0.4, { category: "Open_Palm" });
      emissions.push(
        ...agg.process(
          frame(t, {
            hands: [waving],
            faces: [{ headPose: { pitchDeg: 10 * Math.sin(2 * Math.PI * 2 * s), yawDeg: 0, rollDeg: 0 } }],
            poses: [person(0.2)],
          }),
        ),
      );
    }
    const types = emissions.map((e) => (e.type === "perception.gesture" ? e.payload.gesture : e.type));
    expect(types).toEqual(expect.arrayContaining(["perception.presence", "wave_hand", "nod", "perception.pose"]));
    expect(types).not.toContain("open_palm");

    emissions.forEach((e, i) => {
      const result = validateClientEvent({
        schema_version: "1.0",
        type: e.type,
        event_id: `evt-${i}`,
        session_id: "sess-test",
        seq: i + 1,
        timestamp_ms: T0,
        source: "mediapipe-local",
        payload: e.payload,
      });
      expect(result.ok ? [] : result.errors).toEqual([]);
    });
  });

  it("drops out-of-order frames", () => {
    const agg = new PerceptionAggregator({ presence: { appearHoldMs: 0 } });
    expect(agg.process(frame(T0 + 100, { poses: [person(0.7)] }))).toHaveLength(1);
    expect(agg.process(frame(T0 + 50, { poses: [] }))).toEqual([]);
  });
});

describe("toPerceptionFrame", () => {
  const landmarks = [{ x: 0.5, y: 0.5, z: 0, visibility: 1 }];
  const identity = { rows: 4, columns: 4, data: [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1] };
  const category = (categoryName: string, score: number) => ({ categoryName, score, index: 0, displayName: "" });

  it("maps handedness, drops the None gesture and derives head pose", () => {
    const f = toPerceptionFrame(
      T0,
      {
        landmarks: [landmarks, landmarks],
        handedness: [[category("Left", 0.9)], [category("Right", 0.8)]],
        gestures: [[category("None", 0.7)], [category("Thumb_Up", 0.8)]],
      },
      { faceLandmarks: [landmarks], facialTransformationMatrixes: [identity] },
      { landmarks: [landmarks] },
    );
    expect(f.hands.map((h) => [h.handedness, h.gesture?.category ?? null])).toEqual([
      ["left", null],
      ["right", "Thumb_Up"],
    ]);
    expect(f.faces[0]?.headPose).toEqual({ pitchDeg: 0, yawDeg: -0, rollDeg: 0 });
    expect(f.poses).toHaveLength(1);
  });

  it("swaps handedness for mirrored input", () => {
    const f = toPerceptionFrame(
      T0,
      { landmarks: [landmarks], handedness: [[category("Left", 0.9)]], gestures: [[]] },
      null,
      null,
      true,
    );
    expect(f.hands[0]?.handedness).toBe("right");
    expect(f.hands[0]?.gesture).toBeNull();
  });
});
