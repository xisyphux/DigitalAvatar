import type {
  AvatarMotionStatePayload,
  ConsentPayload,
  ConsentState,
  CreateSessionResponse,
  HistoryMessage,
  PresentationAction,
  PresentationWebsiteCue,
  PresentationWebsitePositionPayload,
  PresentationWebsiteSection,
  ServerEventOf,
  SkillDocument,
} from "@da/protocol";
import type { DesktopPresentationApi, PresentationWebsiteSite } from "../../electron/api.js";
import type { PresentationVideoDirective } from "../../electron/presentationVideoPolicy.js";
import type { MediaPipePerception, MediaPipePerceptionOptions } from "@da/perception-client";
import {
  createSession,
  deleteSession,
  detectPlatform,
  fetchSlideImage,
  prepareSessionPortrait,
  presentationUploadUrl,
  setSessionPortrait,
  uploadPresentation,
} from "./api.js";
import { ControlChannel, type ConnectionStatus } from "./controlChannel.js";
import type { Shell } from "./desktopBridge.js";
import { canvasJpegEncoder, captureFrame } from "./frameCapture.js";
import { EMPTY_LATENCY, latencyReducer, type LatencyState } from "./latency.js";
import type { OacMessage } from "./oacChannel.js";
import {
  isPortraitScene, type PortraitCrop, type PortraitOverlay, type PortraitRenderer, type WholePortraitOverlay,
} from "./portraitCrop.js";
import { PortraitMotionPlanner, type PortraitMotionCue } from "./portraitMotion.js";
import { playbackEvent, presentationReducer, websiteOnStage, websitePreviewOnStage, type PresentationView } from "./presentation.js";
import { validateWebexAudioDevices, type WebexAudioDevices } from "./audioRouting.js";
import type { Settings } from "./settings.js";
import {
  deckVideos, deckWebsite, deckWebsitePreviews, isAllowedDeckPath, parseSkill, skillForSync,
  type DeckWebsite, type DeckWebsitePreview,
} from "./skills.js";
import { EMPTY_TRANSCRIPT, transcriptReducer, type TranscriptAction, type TranscriptState } from "./transcript.js";
import { TriggerTracker, triggerNote } from "./triggers.js";
import type { VoiceParams } from "./voices.js";
import {
  AvatarPeer,
  AvatarSignalingError,
  createPlaceholderVideoTrack,
  createSilentAudioTrack,
  makeWebrtcId,
  toRtcIceServers,
  type AvatarMotionOption,
  type OwnedTrack,
} from "./webrtc.js";

export type SessionPhase = "idle" | "starting" | "running" | "ending" | "ended" | "error";
export type AvatarStatus = RTCPeerConnectionState | "idle" | "signaling";
export type PresentationVideoStatus = "ended" | "error";

export interface PresentationVideoCue {
  id: string;
  path: string | null;
  audio?: true;
}

export type PresentationWebsiteStage =
  | { site: PresentationWebsiteSite; cue?: PresentationWebsiteCue; preview?: never }
  | { site?: never; cue?: never; preview: DeckWebsitePreview };

export interface PerceptionStatus {
  state: "off" | "loading" | "running" | "error";
  message: string | null;
  lastDetection: string | null;
  /** When `lastDetection` was last (re)detected; lets the UI re-show repeated gestures. */
  detectedAtMs?: number;
  /** MediaPipe delegate in use; "CPU" after a GPU fallback. */
  delegate?: "CPU" | "GPU";
}

export interface SessionState {
  phase: SessionPhase;
  error: string | null;
  sessionId: string | null;
  control: ConnectionStatus;
  avatar: AvatarStatus;
  dataChannelOpen: boolean;
  /** What the user asked for (toggles). */
  consent: ConsentPayload & { microphone: boolean };
  /** What the orchestrator has applied (authoritative). */
  serverConsent: ConsentState | null;
  transcript: TranscriptState;
  latency: LatencyState;
  rttMs: number | null;
  fusionSummary: string | null;
  remoteStream: MediaStream | null;
  audioOutputDeviceId: string | null;
  /** Undefined until the current peer provides scene metadata. Null means no face was located. */
  portraitOverlay: PortraitOverlay | WholePortraitOverlay | null | undefined;
  /** The renderer explicitly acknowledged by the current peer. */
  portraitRenderer: PortraitRenderer | undefined;
  portraitMotion: PortraitMotionCue | null;
  /** Preset motions offered by the current whole-photo peer (Realita); empty when unsupported. */
  avatarMotions: AvatarMotionOption[];
  /** Latest motion request outcome, from a button or recognised in speech. */
  avatarMotionState: AvatarMotionStatePayload | null;
  cameraStream: MediaStream | null;
  perception: PerceptionStatus;
  framesSent: number;
  framesSkipped: number;
  /** Desired local camera state (mode). The camera is only opened while a session is active. */
  camera: boolean;
  /** A microphone track is currently captured (drives the orange privacy dot). */
  microphoneLive: boolean;
  /** Wall-clock ms when the session became `running`. */
  startedAtMs: number | null;
  /** PPT presenter: deck, current slide and status as reported by the orchestrator. */
  presentation: PresentationView | null;
  /** An explicitly enabled website awaiting display on its matching slide. */
  presentationWebsite: PresentationWebsiteStage | null;
  /** Local video cue. A null path returns an error without asking Electron to open a file. */
  presentationVideo: PresentationVideoCue | null;
}

const PERCEPTION_OFF: PerceptionStatus = { state: "off", message: null, lastDetection: null };

const INITIAL_STATE: SessionState = {
  phase: "idle",
  error: null,
  sessionId: null,
  control: "idle",
  avatar: "idle",
  dataChannelOpen: false,
  consent: { camera_upload: false, microphone: true },
  serverConsent: null,
  transcript: EMPTY_TRANSCRIPT,
  latency: EMPTY_LATENCY,
  rttMs: null,
  fusionSummary: null,
  remoteStream: null,
  audioOutputDeviceId: null,
  portraitOverlay: undefined,
  portraitRenderer: undefined,
  portraitMotion: null,
  avatarMotions: [],
  avatarMotionState: null,
  cameraStream: null,
  perception: PERCEPTION_OFF,
  framesSent: 0,
  framesSkipped: 0,
  camera: true,
  microphoneLive: false,
  startedAtMs: null,
  presentation: null,
  presentationWebsite: null,
  presentationVideo: null,
};

const GESTURE_TEXT: Record<string, string> = {
  wave_hand: "挥手",
  thumbs_up: "点赞",
  thumbs_down: "踩",
  open_palm: "张开手掌",
  victory: "比耶",
  pointing_up: "食指向上",
  closed_fist: "握拳",
  i_love_you: "我爱你",
  nod: "点头",
  head_shake: "摇头",
};

export interface SessionControllerOptions {
  appVersion: string;
  shell: Shell;
  /** Initial desired camera state (default on). */
  camera?: boolean;
  mediapipe?: Partial<MediaPipePerceptionOptions>;
  /** Max avatar (WebRTC) reconnect attempts before giving up. */
  avatarReconnectAttempts?: number;
  /** Local file access for the PPT presenter (Electron only). */
  presentationFiles?: (Pick<DesktopPresentationApi, "read"> & Partial<Pick<DesktopPresentationApi,
    "openVideo" | "closeVideo" | "showWebsite" | "websiteSections" | "scrollWebsite">>) | null;
}

/**
 * Glue between the orchestrator session, the control channel, the avatar WebRTC connection,
 * local perception and the UI. Exposes an immutable snapshot for `useSyncExternalStore`.
 */
export class SessionController {
  private state: SessionState;
  private readonly listeners = new Set<() => void>();

  private settings: Settings | null = null;
  private session: CreateSessionResponse | null = null;
  private channel: ControlChannel | null = null;
  private peer: AvatarPeer | null = null;
  private portraitScene: { renderer?: PortraitRenderer } | null = null;
  private portraitMotion = new PortraitMotionPlanner();
  private perception: MediaPipePerception | null = null;
  private perceptionLoad: Promise<MediaPipePerception> | null = null;
  /** Video element perception was (or is being) started for; prevents double starts. */
  private perceptionVideo: HTMLVideoElement | null = null;
  private triggers = new TriggerTracker();
  private cameraStream: MediaStream | null = null;
  private cameraVideo: HTMLVideoElement | null = null;
  /** Serializes camera open/close so rapid mode switches cannot interleave getUserMedia calls. */
  private cameraQueue: Promise<void> = Promise.resolve();
  /** Bumped on teardown so in-flight camera capture results are discarded. */
  private mediaEpoch = 0;
  private micTrack: MediaStreamTrack | null = null;
  /** One capture attempt until the microphone is turned off or the session is torn down. */
  private micRequest: Promise<void> | null = null;
  private silentAudio: OwnedTrack | null = null;
  private placeholderVideo: OwnedTrack | null = null;
  private avatarAttempt = 0;
  private avatarRetryTimer: ReturnType<typeof setTimeout> | null = null;
  private unsubscribers: Array<() => void> = [];
  private generation = 0;
  /** Enabled skill documents (SKILL.md text); decks are only read for paths written here. */
  private skillTexts: string[] = [];
  private presentationMediaUploads = new Map<string, {
    path: string; website: DeckWebsite | null; websiteNarration: boolean;
    previews: DeckWebsitePreview[]; videos: PresentationVideoDirective[];
  }>();
  private supportsWebsiteNarration = false;
  private pendingVideoUploads = new Set<string>();
  private finishedVideos = new Set<string>();

  constructor(private readonly options: SessionControllerOptions) {
    this.state = { ...INITIAL_STATE, camera: options.camera ?? INITIAL_STATE.camera };
  }

  // ------------------------------------------------------------------------------------------ store

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  getSnapshot = (): SessionState => this.state;

  private update(patch: Partial<SessionState>): void {
    this.state = { ...this.state, ...patch };
    for (const listener of this.listeners) listener();
  }

  private transcript(action: TranscriptAction): void {
    this.update({ transcript: transcriptReducer(this.state.transcript, action) });
  }

  private note(text: string): void {
    this.transcript({ type: "system", text, atMs: Date.now() });
  }

  // ------------------------------------------------------------------------------------------ lifecycle

  async start(
    settings: Settings,
    portrait?: Blob,
    portraitCrop?: PortraitCrop,
    portraitRenderer?: PortraitRenderer,
    voice?: VoiceParams,
    /** Earlier turns of the saved conversation being continued (sent as LLM context). */
    history?: readonly HistoryMessage[],
  ): Promise<void> {
    if (this.isActive()) return;
    const generation = ++this.generation;
    this.settings = settings;
    const { consent, camera } = this.state;
    const route = settings.webexAudio;
    // Every call starts with an empty transcript; earlier turns live in the saved conversation.
    this.update({ ...INITIAL_STATE, consent, camera, phase: "starting", audioOutputDeviceId: route?.outputDeviceId ?? null });
    try {
      if (route) {
        validateWebexAudioDevices(await navigator.mediaDevices.enumerateDevices(), route);
        if (generation !== this.generation) return;
        this.watchWebexAudioDevices(route, generation);
      }
      const wholeScene = portraitRenderer === "whole_scene";
      const prepared = portrait ? await prepareSessionPortrait(portrait, wholeScene ? undefined : portraitCrop) : undefined;
      if (generation !== this.generation) return;
      await this.reconcileCamera();
      if (generation !== this.generation) return;
      await this.enableMicrophone();
      if (generation !== this.generation) return;

      const session = await createSession(settings.baseUrl, settings.clientToken, {
        platform: detectPlatform(navigator.userAgent, this.options.shell),
        appVersion: this.options.appVersion,
        consent: this.state.consent,
        history,
        ...(route ? { presentationAutoResume: true as const } : {}),
      });
      if (generation !== this.generation) {
        void deleteSession(settings.baseUrl, session.session_id, session.session_token).catch(() => undefined);
        return;
      }
      this.session = session;
      if (prepared) {
        await setSessionPortrait(settings.baseUrl, session.session_id, session.session_token, prepared.jpeg, undefined, wholeScene ? {
          layout: "whole_scene", voice,
        } : {
          layout: "scene", faceRegion: prepared.faceRegion, renderer: portraitRenderer, voice,
        });
        if (generation !== this.generation) return;
        this.portraitScene = { renderer: portraitRenderer };
      }
      this.update({ sessionId: session.session_id, phase: "running", startedAtMs: Date.now() });
      this.note(`会话已创建：${session.session_id}`);

      this.startControlChannel(session);
      void this.startPerception();
      await this.connectAvatar();
    } catch (err) {
      if (generation !== this.generation) return;
      const message = err instanceof Error ? err.message : String(err);
      await this.teardown();
      this.update({ phase: "error", error: message });
    }
  }

  private isActive(): boolean {
    return this.state.phase === "starting" || this.state.phase === "running" || this.state.phase === "ending";
  }

  /** Empties the transcript between calls (switching conversations); ignored during a call. */
  clearTranscript(): void {
    if (!this.isActive() && this.state.transcript !== EMPTY_TRANSCRIPT) this.transcript({ type: "clear" });
  }

  async stop(): Promise<void> {
    if (this.state.phase === "idle" || this.state.phase === "ended") return;
    this.generation++;
    this.update({ phase: "ending" });
    await this.teardown();
    this.update({ phase: "ended" });
    this.note("会话已结束");
  }

  /** Stops tracks, closes pc/dc/ws, clears timers and deletes the server session. */
  private async teardown(): Promise<void> {
    for (const off of this.unsubscribers.splice(0)) off();
    if (this.avatarRetryTimer) clearTimeout(this.avatarRetryTimer);
    this.avatarRetryTimer = null;

    this.mediaEpoch++;
    this.closeCamera();
    this.perception?.close();
    this.perception = null;
    this.perceptionLoad = null;

    this.peer?.dispose();
    this.peer = null;
    this.portraitScene = null;
    this.presentationMediaUploads.clear();
    this.supportsWebsiteNarration = false;
    this.pendingVideoUploads.clear();
    this.finishedVideos.clear();
    this.update({
      remoteStream: null, portraitOverlay: undefined, portraitRenderer: undefined, portraitMotion: null, presentation: null,
      presentationWebsite: null, presentationVideo: null, audioOutputDeviceId: null,
    });
    this.channel?.close();
    this.channel = null;

    this.stopMicrophone();
    this.silentAudio?.stop();
    this.silentAudio = null;
    this.placeholderVideo?.stop();
    this.placeholderVideo = null;

    const session = this.session;
    this.session = null;
    if (session && this.settings) {
      try {
        await deleteSession(this.settings.baseUrl, session.session_id, session.session_token);
      } catch (err) {
        console.warn("session delete failed", err);
      }
    }
    this.update({
      control: "closed",
      avatar: "closed",
      dataChannelOpen: false,
      startedAtMs: null,
    });
  }

  // ------------------------------------------------------------------------------------------ media

  private wantsCamera(): boolean {
    return this.state.camera && (this.state.phase === "starting" || this.state.phase === "running");
  }

  /** Mode switch: opens/closes the local camera (and perception) and updates the avatar video track. */
  async setCamera(enabled: boolean): Promise<void> {
    if (this.state.camera !== enabled) this.update({ camera: enabled });
    if (this.state.phase === "starting" || this.state.phase === "running") await this.reconcileCamera();
  }

  private reconcileCamera(): Promise<void> {
    const run = this.cameraQueue.then(() => this.syncCamera());
    this.cameraQueue = run.catch(() => undefined);
    return run;
  }

  private async syncCamera(): Promise<void> {
    if (this.wantsCamera()) {
      if (!this.cameraStream && (await this.openCamera()) && this.state.phase === "running") {
        void this.startPerception();
      }
    } else if (this.cameraStream) {
      this.closeCamera();
    }
    if (this.peer && this.session?.avatar.send_camera_video) {
      await this.peer.replaceVideoTrack(this.videoTrackForAvatar());
    }
  }

  private async openCamera(): Promise<boolean> {
    const epoch = this.mediaEpoch;
    const stale = () => epoch !== this.mediaEpoch || !this.wantsCamera();
    let stream: MediaStream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({
        video: { width: { ideal: 1280 }, height: { ideal: 720 }, frameRate: { ideal: 30 } },
        audio: false,
      });
    } catch (err) {
      const message = err instanceof Error ? err.message : String(err);
      this.note(`无法打开摄像头（本地感知与画面上传不可用）：${message}`);
      this.update({ perception: { state: "error", message: `无法打开摄像头：${message}`, lastDetection: null } });
      return false;
    }
    const discard = () => {
      for (const track of stream.getTracks()) track.stop();
      return false;
    };
    // The mode may have changed (or the session ended) while the permission prompt was open.
    if (stale()) return discard();
    const video = document.createElement("video");
    video.muted = true;
    video.playsInline = true;
    video.srcObject = stream;
    await video.play().catch(() => undefined);
    if (stale()) {
      video.srcObject = null;
      return discard();
    }
    this.cameraStream = stream;
    this.cameraVideo = video;
    this.update({ cameraStream: stream, perception: PERCEPTION_OFF });
    return true;
  }

  private closeCamera(): void {
    this.perception?.stop();
    this.perceptionVideo = null;
    for (const track of this.cameraStream?.getTracks() ?? []) track.stop();
    this.cameraStream = null;
    if (this.cameraVideo) this.cameraVideo.srcObject = null;
    this.cameraVideo = null;
    this.update({ cameraStream: null, perception: PERCEPTION_OFF });
  }

  /** Never switch a live meeting to a default device if the selected route disappears. */
  async audioRoutingFailed(message: string): Promise<void> {
    if (!this.settings?.webexAudio || (this.state.phase !== "starting" && this.state.phase !== "running")) return;
    const generation = ++this.generation;
    this.update({ phase: "ending" });
    await this.teardown();
    if (generation === this.generation) this.update({ phase: "error", error: message });
  }

  private watchWebexAudioDevices(route: WebexAudioDevices, generation: number): void {
    const devices = navigator.mediaDevices;
    let listening = true;
    const check = () => {
      void devices.enumerateDevices().then((list) => validateWebexAudioDevices(list, route)).catch(() => {
        if (listening && generation === this.generation) {
          void this.audioRoutingFailed("Webex 音频设备已断开。请检查设备后重新开始会话。");
        }
      });
    };
    devices.addEventListener("devicechange", check);
    this.unsubscribers.push(() => {
      listening = false;
      devices.removeEventListener("devicechange", check);
    });
  }

  private enableMicrophone(): Promise<void> {
    if (!this.state.consent.microphone) return Promise.resolve();
    if (this.micRequest) return this.micRequest;
    // Register the attempt before requesting capture so toggling off can invalidate it.
    const request: Promise<void> = Promise.resolve().then(async () => {
      if (this.micRequest !== request) return;
      const input = this.settings?.webexAudio?.inputDeviceId;
      try {
        const stream = await navigator.mediaDevices.getUserMedia({
          audio: input ? {
            deviceId: { exact: input }, echoCancellation: false, noiseSuppression: false, autoGainControl: false,
          } : { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
          video: false,
        });
        const current = this.micRequest === request;
        const track = current ? stream.getAudioTracks().find((audio) => audio.readyState === "live" &&
          (!input || audio.getSettings().deviceId === input)) ?? null : null;
        for (const other of stream.getTracks()) {
          if (other !== track) other.stop();
        }
        if (!current) return;
        if (input && !track) throw new Error("所选会议音频输入没有提供有效音轨。");
        this.micTrack = track;
        track?.addEventListener("ended", () => {
          if (this.micTrack !== track) return;
          this.micTrack = null;
          this.update({ microphoneLive: false });
          if (input) void this.audioRoutingFailed("Webex 提问输入已断开。请检查设备后重新开始会话。");
        }, { once: true });
        this.update({ microphoneLive: track !== null });
      } catch (err) {
        if (this.micRequest === request) {
          if (input) throw new Error("无法打开所选的 Webex 提问输入。请检查设备和麦克风权限。");
          this.note(`无法打开麦克风：${err instanceof Error ? err.message : String(err)}`);
        }
      }
    });
    this.micRequest = request;
    return request;
  }

  private stopMicrophone(): void {
    this.micRequest = null;
    const track = this.micTrack;
    this.micTrack = null;
    track?.stop();
    if (this.state.microphoneLive) this.update({ microphoneLive: false });
  }

  private audioTrackForAvatar(): MediaStreamTrack {
    if (this.state.consent.microphone && this.micTrack) return this.micTrack;
    this.silentAudio ??= createSilentAudioTrack();
    return this.silentAudio.track;
  }

  /** Real camera only when the server allows it AND the user consented to camera upload. */
  private videoTrackForAvatar(): MediaStreamTrack {
    const camera = this.cameraStream?.getVideoTracks()[0];
    if (this.session?.avatar.send_camera_video && this.state.consent.camera_upload && camera) return camera;
    this.placeholderVideo ??= createPlaceholderVideoTrack();
    return this.placeholderVideo.track;
  }

  // ------------------------------------------------------------------------------------------ control channel

  private startControlChannel(session: CreateSessionResponse): void {
    const channel = new ControlChannel({
      sessionId: session.session_id,
      wsUrl: session.ws_url,
      sessionToken: session.session_token,
      client: {
        platform: detectPlatform(navigator.userAgent, this.options.shell),
        app_version: this.options.appVersion,
      },
      limits: session.limits,
      capabilities: ["avatar.trigger", "vision.frame", "presentation"],
    });
    this.channel = channel;
    const subs = this.unsubscribers;
    subs.push(
      channel.on("status", (control) => {
        this.update({ control });
        if (control !== "open") this.failVideoOnDisconnect();
      }),
      channel.on("rtt", ({ rttMs }) => this.update({ rttMs })),
      channel.on("protocolError", (message) => console.warn("[control]", message)),
      channel.on("welcome", ({ fresh, resumed, event }) => {
        const [major, minor] = (event.schema_version ?? "").split(".").map(Number);
        this.supportsWebsiteNarration = major === 1 && minor !== undefined && minor >= 7;
        if (fresh && this.settings?.webexAudio && (major !== 1 || minor === undefined || minor < 8)) {
          this.note("当前服务器未支持 Webex 问答后的自动续讲。");
        }
        this.update({ serverConsent: event.payload.consent });
        if (!fresh && !resumed) {
          this.note("控制通道已重连（部分服务器事件已丢失）");
          const presentation = this.state.presentation;
          if (presentation?.sourceRequestId) {
            this.update({
              presentation: { ...presentation, sourceRequestId: null, videoId: null },
              presentationWebsite: null,
              presentationVideo: null,
            });
          }
        }
        if (fresh && !this.consentMatches(event.payload.consent)) this.sendConsent();
        this.syncSkills();
      }),
      channel.on("closed", ({ code, closing }) => {
        if (this.state.phase !== "running") return;
        const why = closing ? `服务器关闭会话（${closing}）` : `控制通道已断开（${code}）`;
        this.note(why);
        this.session = null; // already gone server-side
        void this.teardown().then(() => this.update({ phase: "ended", error: why }));
      }),
      channel.onEvent("consent.state", (e) => this.update({ serverConsent: e.payload })),
      channel.onEvent("vision.frame_request", (e) => void this.handleFrameRequest(e)),
      channel.onEvent("avatar.trigger", (e) => this.handleTrigger(e)),
      channel.onEvent("assistant.turn", (e) =>
        this.update({ latency: latencyReducer(this.state.latency, e.payload) }),
      ),
      channel.onEvent("fusion.state", (e) => this.update({ fusionSummary: e.payload.summary })),
      channel.onEvent("avatar.motion_state", (e) => this.handleMotionState(e.payload)),
      channel.onEvent("presentation.state", (e) => {
        const presentation = presentationReducer(this.state.presentation, e.payload);
        this.update({ presentation, presentationWebsite: this.websiteFor(presentation), presentationVideo: this.videoFor(presentation) });
      }),
      channel.onEvent("presentation.file_request", (e) => void this.handleFileRequest(e)),
      channel.onEvent("control.interrupt_ack", (e) => {
        if (e.payload.cancelled_turns > 0) this.note(`已打断 ${e.payload.cancelled_turns} 个回复`);
      }),
      channel.onEvent("error", (e) => {
        if (e.payload.code !== "RATE_LIMITED") this.note(`服务器错误 ${e.payload.code}：${e.payload.message}`);
      }),
    );
    channel.connect();
  }

  private consentMatches(server: ConsentState): boolean {
    const desired = this.state.consent;
    return server.camera_upload === desired.camera_upload && server.microphone === desired.microphone;
  }

  private sendConsent(): void {
    const { camera_upload, microphone } = this.state.consent;
    this.channel?.send("consent.update", { camera_upload, microphone });
  }

  async setConsent(patch: Partial<SessionState["consent"]>): Promise<void> {
    const current = this.state.consent;
    const consent = { ...current, ...patch };
    if (consent.camera_upload === current.camera_upload && consent.microphone === current.microphone) return;
    this.update({ consent });
    const microphoneChanged = consent.microphone !== current.microphone;
    if (microphoneChanged && !consent.microphone) this.stopMicrophone();
    if (this.state.phase !== "starting" && this.state.phase !== "running") return;
    const generation = this.generation;
    if (this.state.phase === "running") this.sendConsent();
    if (microphoneChanged) {
      if (consent.microphone) {
        try {
          await this.enableMicrophone();
        } catch (err) {
          if (generation === this.generation) await this.audioRoutingFailed((err as Error).message);
          return;
        }
      }
      if (generation !== this.generation) return;
      await this.peer?.replaceAudioTrack(this.audioTrackForAvatar());
    }
    if (generation === this.generation && consent.camera_upload !== current.camera_upload && this.session?.avatar.send_camera_video) {
      await this.peer?.replaceVideoTrack(this.videoTrackForAvatar());
    }
  }

  private async handleFrameRequest(event: ServerEventOf<"vision.frame_request">): Promise<void> {
    const channel = this.channel;
    const video = this.cameraVideo;
    // Upload only with consent (both locally and as applied by the server); otherwise let it time out.
    const allowed = this.state.consent.camera_upload && this.state.serverConsent?.camera_upload === true;
    if (!channel || !video || !allowed || video.videoWidth === 0) {
      this.update({ framesSkipped: this.state.framesSkipped + 1 });
      return;
    }
    try {
      const frame = await captureFrame(
        video.videoWidth,
        video.videoHeight,
        event.payload,
        channel.limits,
        canvasJpegEncoder(video),
        Date.now(),
      );
      if (!frame || !this.state.consent.camera_upload) {
        this.update({ framesSkipped: this.state.framesSkipped + 1 });
        return;
      }
      const sent = channel.send("vision.frame", frame, { ttlMs: event.payload.timeout_ms, requireOpen: true });
      this.update(sent ? { framesSent: this.state.framesSent + 1 } : { framesSkipped: this.state.framesSkipped + 1 });
    } catch (err) {
      console.warn("frame capture failed", err);
      this.update({ framesSkipped: this.state.framesSkipped + 1 });
    }
  }

  private handleTrigger(event: ServerEventOf<"avatar.trigger">): void {
    const channel = this.channel;
    if (!channel || !this.triggers.accept(event.payload, Date.now(), channel.clockOffsetMs)) return;
    const sent = this.peer?.sendText(event.payload.token);
    this.note(sent ? triggerNote(event.payload.reason) : `${triggerNote(event.payload.reason)}（数字人未连接，已忽略）`);
  }

  // ------------------------------------------------------------------------------------------ avatar

  private async connectAvatar(): Promise<void> {
    const session = this.session;
    if (!session) return;
    this.peer?.dispose();
    const peer = new AvatarPeer({
      offerUrl: session.avatar.offer_url,
      sessionToken: session.session_token,
      iceServers: toRtcIceServers(session.avatar.ice_servers),
    });
    this.peer = peer;
    peer.on("remoteStream", (remoteStream) => this.update({ remoteStream }));
    const scene = this.portraitScene;
    if (scene) {
      peer.on("portrait", ({ overlay, renderer, motions }) => {
        if (this.peer !== peer) return;
        const matchesRenderer = renderer === scene.renderer
          || (scene.renderer === "painting_layers" && renderer === "painting");
        let sceneOverlay = matchesRenderer ? overlay : undefined;
        if (sceneOverlay && !isPortraitScene(sceneOverlay)) sceneOverlay = undefined;
        if ((renderer === "painting" || renderer === "painting_layers") && sceneOverlay
          && (!("face" in sceneOverlay) || !sceneOverlay.regions)) sceneOverlay = null;
        const actualRenderer = renderer === "painting_layers" && (!sceneOverlay || !("face" in sceneOverlay) || !sceneOverlay.layers)
          ? "painting" : renderer;
        this.update({
          portraitOverlay: sceneOverlay,
          portraitRenderer: matchesRenderer ? actualRenderer : undefined,
          avatarMotions: matchesRenderer && renderer === "whole_scene" ? motions ?? [] : [],
        });
      });
    }
    peer.on("dataChannelOpen", (dataChannelOpen) => {
      if (this.peer !== peer) return;
      this.update({ dataChannelOpen });
      if (!dataChannelOpen) this.failVideoOnDisconnect();
    });
    peer.on("message", (message) => {
      if (this.peer === peer) this.handleOacMessage(message);
    });
    peer.on("state", (avatar) => {
      if (this.peer !== peer) return;
      this.update({ avatar });
      if (avatar === "failed" || avatar === "disconnected" || avatar === "closed") this.failVideoOnDisconnect();
      if (avatar === "failed" || avatar === "disconnected") this.scheduleAvatarReconnect(peer);
      if (avatar === "connected") this.avatarAttempt = 0;
    });
    this.portraitMotion = new PortraitMotionPlanner();
    this.update({
      avatar: "signaling", remoteStream: null, portraitOverlay: undefined, portraitRenderer: undefined,
      portraitMotion: null, avatarMotions: [], avatarMotionState: null,
    });
    const webrtcId = makeWebrtcId(session.avatar.webrtc_id, this.avatarAttempt);
    try {
      await peer.connect(webrtcId, this.audioTrackForAvatar(), this.videoTrackForAvatar());
    } catch (err) {
      if (this.peer !== peer) return;
      const message = err instanceof Error ? err.message : String(err);
      this.note(message);
      if (err instanceof AvatarSignalingError &&
          (err.code === "PORTRAIT_AVATAR_UNAVAILABLE" || err.code === "INVALID_AVATAR_PORTRAIT"
            || err.code === "WHOLE_SCENE_UNAVAILABLE")) {
        const generation = this.generation;
        this.update({ phase: "ending" });
        await this.teardown();
        if (generation === this.generation) this.update({ phase: "error", sessionId: null, error: message });
        return;
      }
      this.update({ avatar: "failed", remoteStream: null, portraitOverlay: undefined, portraitRenderer: undefined });
      this.scheduleAvatarReconnect(peer);
    }
  }

  private scheduleAvatarReconnect(peer: AvatarPeer): void {
    if (this.peer !== peer || this.avatarRetryTimer || this.state.phase !== "running") return;
    const max = this.options.avatarReconnectAttempts ?? 3;
    if (this.avatarAttempt >= max) {
      this.note("数字人连接失败，已停止重试");
      return;
    }
    this.avatarAttempt += 1;
    const delay = Math.min(8000, 1000 * 2 ** (this.avatarAttempt - 1));
    // "disconnected" may recover by itself; only reconnect if it is still not connected later.
    this.avatarRetryTimer = setTimeout(() => {
      this.avatarRetryTimer = null;
      if (this.peer === peer && peer.connectionState !== "connected") void this.connectAvatar();
    }, delay);
  }

  private handleOacMessage(message: OacMessage): void {
    if (message.kind === "error") this.note(`数字人错误：${message.message}`);
    this.transcript({ type: "oac", message, atMs: Date.now() });
    const playback = playbackEvent(message, Boolean(this.settings?.webexAudio));
    if (playback) this.channel?.send("avatar.playback", playback, { requireOpen: true });
    if (this.state.portraitRenderer !== "painting_layers") return;
    if (message.kind === "avatar_text" && message.streamKey) {
      const cue = this.portraitMotion.update(message.streamKey, message.text, message.mode === "full_text",
        message.endOfSpeech, Date.now());
      if (cue !== undefined && cue !== this.state.portraitMotion) this.update({ portraitMotion: cue });
    }
    if (message.kind === "chat_signal" && message.signalType === "stream_cancel") this.clearPortraitMotion();
  }

  private clearPortraitMotion(): void {
    this.portraitMotion.cancel();
    if (this.state.portraitMotion) this.update({ portraitMotion: null });
  }

  fallbackPaintingLayers(): void {
    if (this.state.portraitRenderer === "painting_layers") {
      this.clearPortraitMotion();
      this.update({ portraitRenderer: "painting" });
    }
  }

  // ------------------------------------------------------------------------------------------ user actions

  sendText(text: string): boolean {
    const trimmed = text.trim();
    if (!trimmed || !this.peer) return false;
    const ids = this.peer.sendText(trimmed);
    if (!ids) return false;
    this.transcript({ type: "local_user", text: trimmed, streamKey: ids.streamKey, atMs: Date.now() });
    return true;
  }

  /** Ask the whole-photo avatar to play a preset motion; it starts with the next rendered chunk. */
  requestMotion(motion: string): boolean {
    if (!this.state.avatarMotions.some((option) => option.id === motion)) return false;
    return Boolean(this.channel?.send("avatar.motion", { motion }, { requireOpen: true }));
  }

  private handleMotionState(payload: AvatarMotionStatePayload): void {
    this.update({ avatarMotionState: payload });
    const label = this.state.avatarMotions.find((option) => option.id === payload.motion)?.label ?? payload.motion;
    if (payload.origin === "voice" && payload.accepted) this.note(`识别到动作指令：${label}`);
    if (!payload.accepted) this.note(`动作「${label}」未执行${payload.reason ? `：${payload.reason}` : ""}`);
  }

  // ------------------------------------------------------------------------------------------ PPT presenter

  /** Enabled skill documents (SKILL.md text). Sent now and after every (re)connect of the control channel. */
  setSkills(texts: readonly string[]): void {
    this.skillTexts = [...texts];
    this.refreshPresentationMedia();
    this.syncSkills();
  }

  private websiteFor(presentation: PresentationView | null): PresentationWebsiteStage | null {
    const upload = presentation?.sourceRequestId ? this.presentationMediaUploads.get(presentation.sourceRequestId) : null;
    if (!upload) return null;
    // The directive must still be enabled and unchanged from the time this exact upload began.
    if (upload.website && upload.website.slide === presentation?.currentSlide) {
      const current = deckWebsite(upload.path, this.skillTexts);
      if (current?.slide !== upload.website.slide || current.site !== upload.website.site ||
          current.narrate !== upload.website.narrate) return null;
      const site = websiteOnStage(presentation, current);
      if (!site) return null;
      if (!upload.websiteNarration) return { site };
      const cue = presentation?.website;
      return cue?.site === site ? { site, cue } : null;
    }
    const preview = websitePreviewOnStage(presentation, upload.previews);
    if (!preview) return null;
    const current = websitePreviewOnStage(presentation, deckWebsitePreviews(upload.path, this.skillTexts));
    return current && current.sites.length === preview.sites.length &&
      current.sites.every((site, index) => site === preview.sites[index]) ? { preview } : null;
  }

  private videoFor(presentation: PresentationView | null): PresentationVideoCue | null {
    const id = presentation?.videoId;
    if (!id || presentation.status !== "presenting" || this.finishedVideos.has(id)) return null;
    const source = presentation.sourceRequestId;
    if (source && this.pendingVideoUploads.has(source)) return null;
    const upload = source ? this.presentationMediaUploads.get(source) : null;
    const selected = upload?.videos.find((video) => video.slide === presentation.currentSlide);
    const authorized = selected && upload && deckVideos(upload.path, this.skillTexts)
      .find((video) => video.slide === selected.slide && video.path === selected.path);
    return {
      id, path: authorized ? authorized.path : null,
      ...(authorized?.audio && selected?.audio ? { audio: true as const } : {}),
    };
  }

  private refreshPresentationMedia(): void {
    const { presentation } = this.state;
    const presentationWebsite = this.websiteFor(presentation);
    const presentationVideo = this.videoFor(presentation);
    if (presentationWebsite?.site !== this.state.presentationWebsite?.site ||
      presentationWebsite?.preview !== this.state.presentationWebsite?.preview ||
      presentationWebsite?.cue !== this.state.presentationWebsite?.cue || presentationVideo?.id !== this.state.presentationVideo?.id ||
      presentationVideo?.path !== this.state.presentationVideo?.path || presentationVideo?.audio !== this.state.presentationVideo?.audio) {
      this.update({ presentationWebsite, presentationVideo });
    }
  }

  presentationWebsiteContent(id: string, sections: PresentationWebsiteSection[]): boolean {
    const cue = this.websiteFor(this.state.presentation)?.cue;
    if (cue?.id !== id || cue.section != null) return false;
    return Boolean(this.channel?.send("presentation.website_content", { website_id: id, sections }, { requireOpen: true }));
  }

  presentationWebsitePosition(id: string, section: number, status: PresentationWebsitePositionPayload["status"]): void {
    const cue = this.websiteFor(this.state.presentation)?.cue;
    if (cue?.id !== id || cue.section !== section) return;
    this.channel?.send("presentation.website_position", { website_id: id, section, status }, { requireOpen: true });
  }

  presentationVideoStatus(id: string, status: PresentationVideoStatus): boolean {
    if (this.state.presentation?.videoId !== id || this.finishedVideos.has(id)) return false;
    if (!this.channel?.send("presentation.video_status", { video_id: id, status })) return false;
    this.finishPresentationVideo(id);
    return true;
  }

  private finishPresentationVideo(id: string): void {
    this.finishedVideos.add(id);
    this.update({ presentationVideo: null });
  }

  private failVideoOnDisconnect(): void {
    const id = this.state.presentation?.videoId;
    if (id && this.state.phase === "running") this.presentationVideoStatus(id, "error");
  }

  private syncSkills(): void {
    const skills: SkillDocument[] = [];
    for (const text of this.skillTexts) {
      const parsed = parseSkill(text);
      if (parsed.ok) skills.push(skillForSync(parsed.skill));
    }
    this.channel?.send("skill.sync", { skills }, { requireOpen: true });
  }

  /** Asks the avatar (and through it the LLM) to present, exactly as if the user had said it. */
  startPresentation(): boolean {
    return this.sendText("请按照技能文档，打开并讲解这份 PPT。");
  }

  /** Presenter buttons. Everything except "resume" first stops the reply that is playing. */
  presentationControl(action: PresentationAction, slide?: number): boolean {
    const channel = this.channel;
    if (!channel) return false;
    if (action !== "resume") this.interrupt();
    const sent = channel.send("presentation.control", slide === undefined ? { action } : { action, slide }, { requireOpen: true });
    const id = this.state.presentation?.videoId;
    if (sent && action !== "resume" && id) this.finishPresentationVideo(id);
    return Boolean(sent);
  }

  async slideImage(url: string): Promise<Blob> {
    const session = this.session;
    const settings = this.settings;
    if (!session || !settings) throw new Error("会话未开始");
    return fetchSlideImage(settings.baseUrl, url, session.session_token);
  }

  private async handleFileRequest(event: ServerEventOf<"presentation.file_request">): Promise<void> {
    const { request_id, path, max_bytes, upload_url } = event.payload;
    const channel = this.channel;
    const session = this.session;
    const settings = this.settings;
    if (!channel || !session || !settings) return;
    const refuse = (status: "denied" | "not_found" | "too_large" | "unsupported" | "error", message: string) => {
      channel.send("presentation.file_status", { request_id, status, message: message.slice(0, 256) });
      this.note(`没有打开 PPT：${message}`);
    };
    // The path comes from the LLM: only files the user named in an enabled skill are ever read.
    if (!isAllowedDeckPath(path, this.skillTexts)) {
      refuse("denied", "这个路径不在已启用的技能文档里");
      return;
    }
    const files = this.options.presentationFiles;
    if (!files) {
      refuse("unsupported", "浏览器版不能读取本地文件，请使用桌面版");
      return;
    }
    let result: Awaited<ReturnType<DesktopPresentationApi["read"]>>;
    try {
      result = await files.read(path, max_bytes);
    } catch (err) {
      refuse("error", err instanceof Error ? err.message : String(err));
      return;
    }
    if (!result.ok) {
      refuse(result.status, result.message);
      return;
    }
    if (this.session !== session) return;
    try {
      const ids = new URL(upload_url, settings.baseUrl).searchParams.getAll("request_id");
      const bound = ids.length === 1 && ids[0] === request_id;
      const website = bound ? deckWebsite(path, this.skillTexts) : null;
      const previews = bound && files.showWebsite ? deckWebsitePreviews(path, this.skillTexts) : [];
      const videos = bound && files.openVideo && files.closeVideo ? deckVideos(path, this.skillTexts) : [];
      const websiteNarration = Boolean(website?.narrate && this.supportsWebsiteNarration &&
        files.websiteSections && files.scrollWebsite);
      if (videos.length > 0) this.pendingVideoUploads.add(request_id);
      channel.send("presentation.file_status", { request_id, status: "uploading" });
      this.note(`正在上传 PPT：${result.name}（${(result.data.byteLength / 1048576).toFixed(1)} MB）`);
      const target = presentationUploadUrl(settings.baseUrl, upload_url, videos.map(({ slide }) => slide),
        websiteNarration ? website?.slide : undefined);
      await uploadPresentation(settings.baseUrl, target, session.session_token, result.data);
      if ((website || previews.length > 0 || videos.length > 0) && this.session === session) {
        this.presentationMediaUploads.set(request_id, { path, website, websiteNarration, previews, videos });
        if (this.presentationMediaUploads.size > 8) {
          const oldest = this.presentationMediaUploads.keys().next().value;
          if (oldest !== undefined) this.presentationMediaUploads.delete(oldest);
        }
      }
    } catch (err) {
      if (this.session === session) refuse("error", err instanceof Error ? err.message : String(err));
    } finally {
      if (this.session === session) {
        this.pendingVideoUploads.delete(request_id);
        // A ready/presenting state may arrive over WebSocket before the HTTP response.
        this.refreshPresentationMedia();
      }
    }
  }

  /** Interrupt button: tells the orchestrator (cancels LLM turns) and the avatar (stops speech). */
  interrupt(): void {
    this.clearPortraitMotion();
    this.channel?.send("control.interrupt", { reason: "user_button" });
    this.peer?.interrupt();
  }

  /** WebRTC stats of the avatar connection (HUD diagnostics only). */
  async avatarStats(): Promise<RTCStatsReport | null> {
    return (await this.peer?.getStats()) ?? null;
  }

  // ------------------------------------------------------------------------------------------ perception

  private async startPerception(): Promise<void> {
    const video = this.cameraVideo;
    if (!video || this.perceptionVideo === video) return;
    this.perceptionVideo = video;
    const epoch = this.mediaEpoch;
    if (!this.perception) {
      this.update({ perception: { state: "loading", message: "正在加载 MediaPipe 模型…", lastDetection: null } });
    }
    try {
      // Loaded lazily: MediaPipe is large and only needed once a camera is available.
      const { PerceptionAggregator } = await import("@da/perception-client");
      const perception = await this.loadPerception();
      if (epoch !== this.mediaEpoch) {
        perception.close();
        return;
      }
      this.perception = perception;
      // Camera switched off (or reopened) while loading: the models stay loaded for the next start.
      if (this.cameraVideo !== video) return;
      const aggregator = new PerceptionAggregator();
      perception.start(video, (frame) => {
        for (const emission of aggregator.process(frame)) {
          this.channel?.sendPerception(emission);
          if (emission.type === "perception.gesture") {
            this.updatePerceptionDetection(GESTURE_TEXT[emission.payload.gesture] ?? emission.payload.gesture);
          } else if (emission.type === "perception.pose") {
            this.updatePerceptionDetection(emission.payload.state === "start" ? "举手" : "放下手");
          }
        }
      }, (err) => {
        if (this.perception !== perception) return;
        const message = err instanceof Error ? err.message : String(err);
        this.note(`本地感知已停止：${message}`);
        this.update({ perception: { state: "error", message: `本地感知出错：${message}`, lastDetection: null } });
      });
      this.update({ perception: { state: "running", message: null, lastDetection: null, delegate: perception.delegate } });
    } catch (err) {
      if (epoch === this.mediaEpoch) this.perceptionLoad = null;
      if (epoch !== this.mediaEpoch || this.cameraVideo !== video) return;
      const message = err instanceof Error ? err.message : String(err);
      this.update({ perception: { state: "error", message: `本地感知不可用：${message}`, lastDetection: null } });
    }
  }

  /** One MediaPipe instance per session, shared by every camera (re)open. */
  private loadPerception(): Promise<MediaPipePerception> {
    this.perceptionLoad ??= import("@da/perception-client").then(({ MediaPipePerception }) =>
      MediaPipePerception.create(this.options.mediapipe),
    );
    return this.perceptionLoad;
  }

  private updatePerceptionDetection(label: string): void {
    this.update({ perception: { ...this.state.perception, lastDetection: label, detectedAtMs: Date.now() } });
  }
}
