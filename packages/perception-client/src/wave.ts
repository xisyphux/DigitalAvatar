import type { GesturePayload, Handedness } from "@da/protocol";
import { looksLikeOpenPalm } from "./handShape.js";
import { analyzeOscillation, clamp01, round2, SampleWindow } from "./oscillation.js";
import type { HandObservation } from "./types.js";

export interface WaveOptions {
  windowMs: number;
  /** Tracking gap that resets the window. */
  maxGapMs: number;
  /** Minimum wrist x movement (normalized) between two reversals. */
  minSwing: number;
  minReversals: number;
  /** Minimum overall wrist x range within the window. */
  minAmplitude: number;
  /** Fraction of window samples that must show an open palm. */
  minOpenPalmRatio: number;
  openPalmMinScore: number;
  cooldownMs: number;
}

export const DEFAULT_WAVE_OPTIONS: WaveOptions = {
  windowMs: 1500,
  maxGapMs: 400,
  minSwing: 0.04,
  minReversals: 2,
  minAmplitude: 0.08,
  minOpenPalmRatio: 0.6,
  openPalmMinScore: 0.5,
  cooldownMs: 2500,
};

interface WaveSample {
  t: number;
  v: number;
  open: boolean;
}

export const WAVE_DETECTOR_ID = "wave-v1";

/** Detects a wave: open palm whose wrist oscillates horizontally. Tracks each hand separately. */
export class WaveDetector {
  private readonly options: WaveOptions;
  private readonly windows = new Map<Handedness, SampleWindow<WaveSample>>();
  private lastEmitAt = Number.NEGATIVE_INFINITY;

  constructor(options: Partial<WaveOptions> = {}) {
    this.options = { ...DEFAULT_WAVE_OPTIONS, ...options };
  }

  update(timestampMs: number, hands: readonly HandObservation[]): GesturePayload | null {
    let result: GesturePayload | null = null;
    for (const hand of hands) {
      const wrist = hand.landmarks[0];
      if (wrist === undefined) continue;
      const window = this.windowFor(hand.handedness);
      window.push({ t: timestampMs, v: wrist.x, open: this.isOpen(hand) });
      result ??= this.evaluate(timestampMs, hand.handedness, window);
    }
    return result;
  }

  reset(): void {
    this.windows.clear();
    this.lastEmitAt = Number.NEGATIVE_INFINITY;
  }

  private isOpen(hand: HandObservation): boolean {
    if (hand.gesture?.category === "Open_Palm" && hand.gesture.score >= this.options.openPalmMinScore) {
      return true;
    }
    return looksLikeOpenPalm(hand.landmarks);
  }

  private windowFor(hand: Handedness): SampleWindow<WaveSample> {
    let window = this.windows.get(hand);
    if (window === undefined) {
      window = new SampleWindow<WaveSample>(this.options.windowMs, this.options.maxGapMs);
      this.windows.set(hand, window);
    }
    return window;
  }

  private evaluate(now: number, hand: Handedness, window: SampleWindow<WaveSample>): GesturePayload | null {
    const o = this.options;
    if (now - this.lastEmitAt < o.cooldownMs) return null;
    const samples = window.samples;
    if (samples.length < 4) return null;
    const openRatio = samples.filter((s) => s.open).length / samples.length;
    if (openRatio < o.minOpenPalmRatio) return null;
    const stats = analyzeOscillation(samples, o.minSwing);
    if (stats.reversals < o.minReversals || stats.amplitude < o.minAmplitude || stats.startedAt === null) {
      return null;
    }
    this.lastEmitAt = now;
    window.clear();
    // Heuristic score (not calibrated): more reversals / larger swings / more open-palm frames.
    const confidence = clamp01(
      0.5 +
        0.1 * (stats.reversals - o.minReversals) +
        0.2 * clamp01(stats.amplitude / (2 * o.minAmplitude) - 0.5) +
        0.2 * (openRatio - o.minOpenPalmRatio) / (1 - o.minOpenPalmRatio || 1),
    );
    return {
      gesture: "wave_hand",
      confidence: round2(confidence),
      hand,
      started_at_ms: Math.round(stats.startedAt),
      duration_ms: Math.min(60_000, Math.max(0, Math.round(now - stats.startedAt))),
      detector: WAVE_DETECTOR_ID,
    };
  }
}
