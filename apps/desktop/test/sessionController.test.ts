import { afterEach, describe, expect, it, vi } from "vitest";
import type { PortraitRenderer } from "../src/lib/portraitCrop.js";
import { SessionController } from "../src/lib/sessionController.js";
import { diagnosticsRows } from "../src/lib/status.js";
import { LIMITS } from "./fakes.js";

const settings = { baseUrl: "http://localhost:8100", clientToken: "test-token", rememberToken: false };

function controller() {
  return new SessionController({ appVersion: "test", shell: "web", camera: false });
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => { resolve = done; });
  return { promise, resolve };
}

function microphone(deviceId?: string) {
  const stop = vi.fn();
  const track = Object.assign(new EventTarget(), { readyState: "live", stop, getSettings: () => ({ deviceId }) });
  const stream = { getAudioTracks: () => [track], getTracks: () => [track] } as unknown as MediaStream;
  return { stream, stop };
}

function stubCapture(getUserMedia: () => Promise<MediaStream>) {
  const capture = vi.fn(getUserMedia);
  vi.stubGlobal("navigator", { userAgent: "test", mediaDevices: { getUserMedia: capture } });
  return capture;
}

function stubCreateSession(response: () => Promise<Response>) {
  const fetch = vi.fn((_url: string, _init?: RequestInit) => response());
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

// End startup before WebSocket/WebRTC setup. The tests exercise capture and the session POST.
const refused = () => Response.json({ detail: "fixture" }, { status: 503 });

afterEach(() => vi.unstubAllGlobals());

describe("Webex audio route", () => {
  const meeting = { ...settings, webexAudio: { inputDeviceId: "receive", outputDeviceId: "send" } };
  const input = { kind: "audioinput", deviceId: "receive", label: "BlackHole 2ch", groupId: "rx" };
  const output = { kind: "audiooutput", deviceId: "send", label: "BlackHole 16ch", groupId: "tx" };

  function devices(getUserMedia: () => Promise<MediaStream>, available: typeof input[] = [input, output]) {
    const mediaDevices = Object.assign(new EventTarget(), {
      getUserMedia: vi.fn(getUserMedia), enumerateDevices: vi.fn(async () => available),
    });
    vi.stubGlobal("navigator", { userAgent: "test", mediaDevices });
    return mediaDevices;
  }

  it("opens only the selected digital input and sends the opt-in flag without any device IDs", async () => {
    const session = controller();
    const mic = microphone("receive");
    const available = devices(async () => mic.stream);
    const request = deferred<Response>();
    const fetch = stubCreateSession(() => request.promise);
    const startup = session.start(meeting);
    await vi.waitFor(() => expect(fetch).toHaveBeenCalledOnce());
    expect(available.getUserMedia).toHaveBeenCalledExactlyOnceWith({
      audio: { deviceId: { exact: "receive" }, echoCancellation: false, noiseSuppression: false, autoGainControl: false },
      video: false,
    });
    expect(session.getSnapshot().audioOutputDeviceId).toBe("send");
    expect(JSON.parse(String(fetch.mock.calls[0]?.[1]?.body))).toEqual({
      client: { platform: "web-unknown", app_version: "test" },
      consent: { camera_upload: false, microphone: true },
      presentation_auto_resume: true,
    });
    request.resolve(refused());
    await startup;
    expect(mic.stop).toHaveBeenCalledOnce();
  });

  it("fails before opening a microphone when both endpoints belong to the same device", async () => {
    const session = controller();
    const available = devices(async () => microphone("receive").stream, [input, { ...output, groupId: input.groupId }]);
    const fetch = stubCreateSession(async () => refused());
    await session.start(meeting);
    expect(session.getSnapshot()).toMatchObject({ phase: "error", error: expect.stringContaining("不同的音频设备") });
    expect(available.getUserMedia).not.toHaveBeenCalled();
    expect(fetch).not.toHaveBeenCalled();
  });

  it("stops an input track if the runtime substitutes any other endpoint", async () => {
    const session = controller();
    const mic = microphone("physical-mic");
    devices(async () => mic.stream);
    const fetch = stubCreateSession(async () => refused());
    await session.start(meeting);
    expect(session.getSnapshot()).toMatchObject({ phase: "error", microphoneLive: false });
    expect(mic.stop).toHaveBeenCalledOnce();
    expect(fetch).not.toHaveBeenCalled();
  });

  it("closes the audio path when the selected output is unplugged", async () => {
    const session = controller();
    const mic = microphone("receive");
    const available = devices(async () => mic.stream);
    const request = deferred<Response>();
    const fetch = stubCreateSession(() => request.promise);
    const startup = session.start(meeting);
    await vi.waitFor(() => expect(fetch).toHaveBeenCalledOnce());
    available.enumerateDevices.mockResolvedValueOnce([input]);
    available.dispatchEvent(new Event("devicechange"));
    await vi.waitFor(() => expect(session.getSnapshot().phase).toBe("error"));
    request.resolve(refused());
    await startup;
    expect(mic.stop).toHaveBeenCalledOnce();
    expect(session.getSnapshot().audioOutputDeviceId).toBeNull();
  });
});

describe("microphone consent during startup", () => {
  it("discards a late capture after mute and sends the current consent to the server", async () => {
    const session = controller();
    const pending = deferred<MediaStream>();
    const capture = stubCapture(() => pending.promise);
    const fetch = stubCreateSession(async () => refused());
    const mic = microphone();

    const startup = session.start(settings);
    await vi.waitFor(() => expect(capture).toHaveBeenCalledOnce());
    await session.setConsent({ microphone: false });
    pending.resolve(mic.stream);
    await startup;

    expect(mic.stop).toHaveBeenCalledOnce();
    expect(session.getSnapshot().microphoneLive).toBe(false);
    expect(JSON.parse(String(fetch.mock.calls[0]?.[1]?.body)).consent.microphone).toBe(false);
  });

  it("stops an acquired track immediately when muted while the session POST is pending", async () => {
    const session = controller();
    const mic = microphone();
    stubCapture(async () => mic.stream);
    const pending = deferred<Response>();
    const fetch = stubCreateSession(() => pending.promise);

    const startup = session.start(settings);
    await vi.waitFor(() => expect(fetch).toHaveBeenCalledOnce());
    expect(session.getSnapshot().microphoneLive).toBe(true);
    await session.setConsent({ microphone: false });

    expect(mic.stop).toHaveBeenCalledOnce();
    expect(session.getSnapshot().microphoneLive).toBe(false);
    pending.resolve(refused());
    await startup;
  });

  it("captures the microphone when unmuted while the session POST is pending", async () => {
    const session = controller();
    await session.setConsent({ microphone: false });
    const mic = microphone();
    const capture = stubCapture(async () => mic.stream);
    const pending = deferred<Response>();
    const fetch = stubCreateSession(() => pending.promise);

    const startup = session.start(settings);
    await vi.waitFor(() => expect(fetch).toHaveBeenCalledOnce());
    await session.setConsent({ microphone: true });

    expect(capture).toHaveBeenCalledOnce();
    expect(session.getSnapshot().microphoneLive).toBe(true);
    pending.resolve(refused());
    await startup;
  });

  it("does not reuse an older capture after muting and unmuting", async () => {
    const session = controller();
    const oldCapture = deferred<MediaStream>();
    const newCapture = deferred<MediaStream>();
    const capture = stubCapture(() => newCapture.promise).mockImplementationOnce(() => oldCapture.promise);
    const pending = deferred<Response>();
    stubCreateSession(() => pending.promise);
    const oldMic = microphone();
    const newMic = microphone();

    const startup = session.start(settings);
    await vi.waitFor(() => expect(capture).toHaveBeenCalledOnce());
    await session.setConsent({ microphone: false });
    const unmute = session.setConsent({ microphone: true });
    oldCapture.resolve(oldMic.stream);
    await vi.waitFor(() => expect(oldMic.stop).toHaveBeenCalledOnce());
    expect(session.getSnapshot().microphoneLive).toBe(false);
    newCapture.resolve(newMic.stream);
    await unmute;

    expect(capture).toHaveBeenCalledTimes(2);
    expect(session.getSnapshot().microphoneLive).toBe(true);
    expect(newMic.stop).not.toHaveBeenCalled();
    pending.resolve(refused());
    await startup;
    expect(newMic.stop).toHaveBeenCalledOnce();
  });
});

it("sends a continued conversation's turns as context when the call starts", async () => {
  const session = controller();
  stubCapture(async () => microphone().stream);
  const fetch = stubCreateSession(async () => refused());
  const history = [{ role: "user", text: "我叫小明" }, { role: "assistant", text: "你好，小明" }] as const;

  await session.start(settings, undefined, undefined, undefined, undefined, history);
  await session.start(settings);

  expect(JSON.parse(String(fetch.mock.calls[0]?.[1]?.body)).history).toEqual(history);
  expect(JSON.parse(String(fetch.mock.calls[1]?.[1]?.body))).not.toHaveProperty("history");
});

it("distinguishes capturing, muted, and missing microphone tracks in running diagnostics", () => {
  const state = { ...controller().getSnapshot(), phase: "running" } as const;
  const label = (input: typeof state) => diagnosticsRows(input).find((row) => row.label === "麦克风")?.value;

  expect(label(state)).toBe("未采集到麦克风");
  expect(label({ ...state, consent: { ...state.consent, microphone: false } })).toBe("已关闭");
  expect(label({ ...state, microphoneLive: true })).toBe("正在采集");
});

const validScene = {
  crop: { x: 0, y: 0, width: 1, height: 1 },
  face: { x: 0.25, y: 0, width: 0.5, height: 1 },
  source: { x: 0.167, y: 0, width: 0.666, height: 1 },
};
const paintingScene = {
  ...validScene,
  regions: [{ x: 0.4, y: 0.6, width: 0.2, height: 0.1 }],
};
const wholeScene = { crop: validScene.crop, source: validScene.source };

it.each([
  { description: "explicitly absent", nextOverlay: null, expectedOverlay: null },
  {
    description: "legacy",
    nextOverlay: { crop: validScene.crop, face: validScene.face },
    expectedOverlay: undefined,
  },
  {
    description: "painting ACK is missing",
    renderer: "painting" as const,
    nextOverlay: validScene,
    expectedOverlay: undefined,
  },
  {
    description: "painting ACK confirms no face",
    renderer: "painting" as const,
    nextRenderer: "painting" as const,
    nextOverlay: null,
    expectedOverlay: null,
  },
  {
    description: "older painting ACK has no animation patches",
    renderer: "painting" as const,
    nextRenderer: "painting" as const,
    nextOverlay: validScene,
    expectedOverlay: null,
  },
  {
    description: "whole-scene ACK contains the current full-frame geometry",
    renderer: "whole_scene" as const,
    nextRenderer: "whole_scene" as const,
    nextOverlay: { ...wholeScene, source: { x: 0, y: 0.2, width: 1, height: 0.6 } },
    expectedOverlay: { ...wholeScene, source: { x: 0, y: 0.2, width: 1, height: 0.6 } },
  },
])("pairs scene geometry with the peer before tracks and falls back when $description after reconnect", async ({
  nextOverlay, expectedOverlay, renderer, nextRenderer,
}) => {
  vi.useFakeTimers();
  const session = controller();
  const secondOffer = deferred<Response>();
  const rectanglesAtAnswer: Array<ReturnType<SessionController["getSnapshot"]>["portraitOverlay"]> = [];
  const renderersAtAnswer: Array<PortraitRenderer | undefined> = [];
  const connections: FakePeer[] = [];
  const track = { kind: "video", stop: vi.fn() } as unknown as MediaStreamTrack;
  class FakePeer {
    connectionState = "new";
    iceGatheringState = "complete";
    localDescription = { sdp: "offer-sdp" };
    ontrack?: (event: Pick<RTCTrackEvent, "track">) => void;
    onconnectionstatechange?: () => void;
    constructor() { connections.push(this); }
    addTrack() {}
    createDataChannel() { return { close() {} }; }
    async createOffer() { return this.localDescription; }
    async setLocalDescription() {}
    async setRemoteDescription(answer: RTCSessionDescriptionInit) {
      expect(answer).toEqual({ type: "answer", sdp: "answer-sdp" });
      rectanglesAtAnswer.push(session.getSnapshot().portraitOverlay);
      renderersAtAnswer.push(session.getSnapshot().portraitRenderer);
      this.ontrack?.({ track });
    }
    close() {}
  }
  stubCapture(async () => microphone().stream);
  vi.stubGlobal("RTCPeerConnection", FakePeer);
  vi.stubGlobal("MediaStream", class {
    constructor(private readonly tracks: MediaStreamTrack[] = []) {}
    getTracks() { return this.tracks; }
    addTrack(item: MediaStreamTrack) { this.tracks.push(item); }
  });
  vi.stubGlobal("WebSocket", class { close() {} });
  vi.stubGlobal("createImageBitmap", async () => ({ width: 400, height: 600, close() {} }));
  vi.stubGlobal("document", { createElement: () => ({
    getContext: () => ({ fillRect() {}, drawImage() {} }),
    toBlob: (callback: BlobCallback) => callback(new Blob(["jpeg"], { type: "image/jpeg" })),
    captureStream: () => ({ getVideoTracks: () => [track] }),
  }) });
  const portraitUrl = "/v1/sessions/sess_fixture/avatar/portrait";
  const offerUrl = "/v1/sessions/sess_fixture/avatar/offer";
  const answer = { type: "answer", sdp: "answer-sdp" };
  const offers: string[] = [];
  const firstOverlay = renderer === "whole_scene" ? wholeScene : renderer === "painting" ? paintingScene : validScene;
  // Only a whole-photo answer offers preset motions (Realita); other renderers ignore the field.
  const motions = [{ id: "raise_hand", label: "抬手" }];
  const fetch = vi.fn(async (url: string, init?: RequestInit) => {
    const path = new URL(url).pathname;
    if (path === offerUrl) {
      offers.push(JSON.parse(String(init?.body)).webrtc_id);
      return offers.length === 1
        ? Response.json({ ...answer, portrait_overlay: firstOverlay, portrait_renderer: renderer, avatar_motions: motions })
        : secondOffer.promise;
    }
    if (path === "/v1/sessions") return Response.json({
      session_id: "sess_fixture",
      session_token: "session-token",
      expires_at_ms: 1,
      ws_url: "ws://localhost:8100/v1/ws",
      avatar: {
        kind: "openavatarchat-rtc", offer_url: settings.baseUrl + offerUrl, webrtc_id: "sess_fixture",
        ice_servers: [], send_camera_video: false,
      },
      limits: LIMITS,
    }, { status: 201 });
    return new Response(null, { status: 204 });
  });
  vi.stubGlobal("fetch", fetch);
  try {
    await session.start(settings, new Blob(["source"]), { x: 0.5, y: 0.5, size: 0.5 }, renderer);
    const faceRegion = encodeURIComponent([0.25, 1 / 3, 0.5, 1 / 3].join(","));
    const rendererQuery = renderer ? "&renderer=painting" : "";
    const query = renderer === "whole_scene" ? "?layout=whole_scene" : "?layout=scene" + rendererQuery + "&face_region=" + faceRegion;
    expect(fetch).toHaveBeenCalledWith(settings.baseUrl + portraitUrl + query,
      expect.objectContaining({ method: "PUT" }));
    expect(rectanglesAtAnswer).toEqual([firstOverlay]);
    expect(renderersAtAnswer).toEqual([renderer]);
    expect(session.getSnapshot().remoteStream?.getTracks()).toEqual([track]);
    expect(session.getSnapshot().avatarMotions).toEqual(renderer === "whole_scene" ? motions : []);
    expect(session.requestMotion("dance")).toBe(false);

    connections[0]!.connectionState = "failed";
    connections[0]!.onconnectionstatechange?.();
    await vi.advanceTimersByTimeAsync(1000);
    expect(offers).toEqual(["sess_fixture", expect.stringMatching(/^sess_fixture-[a-z0-9]+$/i)]);
    expect(session.getSnapshot()).toMatchObject({
      remoteStream: null, portraitOverlay: undefined, portraitRenderer: undefined, avatarMotions: [],
    });
    connections[0]!.ontrack?.({ track });
    expect(session.getSnapshot().remoteStream).toBeNull();

    secondOffer.resolve(Response.json({ ...answer, portrait_overlay: nextOverlay, portrait_renderer: nextRenderer }));
    await vi.advanceTimersByTimeAsync(0);
    expect(rectanglesAtAnswer).toEqual([firstOverlay, expectedOverlay]);
    expect(renderersAtAnswer).toEqual([renderer, nextRenderer]);
    expect(session.getSnapshot().remoteStream?.getTracks()).toEqual([track]);
  } finally {
    await session.stop();
    vi.useRealTimers();
  }
  expect(session.getSnapshot()).toMatchObject({ remoteStream: null, portraitOverlay: undefined, portraitRenderer: undefined });
});
