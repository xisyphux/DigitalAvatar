import type { IceServer } from "@da/protocol";
import type { FetchLike } from "./api.js";
import { errorDetail } from "./api.js";
import { Emitter } from "./emitter.js";
import { newId, randomAlnum, type RandomSource } from "./ids.js";
import {
  OAC_DATA_CHANNEL_LABEL,
  OAC_OPEN_MESSAGES,
  buildInterrupt,
  buildSendHumanText,
  parseOacMessage,
  type OacMessage,
} from "./oacChannel.js";
import {
  parsePortraitOverlay, parseWholePortraitOverlay, type PortraitOverlay, type PortraitRenderer, type WholePortraitOverlay,
} from "./portraitCrop.js";

// ---------------------------------------------------------------------------------------------- pure helpers

/** OAC rejects re-used webrtc ids; the orchestrator accepts `<webrtc_id>-<1..16 alnum>` for reconnects. */
export const WEBRTC_ID_SUFFIX_LENGTH = 8;

export function makeWebrtcId(baseId: string, attempt: number, random: RandomSource = Math.random): string {
  return attempt <= 0 ? baseId : `${baseId}-${randomAlnum(WEBRTC_ID_SUFFIX_LENGTH, random)}`;
}

export function toRtcIceServers(servers: readonly IceServer[] | undefined): RTCIceServer[] {
  return (servers ?? []).map((s) => ({
    urls: s.urls,
    ...(s.username ? { username: s.username } : {}),
    ...(s.credential ? { credential: s.credential } : {}),
  }));
}

export class AvatarSignalingError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly code: string | null = null,
  ) {
    super(message);
    this.name = "AvatarSignalingError";
  }
}

const OFFER_STATUS_HINTS: Record<number, string> = {
  401: "会话令牌无效",
  403: "webrtc_id 不被允许",
  404: "会话不存在",
  409: "数字人连接冲突（webrtc_id 已被使用）",
  413: "SDP 过大",
  502: "数字人服务不可用",
};

const PORTRAIT_ERRORS: Record<string, string> = {
  PORTRAIT_AVATAR_UNAVAILABLE: "服务器尚未启用 FlashHead Lite 照片角色",
  INVALID_AVATAR_PORTRAIT: "服务器无法读取这张照片，请换一张再试",
  AVATAR_PORTRAIT_BUSY: "照片角色正在准备，请稍后再试",
  WHOLE_SCENE_UNAVAILABLE: "服务器版本暂不支持整图渲染，请更新服务端",
};

/** A preset motion the whole-photo renderer (Realita) plays on request. */
export interface AvatarMotionOption {
  id: string;
  label: string;
}

interface PortraitMetadata {
  overlay: PortraitOverlay | WholePortraitOverlay | null | undefined;
  renderer: PortraitRenderer | undefined;
  motions?: AvatarMotionOption[];
}

const MOTION_ID_RE = /^[a-z][a-z0-9_]{0,31}$/;

export function parseAvatarMotions(value: unknown): AvatarMotionOption[] {
  if (!Array.isArray(value)) return [];
  const motions: AvatarMotionOption[] = [];
  for (const item of value.slice(0, 32)) {
    if (typeof item !== "object" || item === null) continue;
    const { id, label } = item as Record<string, unknown>;
    if (typeof id === "string" && MOTION_ID_RE.test(id) && typeof label === "string" && label.length > 0 &&
        label.length <= 16 && !motions.some((motion) => motion.id === id)) {
      motions.push({ id, label });
    }
  }
  return motions;
}

type PortraitMetadataListener = (portrait: PortraitMetadata) => void;

/**
 * Interprets the orchestrator's offer proxy response: OAC/fastrtc answers `{sdp, type: "answer"}`;
 * failures are `{"detail": ...}` (orchestrator) or `{"status": "failed", "meta": {"error": ...}}` (fastrtc).
 */
export function parseOfferAnswer(status: number, body: string, onPortrait?: PortraitMetadataListener): RTCSessionDescriptionInit {
  let data: unknown = null;
  try {
    data = JSON.parse(body);
  } catch {
    // handled below
  }
  if (status < 200 || status >= 300) {
    const hint = OFFER_STATUS_HINTS[status];
    const detail = errorDetail(body);
    const portraitError = detail && Object.hasOwn(PORTRAIT_ERRORS, detail) ? PORTRAIT_ERRORS[detail] : undefined;
    throw new AvatarSignalingError(
      portraitError ?? [`数字人信令失败 (HTTP ${status})`, hint, detail].filter(Boolean).join("："),
      status,
      detail,
    );
  }
  if (typeof data !== "object" || data === null) throw new AvatarSignalingError("数字人信令返回了非 JSON 内容", status);
  const record = data as Record<string, unknown>;
  if (record.status === "failed") {
    const meta = record.meta as Record<string, unknown> | undefined;
    throw new AvatarSignalingError(`数字人拒绝连接：${String(meta?.error ?? "unknown")}`, status);
  }
  if (typeof record.sdp !== "string" || !record.sdp) throw new AvatarSignalingError("数字人信令缺少 SDP 应答", status);
  const name = record.portrait_renderer;
  if (name === "whole_scene") {
    onPortrait?.({
      renderer: name,
      overlay: parseWholePortraitOverlay(record.portrait_overlay),
      motions: parseAvatarMotions(record.avatar_motions),
    });
  } else {
    onPortrait?.({
      overlay: parsePortraitOverlay(record.portrait_overlay),
      renderer: name === "painting" || name === "painting_layers" ? name : undefined,
    });
  }
  return { type: "answer", sdp: record.sdp };
}

export async function postOffer(
  offerUrl: string,
  sessionToken: string,
  offer: { sdp: string; webrtcId: string },
  fetchImpl: FetchLike = fetch,
  onPortrait?: PortraitMetadataListener,
): Promise<RTCSessionDescriptionInit> {
  const res = await fetchImpl(offerUrl, {
    method: "POST",
    headers: { "Content-Type": "application/json", Authorization: `Bearer ${sessionToken}` },
    body: JSON.stringify({ type: "offer", sdp: offer.sdp, webrtc_id: offer.webrtcId }),
  });
  return parseOfferAnswer(res.status, await res.text(), onPortrait);
}

type GatheringTarget = Pick<RTCPeerConnection, "iceGatheringState" | "addEventListener" | "removeEventListener">;

/** Non-trickle signaling: resolves once ICE gathering is complete (or after `timeoutMs` with what we have). */
export function waitForIceGatheringComplete(pc: GatheringTarget, timeoutMs = 3000): Promise<void> {
  if (pc.iceGatheringState === "complete") return Promise.resolve();
  return new Promise((resolve) => {
    const done = () => {
      clearTimeout(timer);
      pc.removeEventListener("icegatheringstatechange", check);
      resolve();
    };
    const check = () => {
      if (pc.iceGatheringState === "complete") done();
    };
    const timer = setTimeout(done, timeoutMs);
    pc.addEventListener("icegatheringstatechange", check);
  });
}

// ---------------------------------------------------------------------------------------------- synthetic tracks

export interface OwnedTrack {
  track: MediaStreamTrack;
  stop(): void;
}

/**
 * 64×64 black video track. fastrtc only sends the avatar video back when the client offers a video
 * track, but the real camera is not sent unless explicitly enabled. A pixel is toggled periodically
 * because Chrome's captureStream only emits frames when the canvas changes.
 */
export function createPlaceholderVideoTrack(fps = 2): OwnedTrack {
  const canvas = document.createElement("canvas");
  canvas.width = 64;
  canvas.height = 64;
  const ctx = canvas.getContext("2d");
  if (!ctx) throw new Error("2D canvas unavailable");
  let tick = 0;
  const paint = () => {
    ctx.fillStyle = "#000";
    ctx.fillRect(0, 0, 64, 64);
    ctx.fillStyle = tick++ % 2 ? "#010101" : "#000";
    ctx.fillRect(0, 0, 1, 1);
  };
  paint();
  const timer = setInterval(paint, Math.round(1000 / fps));
  const track = canvas.captureStream(fps).getVideoTracks()[0];
  if (!track) {
    clearInterval(timer);
    throw new Error("canvas.captureStream produced no video track");
  }
  return {
    track,
    stop: () => {
      clearInterval(timer);
      track.stop();
    },
  };
}

/** Silent audio track (used while microphone consent is off; fastrtc needs an audio m-line to return audio). */
export function createSilentAudioTrack(): OwnedTrack {
  const ctx = new AudioContext();
  const destination = ctx.createMediaStreamDestination();
  const gain = ctx.createGain();
  gain.gain.value = 0;
  const osc = ctx.createOscillator();
  osc.connect(gain).connect(destination);
  osc.start();
  const track = destination.stream.getAudioTracks()[0];
  if (!track) throw new Error("AudioContext produced no audio track");
  return {
    track,
    stop: () => {
      track.stop();
      osc.stop();
      void ctx.close();
    },
  };
}

// ---------------------------------------------------------------------------------------------- peer

export interface AvatarPeerEvents {
  remoteStream: MediaStream;
  portrait: PortraitMetadata;
  message: OacMessage;
  dataChannelOpen: boolean;
  state: RTCPeerConnectionState;
}

export interface AvatarPeerOptions {
  offerUrl: string;
  sessionToken: string;
  iceServers: RTCIceServer[];
  fetchImpl?: FetchLike;
  iceGatheringTimeoutMs?: number;
  newRequestId?: () => string;
}

/** WebRTC connection to OpenAvatarChat through the orchestrator's offer proxy. */
export class AvatarPeer {
  private readonly emitter = new Emitter<AvatarPeerEvents>();
  private pc: RTCPeerConnection | null = null;
  private channel: RTCDataChannel | null = null;
  private audioSender: RTCRtpSender | null = null;
  private videoSender: RTCRtpSender | null = null;
  private readonly newRequestId: () => string;

  constructor(private readonly options: AvatarPeerOptions) {
    this.newRequestId = options.newRequestId ?? newId;
  }

  on<K extends keyof AvatarPeerEvents>(event: K, fn: (value: AvatarPeerEvents[K]) => void): () => void {
    return this.emitter.on(event, fn);
  }

  get connectionState(): RTCPeerConnectionState {
    return this.pc?.connectionState ?? "closed";
  }

  get dataChannelOpen(): boolean {
    return this.channel?.readyState === "open";
  }

  async connect(webrtcId: string, audio: MediaStreamTrack, video: MediaStreamTrack): Promise<void> {
    this.close();
    const pc = new RTCPeerConnection({ iceServers: this.options.iceServers });
    this.pc = pc;
    const local = new MediaStream([audio, video]);
    this.audioSender = pc.addTrack(audio, local);
    this.videoSender = pc.addTrack(video, local);

    const remote = new MediaStream();
    pc.ontrack = (ev) => {
      if (this.pc !== pc) return;
      if (!remote.getTracks().includes(ev.track)) remote.addTrack(ev.track);
      this.emitter.emit("remoteStream", remote);
    };
    pc.onconnectionstatechange = () => {
      if (this.pc === pc) this.emitter.emit("state", pc.connectionState);
    };

    const channel = pc.createDataChannel(OAC_DATA_CHANNEL_LABEL);
    this.channel = channel;
    channel.onopen = () => {
      for (const message of OAC_OPEN_MESSAGES) channel.send(message);
      this.emitter.emit("dataChannelOpen", true);
    };
    channel.onclose = () => {
      if (this.channel === channel) this.emitter.emit("dataChannelOpen", false);
    };
    channel.onmessage = (ev: MessageEvent) => {
      if (typeof ev.data === "string") this.emitter.emit("message", parseOacMessage(ev.data));
    };

    const offer = await pc.createOffer();
    await pc.setLocalDescription(offer);
    await waitForIceGatheringComplete(pc, this.options.iceGatheringTimeoutMs);
    if (this.pc !== pc) throw new Error("avatar connection closed during signaling");
    const sdp = pc.localDescription?.sdp;
    if (!sdp) throw new Error("本地 SDP 生成失败");
    const answer = await postOffer(this.options.offerUrl, this.options.sessionToken, { sdp, webrtcId }, this.options.fetchImpl,
      (portrait) => {
        if (this.pc === pc) this.emitter.emit("portrait", portrait);
      });
    if (this.pc !== pc) throw new Error("avatar connection closed during signaling");
    await pc.setRemoteDescription(answer);
  }

  /** Sends text to the avatar as a finished human utterance. Returns the request id, or null if not open. */
  sendText(text: string): { requestId: string; streamKey: string } | null {
    if (!this.channel || this.channel.readyState !== "open") return null;
    const ids = { requestId: this.newRequestId(), streamKey: this.newRequestId() };
    this.channel.send(buildSendHumanText(text, ids));
    return ids;
  }

  interrupt(): boolean {
    if (!this.channel || this.channel.readyState !== "open") return false;
    this.channel.send(buildInterrupt(this.newRequestId()));
    return true;
  }

  /** Stats of the current connection (for the HUD's playout diagnostics), or null when closed. */
  async getStats(): Promise<RTCStatsReport | null> {
    return this.pc ? this.pc.getStats() : null;
  }

  async replaceAudioTrack(track: MediaStreamTrack): Promise<void> {
    await this.audioSender?.replaceTrack(track);
  }

  async replaceVideoTrack(track: MediaStreamTrack): Promise<void> {
    await this.videoSender?.replaceTrack(track);
  }

  close(): void {
    const pc = this.pc;
    this.pc = null;
    const channel = this.channel;
    this.channel = null;
    this.audioSender = null;
    this.videoSender = null;
    try {
      channel?.close();
    } catch {
      // ignore
    }
    pc?.close();
  }

  dispose(): void {
    this.close();
    this.emitter.clear();
  }
}
