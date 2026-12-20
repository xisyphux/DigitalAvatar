import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { albumPortraitMode, albumVoice, type AlbumPortraitMode } from "../lib/album.js";
import { previewVoice } from "../lib/api.js";
import { currentCaption } from "../lib/captions.js";
import { contextHistory, indexedDbConversations, transcriptMessages } from "../lib/conversations.js";
import { currentShell, desktopApi, macWindowButtons, uiPlatform } from "../lib/desktopBridge.js";
import { adjacentMode, modeSpec, planModeChange, type ModeId } from "../lib/modes.js";
import { loadPreferences, savePreferences, type Preferences } from "../lib/preferences.js";
import { presentationOnStage } from "../lib/presentation.js";
import { enabledSkillTexts } from "../lib/skillStore.js";
import type { PortraitRenderer } from "../lib/portraitCrop.js";
import { SessionController } from "../lib/sessionController.js";
import type { TranscriptEntry } from "../lib/transcript.js";
import {
  browserStore,
  loadSettings,
  localTokenStore,
  normalizeBaseUrl,
  saveSettings,
  saveWebexAudio,
  vaultTokenStore,
  type Settings,
} from "../lib/settings.js";
import { voiceParams, type VoiceParams, type VoiceSettings } from "../lib/voices.js";
import { AlbumPhotoStage } from "./AlbumPhotoStage.js";
import { AvatarMotionPanel } from "./AvatarMotionPanel.js";
import { AlbumSheet } from "./AlbumSheet.js";
import { CameraControls } from "./CameraControls.js";
import { ConsentAlert } from "./ConsentAlert.js";
import { useNow, useTransient } from "./hooks.js";
import { Sidebar } from "./Sidebar.js";
import { MediaView } from "./MediaView.js";
import { CaptionView, GestureTag, Hud, StagePlaceholder, Toast } from "./Overlays.js";
import { SearchSheet } from "./SearchSheet.js";
import { SettingsSheet } from "./SettingsSheet.js";
import { SkillSheet, type SkillDraft } from "./SkillSheet.js";
import { SlideStage } from "./SlideStage.js";
import { TopBar } from "./TopBar.js";
import { TranscriptSheet } from "./TranscriptSheet.js";
import { useAlbum, type AlbumPhoto } from "./useAlbum.js";
import { useSessionState } from "./useController.js";
import { useAvSync } from "./useAvSync.js";
import { useConversations } from "./useConversations.js";
import { useSkillLibrary } from "./useSkillLibrary.js";
import { VoiceOptions } from "./VoiceOptions.js";

const APP_VERSION = "0.1.0";
const desktop = desktopApi();
const store = browserStore();
const tokens = desktop ? vaultTokenStore(desktop.token) : localTokenStore(store);
const conversationRepository = indexedDbConversations();

type SheetId = "search" | "settings" | "transcript" | "album" | "skills";

type PendingDelete =
  | { kind: "conversation"; id: string; title: string }
  | { kind: "conversations" }
  | { kind: "skill"; name: string };

const portraitModes = [
  { value: "whole_scene", label: "整图渲染" },
  { value: "painting", label: "画作口型（保留笔触）" },
] as const satisfies readonly { value: AlbumPortraitMode; label: string }[];

interface PortraitConsent {
  photo: AlbumPhoto;
  settings: Settings;
  renderer: AlbumPortraitMode;
  paintingMotion: boolean;
  voice: VoiceSettings;
  actionClip?: File;
}

interface ConversationPortrait {
  name: string;
  url: string;
  renderer?: PortraitRenderer;
  actionClip?: File;
}

function mediapipeModels() {
  const base = import.meta.env.VITE_MEDIAPIPE_MODEL_BASE as string | undefined;
  if (!base) return undefined;
  const root = base.replace(/\/+$/, "");
  return {
    gestureRecognizer: `${root}/gesture_recognizer.task`,
    faceLandmarker: `${root}/face_landmarker.task`,
    poseLandmarker: `${root}/pose_landmarker_lite.task`,
  };
}

function isEditable(target: EventTarget | null): boolean {
  return target instanceof HTMLElement && target.closest("input, textarea, select, button, [contenteditable]") !== null;
}

function message(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

function serverLabel(baseUrl: string): string {
  try {
    return new URL(baseUrl).host || baseUrl;
  } catch {
    return baseUrl || "未设置服务器";
  }
}

export function App() {
  const [preferences, setPreferences] = useState<Preferences>(() => loadPreferences(store));
  // Created once (empty deps); later mode changes go through applyMode.
  const controller = useMemo(() => {
    const models = mediapipeModels();
    return new SessionController({
      appVersion: APP_VERSION,
      shell: currentShell(desktop),
      camera: modeSpec(preferences.mode).camera,
      mediapipe: { mirrored: false, ...(models ? { models } : {}) },
      presentationFiles: desktop?.presentation ?? null,
    });
  }, []);
  const state = useSessionState(controller);
  const [settings, setSettings] = useState<Settings>(() =>
    loadSettings(store, (import.meta.env.VITE_ORCHESTRATOR_URL as string | undefined) ?? undefined),
  );
  const [sheet, setSheet] = useState<SheetId | null>(null);
  const [diagnosticsOpen, setDiagnosticsOpen] = useState(false);
  const [pendingMode, setPendingMode] = useState<ModeId | null>(null);
  const [pendingPortrait, setPendingPortrait] = useState<PortraitConsent | null>(null);
  const [conversationPortrait, setConversationPortrait] = useState<ConversationPortrait | null>(null);
  const [formError, setFormError] = useState<string | null>(null);
  const [tokenNote, setTokenNote] = useState<string | null>(null);
  const [dismissedError, setDismissedError] = useState<string | null>(null);
  const [portraitPreferenceFailed, setPortraitPreferenceFailed] = useState(false);
  const [fullscreen, setFullscreen] = useState(() => document.fullscreenElement !== null);
  const [fullscreenError, setFullscreenError] = useState<string | null>(null);
  // Frame-upload consent lives in memory only: asked again on every launch.
  const uploadConsented = useRef(false);
  const skills = useSkillLibrary(desktop, store);
  const [skillDraft, setSkillDraft] = useState<SkillDraft | null>(null);
  const conversations = useConversations(conversationRepository);
  const [pendingDelete, setPendingDelete] = useState<PendingDelete | null>(null);
  // Server session whose transcript is on screen; outlives the call so its last turns are still saved.
  const [lastRunKey, setLastRunKey] = useState<string | null>(null);
  // Deck the user closed with "结束讲解"; it reappears when a talk starts again.
  const [hiddenDeck, setHiddenDeck] = useState<string | null>(null);

  const active = state.phase === "starting" || state.phase === "running";
  const running = state.phase === "running";
  const locked = active || state.phase === "ending";
  const album = useAlbum({ paused: locked || sheet === "album" || pendingPortrait !== null });
  const photo = album.currentPhoto;
  const stagePhoto = locked ? conversationPortrait : photo;
  const photoAction = !locked && photo ? (photo.interactive ? "与这张照片对话" : "选择可对话角色") : undefined;
  const now = useNow(state.startedAtMs !== null);
  const [avatarVideo, setAvatarVideo] = useState<HTMLVideoElement | null>(null);
  const avatarStats = useCallback(() => controller.avatarStats(), [controller]);
  const onAudioOutputError = useCallback((message: string) => void controller.audioRoutingFailed(message), [controller]);
  const fallbackPaintingLayers = useCallback(() => controller.fallbackPaintingLayers(), [controller]);

  // Restores a remembered token once at launch.
  useEffect(() => {
    if (!settings.rememberToken) return;
    let cancelled = false;
    tokens
      .load()
      .then((token) => {
        if (!cancelled && token) setSettings((s) => (s.clientToken ? s : { ...s, clientToken: token }));
      })
      .catch((err: unknown) => setTokenNote(`读取已保存的令牌失败：${message(err)}`));
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    savePreferences(store, preferences);
  }, [preferences]);

  const skillTexts = useMemo(() => enabledSkillTexts(skills.skills), [skills.skills]);
  useEffect(() => {
    controller.setSkills(skillTexts);
  }, [controller, skillTexts]);

  useEffect(() => {
    if (state.sessionId) setLastRunKey(state.sessionId);
  }, [state.sessionId]);
  const runKey = state.sessionId ?? lastRunKey;

  // Copies finished turns of the call into the active conversation (created by the first one).
  const { record } = conversations;
  useEffect(() => {
    if (!runKey) return;
    const final = !(state.phase === "starting" || state.phase === "running");
    record(transcriptMessages(state.transcript.entries, runKey, final));
  }, [record, runKey, state.phase, state.transcript.entries]);

  const presentationStatus = state.presentation?.status;
  useEffect(() => {
    if (presentationStatus === "presenting" || presentationStatus === "loading") setHiddenDeck(null);
  }, [presentationStatus]);

  useEffect(() => {
    if (!locked) setConversationPortrait(null);
  }, [locked]);

  useEffect(() => {
    const onFullscreenChange = () => setFullscreen(document.fullscreenElement !== null);
    document.addEventListener("fullscreenchange", onFullscreenChange);
    return () => document.removeEventListener("fullscreenchange", onFullscreenChange);
  }, []);

  useEffect(() => {
    const onUnload = () => void controller.stop();
    window.addEventListener("beforeunload", onUnload);
    return () => {
      window.removeEventListener("beforeunload", onUnload);
      void controller.stop();
    };
  }, [controller]);

  const applyMode = useCallback(
    async (mode: ModeId) => {
      const spec = modeSpec(mode);
      setPreferences((p) => ({ ...p, mode }));
      // Revoke upload before closing the camera; open the camera before granting upload.
      if (!spec.cameraUpload) await controller.setConsent({ camera_upload: false });
      await controller.setCamera(spec.camera);
      if (spec.cameraUpload) await controller.setConsent({ camera_upload: true });
    },
    [controller],
  );

  const requestMode = useCallback(
    (mode: ModeId) => {
      const plan = planModeChange(preferences.mode, mode, uploadConsented.current);
      if (plan.kind === "apply") void applyMode(plan.mode);
      else if (plan.kind === "confirm") setPendingMode(plan.mode);
    },
    [applyMode, preferences.mode],
  );

  const updateSettings = (patch: Partial<Settings>) => {
    setSettings((s) => ({ ...s, ...patch }));
    setFormError(null);
    if ("webexAudio" in patch) {
      try { saveWebexAudio(store, patch.webexAudio); }
      catch { setFormError("无法保存 Webex 音频设置。"); }
    }
    if (patch.rememberToken === false) {
      setTokenNote(null);
      void tokens.clear().catch((err: unknown) => setTokenNote(`清除令牌失败：${message(err)}`));
    }
  };

  const settingsForStart = (): Settings | null => {
    try {
      if (!settings.clientToken.trim()) throw new Error("请先填写客户端访问令牌");
      return { ...settings, baseUrl: normalizeBaseUrl(settings.baseUrl), clientToken: settings.clientToken.trim() };
    } catch (err) {
      setFormError(message(err));
      setSheet("settings");
      return null;
    }
  };

  const startConversation = (next: Settings, portrait?: AlbumPhoto, renderer?: PortraitRenderer, voice?: VoiceParams, actionClip?: File) => {
    setSheet(null);
    setFormError(null);
    setDismissedError(null);
    setPortraitPreferenceFailed(false);
    setSettings(next);
    setConversationPortrait(portrait ? { name: portrait.name, url: portrait.url, renderer, actionClip } : null);
    const crop = renderer === "painting" || renderer === "painting_layers" ? portrait?.portraitCrop : undefined;
    const history = conversations.active ? contextHistory(conversations.active.messages) : undefined;
    void controller.start(next, portrait?.blob, crop, renderer, voice, history);
    void saveSettings(store, tokens, next)
      .then((saved) => setTokenNote(saved.token && !saved.token.persisted ? saved.token.reason : null))
      .catch((err: unknown) => setTokenNote(`保存设置失败：${message(err)}`));
  };

  const onShutter = () => {
    if (active) {
      void controller.stop();
      return;
    }
    if (locked || album.loading || pendingPortrait || pendingMode) return;
    if (photo && !photo.interactive) {
      setSheet("album");
      return;
    }
    const next = settingsForStart();
    if (!next) return;
    if (photo) setPendingPortrait({
      photo,
      settings: next,
      renderer: albumPortraitMode(photo),
      paintingMotion: photo.paintingMotion === true,
      voice: albumVoice(photo),
    });
    else startConversation(next);
  };

  const newConversation = useCallback(() => {
    if (locked) return;
    conversations.select(null);
    controller.clearTranscript();
  }, [controller, conversations, locked]);

  const selectConversation = (id: string) => {
    if (locked && id !== conversations.activeId) return;
    if (id !== conversations.activeId) {
      conversations.select(id);
      controller.clearTranscript();
    }
    setSheet("transcript");
  };

  const confirmDelete = (target: PendingDelete) => {
    setPendingDelete(null);
    if (target.kind === "skill") {
      void skills.remove(target.name).then((removed) => {
        if (removed) setSkillDraft(null);
      });
      return;
    }
    const clearsActive = target.kind === "conversations" || target.id === conversations.activeId;
    if (clearsActive && locked) return;
    if (target.kind === "conversations") conversations.removeAll();
    else conversations.remove(target.id);
    if (clearsActive) controller.clearTranscript();
  };

  const toggleFullscreen = async () => {
    setFullscreenError(null);
    try {
      if (document.fullscreenElement) await document.exitFullscreen();
      else await document.documentElement.requestFullscreen();
    } catch {
      setFullscreenError("无法切换全屏，请使用窗口的全屏按钮。");
    }
  };

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const blocked = pendingPortrait || pendingMode || pendingDelete;
      if ((e.metaKey || e.ctrlKey) && !e.shiftKey && !e.altKey && !blocked && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setSheet((current) => (current === "search" ? null : "search"));
        return;
      }
      if ((e.metaKey || e.ctrlKey) && e.shiftKey && !e.altKey && !blocked) {
        const key = e.key.toLowerCase();
        if (key === "s") {
          e.preventDefault();
          setPreferences((p) => ({ ...p, sidebarCollapsed: !p.sidebarCollapsed }));
          return;
        }
        if (key === "o") {
          e.preventDefault();
          newConversation();
          return;
        }
      }
      if (e.key === "Escape") {
        if (pendingDelete) setPendingDelete(null);
        else if (pendingPortrait) setPendingPortrait(null);
        else if (pendingMode) setPendingMode(null);
        else if (sheet) setSheet(null);
        else setDiagnosticsOpen(false);
        return;
      }
      if (sheet || blocked || isEditable(e.target) || e.metaKey || e.ctrlKey || e.altKey) return;
      if (e.key === " " && running) {
        e.preventDefault();
        controller.interrupt();
      } else if ((e.key === "PageDown" || e.key === "PageUp") && state.presentation?.currentSlide) {
        e.preventDefault();
        controller.presentationControl(e.key === "PageDown" ? "next" : "previous");
      } else if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
        e.preventDefault();
        requestMode(adjacentMode(preferences.mode, e.key === "ArrowLeft" ? -1 : 1));
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [controller, newConversation, pendingDelete, pendingMode, pendingPortrait, preferences.mode, requestMode, running,
    sheet, state.presentation?.currentSlide]);

  const caption = preferences.captions && active ? currentCaption(state.transcript.entries) : null;
  const visibleCaption = useTransient(
    caption,
    caption ? `${caption.key}:${caption.text}` : null,
    4000,
    caption?.pending ?? false,
  );
  const detection = running ? state.perception.lastDetection : null;
  const detectionKey = detection ? `${detection}:${state.perception.detectedAtMs ?? 0}` : null;
  const gesture = useTransient(detection, detectionKey, 2200);
  const errorText = state.error && state.error !== dismissedError ? state.error : null;
  let negotiatedRenderer: "整图渲染" | "画作口型" | "画作口型 · 头肩动作" | "仅语音" | undefined;
  let animationStatus: string | undefined;
  if (running && conversationPortrait && state.remoteStream) {
    if (state.portraitOverlay == null) {
      negotiatedRenderer = "仅语音";
      if (conversationPortrait.renderer === "whole_scene") {
        animationStatus = "服务器未提供整图动画，当前仅语音";
      } else {
        animationStatus = state.portraitRenderer === undefined
          ? "服务器未启用画作口型，当前仅语音"
          : "服务器未提供可用的画作动画，当前仅语音";
      }
    } else if (state.portraitRenderer === "painting_layers") {
      negotiatedRenderer = "画作口型 · 头肩动作";
    } else if (state.portraitRenderer === "painting") {
      negotiatedRenderer = "画作口型";
      if (conversationPortrait.renderer === "painting_layers") animationStatus = "分层头肩动作当前不可用，已保留画作口型";
    } else if (state.portraitRenderer === "whole_scene") {
      negotiatedRenderer = "整图渲染";
    }
  }
  const hudVisible = preferences.hud && active;
  const presentation = state.presentation;
  const onStage = active && presentation !== null && presentationOnStage(presentation)
    && !(hiddenDeck !== null && hiddenDeck === presentation.deckId);
  const website = running && state.control === "open" && state.avatar === "connected" && state.dataChannelOpen
    ? state.presentationWebsite : null;
  const loadSlideImage = useCallback((url: string) => controller.slideImage(url), [controller]);
  const onPresentationVideoStatus = useCallback((id: string, status: "ended" | "error") => {
    controller.presentationVideoStatus(id, status);
  }, [controller]);
  const onWebsiteContent = useCallback<Parameters<typeof SlideStage>[0]["onWebsiteContent"]>(
    (id, sections) => controller.presentationWebsiteContent(id, sections), [controller]);
  const onWebsitePosition = useCallback<Parameters<typeof SlideStage>[0]["onWebsitePosition"]>(
    (id, section, status) => controller.presentationWebsitePosition(id, section, status), [controller]);
  const avDiagnostics = useAvSync(hudVisible, avatarVideo, state.remoteStream, avatarStats);

  // Saved turns of the active conversation, then this call's live transcript (with its pending lines).
  const activeConversation = conversations.active;
  const transcriptEntries = useMemo(() => {
    const live = state.transcript.entries;
    const liveIds = new Set(runKey ? live.map((e) => `${runKey}:${e.id}`) : []);
    const saved: TranscriptEntry[] = (activeConversation?.messages ?? [])
      .filter((m) => !liveIds.has(m.id))
      .map((m) => ({ id: `saved:${m.id}`, speaker: m.role, text: m.text, pending: false, atMs: m.atMs }));
    return [...saved, ...live];
  }, [activeConversation, runKey, state.transcript.entries]);
  const conversationError = conversations.error;

  return (
    <div
      className="app"
      data-platform={uiPlatform(desktop)}
      data-mac-buttons={macWindowButtons(desktop) ?? undefined}
      data-phase={state.phase}
      data-presenting={onStage}
      data-sidebar={preferences.sidebarCollapsed ? "collapsed" : "expanded"}
    >
      <Sidebar
        collapsed={preferences.sidebarCollapsed}
        onToggleCollapsed={() => setPreferences((p) => ({ ...p, sidebarCollapsed: !p.sidebarCollapsed }))}
        activeSheet={sheet}
        onOpenSheet={(next) => {
          setSheet((current) => (current === next ? null : next));
          if (next === "skills") void skills.reload();
        }}
        enabledSkills={skillTexts.length}
        serverLabel={serverLabel(settings.baseUrl)}
        conversations={conversations.list}
        activeConversationId={conversations.activeId}
        locked={locked}
        onNewConversation={newConversation}
        onSelectConversation={selectConversation}
        onRenameConversation={conversations.rename}
        onPinConversation={conversations.setPinned}
        onDeleteConversation={(id) => {
          const target = conversations.list.find((c) => c.id === id);
          if (target) setPendingDelete({ kind: "conversation", id, title: target.title });
        }}
      />

      <div className="workspace">
        <main className="stage">
          {onStage && presentation && (
            <SlideStage view={presentation} loadImage={loadSlideImage} website={website}
              websiteApi={desktop?.presentation} onWebsiteContent={onWebsiteContent} video={state.presentationVideo}
              onWebsitePosition={onWebsitePosition}
              openVideo={desktop?.presentation.openVideo} closeVideo={desktop?.presentation.closeVideo}
              audioOutputDeviceId={state.audioOutputDeviceId}
              onVideoStatus={onPresentationVideoStatus} onControl={(action, slide) => {
              if (action === "stop") setHiddenDeck(presentation.deckId);
              controller.presentationControl(action, slide);
            }} />
          )}
          {stagePhoto ? (
            <AlbumPhotoStage photo={stagePhoto} stream={locked ? state.remoteStream : null}
              renderer={locked ? state.portraitRenderer : undefined}
              actionClip={running ? conversationPortrait?.actionClip : undefined}
              actionClipAvailable={state.avatar === "connected" && state.control === "open" && !state.latency.current}
              motionCue={state.portraitMotion}
              onLayerUnavailable={fallbackPaintingLayers}
              audioOutputDeviceId={state.audioOutputDeviceId} onAudioOutputError={onAudioOutputError}
              overlay={locked ? state.portraitOverlay : undefined} onVideoElement={setAvatarVideo} />
          ) : (
            <MediaView stream={state.remoteStream} className="avatar" onVideoElement={setAvatarVideo}
              audioOutputDeviceId={state.audioOutputDeviceId} onAudioOutputError={onAudioOutputError} />
          )}
          {locked && state.portraitRenderer === "whole_scene" && (
            <AvatarMotionPanel motions={state.avatarMotions} state={state.avatarMotionState}
              disabled={state.avatar !== "connected" || state.control !== "open"}
              onMotion={(motion) => controller.requestMotion(motion)} />
          )}
          {!state.remoteStream && (!stagePhoto || active) && <StagePlaceholder state={state} />}
          {animationStatus && <div className="album-animation-status" role="status">{animationStatus}</div>}
        </main>

        <TopBar
          state={state}
          now={now}
          portraitRenderer={negotiatedRenderer}
          diagnosticsOpen={diagnosticsOpen}
          onToggleDiagnostics={() => setDiagnosticsOpen((open) => !open)}
        />

        {hudVisible && <Hud state={state} av={avDiagnostics} portraitRenderer={negotiatedRenderer} />}
        {errorText && <Toast message={errorText} onDismiss={() => setDismissedError(state.error)} />}
        {!errorText && portraitPreferenceFailed && (
          <Toast message="照片的渲染方式或声音保存失败，本次通话仍按所选设置连接。" onDismiss={() => setPortraitPreferenceFailed(false)} />
        )}
        {!errorText && !portraitPreferenceFailed && fullscreenError && <Toast message={fullscreenError} onDismiss={() => setFullscreenError(null)} />}
        {!errorText && !portraitPreferenceFailed && !fullscreenError && conversationError && (
          <Toast message={conversationError} onDismiss={conversations.clearError} />
        )}
        {gesture && detectionKey && <GestureTag key={detectionKey} label={gesture} />}
        {visibleCaption && <CaptionView caption={visibleCaption} />}

        <CameraControls
          state={state}
          mode={preferences.mode}
          mirror={preferences.mirror}
          photoAction={photoAction}
          startDisabled={album.loading}
          fullscreen={fullscreen}
          onMode={requestMode}
          onShutter={onShutter}
          onInterrupt={() => controller.interrupt()}
          onToggleMicrophone={() => void controller.setConsent({ microphone: !state.consent.microphone })}
          onToggleFullscreen={!locked && (photo || fullscreen) ? () => void toggleFullscreen() : undefined}
        />

        {sheet === "settings" && (
          <SettingsSheet
            state={state}
            settings={settings}
            onSettings={updateSettings}
            formError={formError}
            tokenKind={tokens.kind}
            tokenNote={tokenNote}
            preferences={preferences}
            onPreferences={(patch) => setPreferences((p) => ({ ...p, ...patch }))}
            mode={preferences.mode}
            onMicrophone={(microphone) => void controller.setConsent({ microphone })}
            appVersion={APP_VERSION}
            desktop={desktop}
            conversationCount={conversations.list.length}
            onDeleteAllConversations={() => setPendingDelete({ kind: "conversations" })}
            onClose={() => setSheet(null)}
          />
        )}
        {sheet === "search" && (
          <SearchSheet
            conversations={conversations.list}
            activeId={conversations.activeId}
            locked={locked}
            onSelect={selectConversation}
            onClose={() => setSheet(null)}
          />
        )}
        {sheet === "transcript" && (
          <TranscriptSheet
            title={activeConversation?.title ?? "对话记录"}
            entries={transcriptEntries}
            canSend={state.dataChannelOpen}
            onSend={(text) => controller.sendText(text)}
            onClose={() => setSheet(null)}
          />
        )}
        {sheet === "skills" && (
          <SkillSheet
            library={skills}
            draft={skillDraft}
            onDraft={setSkillDraft}
            onDelete={(name) => setPendingDelete({ kind: "skill", name })}
            pathForFile={desktop ? (file) => desktop.presentation.pathForFile(file) : undefined}
            presentation={state.presentation}
            canStart={running && state.dataChannelOpen}
            onStart={() => {
              if (controller.startPresentation()) setSheet(null);
            }}
            onClose={() => setSheet(null)}
          />
        )}
        {sheet === "album" && (
          <AlbumSheet
            album={album}
            locked={locked}
            onStartDefault={() => {
              if (locked || pendingMode || pendingPortrait) return;
              const next = settingsForStart();
              if (next) startConversation(next);
            }}
            onClose={() => setSheet(null)}
          />
        )}
      </div>

      {pendingDelete && (
        <ConsentAlert
          title={pendingDelete.kind === "skill" ? "删除技能？" : pendingDelete.kind === "conversation" ? "删除对话？" : "删除全部对话？"}
          description={
            pendingDelete.kind === "skill"
              ? `将删除技能「${pendingDelete.name}」及其文件夹，此操作无法撤销。`
              : pendingDelete.kind === "conversation"
                ? `将删除「${pendingDelete.title}」，此操作无法撤销。`
                : `将删除本机保存的全部 ${conversations.list.length} 个对话，此操作无法撤销。`
          }
          allowLabel="删除"
          denyLabel="取消"
          destructive
          onAllow={() => confirmDelete(pendingDelete)}
          onDeny={() => setPendingDelete(null)}
        />
      )}
      {pendingMode && (
        <ConsentAlert
          onAllow={() => {
            uploadConsented.current = true;
            setPendingMode(null);
            void applyMode(pendingMode);
          }}
          onDeny={() => setPendingMode(null)}
        />
      )}
      {pendingPortrait && (
        <ConsentAlert
          title="与这张照片对话？"
          description={
            `确认后，完整照片“${pendingPortrait.photo.name}”将发送到 ${pendingPortrait.settings.baseUrl}。` +
            (pendingPortrait.renderer === "painting" && pendingPortrait.photo.portraitCrop
              ? "画作口型会使用已保存的人脸位置提示。"
              : "")
          }
          allowLabel="与这张照片对话"
          denyLabel="取消"
          onAllow={() => {
            const { photo, settings, renderer, paintingMotion, voice, actionClip } = pendingPortrait;
            const requested = renderer === "painting" && paintingMotion ? "painting_layers" : renderer;
            setPendingPortrait(null);
            startConversation(settings, photo, requested, voiceParams(voice), renderer === "whole_scene" ? actionClip : undefined);
            void Promise.all([
              album.setPortraitMode(photo.id, renderer, renderer === "painting" ? paintingMotion : undefined),
              album.setVoice(photo.id, voice),
            ]).then((saved) => {
              if (!saved.every(Boolean)) setPortraitPreferenceFailed(true);
            });
          }}
          onDeny={() => setPendingPortrait(null)}
        >
          <fieldset className="portrait-renderer-options">
            <legend>渲染方式</legend>
            {portraitModes.map(({ value, label }) => (
              <label key={value}>
                <input
                  type="radio"
                  name="portrait-renderer"
                  value={value}
                  checked={pendingPortrait.renderer === value}
                  onChange={() => setPendingPortrait({ ...pendingPortrait, renderer: value, actionClip: undefined })}
                />
                {label}
              </label>
            ))}
            {pendingPortrait.renderer === "painting" && <label className="portrait-motion-option">
              <input
                type="checkbox"
                name="portrait-motion"
                checked={pendingPortrait.paintingMotion}
                onChange={(event) => setPendingPortrait({ ...pendingPortrait, paintingMotion: event.currentTarget.checked })}
              />
              分层头肩动作
            </label>}
          </fieldset>
          {pendingPortrait.renderer === "whole_scene" && (
            <label className="portrait-action-file">
              Realita 动作片段（可选，本次通话，MP4 最长 10 秒）
              <input
                type="file"
                accept=".mp4,video/mp4"
                onChange={(event) => {
                  const actionClip = event.currentTarget.files?.[0];
                  setPendingPortrait((current) => current && { ...current, actionClip });
                }}
              />
            </label>
          )}
          <VoiceOptions
            value={pendingPortrait.voice}
            onChange={(voice) => setPendingPortrait((current) => current && { ...current, voice })}
            preview={(voice) => previewVoice(pendingPortrait.settings.baseUrl, pendingPortrait.settings.clientToken, voice)}
          />
        </ConsentAlert>
      )}
    </div>
  );
}
