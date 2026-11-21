import { ScanFace, X } from "lucide-react";
import type { Caption } from "../lib/captions.js";
import type { SessionState } from "../lib/sessionController.js";
import { formatMs } from "../lib/status.js";
import { median } from "../lib/latency.js";
import type { AvDiagnostics } from "./useAvSync.js";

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

function signedMs(ms: number | null): string {
  if (ms === null) return "—";
  return `${ms > 0 ? "+" : ""}${Math.round(ms)} ms`;
}

export function Hud({ state, av, portraitRenderer }: {
  state: SessionState;
  av?: AvDiagnostics;
  portraitRenderer?: "FlashHead Lite" | "画作口型" | "画作口型 · 头肩动作" | "仅语音";
}) {
  const turn = state.latency.current ?? state.latency.recent[0] ?? null;
  const firstTokens = state.latency.recent.flatMap((t) => (t.firstTokenMs === null ? [] : [t.firstTokenMs]));
  const playout = av?.playout ?? null;
  return (
    <div className="hud" aria-label="性能信息">
      {portraitRenderer && <div>相册渲染 {portraitRenderer}</div>}
      <div>
        首 token {formatMs(turn?.firstTokenMs ?? null)} · 总计 {formatMs(turn?.totalMs ?? null)}
        {turn?.usedVision ? " · 视觉" : ""}
      </div>
      <div>
        中位数 {formatMs(median(firstTokens))} · RTT {formatMs(state.rttMs)}
      </div>
      {av && (
        <div title="视频相对独立音频轨采样的相关性估计，非扬声器实测；不能据此判断实际口型已同步">
          轨道估计 {signedMs(av.sync.lagMs)}
          {av.sync.estimates ? ` (n=${av.sync.estimates})` : ""} · 未校准
          {" · "}播放时间估计差 {signedMs(playout?.playoutDiffMs ?? null)}
        </div>
      )}
      {playout && (
        <>
          <div title="接收端抖动缓冲时延与视频关键帧/丢帧计数">
            缓冲 音 {formatMs(playout.audioJitterBufferMs)} / 视 {formatMs(playout.videoJitterBufferMs)} · 关键帧{" "}
            {playout.keyFramesDecoded ?? "—"} · 丢帧 {playout.framesDropped ?? "—"}
          </div>
          <div title="WebRTC 接收端视频分辨率、帧率、累计解码帧和冻结次数">
            视频 {playout.videoSize ? `${playout.videoSize.width}×${playout.videoSize.height}` : "—"}
            {" · "}{playout.videoFps === null ? "—" : `${Math.round(playout.videoFps)} fps`}
            {" · "}解码 {playout.framesDecoded ?? "—"} · 冻结 {playout.freezeCount ?? "—"}
          </div>
        </>
      )}
    </div>
  );
}
