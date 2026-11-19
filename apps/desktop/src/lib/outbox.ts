import type { ClientEvent } from "@da/protocol";

export interface OutboxEntry {
  seq: number;
  eventId: string;
  type: ClientEvent["type"];
  /** Serialized event; dropped (null) once expired to free memory (frames can be large). */
  raw: string | null;
  /** Wall-clock time after which re-sending the original is pointless. */
  expiresAtMs: number;
  /** Kept so that events can be re-numbered after a fresh hello. */
  event: ClientEvent | null;
}

export type ResendItem = { seq: number; eventId: string; raw: string } | { seq: number; eventId: string; raw: null };

/**
 * Unacknowledged client events, ordered by seq.
 *
 * The orchestrator tracks the highest *contiguous* client seq (`ack` on every server event and
 * `last_client_seq` in `session.welcome`). Anything above it that was lost with a dropped
 * connection is re-sent after resume; expired entries become gap fillers so the contiguous seq
 * keeps advancing.
 */
export class Outbox {
  private items: OutboxEntry[] = [];

  constructor(private readonly maxLive = 256) {}

  get size(): number {
    return this.items.length;
  }

  add(event: ClientEvent, raw: string, expiresAtMs: number): void {
    const last = this.items[this.items.length - 1];
    if (last && last.seq >= event.seq) throw new Error(`outbox seq must increase (${last.seq} -> ${event.seq})`);
    this.items.push({ seq: event.seq, eventId: event.event_id, type: event.type, raw, expiresAtMs, event });
    // Never drop entries (that would leave a permanent seq gap); shed the oldest payloads instead.
    let excess = this.items.filter((item) => item.raw !== null).length - this.maxLive;
    for (const item of this.items) {
      if (excess <= 0) break;
      if (item.raw === null) continue;
      item.raw = null;
      item.event = null;
      item.expiresAtMs = 0;
      excess -= 1;
    }
  }

  /** Removes everything with seq <= `seq`. */
  ackUpTo(seq: number): void {
    if (!this.items.length || this.items[0]!.seq > seq) return;
    this.items = this.items.filter((item) => item.seq > seq);
  }

  /** Drops payloads of expired entries (keeps their seq/event_id for gap filling). */
  compact(nowMs: number): void {
    for (const item of this.items) {
      if (item.raw !== null && item.expiresAtMs <= nowMs) {
        item.raw = null;
        item.event = null;
      }
    }
  }

  get(eventId: string): OutboxEntry | undefined {
    return this.items.find((item) => item.eventId === eventId);
  }

  /**
   * Entries to transmit after a resume: seq > `afterSeq`, excluding `skipSeq` (the hello that was
   * just sent). Expired entries are returned with `raw: null` and must be replaced by gap fillers.
   */
  resendPlan(afterSeq: number, nowMs: number, skipSeq?: number): ResendItem[] {
    this.compact(nowMs);
    return this.items
      .filter((item) => item.seq > afterSeq && item.seq !== skipSeq)
      .map((item) => ({ seq: item.seq, eventId: item.eventId, raw: item.raw }) as ResendItem);
  }

  /** Removes and returns the still-valid events (used before a fresh hello re-numbers them). */
  drainLive(nowMs: number): ClientEvent[] {
    this.compact(nowMs);
    const live = this.items.flatMap((item) => (item.event ? [item.event] : []));
    this.items = [];
    return live;
  }

  clear(): void {
    this.items = [];
  }
}
