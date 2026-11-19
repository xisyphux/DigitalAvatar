export interface Sample {
  t: number;
  v: number;
}

export interface OscillationStats {
  /** Direction changes, each preceded and followed by a movement of at least `minSwing`. */
  reversals: number;
  /** max - min over the analysed samples. */
  amplitude: number;
  /** Timestamp of the extreme where the first qualifying movement started. */
  startedAt: number | null;
}

/**
 * Counts hysteresis-filtered direction reversals in a 1-D signal. Jitter smaller than
 * `minSwing` never produces a reversal, which makes this robust to landmark noise.
 */
export function analyzeOscillation(samples: readonly Sample[], minSwing: number): OscillationStats {
  if (samples.length === 0) {
    return { reversals: 0, amplitude: 0, startedAt: null };
  }
  const first = samples[0] as Sample;
  let lo = first;
  let hi = first;
  let min = first.v;
  let max = first.v;
  let dir: -1 | 0 | 1 = 0;
  let extreme = first.v;
  let reversals = 0;
  let startedAt: number | null = null;

  for (const s of samples) {
    min = Math.min(min, s.v);
    max = Math.max(max, s.v);
    if (dir === 0) {
      if (s.v < lo.v) lo = s;
      if (s.v > hi.v) hi = s;
      if (s.v - lo.v >= minSwing) {
        dir = 1;
        extreme = s.v;
        startedAt = lo.t;
      } else if (hi.v - s.v >= minSwing) {
        dir = -1;
        extreme = s.v;
        startedAt = hi.t;
      }
    } else if (dir === 1) {
      if (s.v > extreme) {
        extreme = s.v;
      } else if (extreme - s.v >= minSwing) {
        dir = -1;
        extreme = s.v;
        reversals++;
      }
    } else if (s.v < extreme) {
      extreme = s.v;
    } else if (s.v - extreme >= minSwing) {
      dir = 1;
      extreme = s.v;
      reversals++;
    }
  }
  return { reversals, amplitude: max - min, startedAt };
}

/** Time-bounded sample buffer that resets on tracking gaps. */
export class SampleWindow<T extends { t: number }> {
  private items: T[] = [];

  constructor(
    private readonly windowMs: number,
    private readonly maxGapMs: number,
  ) {}

  push(item: T): void {
    const last = this.items[this.items.length - 1];
    if (last !== undefined && (item.t - last.t > this.maxGapMs || item.t < last.t)) {
      this.items = [];
    }
    this.items.push(item);
    const cutoff = item.t - this.windowMs;
    while (this.items.length > 0 && (this.items[0] as T).t < cutoff) {
      this.items.shift();
    }
  }

  get samples(): readonly T[] {
    return this.items;
  }

  clear(): void {
    this.items = [];
  }
}

export function clamp01(v: number): number {
  return Math.min(1, Math.max(0, v));
}

export function round2(v: number): number {
  return Math.round(v * 100) / 100;
}
