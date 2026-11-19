import { describe, expect, it } from "vitest";
import { HeadGestureDetector, headPoseFromMatrix } from "../src/index.js";
import { T0, ticks } from "./synth.js";

function run(pose: (s: number) => { pitch: number; yaw: number }, durationMs = 1400) {
  const detector = new HeadGestureDetector();
  return ticks(durationMs)
    .map((t) => {
      const p = pose((t - T0) / 1000);
      return detector.update(t, { pitchDeg: p.pitch, yawDeg: p.yaw, rollDeg: 0 });
    })
    .filter((e) => e !== null);
}

describe("HeadGestureDetector", () => {
  it("detects a nod from pitch oscillation", () => {
    const events = run((s) => ({ pitch: 10 * Math.sin(2 * Math.PI * 2 * s), yaw: 0.5 * Math.sin(9 * s) }));
    expect(events).toHaveLength(1);
    expect(events[0]).toMatchObject({ gesture: "nod", detector: "nod-v1", hand: null });
  });

  it("detects a head shake from yaw oscillation", () => {
    const events = run((s) => ({ pitch: 1, yaw: 15 * Math.sin(2 * Math.PI * 2 * s) }));
    expect(events).toHaveLength(1);
    expect(events[0]).toMatchObject({ gesture: "head_shake", detector: "headshake-v1" });
  });

  it("rejects diagonal head motion (both axes moving)", () => {
    const events = run((s) => {
      const v = 12 * Math.sin(2 * Math.PI * 2 * s);
      return { pitch: v, yaw: v };
    });
    expect(events).toHaveLength(0);
  });

  it("rejects looking down once and back up", () => {
    const events = run((s) => ({ pitch: s < 0.5 ? -15 * s * 2 : -15 + (s - 0.5) * 30, yaw: 0 }), 1000);
    expect(events).toHaveLength(0);
  });

  it("ignores frames without a face", () => {
    expect(new HeadGestureDetector().update(T0, null)).toBeNull();
  });
});

function rotation(pitchDeg: number, yawDeg: number, rollDeg: number, scale = 1): number[] {
  const [p, y, r] = [pitchDeg, yawDeg, rollDeg].map((d) => (d * Math.PI) / 180) as [number, number, number];
  const rx = [
    [1, 0, 0],
    [0, Math.cos(p), -Math.sin(p)],
    [0, Math.sin(p), Math.cos(p)],
  ];
  const ry = [
    [Math.cos(y), 0, Math.sin(y)],
    [0, 1, 0],
    [-Math.sin(y), 0, Math.cos(y)],
  ];
  const rz = [
    [Math.cos(r), -Math.sin(r), 0],
    [Math.sin(r), Math.cos(r), 0],
    [0, 0, 1],
  ];
  const mul = (a: number[][], b: number[][]) =>
    a.map((row, i) => b[0]!.map((_, j) => row.reduce((acc, _v, k) => acc + a[i]![k]! * b[k]![j]!, 0)));
  const m = mul(mul(rz, ry), rx);
  const data = new Array<number>(16).fill(0);
  for (let row = 0; row < 3; row++) for (let col = 0; col < 3; col++) data[col * 4 + row] = m[row]![col]! * scale;
  data[15] = 1;
  return data;
}

describe("headPoseFromMatrix", () => {
  it("recovers Euler angles from a column-major transform, ignoring uniform scale", () => {
    const pose = headPoseFromMatrix(rotation(12, -20, 5, 1.7));
    expect(pose?.pitchDeg).toBeCloseTo(12, 5);
    expect(pose?.yawDeg).toBeCloseTo(-20, 5);
    expect(pose?.rollDeg).toBeCloseTo(5, 5);
  });

  it("returns null for malformed data", () => {
    expect(headPoseFromMatrix([1, 0, 0])).toBeNull();
  });
});
