import type { Gesture, GesturePayload, Handedness } from "@da/protocol";
import { clamp01, round2 } from "./oscillation.js";
import type { HandObservation } from "./types.js";

/** MediaPipe GestureRecognizer canned categories → protocol gesture enum. */
export const MEDIAPIPE_GESTURE_MAP: Readonly<Record<string, Gesture>> = {
  Thumb_Up: "thumbs_up",
  Thumb_Down: "thumbs_down",
  Open_Palm: "open_palm",
  Victory: "victory",
  Pointing_Up: "pointing_up",
  Closed_Fist: "closed_fist",
  ILoveYou: "i_love_you",
};

export interface StaticGestureOptions {
  minConfidence: number;
  /** The gesture must be held this long before it is reported (once per hold). */
  minHoldMs: number;
  /** Short recognition dropouts inside a hold are tolerated. */
  maxDropoutMs: number;
  /** Per-gesture quiet period after a report. */
  cooldownMs: number;
  /** Max wrist travel (normalized) during the hold; suppresses e.g. Open_Palm while waving. */
  maxWristTravel: number;
}

export const DEFAULT_STATIC_GESTURE_OPTIONS: StaticGestureOptions = {
  minConfidence: 0.6,
  minHoldMs: 400,
  maxDropoutMs: 250,
  cooldownMs: 3000,
  maxWristTravel: 0.08,
};

export const STATIC_GESTURE_DETECTOR_ID = "static-gesture-v1";

interface Hold {
  gesture: Gesture;
  since: number;
  lastSeen: number;
  scoreSum: number;
  frames: number;
  minX: number;
  maxX: number;
  minY: number;
  maxY: number;
  reported: boolean;
}

/** Debounces per-frame MediaPipe gesture categories into one event per sustained, still hold. */
export class StaticGestureDebouncer {
  private readonly options: StaticGestureOptions;
  private readonly holds = new Map<Handedness, Hold>();
  private readonly lastReported = new Map<Gesture, number>();

  constructor(options: Partial<StaticGestureOptions> = {}) {
    this.options = { ...DEFAULT_STATIC_GESTURE_OPTIONS, ...options };
  }

  update(timestampMs: number, hands: readonly HandObservation[]): GesturePayload[] {
    const out: GesturePayload[] = [];
    const seen = new Set<Handedness>();
    for (const hand of hands) {
      seen.add(hand.handedness);
      const payload = this.updateHand(timestampMs, hand);
      if (payload !== null) out.push(payload);
    }
    for (const [handedness, hold] of this.holds) {
      if (!seen.has(handedness) && timestampMs - hold.lastSeen > this.options.maxDropoutMs) {
        this.holds.delete(handedness);
      }
    }
    return out;
  }

  reset(): void {
    this.holds.clear();
    this.lastReported.clear();
  }

  private updateHand(now: number, hand: HandObservation): GesturePayload | null {
    const o = this.options;
    const mapped = hand.gesture ? MEDIAPIPE_GESTURE_MAP[hand.gesture.category] : undefined;
    const score = hand.gesture?.score ?? 0;
    let hold = this.holds.get(hand.handedness);

    if (mapped === undefined || score < o.minConfidence) {
      if (hold !== undefined && now - hold.lastSeen > o.maxDropoutMs) {
        this.holds.delete(hand.handedness);
      }
      return null;
    }

    const wrist = hand.landmarks[0];
    if (hold === undefined || hold.gesture !== mapped || now - hold.lastSeen > o.maxDropoutMs) {
      hold = {
        gesture: mapped,
        since: now,
        lastSeen: now,
        scoreSum: 0,
        frames: 0,
        minX: wrist?.x ?? 0,
        maxX: wrist?.x ?? 0,
        minY: wrist?.y ?? 0,
        maxY: wrist?.y ?? 0,
        reported: false,
      };
      this.holds.set(hand.handedness, hold);
    }
    hold.lastSeen = now;
    hold.scoreSum += score;
    hold.frames += 1;
    if (wrist !== undefined) {
      hold.minX = Math.min(hold.minX, wrist.x);
      hold.maxX = Math.max(hold.maxX, wrist.x);
      hold.minY = Math.min(hold.minY, wrist.y);
      hold.maxY = Math.max(hold.maxY, wrist.y);
    }

    if (hold.reported || now - hold.since < o.minHoldMs) return null;
    const travel = Math.max(hold.maxX - hold.minX, hold.maxY - hold.minY);
    if (travel > o.maxWristTravel) return null;
    const last = this.lastReported.get(mapped);
    if (last !== undefined && now - last < o.cooldownMs) return null;

    hold.reported = true;
    this.lastReported.set(mapped, now);
    return {
      gesture: mapped,
      confidence: round2(clamp01(hold.scoreSum / hold.frames)),
      hand: hand.handedness,
      started_at_ms: Math.round(hold.since),
      duration_ms: Math.min(60_000, Math.round(now - hold.since)),
      detector: STATIC_GESTURE_DETECTOR_ID,
    };
  }
}
