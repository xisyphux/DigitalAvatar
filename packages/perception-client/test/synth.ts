import type { Handedness } from "@da/protocol";
import type { HandObservation, Landmark, PerceptionFrame, PoseObservation } from "../src/index.js";

export const T0 = 1_730_000_000_000;
export const FRAME_MS = 1000 / 12;

/** 21 hand landmarks with the wrist at (x, y); fingers point up, extended or curled. */
export function handLandmarks(x: number, y: number, open: boolean): Landmark[] {
  const lm: Landmark[] = Array.from({ length: 21 }, () => ({ x, y, z: 0 }));
  const fingers: Array<[number, number, number]> = [
    [6, 8, -0.03],
    [10, 12, -0.01],
    [14, 16, 0.01],
    [18, 20, 0.03],
  ];
  for (const [pip, tip, dx] of fingers) {
    lm[pip] = { x: x + dx, y: y - 0.1, z: 0 };
    lm[tip] = { x: x + dx, y: y - (open ? 0.18 : 0.06), z: 0 };
  }
  return lm;
}

export function hand(
  x: number,
  y: number,
  opts: { open?: boolean; category?: string; score?: number; handedness?: Handedness } = {},
): HandObservation {
  return {
    handedness: opts.handedness ?? "right",
    handednessScore: 0.95,
    landmarks: handLandmarks(x, y, opts.open ?? true),
    gesture: opts.category ? { category: opts.category, score: opts.score ?? 0.9 } : null,
  };
}

/** BlazePose-like landmarks: nose at y=0.3, shoulders at y=0.5, right wrist at `wristY`. */
export function person(wristY: number, visibility = 0.95): PoseObservation {
  const lm: Landmark[] = Array.from({ length: 33 }, () => ({ x: 0.5, y: 0.9, visibility }));
  lm[0] = { x: 0.5, y: 0.3, visibility };
  lm[11] = { x: 0.6, y: 0.5, visibility };
  lm[12] = { x: 0.4, y: 0.5, visibility };
  lm[15] = { x: 0.65, y: 0.8, visibility };
  lm[16] = { x: 0.35, y: wristY, visibility };
  return { landmarks: lm };
}

export function frame(t: number, parts: Partial<Omit<PerceptionFrame, "timestampMs">> = {}): PerceptionFrame {
  return { timestampMs: t, hands: [], faces: [], poses: [], ...parts };
}

/** Timestamps for `durationMs` of video at 12 fps starting at `start`. */
export function ticks(durationMs: number, start = T0, step = FRAME_MS): number[] {
  const out: number[] = [];
  for (let t = 0; t <= durationMs; t += step) out.push(Math.round(start + t));
  return out;
}
