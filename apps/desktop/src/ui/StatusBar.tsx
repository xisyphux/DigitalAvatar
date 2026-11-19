import { median } from "../lib/latency.js";
import type { SessionState } from "../lib/sessionController.js";

const CONTROL_LABEL: Record<SessionState["control"], string> = {
  idle: "未连接",
  connecting: "连接中",
  open: "已连接",
  reconnecting: "重连中",
  closed: "已关闭",
};

const AVATAR_LABEL: Record<SessionState["avatar"], string> = {
  idle: "未连接",
  signaling: "信令中",
  new: "初始化",
  connecting: "连接中",
  connected: "已连接",
  disconnected: "已断开",
  failed: "失败",
  closed: "已关闭",
};

function ms(value: number | null): string {
  return value === null ? "—" : `${Math.round(value)} ms`;
}

export function StatusBar({ state }: { state: SessionState }) {
  const { latency } = state;
  const current = latency.current ?? latency.recent[0] ?? null;
  const firstTokens = latency.recent.flatMap((t) => (t.firstTokenMs === null ? [] : [t.firstTokenMs]));
  return (
    <div className="status-bar">
      <span className={`pill ${state.control}`}>控制通道：{CONTROL_LABEL[state.control]}</span>
      <span className={`pill ${state.avatar}`}>
        数字人：{AVATAR_LABEL[state.avatar]}
        {state.dataChannelOpen ? "（文本通道就绪）" : ""}
      </span>
      <span className="pill">RTT：{ms(state.rttMs)}</span>
      <span className="pill" title="orchestrator 统计的回合耗时">
        最近回合：{current ? `${current.phase} · 首 token ${ms(current.firstTokenMs)} · 总计 ${ms(current.totalMs)}` : "—"}
        {current?.usedVision ? " · 使用了画面" : ""}
      </span>
      <span className="pill">首 token 中位数：{ms(median(firstTokens))}</span>
    </div>
  );
}
