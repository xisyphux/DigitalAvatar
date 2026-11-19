# ADR-0002：控制事件走编排器 WebSocket，OAC DataChannel 只用于原生指令

- 状态：已采纳

## 背景

AGENTS.md 要求明确记录控制事件走 WebSocket 还是 DataChannel。WebRTC 由 OAC（fastrtc）终结，编排器不在媒体路径上。

## 决策

- 感知、授权、视觉帧、打断确认、轮次状态等**业务控制事件**走编排器 WSS `/v1/ws`（协议 v1：seq/ack/去重/续传）。
- OAC DataChannel `text` 只用于 OAC 原生指令：`SendHumanText`（注入触发令牌）与 `Interrupt`（立即停止播放）。
- 打断时客户端**同时**发送两者：DataChannel 负责立即静音，WS 负责取消 LLM 轮次与状态记录。

## 后果

- 编排器无需理解 WebRTC；控制通道可独立重连、独立鉴权，媒体断开不影响事件补发。
- 两条通道无共同时序，靠 `epoch`、触发令牌 TTL 与一次性消费避免错配。
- 实测（localhost）：WS 打断确认 1–2 ms；DataChannel 打断到静音约 0.02–0.23 s。

## 备选方案

- 全部走 DataChannel：需在 OAC 内部转发到编排器，侵入上游，且 DataChannel 在 OAC `stream_start_delay` 期间会被忽略。
- 编排器做 SFU 中转媒体：增加延迟与复杂度，P1 不需要。
