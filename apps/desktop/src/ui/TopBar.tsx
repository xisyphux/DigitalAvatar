import { Images, MessageSquareText, Mic, MicOff, Presentation, Settings } from "lucide-react";
import type { SessionState } from "../lib/sessionController.js";
import { diagnosticsRows, formatElapsed, sessionStatus } from "../lib/status.js";

interface Props {
  state: SessionState;
  now: number;
  portraitRenderer?: string;
  diagnosticsOpen: boolean;
  onToggleDiagnostics(): void;
  onToggleMicrophone(): void;
  onOpenAlbum(): void;
  onOpenTranscript(): void;
  onOpenSkills(): void;
  onOpenSettings(): void;
}

export function TopBar({
  state,
  now,
  portraitRenderer,
  diagnosticsOpen,
  onToggleDiagnostics,
  onToggleMicrophone,
  onOpenAlbum,
  onOpenTranscript,
  onOpenSkills,
  onOpenSettings,
}: Props) {
  const status = sessionStatus(state);
  const micOn = state.consent.microphone;
  const uploading = state.phase === "running" && state.serverConsent?.camera_upload === true;
  return (
    <header className="topbar">
      <div className="topbar-side left">
        <button
          type="button"
          className={`capsule status ${status.tone}`}
          onClick={onToggleDiagnostics}
          aria-expanded={diagnosticsOpen}
          title="连接诊断"
        >
          <span className="status-dot" />
          {status.label}
        </button>
      </div>

      <div className="topbar-center">
        {state.startedAtMs !== null && (
          <span className="timer" aria-label="通话时长">
            {formatElapsed(now - state.startedAtMs)}
          </span>
        )}
        {uploading && (
          <span className="upload-badge" title="服务器请求时会上传单帧画面给视觉模型">
            画面上传
          </span>
        )}
      </div>

      <div className="topbar-side right">
        <span className="privacy-dots" aria-label="设备使用中">
          {state.cameraStream && <span className="privacy-dot camera" title="摄像头使用中" />}
          {state.microphoneLive && <span className="privacy-dot mic" title="麦克风使用中" />}
        </span>
        <button
          type="button"
          className={`icon-btn${micOn ? "" : " off"}`}
          onClick={onToggleMicrophone}
          aria-pressed={!micOn}
          aria-label={micOn ? "关闭麦克风" : "打开麦克风"}
          title={micOn ? "关闭麦克风" : "打开麦克风"}
        >
          {micOn ? <Mic size={18} /> : <MicOff size={18} />}
        </button>
        <button type="button" className="icon-btn" onClick={onOpenTranscript} aria-label="对话记录" title="对话记录">
          <MessageSquareText size={18} />
        </button>
        <button type="button" className="icon-btn" onClick={onOpenSkills} aria-label="技能 · PPT 讲解" title="技能 · PPT 讲解">
          <Presentation size={18} />
        </button>
        <button type="button" className="icon-btn" onClick={onOpenAlbum} aria-label="相册" title="相册">
          <Images size={18} />
        </button>
        <button type="button" className="icon-btn" onClick={onOpenSettings} aria-label="设置" title="设置">
          <Settings size={18} />
        </button>
      </div>

      {diagnosticsOpen && (
        <div className="popover" role="dialog" aria-label="连接诊断">
          {portraitRenderer && (
            <div className="popover-row">
              <span>相册渲染</span>
              <span>{portraitRenderer}</span>
            </div>
          )}
          {diagnosticsRows(state).map((row) => (
            <div key={row.label} className="popover-row">
              <span>{row.label}</span>
              <span>{row.value}</span>
            </div>
          ))}
        </div>
      )}
    </header>
  );
}
