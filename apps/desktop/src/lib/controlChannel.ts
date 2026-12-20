import {
  validateServerEvent,
  type ClientEvent,
  type ClientEventOf,
  type ClientEventType,
  type ClientInfo,
  type ClientPayloadOf,
  type CloseReason,
  type ConsentState,
  type PerceptionEmission,
  type ServerEvent,
  type ServerEventOf,
  type ServerEventType,
  type SessionLimits,
  type SessionWelcome,
} from "@da/protocol";
import { Emitter } from "./emitter.js";
import { EnvelopeFactory } from "./envelope.js";
import { newId as defaultNewId } from "./ids.js";
import { Outbox } from "./outbox.js";
import { PerceptionThrottle } from "./rateLimiter.js";

// ---------------------------------------------------------------------------------------------- transport

export interface SocketHandlers {
  onOpen(): void;
  onMessage(data: string): void;
  onClose(code: number, reason: string): void;
  onError(): void;
}

export interface SocketLike {
  send(data: string): void;
  close(code?: number, reason?: string): void;
}

export type SocketFactory = (url: string, handlers: SocketHandlers) => SocketLike;

export const browserSocketFactory: SocketFactory = (url, handlers) => {
  const ws = new WebSocket(url);
  ws.onopen = () => handlers.onOpen();
  ws.onmessage = (ev: MessageEvent) => {
    if (typeof ev.data === "string") handlers.onMessage(ev.data);
  };
  ws.onclose = (ev: CloseEvent) => handlers.onClose(ev.code, ev.reason);
  ws.onerror = () => handlers.onError();
  return {
    send: (data) => ws.send(data),
    close: (code, reason) => ws.close(code, reason),
  };
};

export interface Timers {
  setTimeout(fn: () => void, ms: number): unknown;
  clearTimeout(handle: unknown): void;
}

const globalTimers: Timers = {
  setTimeout: (fn, ms) => globalThis.setTimeout(fn, ms),
  clearTimeout: (handle) => globalThis.clearTimeout(handle as ReturnType<typeof setTimeout>),
};

// ---------------------------------------------------------------------------------------------- policy

/** Close codes after which reconnecting cannot succeed (see orchestrator ws.py). */
export const FATAL_CLOSE_CODES: ReadonlySet<number> = new Set([
  4000, // session closed (deleted / expired / idle / shutdown)
  4001, // replaced by a newer connection
  4400, // protocol violation (bad hello)
  4401, // auth failed
  4403, // forbidden
  4404, // session not found
]);

export const DEFAULT_LIMITS: SessionLimits = {
  max_events_per_second: 20,
  max_frames_per_minute: 30,
  max_frame_bytes: 512 * 1024,
  frame_max_width: 640,
  stale_event_ms: 5000,
};

export interface BackoffOptions {
  initialMs: number;
  maxMs: number;
  maxAttempts: number;
}

export const DEFAULT_BACKOFF: BackoffOptions = { initialMs: 500, maxMs: 15_000, maxAttempts: 20 };

/** Exponential backoff with "equal jitter": uniformly in [d/2, d], d = min(max, initial * 2^(attempt-1)). */
export function backoffDelay(attempt: number, options: BackoffOptions, random: () => number): number {
  const capped = Math.min(options.maxMs, options.initialMs * 2 ** Math.max(0, attempt - 1));
  return Math.round(capped / 2 + random() * (capped / 2));
}

export function controlSocketUrl(wsUrl: string, sessionToken: string): string {
  const sep = wsUrl.includes("?") ? "&" : "?";
  return `${wsUrl}${sep}token=${encodeURIComponent(sessionToken)}`;
}

// ---------------------------------------------------------------------------------------------- channel

export type ConnectionStatus = "idle" | "connecting" | "open" | "reconnecting" | "closed";

export interface ClosedInfo {
  code: number;
  reason: string;
  /** Set when the server announced the close with `session.closing`. */
  closing: CloseReason | null;
}

export interface ControlChannelEvents {
  status: ConnectionStatus;
  /** Every new (de-duplicated, schema-valid) server event except `session.ack`. */
  event: ServerEvent;
  welcome: { fresh: boolean; resumed: boolean; event: SessionWelcome };
  rtt: { rttMs: number; clockOffsetMs: number };
  closed: ClosedInfo;
  protocolError: string;
}

export interface ControlChannelOptions {
  sessionId: string;
  wsUrl: string;
  sessionToken: string;
  client: ClientInfo;
  /** Limits from `CreateSessionResponse`; replaced by `session.welcome`. */
  limits?: SessionLimits;
  capabilities?: string[];
  createSocket?: SocketFactory;
  timers?: Timers;
  now?: () => number;
  random?: () => number;
  newId?: () => string;
  backoff?: Partial<BackoffOptions>;
  /** Max time from socket creation to `session.welcome`. */
  connectTimeoutMs?: number;
  /** Delay before re-sending an event the server rejected with RATE_LIMITED. */
  rateLimitRetryMs?: number;
}

export interface SendOptions {
  /** How long re-sending after a reconnect still makes sense. */
  ttlMs?: number;
  /** Drop (return null) instead of queueing when the channel is not open. */
  requireOpen?: boolean;
}

const INTERRUPT_TTL_MS = 3000;
const DEFAULT_FRAME_TTL_MS = 1500;
const SEEN_IDS_MAX = 2048;
const SERVER_PENDING_MAX = 4096;

/**
 * Reliable control channel to the orchestrator (`/v1/ws`).
 *
 * - `session.hello` first; later connections resume with `resume_from_server_seq`.
 * - Client seq is monotonic per session and survives reconnects; unacknowledged events are kept
 *   in an {@link Outbox} and re-sent after resume (expired ones as seq gap fillers).
 * - Server events are de-duplicated by `event_id`; the highest contiguous server seq is tracked
 *   (replays arrive *after* the welcome, so a max() would be wrong).
 * - Heartbeat pings per `welcome.heartbeat_interval_ms`, liveness timeout, exponential backoff
 *   with jitter; stops on `session.closing` or fatal close codes.
 * - Perception events are rate-limited client-side per `limits.max_events_per_second`.
 */
export class ControlChannel {
  private readonly emitter = new Emitter<ControlChannelEvents>();
  private readonly factory: EnvelopeFactory;
  private readonly outbox = new Outbox();
  private readonly createSocket: SocketFactory;
  private readonly timers: Timers;
  private readonly now: () => number;
  private readonly random: () => number;
  private readonly backoff: BackoffOptions;

  private socket: SocketLike | null = null;
  private socketGeneration = 0;
  private socketOpen = false;
  private ready = false;
  private everWelcomed = false;
  private helloSeq = 0;
  private helloFresh = true;
  private attempt = 0;
  private stopped = false;
  private closingReason: CloseReason | null = null;
  private _status: ConnectionStatus = "idle";

  private serverContiguous = 0;
  private readonly serverPending = new Set<number>();
  private readonly seenIds = new Set<string>();

  private _limits: SessionLimits;
  private _consent: ConsentState | null = null;
  private heartbeatMs = 10_000;
  private throttle: PerceptionThrottle | null = null;
  private _clockOffsetMs = 0;
  private _lastRttMs: number | null = null;

  private reconnectTimer: unknown = null;
  private connectTimer: unknown = null;
  private heartbeatTimer: unknown = null;
  private livenessTimer: unknown = null;
  private drainTimer: unknown = null;
  private readonly retryTimers = new Set<unknown>();

  constructor(private readonly options: ControlChannelOptions) {
    this.createSocket = options.createSocket ?? browserSocketFactory;
    this.timers = options.timers ?? globalTimers;
    this.now = options.now ?? Date.now;
    this.random = options.random ?? Math.random;
    this.backoff = { ...DEFAULT_BACKOFF, ...options.backoff };
    this._limits = options.limits ?? DEFAULT_LIMITS;
    this.factory = new EnvelopeFactory(options.sessionId, {
      now: this.now,
      newId: options.newId ?? defaultNewId,
    });
  }

  // ------------------------------------------------------------------------------------------ public API

  get status(): ConnectionStatus {
    return this._status;
  }
  get isOpen(): boolean {
    return this.ready;
  }
  get limits(): SessionLimits {
    return this._limits;
  }
  get consent(): ConsentState | null {
    return this._consent;
  }
  /** server_time ≈ local_time + clockOffsetMs (estimated from pongs). */
  get clockOffsetMs(): number {
    return this._clockOffsetMs;
  }
  get lastRttMs(): number | null {
    return this._lastRttMs;
  }
  get lastServerSeq(): number {
    return this.serverContiguous;
  }
  get lastClientSeq(): number {
    return this.factory.lastSeq;
  }
  get unackedCount(): number {
    return this.outbox.size;
  }

  serverNow(): number {
    return this.now() + this._clockOffsetMs;
  }

  on<K extends keyof ControlChannelEvents>(event: K, fn: (value: ControlChannelEvents[K]) => void): () => void {
    return this.emitter.on(event, fn);
  }

  /** Subscribe to one server event type. */
  onEvent<T extends ServerEventType>(type: T, fn: (event: ServerEventOf<T>) => void): () => void {
    return this.emitter.on("event", (event) => {
      if (event.type === type) fn(event as ServerEventOf<T>);
    });
  }

  connect(): void {
    if (this.stopped || this.socket) return;
    this.openSocket();
  }

  /** User-initiated shutdown. Does not delete the session (see `deleteSession`). */
  close(): void {
    if (this.stopped) return;
    this.stopped = true;
    this.clearAllTimers();
    this.dropSocket(1000, "client closing");
    this.throttle?.clear();
    this.setStatus("closed");
  }

  send<T extends ClientEventType>(
    type: T,
    payload: ClientPayloadOf<T>,
    options: SendOptions = {},
  ): ClientEventOf<T> | null {
    if (this.stopped) return null;
    if (options.requireOpen && !this.ready) return null;
    const event = this.factory.build(type, payload, this.serverContiguous);
    const raw = JSON.stringify(event);
    this.outbox.add(event, raw, this.now() + (options.ttlMs ?? this.ttlFor(type)));
    if (this.ready) this.transmit(raw);
    return event;
  }

  /** Sends a perception payload subject to client-side rate limiting. Returns false if dropped/coalesced. */
  sendPerception(emission: PerceptionEmission): boolean {
    if (!this.ready || !this.throttle) return false;
    const now = this.now();
    const sendable = this.throttle.offer(emission, now);
    for (const item of sendable) this.send(item.type, item.payload, { requireOpen: true });
    this.scheduleDrain();
    return sendable.includes(emission);
  }

  // ------------------------------------------------------------------------------------------ connection lifecycle

  private openSocket(): void {
    this.setStatus(this.everWelcomed || this.attempt > 0 ? "reconnecting" : "connecting");
    const generation = ++this.socketGeneration;
    const current = () => generation === this.socketGeneration;
    this.socketOpen = false;
    this.ready = false;
    try {
      this.socket = this.createSocket(controlSocketUrl(this.options.wsUrl, this.options.sessionToken), {
        onOpen: () => current() && this.handleOpen(),
        onMessage: (data) => current() && this.handleMessage(data),
        onClose: (code, reason) => current() && this.handleClose(code, reason),
        onError: () => undefined, // always followed by close
      });
    } catch (err) {
      this.socket = null;
      this.emitter.emit("protocolError", `WebSocket 创建失败：${String(err)}`);
      this.scheduleReconnect();
      return;
    }
    this.connectTimer = this.timers.setTimeout(() => {
      this.connectTimer = null;
      if (current() && !this.ready) this.abortSocket("connect timeout");
    }, this.options.connectTimeoutMs ?? 10_000);
  }

  private handleOpen(): void {
    this.socketOpen = true;
    const resume = this.everWelcomed;
    this.helloFresh = !resume;
    if (!resume) {
      // A fresh hello restarts the server's client seq space: renumber whatever is still worth sending.
      const live = this.outbox.drainLive(this.now());
      this.factory.reset();
      const hello = this.buildHello(null);
      for (const event of live) {
        // TS cannot correlate `type` and `payload` of a union member; the pair comes from a built event.
        const renumbered = this.factory.build(event.type, event.payload as ClientPayloadOf<typeof event.type>);
        this.outbox.add(renumbered as ClientEvent, JSON.stringify(renumbered), this.now() + this.ttlFor(event.type));
      }
      this.transmit(hello);
    } else {
      this.transmit(this.buildHello(this.serverContiguous));
    }
  }

  private buildHello(resumeFrom: number | null): string {
    const hello = this.factory.build("session.hello", {
      client: this.options.client,
      ...(resumeFrom !== null ? { resume_from_server_seq: resumeFrom } : {}),
      ...(this.options.capabilities ? { capabilities: this.options.capabilities } : {}),
    });
    this.helloSeq = hello.seq;
    const raw = JSON.stringify(hello);
    this.outbox.add(hello, raw, 0);
    return raw;
  }

  private handleClose(code: number, reason: string): void {
    this.socket = null;
    this.socketOpen = false;
    this.ready = false;
    this.clearConnectionTimers();
    if (this.stopped) return;
    if (this.closingReason !== null || FATAL_CLOSE_CODES.has(code)) {
      this.stopped = true;
      this.clearAllTimers();
      this.setStatus("closed");
      this.emitter.emit("closed", { code, reason, closing: this.closingReason });
      return;
    }
    this.scheduleReconnect();
  }

  /** Locally detected failure (timeout): drop the socket without waiting for its close event. */
  private abortSocket(reason: string): void {
    this.dropSocket(1000, reason);
    this.clearConnectionTimers();
    this.ready = false;
    if (!this.stopped) this.scheduleReconnect();
  }

  private dropSocket(code: number, reason: string): void {
    const socket = this.socket;
    this.socket = null;
    this.socketOpen = false;
    this.ready = false;
    this.socketGeneration++;
    if (socket) {
      try {
        socket.close(code, reason);
      } catch {
        // already closed
      }
    }
  }

  private scheduleReconnect(): void {
    this.attempt += 1;
    if (this.attempt > this.backoff.maxAttempts) {
      this.stopped = true;
      this.clearAllTimers();
      this.setStatus("closed");
      this.emitter.emit("closed", { code: 0, reason: "重连次数已用尽", closing: null });
      return;
    }
    this.setStatus("reconnecting");
    const delay = backoffDelay(this.attempt, this.backoff, this.random);
    this.reconnectTimer = this.timers.setTimeout(() => {
      this.reconnectTimer = null;
      if (!this.stopped && !this.socket) this.openSocket();
    }, delay);
  }

  // ------------------------------------------------------------------------------------------ inbound

  private handleMessage(data: string): void {
    this.armLiveness();
    let parsed: unknown;
    try {
      parsed = JSON.parse(data);
    } catch {
      this.emitter.emit("protocolError", "收到无法解析的 JSON");
      return;
    }
    const result = validateServerEvent(parsed);
    if (!result.ok) {
      this.emitter.emit("protocolError", `服务器事件不符合协议：${result.errors.slice(0, 3).join("; ")}`);
      return;
    }
    const event = result.value;
    if (event.session_id !== this.options.sessionId) return;
    if (typeof event.ack === "number") this.outbox.ackUpTo(event.ack);
    if (this.seenIds.has(event.event_id)) return;
    this.rememberId(event.event_id);

    switch (event.type) {
      case "session.ack":
        return; // ephemeral, reuses a seq
      case "session.pong":
        this.handlePong(event);
        break;
      case "session.welcome":
        this.handleWelcome(event);
        break;
      default:
        this.trackServerSeq(event.seq);
    }
    switch (event.type) {
      case "consent.state":
        this._consent = event.payload;
        break;
      case "session.closing":
        this.closingReason = event.payload.reason;
        break;
      case "error":
        if (event.payload.code === "RATE_LIMITED" && event.payload.ref_event_id) {
          this.scheduleRetransmit(event.payload.ref_event_id);
        }
        break;
      default:
        break;
    }
    this.emitter.emit("event", event);
  }

  private handleWelcome(event: SessionWelcome): void {
    const { payload } = event;
    const fresh = this.helloFresh;
    if (fresh || !payload.resumed) {
      this.serverContiguous = event.seq;
      this.serverPending.clear();
    } else {
      this.trackServerSeq(event.seq);
    }
    this.everWelcomed = true;
    this.attempt = 0;
    this._limits = payload.limits;
    this._consent = payload.consent;
    this.heartbeatMs = Math.max(1000, payload.heartbeat_interval_ms);
    if (!this.throttle || fresh) this.throttle = new PerceptionThrottle(payload.limits.max_events_per_second, this.now());
    this.clearTimer("connectTimer");
    this.ready = true;
    this.setStatus("open");

    this.outbox.ackUpTo(payload.last_client_seq);
    for (const item of this.outbox.resendPlan(payload.last_client_seq, this.now(), this.helloSeq)) {
      this.transmit(item.raw ?? JSON.stringify(this.factory.gapFiller(item.seq, item.eventId)));
    }
    this.scheduleHeartbeat();
    this.armLiveness();
    this.emitter.emit("welcome", { fresh, resumed: payload.resumed, event });
  }

  private handlePong(event: ServerEventOf<"session.pong">): void {
    const now = this.now();
    const { client_timestamp_ms: sent, server_timestamp_ms: server } = event.payload;
    const rtt = Math.max(0, now - sent);
    this._lastRttMs = rtt;
    this._clockOffsetMs = Math.round(server - (sent + rtt / 2));
    this.emitter.emit("rtt", { rttMs: rtt, clockOffsetMs: this._clockOffsetMs });
  }

  private trackServerSeq(seq: number): void {
    if (seq <= this.serverContiguous) return;
    this.serverPending.add(seq);
    while (this.serverPending.delete(this.serverContiguous + 1)) this.serverContiguous += 1;
    if (this.serverPending.size > SERVER_PENDING_MAX) {
      this.serverContiguous = Math.max(...this.serverPending);
      this.serverPending.clear();
    }
  }

  private rememberId(id: string): void {
    this.seenIds.add(id);
    if (this.seenIds.size > SEEN_IDS_MAX) {
      const oldest = this.seenIds.values().next().value;
      if (oldest !== undefined) this.seenIds.delete(oldest);
    }
  }

  // ------------------------------------------------------------------------------------------ outbound helpers

  private transmit(raw: string): void {
    if (!this.socket || !this.socketOpen) return;
    try {
      this.socket.send(raw);
    } catch {
      // the close handler will trigger a reconnect; the event stays in the outbox
    }
  }

  private ttlFor(type: ClientEventType): number {
    switch (type) {
      case "session.hello":
      case "session.ping":
      case "session.ack":
        return 0;
      case "perception.gesture":
      case "perception.pose":
      case "perception.presence":
      case "avatar.motion":
      case "avatar.playback":
        return Math.max(0, this._limits.stale_event_ms - 500);
      case "vision.frame":
        return DEFAULT_FRAME_TTL_MS;
      case "control.interrupt":
      case "presentation.control":
        return INTERRUPT_TTL_MS;
      case "presentation.file_status":
        return 30_000;
      case "presentation.video_status":
        return 60_000;
      case "presentation.website_content":
        return 13_000;
      case "presentation.website_position":
        return 3_000;
      case "consent.update":
      case "skill.sync":
        return Number.POSITIVE_INFINITY;
    }
  }

  private scheduleRetransmit(eventId: string): void {
    if (!this.outbox.get(eventId)) return;
    const handle = this.timers.setTimeout(
      () => {
        this.retryTimers.delete(handle);
        const entry = this.outbox.get(eventId);
        if (!entry || !this.ready) return; // acked meanwhile, or resume will handle it
        this.outbox.compact(this.now());
        this.transmit(entry.raw ?? JSON.stringify(this.factory.gapFiller(entry.seq, entry.eventId)));
      },
      (this.options.rateLimitRetryMs ?? 1000) * (1 + this.random() * 0.5),
    );
    this.retryTimers.add(handle);
  }

  private scheduleHeartbeat(): void {
    this.clearTimer("heartbeatTimer");
    this.heartbeatTimer = this.timers.setTimeout(() => {
      this.heartbeatTimer = null;
      if (!this.ready) return;
      this.send("session.ping", { nonce: this.factory.lastSeq.toString(36) });
      this.scheduleHeartbeat();
    }, this.heartbeatMs);
  }

  /** The server answers every ping, so silence for 2.5 heartbeats means the connection is dead. */
  private armLiveness(): void {
    if (!this.everWelcomed) return;
    this.clearTimer("livenessTimer");
    const generation = this.socketGeneration;
    this.livenessTimer = this.timers.setTimeout(
      () => {
        this.livenessTimer = null;
        if (generation === this.socketGeneration && this.socket) this.abortSocket("heartbeat timeout");
      },
      Math.round(this.heartbeatMs * 2.5),
    );
  }

  private scheduleDrain(): void {
    if (this.drainTimer !== null || !this.throttle || this.throttle.pendingCount === 0) return;
    this.drainTimer = this.timers.setTimeout(() => {
      this.drainTimer = null;
      if (!this.ready || !this.throttle) return;
      for (const item of this.throttle.drain(this.now())) this.send(item.type, item.payload, { requireOpen: true });
      this.scheduleDrain();
    }, 250);
  }

  // ------------------------------------------------------------------------------------------ timers / status

  private clearTimer(name: "reconnectTimer" | "connectTimer" | "heartbeatTimer" | "livenessTimer" | "drainTimer") {
    const handle = this[name];
    if (handle !== null) this.timers.clearTimeout(handle);
    this[name] = null;
  }

  private clearConnectionTimers(): void {
    this.clearTimer("connectTimer");
    this.clearTimer("heartbeatTimer");
    this.clearTimer("livenessTimer");
    this.clearTimer("drainTimer");
    for (const handle of this.retryTimers) this.timers.clearTimeout(handle);
    this.retryTimers.clear();
  }

  private clearAllTimers(): void {
    this.clearConnectionTimers();
    this.clearTimer("reconnectTimer");
  }

  private setStatus(status: ConnectionStatus): void {
    if (this._status === status) return;
    this._status = status;
    this.emitter.emit("status", status);
  }
}
