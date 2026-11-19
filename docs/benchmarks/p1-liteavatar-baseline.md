# P1：LiteAvatar + Edge TTS 端到端基线

- 日期：2026-11-19；整理数据：[data/p1-liteavatar-baseline.json](data/p1-liteavatar-baseline.json)
- 代码：OAC `8b7b3b4` + 本仓库适配层（含 [ADR-0005](../decisions/0005-adapter-side-interrupt-fix.md) 的两个打断修复）

## 方法

`services/avatar-adapter/bench/rtc_bench.py` 模拟桌面端：创建会话 → 控制 WebSocket（握手+心跳）→ 经编排器信令代理建立 WebRTC（静音麦克风 + 黑色占位视频）→ 通过 OAC 数据通道 `SendHumanText` 注入文本 → 在接收端（播放缓冲之前）记录时间。

| 配置 | 值 |
| --- | --- |
| 数字人 | LiteAvatar `20250408/sample_data`，GPU0，25 fps，输出 890×1920 |
| TTS | Edge TTS `zh-CN-XiaoxiaoNeural`（公网在线服务） |
| LLM / VLM | **mock**（编排器内置模拟，首 token ≈30 ms） |
| 网络 | 本机回环（127.0.0.1），无 TURN |
| 会话 | 1 个；10 轮普通对话 + 10 轮打断 + 1 次手势触发 + 1 次视觉问答 |
| 声音判定 | 每 20 ms 音频帧 RMS > 200 视为“有声” |

指标定义：

- `first_audio`：发送 SendHumanText → 首个有声音频帧
- `first_text`：发送 → 首条 EchoAvatarText
- `interrupt_to_silence`：同时在数据通道与控制 WS 发送打断 → 出现持续 ≥100 ms 静音的起点
- `resumed`：静音开始后约 3 s 内仍收到的有声音频总时长（判断旧回复是否“复活”）
- `speech_fps`：说话期间收到的视频帧率

## 结果（最终代码，10+10 轮）

| 指标 | P50 | P95 | 最小 | 最大 |
| --- | --- | --- | --- | --- |
| first_audio（ms） | 1339 | 1700 | 1247 | 1700 |
| first_text（ms） | 70 | 98 | 48 | 98 |
| 编排器首 token（ms，mock） | 30 | 31 | 30 | 31 |
| interrupt_to_silence（ms） | 244 | 290 | 222 | 290 |
| interrupt_ack（控制 WS，ms） | 1.5 | 3.8 | 0.7 | 3.8 |
| speech_fps | 25.0 | 25.1 | 23.8 | 25.7 |
| 视频帧间隔（ms，5896 帧） | 40.3 | 67.9 | 3.7 | 136.3 |

- 打断：10/10 轮 `resumed` = 0 ms，无失败轮次。
- 连接：创建会话 2.7 ms；信令 5131 ms；至首帧视频 5810 ms（主要耗时在 OAC/fastrtc 侧 ICE 收集与会话初始化，未进一步拆解）。
- 手势触发：`perception.gesture` → 编排器触发 2.1 ms；手势 → 首音 1416 ms。
- 视觉问答（mock VLM，按需取帧）：首音 1413 ms。
- 显存：GPU0 整卡占用 5065 MiB（含 OAC 全部模型：LiteAvatar、SenseVoice、Silero VAD），利用率均值 1.6%、峰值 5%。

## 打断修复前后

| 运行 | 修复状态 | 打断轮数 | silence P50 / P95（ms） | 旧回复复活（ms，每轮） |
| --- | --- | --- | --- | --- |
| p1_smoke | 无 | 2 | 229 / 230 | 1860, 2000 |
| p1_interrupt_fix | TTS 修复 | 3 | 189 / 222 | 120, 0, 0 |
| p1_final | TTS 修复 | 5 | 229 / 535 | 580, 0, 0, 0, 0 |
| p1_interrupt_fix2 | TTS + LiteAvatar 修复 | 8 | 238 / 330 | 80, 0×7 |
| **p1_final_v2** | TTS + LiteAvatar 修复 | 10 | **244 / 290** | **0×10** |

修复前是确定性复活（上游 EdgeTTS 在取消后继续提交排队句子）；仅修 TTS 后仍偶发（打断瞬间已在 LiteAvatar 输入路径中的音频）。两者合计 18 轮打断中仅 1 轮出现 80 ms 残余。样本量仍小，不能据此断言“永不复活”。

## 解读与限制

- first_audio ≈ 1.3–1.7 s 中，LLM 为 mock（≈30 ms），主要由 **Edge TTS 在线合成首句** 与 LiteAvatar 首帧构成；接入真实云 LLM 后需加上其首 token 延迟（未测）。
- **未覆盖语音输入**：VAD 断句与 SenseVoice ASR 延迟未计入；真实“说完话 → 数字人开口”会更长。
- 本机回环，未包含公网 RTT、抖动与 TURN 中继。
- 接收端测量，不含客户端播放缓冲（通常再增加数十毫秒）。
- 单会话；多会话并发、长时间稳定性、显存泄漏未测。
- 目标对照（README“性能目标”）：
  - 语音首响应约 1–2 s：在 mock LLM、文本注入、本机网络条件下落在区间内（P95 1.7 s）；含 ASR 与真实 LLM 的端到端未验证。
  - 打断 <300 ms：本次 P95 290 ms，余量很小；早期一轮 P95 曾达 330 ms，不能视为稳定达成。
  - 720p/25 FPS：帧率达到；输出分辨率为形象原生 890×1920（竖屏），未做 720p 缩放对比。
  - 手势响应 <200 ms：服务端触发 2.1 ms；客户端 MediaPipe 检测延迟未测。
