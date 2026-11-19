import type { PerceptionEmission } from "@da/protocol";

export class TokenBucket {
  private tokens: number;
  private last: number;

  constructor(
    private readonly ratePerSecond: number,
    private readonly burst: number,
    nowMs: number,
  ) {
    this.tokens = burst;
    this.last = nowMs;
  }

  private refill(nowMs: number): void {
    const elapsed = Math.max(0, nowMs - this.last) / 1000;
    this.tokens = Math.min(this.burst, this.tokens + elapsed * this.ratePerSecond);
    this.last = nowMs;
  }

  tryTake(nowMs: number): boolean {
    this.refill(nowMs);
    if (this.tokens < 1) return false;
    this.tokens -= 1;
    return true;
  }

  available(nowMs: number): number {
    this.refill(nowMs);
    return Math.floor(this.tokens);
  }
}

export interface ThrottleOptions {
  /** Share of the session's `max_events_per_second` budget given to perception (rest: control, pings, frames). */
  budgetShare: number;
  burst: number;
  /** Coalesced events older than this are dropped instead of sent late. */
  maxDelayMs: number;
}

export const DEFAULT_THROTTLE_OPTIONS: ThrottleOptions = { budgetShare: 0.5, burst: 8, maxDelayMs: 2000 };

interface Pending {
  emission: PerceptionEmission;
  queuedAtMs: number;
}

/**
 * Client-side rate limiting of perception events so the orchestrator's token bucket
 * (`limits.max_events_per_second`) is never hit.
 *
 * - gestures are momentary: dropped when over budget;
 * - pose state is coalesced per pose (latest state wins), presence is coalesced to the latest value;
 *   coalesced events are released by `drain()` once tokens are available again.
 */
export class PerceptionThrottle {
  private readonly bucket: TokenBucket;
  private readonly pending = new Map<string, Pending>();
  private readonly options: ThrottleOptions;
  dropped = 0;

  constructor(maxEventsPerSecond: number, nowMs: number, options: Partial<ThrottleOptions> = {}) {
    this.options = { ...DEFAULT_THROTTLE_OPTIONS, ...options };
    const rate = Math.max(0.5, maxEventsPerSecond * this.options.budgetShare);
    this.bucket = new TokenBucket(rate, Math.max(1, Math.min(this.options.burst, rate * 2)), nowMs);
  }

  private static keyOf(emission: PerceptionEmission): string | null {
    switch (emission.type) {
      case "perception.pose":
        return `pose:${emission.payload.pose}`;
      case "perception.presence":
        return "presence";
      case "perception.gesture":
        return null;
    }
  }

  get pendingCount(): number {
    return this.pending.size;
  }

  /** Returns the emissions that may be sent now (possibly including previously coalesced ones). */
  offer(emission: PerceptionEmission, nowMs: number): PerceptionEmission[] {
    const out = this.drain(nowMs);
    const key = PerceptionThrottle.keyOf(emission);
    if (key !== null && this.pending.has(key)) {
      this.pending.set(key, { emission, queuedAtMs: nowMs });
      this.dropped += 1;
      return out;
    }
    if (this.bucket.tryTake(nowMs)) {
      out.push(emission);
    } else if (key === null) {
      this.dropped += 1;
    } else {
      this.pending.set(key, { emission, queuedAtMs: nowMs });
    }
    return out;
  }

  /** Releases coalesced emissions while tokens are available; drops ones that waited too long. */
  drain(nowMs: number): PerceptionEmission[] {
    const out: PerceptionEmission[] = [];
    for (const [key, item] of this.pending) {
      if (nowMs - item.queuedAtMs > this.options.maxDelayMs) {
        this.pending.delete(key);
        this.dropped += 1;
        continue;
      }
      if (!this.bucket.tryTake(nowMs)) break;
      this.pending.delete(key);
      out.push(item.emission);
    }
    return out;
  }

  clear(): void {
    this.pending.clear();
  }
}
