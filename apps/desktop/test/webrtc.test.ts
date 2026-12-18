import { describe, expect, it, vi } from "vitest";
import {
  createSession,
  deleteSession,
  detectPlatform,
  previewVoice,
  setSessionPortrait,
  ApiError,
  type FetchLike,
} from "../src/lib/api.js";
import { voiceParams } from "../src/lib/voices.js";
import { latencyReducer, EMPTY_LATENCY } from "../src/lib/latency.js";
import {
  loadSettings,
  localTokenStore,
  normalizeBaseUrl,
  saveSettings,
  vaultTokenStore,
  type KeyValueStore,
} from "../src/lib/settings.js";
import { AvatarSignalingError, makeWebrtcId, parseOfferAnswer, postOffer, toRtcIceServers } from "../src/lib/webrtc.js";
import { LIMITS, seededRandom } from "./fakes.js";

const json = (status: number, body: unknown) =>
  new Response(body === undefined ? null : JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

describe("webrtc helpers", () => {
  it("uses the plain id first and a short alnum suffix for reconnects", () => {
    const random = seededRandom(7);
    expect(makeWebrtcId("sess_abc", 0, random)).toBe("sess_abc");
    const ids = [1, 2, 3].map((n) => makeWebrtcId("sess_abc", n, random));
    for (const id of ids) expect(id).toMatch(/^sess_abc-[A-Za-z0-9]{1,16}$/);
    expect(new Set(ids).size).toBe(3);
  });

  it("maps ICE servers without null credentials", () => {
    expect(toRtcIceServers([{ urls: ["stun:s"] }, { urls: ["turn:t"], username: "u", credential: "c" }])).toEqual([
      { urls: ["stun:s"] },
      { urls: ["turn:t"], username: "u", credential: "c" },
    ]);
  });

  it("parses answers and the different error shapes", () => {
    expect(parseOfferAnswer(200, JSON.stringify({ sdp: "v=0", type: "answer" }))).toEqual({ type: "answer", sdp: "v=0" });
    expect(() => parseOfferAnswer(403, JSON.stringify({ detail: "WEBRTC_ID_NOT_ALLOWED" }))).toThrow(/WEBRTC_ID_NOT_ALLOWED/);
    expect(() => parseOfferAnswer(200, JSON.stringify({ status: "failed", meta: { error: "concurrency_limit_reached" } })))
      .toThrow(/concurrency_limit_reached/);
    expect(() => parseOfferAnswer(200, "{}")).toThrow(AvatarSignalingError);
    expect(() => parseOfferAnswer(502, "<html>bad gateway</html>")).toThrow(/502/);
  });

  it("passes on the whole-photo motion presets and drops malformed ones", () => {
    const full = { x: 0, y: 0, width: 1, height: 1 };
    const onPortrait = vi.fn();
    parseOfferAnswer(200, JSON.stringify({
      sdp: "v=0", type: "answer", portrait_renderer: "whole_scene", portrait_overlay: { crop: full, source: full },
      avatar_motions: [
        { id: "raise_hand", label: "抬手" }, { id: "Bad Id", label: "x" }, { id: "blink", label: "" },
        { id: "raise_hand", label: "重复" }, { id: "blink", label: "眨眼" },
      ],
    }), onPortrait);
    expect(onPortrait).toHaveBeenCalledWith(expect.objectContaining({
      renderer: "whole_scene",
      motions: [{ id: "raise_hand", label: "抬手" }, { id: "blink", label: "眨眼" }],
    }));
  });

  it("posts a non-trickle offer with the session token", async () => {
    const fetchImpl = vi.fn(async (_url: string, _init?: RequestInit) => json(200, { sdp: "answer-sdp", type: "answer" }));
    await expect(postOffer("http://o/v1/avatar/offer", "stok", { sdp: "offer-sdp", webrtcId: "sess-x1" }, fetchImpl))
      .resolves.toEqual({ type: "answer", sdp: "answer-sdp" });
    const [url, init] = fetchImpl.mock.calls[0]!;
    expect(url).toBe("http://o/v1/avatar/offer");
    expect((init?.headers as Record<string, string>).Authorization).toBe("Bearer stok");
    expect(JSON.parse(String(init?.body))).toEqual({ type: "offer", sdp: "offer-sdp", webrtc_id: "sess-x1" });
  });

  it("reads optional portrait metadata separately from the SDP answer", async () => {
    const portraitOverlay = {
      crop: { x: 0, y: 0, width: 1, height: 1 },
      face: { x: 0.25, y: 0.25, width: 0.5, height: 0.5 },
      source: { x: 0.2, y: 0, width: 0.6, height: 1 },
    };
    const receive = vi.fn();
    const description = { type: "answer", sdp: "answer-sdp" };
    const fetchImpl = vi.fn(async () => json(200, { ...description, portrait_overlay: portraitOverlay, portrait_renderer: "painting" }));
    await expect(postOffer("http://o/v1/avatar/offer", "stok", { sdp: "offer-sdp", webrtcId: "sess-x1" }, fetchImpl, receive))
      .resolves.toEqual(description);
    expect(receive).toHaveBeenNthCalledWith(1, { overlay: portraitOverlay, renderer: "painting" });

    parseOfferAnswer(200, JSON.stringify({ ...description, portrait_overlay: null }), receive);
    expect(receive).toHaveBeenNthCalledWith(2, { overlay: null, renderer: undefined });
    parseOfferAnswer(200, JSON.stringify({ ...description, portrait_renderer: "unknown" }), receive);
    expect(receive).toHaveBeenNthCalledWith(3, { overlay: undefined, renderer: undefined });
  });
});

describe("REST api", () => {
  const response = {
    session_id: "sess_1",
    session_token: "st",
    expires_at_ms: 1,
    ws_url: "ws://o/v1/ws",
    avatar: { kind: "openavatarchat-rtc", offer_url: "http://o/v1/avatar/offer", webrtc_id: "sess_1", ice_servers: [], send_camera_video: false },
    limits: LIMITS,
  };

  it("creates a session with the client token and validates the response", async () => {
    const fetchImpl = vi.fn(async (_url: string, _init?: RequestInit) => json(201, response));
    const res = await createSession("http://o", "ct", { platform: "web-linux", appVersion: "0.1.0", consent: { camera_upload: false, microphone: true } }, fetchImpl);
    expect(res.session_token).toBe("st");
    const [url, init] = fetchImpl.mock.calls[0]!;
    expect(url).toBe("http://o/v1/sessions");
    expect((init?.headers as Record<string, string>).Authorization).toBe("Bearer ct");
    expect(JSON.parse(String(init?.body))).toEqual({
      client: { platform: "web-linux", app_version: "0.1.0" },
      consent: { camera_upload: false, microphone: true },
    });
  });

  it("surfaces orchestrator errors and invalid payloads", async () => {
    const limited = vi.fn(async () => json(429, { detail: "SESSION_LIMIT" }));
    await expect(createSession("http://o", "ct", { platform: "p", appVersion: "v", consent: { camera_upload: false } }, limited))
      .rejects.toMatchObject({ status: 429, code: "SESSION_LIMIT" });
    const bogus = vi.fn(async () => json(201, { session_id: "x" }));
    await expect(createSession("http://o", "ct", { platform: "p", appVersion: "v", consent: { camera_upload: false } }, bogus))
      .rejects.toBeInstanceOf(ApiError);
  });

  it("deletes with the session token and tolerates 404", async () => {
    const fetchImpl = vi.fn(async (_url: string, _init?: RequestInit) => new Response(null, { status: 404 }));
    await deleteSession("http://o", "sess_1", "st", fetchImpl);
    expect(fetchImpl.mock.calls[0]![1]?.method).toBe("DELETE");
    const failing = vi.fn(async () => json(401, { detail: "TOKEN_INVALID" }));
    await expect(deleteSession("http://o", "sess_1", "st", failing)).rejects.toMatchObject({ status: 401 });
  });

  it("uploads only a supplied portrait with the scoped session token", async () => {
    const fetchImpl = vi.fn(async (_url: string, _init?: RequestInit) => new Response(null, { status: 204 }));
    const portrait = new Blob(["jpeg"], { type: "image/jpeg" });
    await setSessionPortrait("http://o", "sess_1", "st", portrait, fetchImpl);
    expect(fetchImpl).toHaveBeenCalledWith("http://o/v1/sessions/sess_1/avatar/portrait", expect.objectContaining({
      method: "PUT",
      headers: { Authorization: "Bearer st", "Content-Type": "image/jpeg" },
      body: portrait,
    }));
    const outdated = vi.fn(async () => json(404, { detail: "Not Found" }));
    await expect(setSessionPortrait("http://o", "sess_1", "st", portrait, outdated)).rejects.toThrow(/升级服务端/);
  });

  it("preserves legacy framing and opts into a full scene with an optional face region", async () => {
    const fetchImpl = vi.fn(async (_url: string, _init?: RequestInit) => new Response(null, { status: 204 }));
    const portrait = new Blob(["jpeg"], { type: "image/jpeg" });
    await setSessionPortrait("http://o", "sess_1", "st", portrait, fetchImpl, { framing: "manual" });
    await setSessionPortrait("http://o", "sess_1", "st", portrait, fetchImpl, { layout: "overlay" });
    await setSessionPortrait("http://o", "sess_1", "st", portrait, fetchImpl, { layout: "overlay", framing: "manual" });
    await setSessionPortrait("http://o", "sess_1", "st", portrait, fetchImpl, { layout: "scene" });
    await setSessionPortrait("http://o", "sess_1", "st", portrait, fetchImpl, {
      layout: "scene", renderer: "painting", faceRegion: { x: 0.25, y: 0.125, width: 0.5, height: 0.75 },
    });
    expect(fetchImpl.mock.calls.map(([url]) => url)).toEqual([
      "http://o/v1/sessions/sess_1/avatar/portrait?framing=manual",
      "http://o/v1/sessions/sess_1/avatar/portrait?layout=overlay",
      "http://o/v1/sessions/sess_1/avatar/portrait?layout=overlay&framing=manual",
      "http://o/v1/sessions/sess_1/avatar/portrait?layout=scene",
      "http://o/v1/sessions/sess_1/avatar/portrait?layout=scene&renderer=painting&face_region=0.25%2C0.125%2C0.5%2C0.75",
    ]);
  });

  it("allows an older server to use the full portrait when its layout enum rejects scene", async () => {
    const fetchImpl = vi.fn<FetchLike>()
      .mockResolvedValueOnce(json(422, { detail: [{
        loc: ["query", "layout"], type: "literal_error", input: "scene", msg: "Input should be 'full' or 'overlay'",
      }] }))
      .mockResolvedValueOnce(new Response(null, { status: 204 }));
    const portrait = new Blob(["jpeg"], { type: "image/jpeg" });
    const url = "http://o/v1/sessions/sess_1/avatar/portrait";
    await setSessionPortrait("http://o", "sess_1", "st", portrait, fetchImpl, {
      layout: "scene", renderer: "painting", faceRegion: { x: 0.25, y: 0.125, width: 0.5, height: 0.75 },
    });
    expect(fetchImpl).toHaveBeenNthCalledWith(1, url + "?layout=scene&renderer=painting&face_region=0.25%2C0.125%2C0.5%2C0.75",
      expect.objectContaining({ body: portrait }));
    expect(fetchImpl).toHaveBeenNthCalledWith(2, url, expect.objectContaining({ method: "PUT", body: portrait }));

    fetchImpl.mockReset().mockResolvedValueOnce(json(422, { detail: "INVALID_PORTRAIT_FACE_REGION" }));
    await expect(setSessionPortrait("http://o", "sess_1", "st", portrait, fetchImpl, { layout: "scene" }))
      .rejects.toMatchObject({ status: 422, code: "INVALID_PORTRAIT_FACE_REGION" });
    expect(fetchImpl).toHaveBeenCalledOnce();
  });

  it("requests only whole-scene layout and surfaces unsupported servers without changing framing", async () => {
    const fetchImpl = vi.fn<FetchLike>().mockResolvedValueOnce(new Response(null, { status: 204 }));
    const portrait = new Blob(["jpeg"], { type: "image/jpeg" });
    await setSessionPortrait("http://o", "sess_1", "st", portrait, fetchImpl, { layout: "whole_scene" });
    expect(fetchImpl).toHaveBeenCalledExactlyOnceWith(
      "http://o/v1/sessions/sess_1/avatar/portrait?layout=whole_scene",
      expect.objectContaining({ method: "PUT", body: portrait }),
    );
    fetchImpl.mockReset().mockResolvedValueOnce(json(422, { detail: [{
      loc: ["query", "layout"], type: "literal_error", input: "whole_scene",
    }] }));
    await expect(setSessionPortrait("http://o", "sess_1", "st", portrait, fetchImpl, { layout: "whole_scene" }))
      .rejects.toMatchObject({ code: "WHOLE_SCENE_UNAVAILABLE" });
    expect(fetchImpl).toHaveBeenCalledOnce();
  });

  it("sends the photo's voice settings with the portrait upload", async () => {
    const fetchImpl = vi.fn<FetchLike>().mockResolvedValue(new Response(null, { status: 204 }));
    const portrait = new Blob(["jpeg"], { type: "image/jpeg" });
    await setSessionPortrait("http://o", "sess_1", "st", portrait, fetchImpl, {
      layout: "whole_scene", voice: voiceParams({ voice: "zh-CN-YunxiNeural", rate: 20, pitch: -6 }),
    });
    await setSessionPortrait("http://o", "sess_1", "st", portrait, fetchImpl, { layout: "scene", voice: {} });
    expect(fetchImpl.mock.calls.map(([url]) => url)).toEqual([
      "http://o/v1/sessions/sess_1/avatar/portrait?layout=whole_scene&voice=zh-CN-YunxiNeural&rate=%2B20%25&pitch=-6Hz",
      "http://o/v1/sessions/sess_1/avatar/portrait?layout=scene",
    ]);
  });

  it("previews a voice with the client token and explains engine refusals", async () => {
    const fetchImpl = vi.fn<FetchLike>().mockResolvedValueOnce(
      new Response(new Uint8Array([0x49, 0x44, 0x33]), { status: 200, headers: { "Content-Type": "audio/mpeg" } }),
    );
    const audio = await previewVoice("http://o", "ct", voiceParams({ rate: -10, pitch: 0 }), fetchImpl);
    expect(audio.type).toBe("audio/mpeg");
    expect(audio.size).toBe(3);
    expect(fetchImpl).toHaveBeenCalledExactlyOnceWith("http://o/v1/tts/preview?rate=-10%25", expect.objectContaining({
      method: "POST", headers: { Authorization: "Bearer ct" },
    }));

    fetchImpl.mockReset().mockResolvedValueOnce(json(429, { detail: "VOICE_PREVIEW_BUSY" }));
    await expect(previewVoice("http://o", "ct", {}, fetchImpl)).rejects.toThrow("试听太频繁，请稍后再试");
    fetchImpl.mockReset().mockResolvedValueOnce(json(404, { detail: "Not Found" }));
    await expect(previewVoice("http://o", "ct", {}, fetchImpl)).rejects.toThrow(/更新服务端/);
    fetchImpl.mockReset().mockResolvedValueOnce(new Response(new Uint8Array(), { status: 200 }));
    await expect(previewVoice("http://o", "ct", {}, fetchImpl)).rejects.toThrow(/空的试听音频/);
  });

  it("labels the platform", () => {
    expect(detectPlatform("Mozilla/5.0 (Windows NT 10.0; Win64; x64)", "electron")).toBe("electron-windows");
    expect(detectPlatform("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)", "web")).toBe("web-macos");
  });
});

describe("settings", () => {
  function memoryStore(): KeyValueStore & { data: Map<string, string> } {
    const data = new Map<string, string>();
    return { data, getItem: (k) => data.get(k) ?? null, setItem: (k, v) => void data.set(k, v), removeItem: (k) => void data.delete(k) };
  }

  it("normalizes and validates the base URL", () => {
    expect(normalizeBaseUrl(" http://127.0.0.1:8100/ ")).toBe("http://127.0.0.1:8100");
    expect(normalizeBaseUrl("https://h.example/api//")).toBe("https://h.example/api");
    expect(() => normalizeBaseUrl("ftp://x")).toThrow();
    expect(() => normalizeBaseUrl("nope")).toThrow();
  });

  it("remembers the token only when asked to", async () => {
    const store = memoryStore();
    const tokens = localTokenStore(store);
    await saveSettings(store, tokens, { baseUrl: "http://h:1/", clientToken: "secret", rememberToken: false });
    expect(await tokens.load()).toBeNull();
    expect(loadSettings(store)).toEqual({ baseUrl: "http://h:1", clientToken: "", rememberToken: false });

    const saved = await saveSettings(store, tokens, { baseUrl: "http://h:1", clientToken: "secret", rememberToken: true });
    expect(saved.token).toEqual({ persisted: true });
    expect(await tokens.load()).toBe("secret");
    expect(loadSettings(store)).toEqual({ baseUrl: "http://h:1", clientToken: "", rememberToken: true });

    await saveSettings(store, tokens, { baseUrl: "http://h:1", clientToken: "secret", rememberToken: false });
    expect(await tokens.load()).toBeNull();
    expect(loadSettings(null, "http://d")).toEqual({ baseUrl: "http://d", clientToken: "", rememberToken: false });
  });

  it("keeps the token out of localStorage when the keychain vault is used", async () => {
    const store = memoryStore();
    const vault = { load: vi.fn(async () => "kc"), save: vi.fn(async () => ({ persisted: true as const })), clear: vi.fn(async () => undefined) };
    await saveSettings(store, vaultTokenStore(vault), { baseUrl: "http://h:1", clientToken: "secret", rememberToken: true });
    expect(vault.save).toHaveBeenCalledWith("secret");
    expect([...store.data.values()]).not.toContain("secret");
  });

  it("treats a legacy stored token as remembered", () => {
    const store = memoryStore();
    store.setItem("da.orchestrator.clientToken", "old");
    expect(loadSettings(store).rememberToken).toBe(true);
  });
});

describe("latencyReducer", () => {
  it("collects per-turn phase timings", () => {
    let s = latencyReducer(EMPTY_LATENCY, { turn_id: "t1", phase: "started", elapsed_ms: 0 });
    s = latencyReducer(s, { turn_id: "t1", phase: "vision_lookup", elapsed_ms: 120, used_vision: true });
    s = latencyReducer(s, { turn_id: "t1", phase: "first_token", elapsed_ms: 640 });
    expect(s.current).toMatchObject({ visionMs: 120, firstTokenMs: 640, totalMs: null, usedVision: true });
    s = latencyReducer(s, { turn_id: "t1", phase: "completed", elapsed_ms: 2100 });
    expect(s.current).toBeNull();
    expect(s.recent[0]).toMatchObject({ turnId: "t1", phase: "completed", totalMs: 2100, firstTokenMs: 640 });
  });
});
