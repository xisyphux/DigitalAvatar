# 系统架构（PoC 实现版）

> 本文描述**仓库中已实现**的结构与数据流。性能数字只引用 [benchmarks](../benchmarks/) 中的实测结果；未实测部分会标注“未验证”。

## 1. 组件与边界

```mermaid
flowchart LR
    subgraph Desktop[桌面端 apps/desktop · Electron + React]
        UI[UI / 设置 / 授权开关]
        PC[packages/perception-client<br/>MediaPipe + 时间窗口检测器]
        CTL[控制通道客户端<br/>WS + outbox + 断线续传]
        RTCc[WebRTC 客户端<br/>麦克风 + 占位视频 → OAC]
    end
    subgraph Server[Ubuntu · 2×RTX 5090]
        ORCH[services/orchestrator<br/>FastAPI :8100]
        subgraph OAC[OpenAvatarChat :8282（仅 127.0.0.1）]
            VAD[SileroVAD] --> ASR[SenseVoice]
            ASR --> BR[da_bridge LLM 处理器]
            BR --> TTS[da_bridge 可打断 EdgeTTS]
            TTS --> AV[LiteAvatar GPU0]
        end
    end
    LLM[(云 LLM / Codex CLI / mock)]
    VLM[(云 VLM / Codex CLI / mock)]

    UI --> CTL
    PC -- perception.* 事件 --> CTL
    CTL <-- "WSS /v1/ws（控制事件）" --> ORCH
    RTCc -- "SDP 经 /v1/sessions/{id}/avatar/offer 代理" --> ORCH
    ORCH -- 转发 fastrtc 信令 --> OAC
    RTCc <-- "WebRTC 媒体 + DataChannel 'text'" --> OAC
    BR -- "OpenAI 兼容 /llm/v1/chat/completions<br/>X-DA-Session-Id" --> ORCH
    ORCH --> LLM
    ORCH --> VLM
```

| 模块 | 职责 | 不负责 |
| --- | --- | --- |
| `packages/protocol` | 控制事件 schema v1（Python Pydantic 为唯一来源 → JSON Schema → TS 类型/校验器）、fixtures | 媒体 |
| `services/orchestrator` | 鉴权（客户端访问令牌 → 短期会话 JWT）、会话生命周期与限额、WS 控制通道（seq/ack/去重/重放）、感知事件融合、触发器、按需视觉、LLM 路由、打断、指标 | 音视频编解码、ASR/TTS |
| `services/avatar-adapter` | 渲染 OAC 配置、fastrtc 信令转发与 `webrtc_id` 校验、OAC 侧桥接处理器（`oac_handlers/da_bridge`）、E2E 基准客户端 | 修改上游源码 |
| `third_party/OpenAvatarChat` | VAD/ASR/TTS/数字人渲染与 WebRTC 媒体（锁定 commit 见 `third_party/LOCK.json`） | 业务编排 |
| `packages/perception-client` | 本地 MediaPipe 关键点 → 去抖后的手势/姿态/在场事件 | 上传原始视频 |
| `apps/desktop` | Electron 外壳（沙箱渲染进程、`app://desktop` + CSP、媒体权限、令牌加密保存）、设备权限、媒体采集与播放、授权 UI、控制/媒体通道管理；**不持有任何云 API 密钥** | 模型推理 |

## 2. 关键设计：编排器“扮演” OAC 的 LLM

OAC 内部链路为 `VAD → ASR → LLM → TTS → Avatar`。我们**不改上游源码**，而是：

1. 在 OAC 配置中用 `da_bridge/llm_handler_orchestrator_bridge`（继承上游 `LLMOpenAICompatible`）替换 LLM 处理器，`api_url` 指向编排器 `/llm/v1`，API key 为仅服务端使用的 `DA_INTERNAL_LLM_KEY`，并在每次请求附带 `X-DA-Session-Id`（= OAC 会话 id = `webrtc_id`）。
2. 编排器在该端点里完成：会话定位 → 感知上下文融合（最近手势/姿态/在场）→ 触发令牌解析 → 必要时按需取帧 + VLM → 转发到配置的 LLM（`mock`、OpenAI 兼容云端，或原型期经本机 `codex app-server` 调用的 Codex，见 [ADR-0007](../decisions/0007-codex-cli-prototype-llm.md)）→ 流式返回。
3. 因此 ASR/TTS/口型/音视频同步全部沿用 OAC 能力，编排逻辑集中在编排器，便于测试和替换。

详见 [ADR-0001](../decisions/0001-orchestrator-as-oac-llm.md)。

## 3. 主要时序

### 3.1 建立会话

```mermaid
sequenceDiagram
    participant C as 桌面端
    participant O as Orchestrator
    participant A as OAC (fastrtc)
    C->>O: POST /v1/sessions (Bearer 客户端访问令牌)
    O-->>C: session_id, session_token(JWT), ws_url, avatar.offer_url, webrtc_id, ice_servers, limits
    C->>O: WS /v1/ws?token=JWT → session.hello
    O-->>C: session.welcome (heartbeat_interval_ms, limits, consent)
    C->>O: POST avatar/offer (SDP, webrtc_id, Bearer JWT)
    O->>A: 转发到 OAC /webrtc/offer（校验 webrtc_id 归属）
    A-->>O: SDP answer
    O-->>C: SDP answer
    C-->>A: WebRTC：麦克风音轨 + 占位视频轨；DataChannel "text"
    A-->>C: 数字人音视频（LiteAvatar 25 FPS）
```

要点（均在 PoC 中实测发现）：

- fastrtc 只有在客户端发送视频轨时才回传数字人视频，因此默认发送**黑色占位视频轨**（`send_camera_video=false`），真实摄像头画面不进入 OAC。
- OAC 拒绝复用的 `webrtc_id`。重连时使用 `<session_id>-<1..16 位字母数字>` 后缀，编排器只允许该会话自己的前缀。
- DataChannel 必须命名为 `text`，打开后发送 `handshake` 与 `{"type":"init"}`；OAC 在 `stream_start_delay` 期间会忽略 DataChannel 输入。
- 控制 WS 需要按 `heartbeat_interval_ms` 发送 `session.ping`，否则以 4408 关闭。
- `DA_MAX_SESSIONS` 默认 1（单卡单路）。客户端异常退出时，会话在 `idle_timeout_s`（默认 120 s）后回收；客户端应显式 `DELETE /v1/sessions/{id}`。

### 3.2 语音轮次

麦克风音频 → OAC VAD/ASR → 桥接 LLM 处理器 → 编排器 `/llm/v1/chat/completions`（融合 + LLM 流式）→ OAC EdgeTTS（按句合成）→ LiteAvatar → WebRTC。编排器通过 WS 推送 `assistant.turn`（started/vision_lookup/first_token/completed/cancelled/failed）供 UI 显示。

### 3.3 非语言触发（手势 → 数字人主动回应）

1. 客户端本地检测（如挥手）→ `perception.gesture`。
2. 编排器融合并按冷却时间决定是否触发 → `avatar.trigger{token:"DATRIGGER<12hex>"}`。
3. 客户端把 token 作为 `SendHumanText` 经 DataChannel 送入 OAC（token 只含字母数字，可通过 OAC 文本过滤）。
4. 桥接 LLM 把 token 原样带回编排器，编排器解析为“用户在挥手”等提示并生成回应。token 有 TTL、一次性消费，不能被伪造为任意提示。

### 3.4 按需视觉（P3）

编排器判断用户问题需要视觉（如“我手里拿的是什么”）且 `consent.camera_upload=true` 时，经 WS 发送 `vision.frame_request`；客户端在本地压缩（宽度 ≤ `frame_max_width`、JPEG 质量）后回传 `vision.frame`；编排器调用 VLM 得到描述，再注入 LLM 上下文。帧只在内存中短暂缓存（`frame_cache_ttl_s`），不落盘。未授权时直接拒绝（`CONSENT_REQUIRED`），并对帧数/大小限流。

### 3.5 打断

打断需要同时作用于两条路径：

| 路径 | 动作 | 作用 |
| --- | --- | --- |
| 控制 WS | `control.interrupt` → 编排器取消进行中的 LLM 轮次，递增 `epoch`，回 `control.interrupt_ack` | 停止继续生成文本 |
| DataChannel | `{"header":{"name":"Interrupt"}}` → OAC InterruptHandler 取消播放链，LiteAvatar 清空队列 | 停止正在播放的音视频 |
| OAC 内 TTS | `da_bridge/tts_handler_edgetts_interruptible` 监听 `STREAM_CANCEL`，丢弃被取消文本流的剩余句子和正在合成的音频 | 防止旧回复“复活” |
| OAC 内 LiteAvatar | `da_bridge/avatar_handler_liteavatar_interruptible` 丢弃已取消音频流的后续输入，并在 0.08/0.25/0.6 s 追加幂等打断（新回复开始即停止） | 清除打断瞬间已在途的音频 |

后两行是 PoC 中发现并修复的问题：上游 EdgeTTS 在打断后仍会把已排队的句子合成出来并开启新的音频流，导致约 1 s 后旧回复继续播放约 2 s；此外打断前一刻已交给 LiteAvatar 的音频偶尔仍会被播出。两处修复后最终基准 10/10 轮无复活，打断到静音 P50 244 ms / P95 290 ms，详见 [ADR-0005](../decisions/0005-adapter-side-interrupt-fix.md) 与 [P1 基线报告](../benchmarks/p1-liteavatar-baseline.md)。

## 4. 安全与隐私

- 云 LLM/VLM 密钥只在编排器进程环境中；OAC 只拿到内部 key（`scripts/oac_run.sh` 显式 `env -u` 去掉其他密钥）；桌面端只有客户端访问令牌，换取 15 分钟会话 JWT。
- OAC HTTP 只监听 `127.0.0.1`，信令由编排器鉴权后代理。
- 摄像头：关键点在本地处理；图像仅在用户授权且服务端请求时上传、限速、限大小、不持久化。
- 日志为结构化 JSON，不记录帧数据与令牌。

## 5. 资源与并发

- GPU0：OAC（LiteAvatar + SenseVoice + SileroVAD），单路空闲时整卡显存约 1.5 GB，对话时约 4.9–5.1 GB（整卡读数，含其他进程，详见基准）。
- GPU1：预留给可选本地 LLM/VLM（`deploy/docker-compose.yml` 的 `local-llm` profile，**未验证**）或第二路数字人。
- 并发：默认 1 路。多路需要提高 OAC `concurrent_limit` 与 `DA_MAX_SESSIONS` 并重新压测，**未验证**。

## 6. 相关文档

- [控制协议](protocol.md)
- [部署指南](../deployment.md)
- [架构决策记录](../decisions/)
- [基准测试](../benchmarks/)
