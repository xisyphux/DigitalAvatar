import {
  SCHEMA_VERSION,
  type ClientEventOf,
  type ClientEventType,
  type ClientPayloadOf,
  type EventSource,
  type SessionAck,
} from "@da/protocol";

export interface EnvelopeOptions {
  now: () => number;
  newId: () => string;
}

/** Perception events originate from the local MediaPipe pipeline; everything else from the app itself. */
export function sourceFor(type: ClientEventType): EventSource {
  return type.startsWith("perception.") ? "mediapipe-local" : "desktop-client";
}

/**
 * Builds client event envelopes with a per-session monotonically increasing `seq`.
 * The counter survives reconnects; it is only reset when a *fresh* `session.hello`
 * (without `resume_from_server_seq`) restarts the server's client sequence space.
 */
export class EnvelopeFactory {
  private seq = 0;

  constructor(
    readonly sessionId: string,
    private readonly options: EnvelopeOptions,
  ) {}

  get lastSeq(): number {
    return this.seq;
  }

  reset(): void {
    this.seq = 0;
  }

  build<T extends ClientEventType>(type: T, payload: ClientPayloadOf<T>, ack?: number | null): ClientEventOf<T> {
    this.seq += 1;
    const event = {
      schema_version: SCHEMA_VERSION,
      type,
      event_id: this.options.newId(),
      session_id: this.sessionId,
      seq: this.seq,
      timestamp_ms: Math.round(this.options.now()),
      source: sourceFor(type),
      ...(ack != null && ack > 0 ? { ack } : {}),
      payload,
    };
    // Structurally `Event<T, ClientPayloadOf<T>>`; TS cannot prove that equals `Extract<ClientEvent, {type: T}>` for generic T.
    return event as unknown as ClientEventOf<T>;
  }

  /**
   * A `session.ack` that occupies the seq (and event_id) of an event that is no longer worth
   * delivering, so the server's contiguous client seq can advance past it.
   */
  gapFiller(seq: number, eventId: string): SessionAck {
    return {
      schema_version: SCHEMA_VERSION,
      type: "session.ack",
      event_id: eventId,
      session_id: this.sessionId,
      seq,
      timestamp_ms: Math.round(this.options.now()),
      source: "desktop-client",
      payload: {},
    };
  }
}
