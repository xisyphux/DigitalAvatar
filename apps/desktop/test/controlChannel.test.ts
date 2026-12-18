import { SCHEMA_VERSION, validateClientEvent, type PerceptionEmission } from "@da/protocol";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { backoffDelay, ControlChannel, controlSocketUrl, DEFAULT_BACKOFF } from "../src/lib/controlChannel.js";
import { fakeSocketFactory, LIMITS, seededRandom, serverEvent, SESSION_ID, welcome, type FakeSocket } from "./fakes.js";

let idCounter = 0;

function setup(overrides: Partial<ConstructorParameters<typeof ControlChannel>[0]> = {}) {
  const { factory, sockets } = fakeSocketFactory();
  const channel = new ControlChannel({
    sessionId: SESSION_ID,
    wsUrl: "ws://orchestrator.test/v1/ws",
    sessionToken: "tok en",
    client: { platform: "test", app_version: "0.1.0" },
    limits: LIMITS,
    createSocket: factory,
    random: seededRandom(),
    newId: () => `evt_${++idCounter}`,
    ...overrides,
  });
  const socket = (i = sockets.length - 1): FakeSocket => {
    const s = sockets[i];
    if (!s) throw new Error(`no socket #${i}`);
    return s;
  };
  return { channel, sockets, socket };
}

const gesture: PerceptionEmission = {
  type: "perception.gesture",
  payload: {
    gesture: "wave_hand",
    confidence: 0.9,
    hand: "right",
    started_at_ms: 0,
    duration_ms: 800,
    detector: "wave-v1",
  },
};

beforeEach(() => {
  vi.useFakeTimers({ now: 1_730_000_000_000 });
  idCounter = 0;
});
afterEach(() => {
  vi.useRealTimers();
});

describe("ControlChannel handshake", () => {
  it("sends a fresh hello first and queues events until the welcome", () => {
    const { channel, socket } = setup();
    channel.connect();
    expect(socket().url).toBe("ws://orchestrator.test/v1/ws?token=tok%20en");
    expect(channel.status).toBe("connecting");

    socket().open();
    channel.send("consent.update", { camera_upload: true, microphone: true });
    expect(socket().events.map((e) => [e.type, e.seq])).toEqual([["session.hello", 1]]);
    expect(socket().events[0]?.payload).toEqual({ client: { platform: "test", app_version: "0.1.0" } });

    socket().deliver(welcome(3, { lastClientSeq: 1 }));
    expect(channel.status).toBe("open");
    expect(channel.lastServerSeq).toBe(3);
    const events = socket().events;
    expect(events.map((e) => [e.type, e.seq])).toEqual([
      ["session.hello", 1],
      ["consent.update", 2],
    ]);
    for (const e of events) {
      const result = validateClientEvent(e);
      expect(result.ok ? [] : result.errors).toEqual([]);
      expect(e).toMatchObject({ session_id: SESSION_ID, source: "desktop-client", schema_version: SCHEMA_VERSION });
    }
  });

  it("prunes the outbox with the piggy-backed ack", () => {
    const { channel, socket } = setup();
    channel.connect();
    socket().open();
    socket().deliver(welcome(1));
    channel.send("consent.update", { camera_upload: false });
    channel.send("control.interrupt", { reason: "user_button" });
    expect(channel.unackedCount).toBe(2);
    socket().deliver(serverEvent("session.ack", 1, {}, { ack: 2 }));
    expect(channel.unackedCount).toBe(1);
    socket().deliver(serverEvent("consent.state", 2, { camera_upload: false, microphone: true, updated_at_ms: 1 }, { ack: 3 }));
    expect(channel.unackedCount).toBe(0);
    expect(channel.consent?.camera_upload).toBe(false);
  });
});

describe("ControlChannel resume", () => {
  function connected() {
    const ctx = setup();
    ctx.channel.connect();
    ctx.socket().open();
    ctx.socket().deliver(welcome(5));
    return ctx;
  }

  it("resumes with the contiguous server seq, keeps client seq and re-sends unacked events", () => {
    const { channel, socket, sockets } = connected();
    socket().deliver(serverEvent("fusion.state", 6, { summary: "a" }, { ack: 1 }));
    socket().deliver(serverEvent("fusion.state", 8, { summary: "c" }, { ack: 1 })); // 7 lost
    expect(channel.lastServerSeq).toBe(6);

    const consent = channel.send("consent.update", { camera_upload: true }); // seq 2
    channel.sendPerception(gesture); // seq 3, perception TTL = stale_event_ms - 500
    const interrupt = channel.send("control.interrupt", { reason: "user_button" }); // seq 4, TTL 3 s
    socket().serverClose(1006);
    expect(channel.status).toBe("reconnecting");

    vi.advanceTimersByTime(4000); // backoff, and the interrupt expires
    expect(sockets).toHaveLength(2);
    socket().open();
    const hello = socket().events[0]!;
    expect(hello).toMatchObject({ type: "session.hello", seq: 5, payload: { resume_from_server_seq: 6 } });

    // Server only got the consent (seq 2) before the drop.
    socket().deliver(welcome(9, { resumed: true, lastClientSeq: 2 }));
    const resent = socket().events.slice(1);
    expect(resent.map((e) => [e.type, e.seq])).toEqual([
      ["perception.gesture", 3],
      ["session.ack", 4],
    ]);
    expect(resent[1]?.event_id).toBe(interrupt?.event_id); // gap filler reuses seq + event_id
    expect(resent.some((e) => e.event_id === consent?.event_id)).toBe(false);

    // Replay (seq 7, 8) arrives after the welcome (seq 9); 8 is a duplicate of what we already saw.
    const seen = vi.fn();
    channel.on("event", seen);
    socket().deliver(serverEvent("fusion.state", 7, { summary: "b" }));
    expect(channel.lastServerSeq).toBe(9);
    expect(seen).toHaveBeenCalledTimes(1);
  });

  it("does not count ephemeral acks/pongs towards the server seq", () => {
    const { channel, socket } = connected();
    socket().deliver(serverEvent("session.ack", 5, {}));
    socket().deliver(serverEvent("session.pong", 5, { client_timestamp_ms: Date.now() - 40, server_timestamp_ms: Date.now() }));
    expect(channel.lastServerSeq).toBe(5);
    expect(channel.lastRttMs).toBe(40);
    expect(channel.clockOffsetMs).toBe(20);
  });

  it("accepts a failed replay (resumed=false) by jumping to the welcome seq", () => {
    const { channel, socket } = connected();
    socket().serverClose(1006);
    vi.advanceTimersByTime(DEFAULT_BACKOFF.maxMs);
    socket().open();
    socket().deliver(welcome(40, { resumed: false, lastClientSeq: 2 }));
    expect(channel.lastServerSeq).toBe(40);
    socket().deliver(serverEvent("fusion.state", 41, { summary: "x" }));
    expect(channel.lastServerSeq).toBe(41);
  });

  it("renumbers queued events when the first connection drops before the welcome", () => {
    const { channel, socket } = setup();
    channel.connect();
    socket().open();
    channel.send("consent.update", { camera_upload: true });
    socket().serverClose(1006);
    vi.advanceTimersByTime(DEFAULT_BACKOFF.maxMs);
    socket().open();
    expect(socket().events.map((e) => [e.type, e.seq])).toEqual([["session.hello", 1]]);
    expect(socket().events[0]?.payload).not.toHaveProperty("resume_from_server_seq");
    socket().deliver(welcome(1));
    expect(socket().events.map((e) => [e.type, e.seq])).toEqual([
      ["session.hello", 1],
      ["consent.update", 2],
    ]);
  });

  it("re-sends an event rejected with RATE_LIMITED", () => {
    const { channel, socket } = connected();
    const sent = channel.send("consent.update", { camera_upload: true })!;
    socket().deliver(
      serverEvent("error", 6, { code: "RATE_LIMITED", message: "event rate exceeded", retryable: true, ref_event_id: sent.event_id }, { ack: 1 }),
    );
    vi.advanceTimersByTime(1600);
    const copies = socket().sent.filter((raw) => raw.includes(sent.event_id));
    expect(copies).toHaveLength(2);
    expect(copies[0]).toBe(copies[1]);
  });
});

describe("ControlChannel lifecycle", () => {
  it("stops after session.closing and does not reconnect", () => {
    const { channel, socket, sockets } = setup();
    const closed = vi.fn();
    channel.on("closed", closed);
    channel.connect();
    socket().open();
    socket().deliver(welcome(1));
    socket().deliver(serverEvent("session.closing", 2, { reason: "expired" }));
    socket().serverClose(4000, "SESSION_CLOSED");
    vi.advanceTimersByTime(60_000);
    expect(sockets).toHaveLength(1);
    expect(channel.status).toBe("closed");
    expect(closed).toHaveBeenCalledWith({ code: 4000, reason: "SESSION_CLOSED", closing: "expired" });
  });

  it.each([4001, 4401, 4404])("treats close code %i as fatal", (code) => {
    const { channel, socket, sockets } = setup();
    channel.connect();
    socket().open();
    socket().serverClose(code);
    vi.advanceTimersByTime(60_000);
    expect(sockets).toHaveLength(1);
    expect(channel.status).toBe("closed");
  });

  it("reconnects after a heartbeat timeout (4408) with growing backoff", () => {
    const { socket, sockets, channel } = setup();
    channel.connect();
    socket().open();
    socket().serverClose(4408);
    vi.advanceTimersByTime(DEFAULT_BACKOFF.initialMs);
    expect(sockets).toHaveLength(2);
    socket().serverClose(1006);
    vi.advanceTimersByTime(DEFAULT_BACKOFF.initialMs / 2);
    expect(sockets).toHaveLength(2); // second delay is in [500, 1000]
    vi.advanceTimersByTime(DEFAULT_BACKOFF.initialMs * 2);
    expect(sockets).toHaveLength(3);
  });

  it("pings on the heartbeat interval and reconnects when the server goes silent", () => {
    const { channel, socket, sockets } = setup();
    channel.connect();
    socket().open();
    socket().deliver(welcome(1, { heartbeatMs: 2000 }));
    vi.advanceTimersByTime(2000);
    expect(socket().events.at(-1)).toMatchObject({ type: "session.ping", seq: 2 });
    socket().deliver(serverEvent("session.pong", 1, { client_timestamp_ms: Date.now(), server_timestamp_ms: Date.now() }));
    vi.advanceTimersByTime(4999);
    expect(sockets).toHaveLength(1);
    vi.advanceTimersByTime(1 + DEFAULT_BACKOFF.initialMs);
    expect(sockets[0]?.closed).not.toBeNull();
    expect(sockets).toHaveLength(2);
  });

  it("close() is final and closes the socket", () => {
    const { channel, socket, sockets } = setup();
    channel.connect();
    socket().open();
    channel.close();
    expect(socket().closed?.code).toBe(1000);
    vi.advanceTimersByTime(60_000);
    expect(sockets).toHaveLength(1);
    expect(channel.send("control.interrupt", { reason: "user_button" })).toBeNull();
  });
});

describe("ControlChannel perception", () => {
  it("drops perception while not connected and rate-limits bursts", () => {
    const { channel, socket } = setup();
    expect(channel.sendPerception(gesture)).toBe(false);
    channel.connect();
    socket().open();
    socket().deliver(welcome(1));
    const accepted = Array.from({ length: 50 }, () => channel.sendPerception(gesture)).filter(Boolean).length;
    expect(accepted).toBeGreaterThan(0);
    expect(accepted).toBeLessThanOrEqual(10);
    const perception = socket().events.filter((e) => e.type === "perception.gesture");
    expect(perception).toHaveLength(accepted);
    expect(perception[0]?.source).toBe("mediapipe-local");
  });
});

describe("helpers", () => {
  it("backoff grows exponentially with jitter and is capped", () => {
    const opts = { initialMs: 500, maxMs: 15_000, maxAttempts: 10 };
    expect(backoffDelay(1, opts, () => 0)).toBe(250);
    expect(backoffDelay(1, opts, () => 0.999999)).toBe(500);
    expect(backoffDelay(3, opts, () => 0.5)).toBe(1500);
    expect(backoffDelay(30, opts, () => 1)).toBe(15_000);
  });

  it("appends the token to URLs that already have a query", () => {
    expect(controlSocketUrl("wss://h/v1/ws?x=1", "a+b")).toBe("wss://h/v1/ws?x=1&token=a%2Bb");
  });
});
