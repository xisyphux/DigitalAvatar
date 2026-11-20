import { CameraOff, Hand, Maximize, Mic, Minimize } from "lucide-react";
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
  onToggleFullscreen?: () => void;
}

/** iPhone Camera-style bottom bar: mode strip, then thumbnail · shutter · action. */
export function CameraControls({
  state, mode, mirror, photoAction, startDisabled, fullscreen, onMode, onShutter, onInterrupt, onToggleFullscreen,
}: Props) {
  const running = state.phase === "running";
  const busy = state.phase === "starting";
  const shutterLabel = running ? "结束会话" : busy ? "取消连接" : photoAction ?? "开始会话";
  const fullscreenLabel = fullscreen ? "退出全屏" : "全屏显示照片";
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
          <div className="thumb" title={state.cameraStream ? "本地摄像头（仅本机）" : "摄像头未开启"}>
            {state.cameraStream ? (
              <MediaView stream={state.cameraStream} muted mirrored={mirror} />
            ) : mode === "voice" ? (
              <Mic size={20} />
            ) : (
              <CameraOff size={20} />
            )}
          </div>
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
