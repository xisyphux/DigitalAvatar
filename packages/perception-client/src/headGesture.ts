import type { GesturePayload } from "@da/protocol";
import { analyzeOscillation, clamp01, round2, SampleWindow } from "./oscillation.js";
import type { HeadPose } from "./types.js";

export interface HeadGestureOptions {
  windowMs: number;
  maxGapMs: number;
  /** Minimum pitch swing (degrees) between reversals for a nod. */
  nodMinSwingDeg: number;
  /** Minimum yaw swing (degrees) between reversals for a head shake. */
  shakeMinSwingDeg: number;
  minReversals: number;
  /** The other axis' range must stay below this fraction of the main axis' range. */
  maxCrossAxisRatio: number;
  cooldownMs: number;
}

export const DEFAULT_HEAD_GESTURE_OPTIONS: HeadGestureOptions = {
  windowMs: 1500,
  maxGapMs: 400,
  nodMinSwingDeg: 6,
  shakeMinSwingDeg: 9,
  minReversals: 2,
  maxCrossAxisRatio: 0.6,
  cooldownMs: 2500,
};

export const NOD_DETECTOR_ID = "nod-v1";
export const HEAD_SHAKE_DETECTOR_ID = "headshake-v1";

interface PoseSample {
  t: number;
  pitch: number;
  yaw: number;
}

function range(values: readonly number[]): number {
  return values.length === 0 ? 0 : Math.max(...values) - Math.min(...values);
}

/** Detects nods (pitch oscillation) and head shakes (yaw oscillation) of the primary face. */
export class HeadGestureDetector {
  private readonly options: HeadGestureOptions;
  private readonly window: SampleWindow<PoseSample>;
  private lastEmitAt = Number.NEGATIVE_INFINITY;

  constructor(options: Partial<HeadGestureOptions> = {}) {
    this.options = { ...DEFAULT_HEAD_GESTURE_OPTIONS, ...options };
    this.window = new SampleWindow<PoseSample>(this.options.windowMs, this.options.maxGapMs);
  }

  update(timestampMs: number, pose: HeadPose | null): GesturePayload | null {
    if (pose === null) return null;
    this.window.push({ t: timestampMs, pitch: pose.pitchDeg, yaw: pose.yawDeg });
    const o = this.options;
    if (timestampMs - this.lastEmitAt < o.cooldownMs) return null;
    const samples = this.window.samples;
    if (samples.length < 4) return null;

    const pitchRange = range(samples.map((s) => s.pitch));
    const yawRange = range(samples.map((s) => s.yaw));
    const candidates = [
      {
        gesture: "nod" as const,
        detector: NOD_DETECTOR_ID,
        swing: o.nodMinSwingDeg,
        main: samples.map((s) => ({ t: s.t, v: s.pitch })),
        cross: yawRange / Math.max(pitchRange, 1e-6),
      },
      {
        gesture: "head_shake" as const,
        detector: HEAD_SHAKE_DETECTOR_ID,
        swing: o.shakeMinSwingDeg,
        main: samples.map((s) => ({ t: s.t, v: s.yaw })),
        cross: pitchRange / Math.max(yawRange, 1e-6),
      },
    ];
    for (const c of candidates) {
      if (c.cross > o.maxCrossAxisRatio) continue;
      const stats = analyzeOscillation(c.main, c.swing);
      if (stats.reversals < o.minReversals || stats.startedAt === null) continue;
      this.lastEmitAt = timestampMs;
      this.window.clear();
      const confidence = clamp01(
        0.55 + 0.1 * (stats.reversals - o.minReversals) + 0.25 * (1 - c.cross / o.maxCrossAxisRatio),
      );
      return {
        gesture: c.gesture,
        confidence: round2(confidence),
        hand: null,
        started_at_ms: Math.round(stats.startedAt),
        duration_ms: Math.min(60_000, Math.max(0, Math.round(timestampMs - stats.startedAt))),
        detector: c.detector,
      };
    }
    return null;
  }

  reset(): void {
    this.window.clear();
    this.lastEmitAt = Number.NEGATIVE_INFINITY;
  }
}

const RAD_TO_DEG = 180 / Math.PI;

/**
 * Euler angles from a 4x4 facial transformation matrix (MediaPipe FaceLandmarker
 * `facialTransformationMatrixes[i].data`). Assumes R = Rz(roll)·Ry(yaw)·Rx(pitch).
 * If the layout is transposed, angles flip sign, which does not affect oscillation detection.
 */
export function headPoseFromMatrix(
  data: ArrayLike<number>,
  layout: "column-major" | "row-major" = "column-major",
): HeadPose | null {
  if (data.length < 16) return null;
  const at = (row: number, col: number): number =>
    (layout === "column-major" ? data[col * 4 + row] : data[row * 4 + col]) ?? 0;
  const r00 = at(0, 0);
  const r10 = at(1, 0);
  const r20 = at(2, 0);
  const r21 = at(2, 1);
  const r22 = at(2, 2);
  // Normalise away uniform scale (the face geometry matrix may include it).
  const scale = Math.hypot(r00, r10, r20) || 1;
  const pitch = Math.atan2(r21, r22);
  const yaw = Math.asin(Math.max(-1, Math.min(1, -r20 / scale)));
  const roll = Math.atan2(r10, r00);
  return { pitchDeg: pitch * RAD_TO_DEG, yawDeg: yaw * RAD_TO_DEG, rollDeg: roll * RAD_TO_DEG };
}
