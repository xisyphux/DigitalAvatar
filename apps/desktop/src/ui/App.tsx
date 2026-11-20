import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { currentCaption } from "../lib/captions.js";
import { currentShell, desktopApi, uiPlatform } from "../lib/desktopBridge.js";
import { adjacentMode, modeSpec, planModeChange, type ModeId } from "../lib/modes.js";
import { loadPreferences, savePreferences, type Preferences } from "../lib/preferences.js";
import { SessionController } from "../lib/sessionController.js";
import {
  browserStore,
  loadSettings,
  localTokenStore,
  normalizeBaseUrl,
  saveSettings,
  vaultTokenStore,
  type Settings,
} from "../lib/settings.js";
import { CameraControls } from "./CameraControls.js";
import { ConsentAlert } from "./ConsentAlert.js";
import { useNow, useTransient } from "./hooks.js";
import { MediaView } from "./MediaView.js";
import { CaptionView, GestureTag, Hud, StagePlaceholder, Toast } from "./Overlays.js";
import { SettingsSheet } from "./SettingsSheet.js";
import { TopBar } from "./TopBar.js";
import { TranscriptSheet } from "./TranscriptSheet.js";
import { useSessionState } from "./useController.js";
import { useAvSync } from "./useAvSync.js";

const APP_VERSION = "0.1.0";
const desktop = desktopApi();
const store = browserStore();
const tokens = desktop ? vaultTokenStore(desktop.token) : localTokenStore(store);

type SheetId = "settings" | "transcript";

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
    });
  }, []);
  const state = useSessionState(controller);
  const [settings, setSettings] = useState<Settings>(() =>
    loadSettings(store, (import.meta.env.VITE_ORCHESTRATOR_URL as string | undefined) ?? undefined),
  );
  const [sheet, setSheet] = useState<SheetId | null>(null);
  const [diagnosticsOpen, setDiagnosticsOpen] = useState(false);
  const [pendingMode, setPendingMode] = useState<ModeId | null>(null);
  const [formError, setFormError] = useState<string | null>(null);
  const [tokenNote, setTokenNote] = useState<string | null>(null);
  const [dismissedError, setDismissedError] = useState<string | null>(null);
  // Frame-upload consent lives in memory only: asked again on every launch.
  const uploadConsented = useRef(false);

  const active = state.phase === "starting" || state.phase === "running";
  const running = state.phase === "running";
  const now = useNow(state.startedAtMs !== null);
  const [avatarVideo, setAvatarVideo] = useState<HTMLVideoElement | null>(null);
  const avatarStats = useCallback(() => controller.avatarStats(), [controller]);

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
    if (patch.rememberToken === false) {
      setTokenNote(null);
      void tokens.clear().catch((err: unknown) => setTokenNote(`清除令牌失败：${message(err)}`));
    }
  };

  const onShutter = async () => {
    if (active) {
      void controller.stop();
      return;
    }
    if (state.phase === "ending") return;
    let next: Settings;
    try {
      if (!settings.clientToken.trim()) throw new Error("请先填写客户端访问令牌");
      next = { ...settings, baseUrl: normalizeBaseUrl(settings.baseUrl), clientToken: settings.clientToken.trim() };
    } catch (err) {
      setFormError(message(err));
      setSheet("settings");
      return;
    }
    setFormError(null);
    setDismissedError(null);
    setSettings(next);
    try {
      const saved = await saveSettings(store, tokens, next);
      setTokenNote(saved.token && !saved.token.persisted ? saved.token.reason : null);
    } catch (err) {
      setTokenNote(`保存设置失败：${message(err)}`);
    }
    void controller.start(next);
  };

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        if (pendingMode) setPendingMode(null);
        else if (sheet) setSheet(null);
        else setDiagnosticsOpen(false);
        return;
      }
      if (sheet || pendingMode || isEditable(e.target) || e.metaKey || e.ctrlKey || e.altKey) return;
      if (e.key === " " && running) {
        e.preventDefault();
        controller.interrupt();
      } else if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
        e.preventDefault();
        requestMode(adjacentMode(preferences.mode, e.key === "ArrowLeft" ? -1 : 1));
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [controller, pendingMode, preferences.mode, requestMode, running, sheet]);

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
  const hudVisible = preferences.hud && active;
  const avDiagnostics = useAvSync(hudVisible, avatarVideo, state.remoteStream, avatarStats);

  return (
    <div className="app" data-platform={uiPlatform(desktop)} data-phase={state.phase}>
      <main className="stage">
        <MediaView stream={state.remoteStream} className="avatar" onVideoElement={setAvatarVideo} />
        {!state.remoteStream && <StagePlaceholder state={state} />}
      </main>

      <TopBar
        state={state}
        now={now}
        diagnosticsOpen={diagnosticsOpen}
        onToggleDiagnostics={() => setDiagnosticsOpen((open) => !open)}
        onToggleMicrophone={() => void controller.setConsent({ microphone: !state.consent.microphone })}
        onOpenTranscript={() => setSheet("transcript")}
        onOpenSettings={() => setSheet("settings")}
      />

      {hudVisible && <Hud state={state} av={avDiagnostics} />}
      {errorText && <Toast message={errorText} onDismiss={() => setDismissedError(state.error)} />}
      {gesture && detectionKey && <GestureTag key={detectionKey} label={gesture} />}
      {visibleCaption && <CaptionView caption={visibleCaption} />}

      <CameraControls
        state={state}
        mode={preferences.mode}
        mirror={preferences.mirror}
        onMode={requestMode}
        onShutter={() => void onShutter()}
        onInterrupt={() => controller.interrupt()}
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
          onClose={() => setSheet(null)}
        />
      )}
      {sheet === "transcript" && (
        <TranscriptSheet
          entries={state.transcript.entries}
          canSend={state.dataChannelOpen}
          onSend={(text) => controller.sendText(text)}
          onClose={() => setSheet(null)}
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
    </div>
  );
}
