import type { PosePayload } from "@da/protocol";
import { clamp01, round2 } from "./oscillation.js";
import type { Landmark, PoseObservation } from "./types.js";

export interface HandRaisedOptions {
  /** Enter when a wrist is at least this far (normalized y) above the nose. */
  enterMarginAboveNose: number;
  /** Exit when the wrist drops below `shoulder.y - exitMarginAboveShoulder`. */
  exitMarginAboveShoulder: number;
  startHoldMs: number;
  endHoldMs: number;
  /** End an active pose when no usable person is tracked for this long. */
  lostTimeoutMs: number;
  minVisibility: number;
}

export const DEFAULT_HAND_RAISED_OPTIONS: HandRaisedOptions = {
  enterMarginAboveNose: 0.02,
  exitMarginAboveShoulder: 0.05,
  startHoldMs: 300,
  endHoldMs: 500,
  lostTimeoutMs: 1000,
  minVisibility: 0.5,
};

const NOSE = 0;
const SHOULDERS = [11, 12] as const;
const WRISTS = [15, 16] as const;

type Level = "raised" | "lowered" | "between" | "unknown";
const LEVEL_RANK: Readonly<Record<Level, number>> = { raised: 3, between: 2, lowered: 1, unknown: 0 };

function visible(lm: Landmark | undefined, min: number): lm is Landmark {
  return lm !== undefined && (lm.visibility ?? 1) >= min;
}

/**
 * Emits `hand_raised` start/end with hysteresis: entering requires a wrist above the nose,
 * leaving requires it to drop back near shoulder height, each sustained for a hold time.
 */
export class HandRaisedDetector {
  private readonly options: HandRaisedOptions;
  private active = false;
  private pendingSince: number | null = null;
  private lastTracked = Number.NEGATIVE_INFINITY;
  private lastConfidence = 0;

  constructor(options: Partial<HandRaisedOptions> = {}) {
    this.options = { ...DEFAULT_HAND_RAISED_OPTIONS, ...options };
  }

  get isActive(): boolean {
    return this.active;
  }

  update(timestampMs: number, poses: readonly PoseObservation[]): PosePayload | null {
    const { level, confidence } = this.classify(poses);
    if (level !== "unknown") {
      this.lastTracked = timestampMs;
      this.lastConfidence = confidence;
    }

    if (!this.active) {
      if (level !== "raised") {
        this.pendingSince = null;
        return null;
      }
      this.pendingSince ??= timestampMs;
      if (timestampMs - this.pendingSince < this.options.startHoldMs) return null;
      this.active = true;
      this.pendingSince = null;
      return { pose: "hand_raised", state: "start", confidence: round2(confidence) };
    }

    if (level === "unknown") {
      if (timestampMs - this.lastTracked < this.options.lostTimeoutMs) return null;
      return this.end(this.lastConfidence);
    }
    if (level !== "lowered") {
      this.pendingSince = null;
      return null;
    }
    this.pendingSince ??= timestampMs;
    if (timestampMs - this.pendingSince < this.options.endHoldMs) return null;
    return this.end(confidence);
  }

  reset(): void {
    this.active = false;
    this.pendingSince = null;
    this.lastTracked = Number.NEGATIVE_INFINITY;
  }

  private end(confidence: number): PosePayload {
    this.active = false;
    this.pendingSince = null;
    return { pose: "hand_raised", state: "end", confidence: round2(confidence) };
  }

  private classify(poses: readonly PoseObservation[]): { level: Level; confidence: number } {
    const o = this.options;
    const lm = poses[0]?.landmarks;
    if (lm === undefined) return { level: "unknown", confidence: 0 };
    const nose = lm[NOSE];
    const shoulders = SHOULDERS.map((i) => lm[i]).filter((s): s is Landmark => visible(s, o.minVisibility));
    if (shoulders.length === 0) return { level: "unknown", confidence: 0 };
    const shoulderY = Math.min(...shoulders.map((s) => s.y));
    const noseY = visible(nose, o.minVisibility) ? nose.y : null;
    const enterLine = noseY !== null ? noseY - o.enterMarginAboveNose : shoulderY - 0.15;
    const exitLine = shoulderY - o.exitMarginAboveShoulder;

    let best: { level: Level; confidence: number } = { level: "unknown", confidence: 0 };
    for (const index of WRISTS) {
      const wrist = lm[index];
      if (!visible(wrist, o.minVisibility)) continue;
      const confidence = clamp01(Math.min(wrist.visibility ?? 1, ...shoulders.map((s) => s.visibility ?? 1)));
      const level: Level = wrist.y <= enterLine ? "raised" : wrist.y >= exitLine ? "lowered" : "between";
      if (LEVEL_RANK[level] > LEVEL_RANK[best.level]) best = { level, confidence };
    }
    if (best.level === "unknown") {
      // Wrists out of frame/occluded while the person is visible: treat as lowered.
      return { level: "lowered", confidence: clamp01(Math.min(...shoulders.map((s) => s.visibility ?? 1))) };
    }
    return best;
  }
}
