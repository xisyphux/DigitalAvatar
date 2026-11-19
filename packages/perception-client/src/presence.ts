import type { PresencePayload } from "@da/protocol";

export interface PresenceOptions {
  /** A non-zero count must persist this long before reporting (first appearance / count change). */
  appearHoldMs: number;
  /** Zero people must persist this long before reporting absence (detectors drop frames). */
  disappearHoldMs: number;
  maxPeople: number;
}

export const DEFAULT_PRESENCE_OPTIONS: PresenceOptions = {
  appearHoldMs: 500,
  disappearHoldMs: 2000,
  maxPeople: 16,
};

/** Debounced people counter; emits only when the stable count changes. */
export class PresenceDetector {
  private readonly options: PresenceOptions;
  private reported: number | null = null;
  private candidate: number | null = null;
  private candidateSince = 0;

  constructor(options: Partial<PresenceOptions> = {}) {
    this.options = { ...DEFAULT_PRESENCE_OPTIONS, ...options };
  }

  update(timestampMs: number, peopleCount: number): PresencePayload | null {
    const count = Math.max(0, Math.min(this.options.maxPeople, Math.round(peopleCount)));
    if (count === this.reported) {
      this.candidate = null;
      return null;
    }
    if (count !== this.candidate) {
      this.candidate = count;
      this.candidateSince = timestampMs;
    }
    const hold = count === 0 ? this.options.disappearHoldMs : this.options.appearHoldMs;
    if (timestampMs - this.candidateSince < hold) return null;
    this.reported = count;
    this.candidate = null;
    return { present: count > 0, people_count: count };
  }

  reset(): void {
    this.reported = null;
    this.candidate = null;
  }
}
