import { median } from "./latency.js";
import type { SessionState } from "./sessionController.js";

export type StatusTone = "idle" | "busy" | "live" | "warn" | "error";

export interface StatusSummary {
  tone: StatusTone;
  label: string;
}

export const CONTROL_LABEL: Record<SessionState["control"], string> = {
  idle: "未连接",
  connecting: "连接中",
  open: "已连接",
  reconnecting: "重连中",
  closed: "已关闭",
};

export const AVATAR_LABEL: Record<SessionState["avatar"], string> = {
  idle: "未连接",
  signaling: "信令中",
  new: "初始化",
  connecting: "连接中",
  connected: "已连接",
  disconnected: "已断开",
  failed: "失败",
  closed: "已关闭",
};

type StatusInput = Pick<SessionState, "phase" | "error" | "control" | "avatar">;

/** One-word session status for the top-left capsule. */
export function sessionStatus(state: StatusInput): StatusSummary {
  switch (state.phase) {
    case "idle":
      return { tone: "idle", label: "就绪" };
    case "starting":
      return { tone: "busy", label: "连接中" };
    case "ending":
      return { tone: "busy", label: "正在结束" };
    case "ended":
      return state.error ? { tone: "error", label: "已断开" } : { tone: "idle", label: "就绪" };
    case "error":
      return { tone: "error", label: "连接失败" };
    case "running":
      if (state.control === "reconnecting" || state.control === "connecting") return { tone: "warn", label: "重连中" };
      if (state.avatar === "connected") return { tone: "live", label: "通话中" };
      if (state.avatar === "failed" || state.avatar === "disconnected" || state.avatar === "closed") {
        return { tone: "warn", label: "数字人断开" };
      }
      return { tone: "busy", label: "数字人连接中" };
  }
}

/** `mm:ss`, or `h:mm:ss` from one hour. */
export function formatElapsed(ms: number): string {
  const total = Math.max(0, Math.floor(ms / 1000));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  const pad = (n: number) => String(n).padStart(2, "0");
  return h > 0 ? `${h}:${pad(m)}:${pad(s)}` : `${pad(m)}:${pad(s)}`;
}

/** `640 ms`, `2.1 s`, or `—` when unknown. */
export function formatMs(value: number | null): string {
  if (value === null) return "—";
  return value < 1000 ? `${Math.round(value)} ms` : `${(value / 1000).toFixed(1)} s`;
}

export function perceptionLabel(perception: SessionState["perception"]): string {
  switch (perception.state) {
    case "off":
      return "未启动";
    case "loading":
      return "加载中";
    case "running": {
      const running = perception.delegate ? `运行中（${perception.delegate}）` : "运行中";
      return perception.lastDetection ? `${running} · 最近：${perception.lastDetection}` : running;
    }
    case "error":
      return perception.message ?? "错误";
  }
}

export interface DiagnosticsRow {
  label: string;
  value: string;
}

type DiagnosticsInput = Pick<
  SessionState,
  | "control"
  | "phase"
  | "consent"
  | "microphoneLive"
  | "avatar"
  | "dataChannelOpen"
  | "rttMs"
  | "latency"
  | "perception"
  | "framesSent"
  | "framesSkipped"
  | "fusionSummary"
>;

export function diagnosticsRows(state: DiagnosticsInput): DiagnosticsRow[] {
  const turn = state.latency.current ?? state.latency.recent[0] ?? null;
  const firstTokens = state.latency.recent.flatMap((t) => (t.firstTokenMs === null ? [] : [t.firstTokenMs]));
  const microphone = !state.consent.microphone ? "已关闭"
    : state.microphoneLive ? "正在采集"
    : state.phase === "running" ? "未采集到麦克风"
    : state.phase === "starting" ? "等待采集" : "未启动";
  return [
    { label: "控制通道", value: CONTROL_LABEL[state.control] },
    { label: "数字人", value: `${AVATAR_LABEL[state.avatar]}${state.dataChannelOpen ? " · 文本通道就绪" : ""}` },
    { label: "麦克风", value: microphone },
    { label: "RTT", value: formatMs(state.rttMs) },
    {
      label: "最近回合",
      value: turn
        ? `首 token ${formatMs(turn.firstTokenMs)} · 总计 ${formatMs(turn.totalMs)}${turn.usedVision ? " · 用了画面" : ""}`
        : "—",
    },
    { label: "首 token 中位数", value: formatMs(median(firstTokens)) },
    { label: "本地感知", value: perceptionLabel(state.perception) },
    { label: "画面上传", value: `已发送 ${state.framesSent} 帧 · 跳过 ${state.framesSkipped} 次` },
    { label: "融合状态", value: state.fusionSummary ?? "—" },
  ];
}
