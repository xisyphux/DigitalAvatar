import { ScanFace, X } from "lucide-react";
import type { Caption } from "../lib/captions.js";
import type { SessionState } from "../lib/sessionController.js";
import { formatMs } from "../lib/status.js";
import { median } from "../lib/latency.js";

export function StagePlaceholder({ state }: { state: SessionState }) {
  const text =
    state.phase === "starting"
      ? "正在连接数字人…"
      : state.phase === "running"
        ? "等待数字人画面…"
        : state.phase === "error"
          ? "连接失败，请检查设置后重试"
          : "按下快门，开始与数字人对话";
  return (
    <div className={`stage-placeholder${state.phase === "starting" || state.phase === "running" ? " busy" : ""}`}>
      <ScanFace size={64} strokeWidth={1.2} />
      <p>{text}</p>
    </div>
  );
}

export function CaptionView({ caption }: { caption: Caption }) {
  return (
    <div className={`caption ${caption.speaker}${caption.pending ? " pending" : ""}`} aria-live="polite">
      {caption.speaker === "user" && <span className="caption-speaker">我</span>}
      {caption.text}
    </div>
  );
}

export function GestureTag({ label }: { label: string }) {
  return (
    <div className="gesture-tag" role="status">
      {label}
    </div>
  );
}

export function Toast({ message, onDismiss }: { message: string; onDismiss(): void }) {
  return (
    <div className="toast" role="alert">
      <span>{message}</span>
      <button type="button" className="toast-close" onClick={onDismiss} aria-label="关闭提示">
        <X size={14} strokeWidth={2.6} />
      </button>
    </div>
  );
}

export function Hud({ state }: { state: SessionState }) {
  const turn = state.latency.current ?? state.latency.recent[0] ?? null;
  const firstTokens = state.latency.recent.flatMap((t) => (t.firstTokenMs === null ? [] : [t.firstTokenMs]));
  return (
    <div className="hud" aria-label="性能信息">
      <div>
        首 token {formatMs(turn?.firstTokenMs ?? null)} · 总计 {formatMs(turn?.totalMs ?? null)}
        {turn?.usedVision ? " · 视觉" : ""}
      </div>
      <div>
        中位数 {formatMs(median(firstTokens))} · RTT {formatMs(state.rttMs)}
      </div>
    </div>
  );
}
