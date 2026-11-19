import { useEffect, useMemo, useState } from "react";
import { SessionController } from "../lib/sessionController.js";
import { browserStore, loadSettings, saveSettings, type Settings } from "../lib/settings.js";
import { ConsentPanel } from "./ConsentPanel.js";
import { MediaView } from "./MediaView.js";
import { SettingsPanel } from "./SettingsPanel.js";
import { StatusBar } from "./StatusBar.js";
import { TranscriptPanel } from "./TranscriptPanel.js";
import { useSessionState } from "./useController.js";

const APP_VERSION = "0.1.0";
const isTauri = typeof window !== "undefined" && "__TAURI_INTERNALS__" in window;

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

export function App() {
  const controller = useMemo(() => {
    const models = mediapipeModels();
    return new SessionController({
      appVersion: APP_VERSION,
      isTauri,
      mediapipe: { mirrored: false, ...(models ? { models } : {}) },
    });
  }, []);
  const state = useSessionState(controller);
  const [settings] = useState<Settings>(() =>
    loadSettings(browserStore(), (import.meta.env.VITE_ORCHESTRATOR_URL as string | undefined) ?? undefined),
  );

  useEffect(() => {
    const onUnload = () => void controller.stop();
    window.addEventListener("beforeunload", onUnload);
    return () => {
      window.removeEventListener("beforeunload", onUnload);
      void controller.stop();
    };
  }, [controller]);

  const active = state.phase === "starting" || state.phase === "running";

  const start = (next: Settings) => {
    try {
      saveSettings(browserStore(), next);
    } catch {
      // storage unavailable: keep in memory only
    }
    void controller.start(next);
  };

  return (
    <div className="app">
      <header>
        <h1>DigitalAvatar</h1>
        <StatusBar state={state} />
      </header>
      <main>
        <div className="stage">
          <MediaView stream={state.remoteStream} className="avatar" placeholder="数字人画面" />
          <MediaView stream={state.cameraStream} muted mirrored className="preview" placeholder="本地摄像头预览" />
          <div className="actions">
            {active ? (
              <>
                <button className="danger" onClick={() => controller.interrupt()} disabled={state.phase !== "running"}>
                  打断
                </button>
                <button onClick={() => void controller.stop()}>结束会话</button>
              </>
            ) : null}
            <span className="perception">
              本地感知：
              {state.perception.state === "running"
                ? `运行中${state.perception.lastDetection ? `（最近：${state.perception.lastDetection}）` : ""}`
                : state.perception.state === "loading"
                  ? "加载中"
                  : state.perception.state === "error"
                    ? state.perception.message
                    : "未启动"}
            </span>
          </div>
          {state.fusionSummary && <p className="hint">融合状态：{state.fusionSummary}</p>}
          {state.error && <p className="error">{state.error}</p>}
        </div>
        <aside>
          {!active && <SettingsPanel initial={settings} disabled={active} onStart={start} />}
          <ConsentPanel state={state} onChange={(patch) => void controller.setConsent(patch)} />
          <TranscriptPanel
            entries={state.transcript.entries}
            canSend={state.dataChannelOpen}
            onSend={(text) => controller.sendText(text)}
          />
        </aside>
      </main>
    </div>
  );
}
