import { Hand, Maximize, Mic, MicOff, Minimize } from "lucide-react";
import { MODES, type ModeId } from "../lib/modes.js";
import type { SessionState } from "../lib/sessionController.js";
import { MediaView } from "./MediaView.js";

interface Props {
  state: SessionState;
  mode: ModeId;
  mirror: boolean;
  photoAction?: string;
  startDisabled: boolean;
  fullscreen: boolean;
  onMode(mode: ModeId): void;
  onShutter(): void;
  onInterrupt(): void;
  onToggleMicrophone(): void;
  onToggleFullscreen?: () => void;
}

/** iPhone Camera-style bottom bar: mode strip, then microphone (camera preview) · shutter · action. */
export function CameraControls({
  state, mode, mirror, photoAction, startDisabled, fullscreen, onMode, onShutter, onInterrupt, onToggleMicrophone,
  onToggleFullscreen,
}: Props) {
  const running = state.phase === "running";
  const busy = state.phase === "starting";
  const shutterLabel = running ? "结束会话" : busy ? "取消连接" : photoAction ?? "开始会话";
  const fullscreenLabel = fullscreen ? "退出全屏" : "全屏显示照片";
  const micOn = state.consent.microphone;
  const micLabel = micOn ? "关闭麦克风" : "打开麦克风";
  return (
    <footer className="bottombar">
      <nav className="modes" aria-label="模式">
        {MODES.map((m) => (
          <button
            key={m.id}
            type="button"
            className={`mode${m.id === mode ? " selected" : ""}`}
            aria-pressed={m.id === mode}
            title={m.description}
            onClick={() => onMode(m.id)}
          >
            {m.label}
          </button>
        ))}
      </nav>

      <div className="controls">
        <div className="thumb-slot">
          <button
            type="button"
            className={`thumb mic-toggle${micOn ? "" : " muted"}`}
            onClick={onToggleMicrophone}
            aria-pressed={!micOn}
            aria-label={micLabel}
            title={state.cameraStream ? `${micLabel}（预览仅在本机）` : micLabel}
          >
            {state.cameraStream && <MediaView stream={state.cameraStream} muted mirrored={mirror} />}
            <span className={state.cameraStream ? "thumb-mic-badge" : "thumb-mic-icon"}>
              {micOn ? <Mic size={state.cameraStream ? 12 : 20} /> : <MicOff size={state.cameraStream ? 12 : 20} />}
            </span>
          </button>
        </div>

        <button
          type="button"
          className={`shutter ${running ? "running" : busy ? "starting" : "idle"}`}
          onClick={onShutter}
          disabled={state.phase === "ending" || (startDisabled && !running && !busy)}
          aria-label={shutterLabel}
          title={shutterLabel}
        >
          <span className="shutter-core" />
        </button>

        <div className="action-slot">
          {running ? (
            <button
              type="button"
              className="round-btn"
              onClick={onInterrupt}
              aria-label="打断数字人"
              title="打断数字人（空格）"
            >
              <Hand size={22} />
            </button>
          ) : onToggleFullscreen && (
            <button
              type="button"
              className="round-btn"
              onClick={onToggleFullscreen}
              aria-label={fullscreenLabel}
              title={fullscreenLabel}
            >
              {fullscreen ? <Minimize size={21} /> : <Maximize size={21} />}
            </button>
          )}
        </div>
      </div>
      {photoAction && <div className="shutter-description" aria-hidden="true">{photoAction}</div>}
    </footer>
  );
}
