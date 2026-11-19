import { SCHEMA_VERSION, type ClientEvent, type ServerEvent, type ServerEventType, type ServerPayloadOf } from "@da/protocol";
import type { SocketFactory, SocketHandlers, SocketLike } from "../src/lib/controlChannel.js";

export const SESSION_ID = "sess_test01";

export class FakeSocket implements SocketLike {
  readonly sent: string[] = [];
  closed: { code?: number; reason?: string } | null = null;

  constructor(
    readonly url: string,
    readonly handlers: SocketHandlers,
  ) {}

  send(data: string): void {
    if (this.closed) throw new Error("send on closed socket");
    this.sent.push(data);
  }

  close(code?: number, reason?: string): void {
    this.closed = { code, reason };
  }

  get events(): ClientEvent[] {
    return this.sent.map((raw) => JSON.parse(raw) as ClientEvent);
  }

  // ---- server side helpers
  open(): void {
    this.handlers.onOpen();
  }
  deliver(event: ServerEvent | Record<string, unknown>): void {
    this.handlers.onMessage(JSON.stringify(event));
  }
  serverClose(code: number, reason = ""): void {
    this.closed ??= { code, reason };
    this.handlers.onClose(code, reason);
  }
}

export function fakeSocketFactory(): { factory: SocketFactory; sockets: FakeSocket[] } {
  const sockets: FakeSocket[] = [];
  return {
    sockets,
    factory: (url, handlers) => {
      const socket = new FakeSocket(url, handlers);
      sockets.push(socket);
      return socket;
    },
  };
}

let serverEventCounter = 0;

export function serverEvent<T extends ServerEventType>(
  type: T,
  seq: number,
  payload: ServerPayloadOf<T>,
  extra: { ack?: number; event_id?: string } = {},
): ServerEvent {
  return {
    schema_version: SCHEMA_VERSION,
    type,
    event_id: extra.event_id ?? `srv_${++serverEventCounter}`,
    session_id: SESSION_ID,
    seq,
    timestamp_ms: Date.now(),
    source: "orchestrator",
    ...(extra.ack !== undefined ? { ack: extra.ack } : {}),
    payload,
  } as ServerEvent;
}

export const LIMITS = {
  max_events_per_second: 20,
  max_frames_per_minute: 30,
  max_frame_bytes: 524288,
  frame_max_width: 640,
  stale_event_ms: 5000,
};

export function welcome(
  seq: number,
  opts: { resumed?: boolean; lastClientSeq?: number; heartbeatMs?: number; ack?: number } = {},
): ServerEvent {
  return serverEvent(
    "session.welcome",
    seq,
    {
      resumed: opts.resumed ?? false,
      server_seq: seq,
      last_client_seq: opts.lastClientSeq ?? 1,
      heartbeat_interval_ms: opts.heartbeatMs ?? 10_000,
      limits: LIMITS,
      consent: { camera_upload: false, microphone: true, updated_at_ms: Date.now() },
    },
    { ack: opts.ack ?? opts.lastClientSeq ?? 1 },
  );
}

/** Deterministic `random()` sequence. */
export function seededRandom(seed = 42): () => number {
  let s = seed >>> 0;
  return () => {
    s = (s * 1664525 + 1013904223) >>> 0;
    return s / 2 ** 32;
  };
}
