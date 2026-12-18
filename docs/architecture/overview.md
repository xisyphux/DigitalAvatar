# 系统架构（PoC 实现版）

> 本文描述**仓库中已实现**的结构与数据流，依据代码 `bda36f6`（2026-11-23）。性能数字只引用 [benchmarks](../benchmarks/) 中的实测结果；未实测部分会标注“未验证”。

## 1. 组件与边界

[![DigitalAvatar 系统组件详图](system-components.drawio.svg)](system-components.drawio.svg)

[README](../../README.md#系统架构) 中的[系统总览图](system-overview.drawio.svg)是这张图的简化版，两张图的连线编号与配色一致。两张图都是内嵌 draw.io XML 的 SVG，可用 VS Code 的 Draw.io Integration 扩展（`hediet.vscode-drawio`）直接打开和编辑。代码变化影响组件或数据流时，请同步修改两张图，并更新副标题中的代码基线。

| 编号 | 方向 | 协议 / 端点 | 鉴权 |
| --- | --- | --- | --- |
| ① | 桌面端 → 编排器 | HTTPS REST `/v1/...` | 建会话、试听：客户端访问令牌。其余：会话 JWT |
| ② | 桌面端 ⇄ 编排器 | WSS `/v1/ws?token=<会话 JWT>` | 会话 JWT |
| ③ | 桌面端 ⇄ OAC | WebRTC 媒体 + DataChannel `text` | `webrtc_id` 由编排器签发，并在信令代理处校验归属 |
| ④ | 编排器 → OAC | `/webrtc/offer`、`/internal/v1/portraits/{webrtc_id}`、`/internal/v1/tts/preview` | OAC 只监听 127.0.0.1。`/internal/*` 另外要求回环地址和 `DA_INTERNAL_LLM_KEY` |
| ⑤ | OAC → 编排器 | `POST /llm/v1/chat/completions` + `X-DA-Session-Id` | `DA_INTERNAL_LLM_KEY` |
| ⑥ | 编排器 → 模型 | OpenAI 兼容 API（本地 vLLM 或云端）、`codex app-server`（编排器子进程） | 云端密钥只在编排器 |
| ⑦ | OAC → Edge TTS | wss | 无需密钥（非官方接口） |

| 模块 | 职责 | 不负责 |
| --- | --- | --- |
| `packages/protocol` | 控制事件 schema v1（Python Pydantic 为唯一来源 → JSON Schema → TS 类型/校验器）、fixtures | 媒体 |
| `services/orchestrator` | 鉴权（客户端访问令牌 → 短期会话 JWT）、会话生命周期与限额、WS 控制通道（seq/ack/去重/重放）、感知事件融合、触发器、按需视觉、LLM/VLM 路由（mock / openai / codex，Codex 线程复用与预建）、技能与 PPT 讲解（LLM 工具调用、讲稿抽取与页面渲染、按播放进度翻页）、信令代理与照片/音色暂存、试听代理、打断、指标 | 音视频编解码、ASR/TTS |
| `services/avatar-adapter` | 渲染 OAC 配置（引擎、音色、TURN、filler 等）、fastrtc 信令转发与 `webrtc_id` 校验、OAC 侧桥接处理器（`oac_handlers/da_bridge`，见 1.1）、E2E 基准客户端 | 修改上游源码 |
| `third_party/` | OpenAvatarChat（VAD/ASR/TTS/数字人渲染/WebRTC 媒体）、FlashHead Lite、Ditto、LivePortrait（锁定 commit 见 `third_party/LOCK.json`） | 业务编排 |
| `packages/perception-client` | 本地 MediaPipe 关键点 → 去抖后的手势/姿态/在场事件 | 上传原始视频 |
| `apps/desktop` | Electron 外壳（沙箱渲染进程、`app://desktop` + CSP、媒体权限、令牌加密保存）、设备权限、媒体采集与播放、授权 UI、控制/媒体通道管理、电子相册（IndexedDB 本地保存、全屏轮播、按照片设置音色）、技能编辑与 PPT 讲解舞台（只读取技能中写明的 .pptx）；**不持有任何云 API 密钥** | 模型推理 |
| `deploy/`、`scripts/`、`simple_run.py` | Compose 栈（`oac`、`orchestrator`，可选 `vllm` / `coturn`）、OAC 配置渲染、镜像构建、启停与监控 | 存放密钥（只来自被 git 忽略的 `deploy/.env`） |

### 1.1 OAC 处理器链（`da_bridge`）

OAC 按 `RtcClient → SileroVad → SenseVoice → LLM → Edge_TTS → 数字人` 处理每路会话。模板 [`oac_liteavatar_edgetts.yaml`](../../services/avatar-adapter/templates/oac_liteavatar_edgetts.yaml) 把每个环节替换为 `da_bridge` 子类。这些子类只依赖 OAC 已安装的包。

| OAC 配置名 | `da_bridge` 模块 | 相对上游的改动 |
| --- | --- | --- |
| `RtcClient` | `client_handler_rtc_server_ice` | - 显式指定服务端 ICE 列表。默认只用 host 候选，避开不可达 STUN 带来的 5 s 等待。<br>- H.264 码率滞回。<br>- libx264 使用 veryfast / Constrained High，并标注 BT.709 |
| `SileroVad` | `vad_handler_silero_asr_recovery` | - ASR 返回空结果后，只为匹配的音频流恢复收音。<br>- 判停静音为 9600 采样（0.6 s）。<br>- 加载时完成 AGC 预热。<br>- 每 5 s 输出 `VAD mic` 诊断日志 |
| `SenseVoice` | `asr_handler_sensevoice_empty_signal` | - 空结果、非语音事件和单独的语气词都按空结果通知 VAD，不发给 LLM。<br>- 开启 ITN（标点、数字）。<br>- 不再写入用户语音文件 |
| `LLMOrchestratorBridge` | `llm_handler_orchestrator_bridge` | - 转发到编排器 `/llm/v1`，附带 `X-DA-Session-Id`。<br>- 可选即时应答 `DA_LLM_FILLER_TEXT`（默认关闭），不进入对话历史 |
| `Edge_TTS` | `tts_handler_edgetts_interruptible`、`edge_tts_pool`、`session_voices` | - 打断后丢弃旧文本流。<br>- 复用 wss 长连接池并保活，用 PyAV 流式解码。<br>- 每段回复的第一个分句单独合成；0.25 s 内未收到音频时，在另一条连接上重发。<br>- 按会话领取音色、语速和音高 |
| `LiteAvatar` | `avatar_handler_liteavatar_interruptible` | 丢弃已取消的音频流，并追加幂等打断（[ADR-0005](../decisions/0005-adapter-side-interrupt-fix.md)） |
| `FlashHead` | `avatar_handler_flashhead`，以及 `session_portraits`、`flashhead_portrait_framing`、`portrait_subject`、`ditto_*`、`painting_*` | - 音画时钟逐帧对齐，抑制已取消的 TTS 输入。<br>- 按 `webrtc_id` 一次性领取会话照片。<br>- 整图照片按主体分流，见 3.6。<br>- 支持画作口型 |

`render-config` 只允许启用一个 LLM 处理器，即桥接处理器。`DA_AVATAR_ENGINE=flashhead-lite` 时会移除 LiteAvatar，改用 FlashHead，并要求单 GPU、单会话、25 FPS。处理器说明与测试见 [services/avatar-adapter](../../services/avatar-adapter/README.md)。

## 2. 关键设计：编排器“扮演” OAC 的 LLM

OAC 内部链路为 `VAD → ASR → LLM → TTS → Avatar`。我们**不改上游源码**，而是：

1. 在 OAC 配置中用 `da_bridge/llm_handler_orchestrator_bridge`（继承上游 `LLMOpenAICompatible`）替换 LLM 处理器，`api_url` 指向编排器 `/llm/v1`，API key 为仅服务端使用的 `DA_INTERNAL_LLM_KEY`，并在每次请求附带 `X-DA-Session-Id`（= OAC 会话 id = `webrtc_id`）。
2. 编排器在该端点中依次完成：
   1. 定位会话；
   2. 融合感知上下文（最近的手势、姿态、在场）；
   3. 解析触发令牌；
   4. 必要时按需取帧并调用 VLM；
   5. 可选注入当前时间（`DA_LLM_CLOCK_CONTEXT`）；
   6. 转发到配置的 LLM，并流式返回。

   可选的 LLM 后端：
   - `mock`；
   - OpenAI 兼容端点，可以是本地 vLLM 或云端；
   - 原型期经本机 `codex app-server` 调用的 Codex。同一会话复用线程，并预建一个备用线程，见 [ADR-0007](../decisions/0007-codex-cli-prototype-llm.md)。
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
    opt 相册照片角色（FlashHead Lite）
        C->>O: PUT /v1/sessions/{id}/avatar/portrait（JPEG/PNG ≤ 5 MiB、layout、voice/rate/pitch）
        O-->>C: 204（照片只保存在该会话的内存中）
    end
    C->>O: POST avatar/offer (SDP, webrtc_id, Bearer JWT)
    opt 会话带照片
        O->>A: PUT /internal/v1/portraits/{webrtc_id}（内部令牌，仅回环）
        A-->>O: 200 portrait_overlay / portrait_renderer（或 204）
    end
    O->>A: 转发到 OAC /webrtc/offer（校验 webrtc_id 归属）
    A-->>O: SDP answer
    O-->>C: SDP answer（照片会话附带 portrait_overlay / portrait_renderer）
    C-->>A: WebRTC：麦克风音轨 + 占位视频轨；DataChannel "text"
    A-->>C: 数字人音视频（25 FPS）
```

要点（均在 PoC 中实测发现）：

- fastrtc 只有在客户端发送视频轨时才回传数字人视频，因此默认发送**黑色占位视频轨**（`send_camera_video=false`），真实摄像头画面不进入 OAC。
- OAC 拒绝复用的 `webrtc_id`。重连时使用 `<session_id>-<1..16 位字母数字>` 后缀，编排器只允许该会话自己的前缀。
- DataChannel 必须命名为 `text`，打开后发送 `handshake` 与 `{"type":"init"}`；OAC 在 `stream_start_delay` 期间会忽略 DataChannel 输入。
- 控制 WS 需要按 `heartbeat_interval_ms` 发送 `session.ping`，否则以 4408 关闭。
- `DA_MAX_SESSIONS` 默认 1（单卡单路）。客户端异常退出时，会话在 `idle_timeout_s`（默认 120 s）后回收；客户端应显式 `DELETE /v1/sessions/{id}`。
- 照片必须在首个 offer 之前上传，之后返回 409 `AVATAR_OFFER_ALREADY_STARTED`。OAC 侧暂存的照片只能被对应 `webrtc_id` 领取一次，120 s 内未领取会自动过期。重连时用同一张会话照片和新的 `webrtc_id` 重新暂存。

### 3.2 语音轮次

麦克风音频依次经过：

1. OAC SileroVAD：静音 0.6 s 判定一句结束。
2. SenseVoice 转写。
3. 桥接 LLM 处理器：开启 filler 时先发即时应答。
4. 编排器 `/llm/v1/chat/completions`：融合上下文，LLM 流式返回。
5. Edge TTS：第一个分句单独合成，必要时在另一条连接上重发；其余部分按 `split_on_commas` 切分，长连接上流式解码。
6. 数字人引擎渲染后经 WebRTC 返回。

编排器通过 WS 推送 `assistant.turn`（started/vision_lookup/first_token/completed/cancelled/failed）供 UI 显示。SenseVoice 结果为空（咳嗽、杂音、单独的语气词）时，VAD 恢复收音，这一轮不发给 LLM。

实测（[容器化基准](../benchmarks/container-stack.md#语音回复延迟优化2026-11-22)）：Codex 作为 LLM 时，线上 26 轮真实语音从说完到听到回复的中位数约 4 s，其中最大一项是 LLM 首字。改用本地 vLLM 后，首字约 40–160 ms，但完整语音链路的端到端时延**未测**。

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
| OAC 内 FlashHead | `da_bridge/avatar_handler_flashhead` 抑制已取消的 TTS 音频流输入，并保持每帧音画样本对应 | 照片角色同样不复活旧回复 |

TTS 和 LiteAvatar 两行是 PoC 中发现并修复的问题：上游 EdgeTTS 在打断后仍会把已排队的句子合成出来并开启新的音频流，导致约 1 s 后旧回复继续播放约 2 s；此外打断前一刻已交给 LiteAvatar 的音频偶尔仍会被播出。两处修复后最终基准 10/10 轮无复活，打断到静音 P50 244 ms / P95 290 ms，详见 [ADR-0005](../decisions/0005-adapter-side-interrupt-fix.md) 与 [P1 基线报告](../benchmarks/p1-liteavatar-baseline.md)。FlashHead Lite 容器单轮打断至静音为 373 ms，样本只有一轮，且超过 300 ms 目标（[单图形象基准](../benchmarks/container-stack.md#flashhead-lite-单图形象)）。

### 3.6 照片角色与整图渲染（FlashHead Lite 引擎）

`DA_AVATAR_ENGINE=flashhead-lite` 时，服务端默认形象来自 `DA_FLASHHEAD_PHOTO`。桌面端也可以从电子相册选一张照片，经确认后随会话上传（见 3.1）。相册默认请求 `layout=whole_scene`，OAC 注册照片时依次判断主体：

1. **人**：InsightFace 检出人脸，MediaPipe 人脸网格确认，且人脸不在一个没有人物框的动物框内。由 Ditto 渲染：音频驱动头部、口型和眨眼，移动原照片的像素，按原比例输出，长边最多 1024 px。
2. **动物正脸**：检测到哺乳动物，且 X-Pose 关键点为足够大的正脸。由 LivePortrait 动物网络使用同一套运动驱动。
3. **其他**：回退为 FlashHead 整图画布，即把原图等比放入 512×512 画布。

照片角色的 SDP 应答带有 `portrait_renderer` 与 `portrait_overlay.source`，客户端据此从首帧起按原构图显示视频。用户也可按照片选择「画作口型」（`layout=scene&renderer=painting`，可附加分层头肩动作），由 CPU 驱动嘴眼区域。`DA_WHOLE_SCENE_RENDERER=flashhead` 可关闭 Ditto。各模式的接口格式见[控制协议 §4](protocol.md#4-rest)，部署与模型准备见[部署指南](../deployment.md#flashhead-lite可选)，效果对照见[容器化基准](../benchmarks/container-stack.md#ditto-整图出画与蒙娜丽莎三方对照)。

### 3.7 PPT 讲解（技能 + LLM 工具，协议 1.2；时长 1.4）

用户在桌面端「技能」面板写一份 `SKILL.md`，内容可以只有 PPT 的文件位置。大模型负责决策，编排器负责节奏，见 [ADR-0012](../decisions/0012-ppt-presenter-skills.md)。

```mermaid
sequenceDiagram
    participant C as 桌面端
    participant O as 编排器
    participant L as 本地 Qwen3（vLLM 工具调用）
    participant A as OAC
    C->>O: skill.sync（技能文档）
    C->>A: "请按照技能文档讲解这份 PPT"（或语音）
    A->>O: /llm/v1（普通轮次，附技能 + 讲解工具）
    O->>L: messages + tools
    L-->>O: open_presentation(path)
    O->>C: presentation.file_request
    C->>O: PUT presentation/file（Electron 读取本地 .pptx）
    O-->>L: 标题、页数、每页标题
    L-->>O: start_presentation(slides?, minutes?)
    O-->>A: "好的，马上开始讲解"
    O->>C: presentation.state（presenting，第 1 页）
    C->>O: avatar.playback ended（这句播完）
    loop 每一页
        O->>C: avatar.trigger（presentation:slide:N）+ presentation.state
        C->>A: SendHumanText(token)
        A->>O: /llm/v1（讲稿轮次）
        O->>L: 本页文字 + 技能中的讲解要求（限时时附本页字数）
        L-->>A: 讲稿 → TTS → 数字人
        C->>O: avatar.playback ended
    end
```

- **工具**：`open_presentation`、`read_slides`、`start_presentation`、`control_presentation`（next/previous/goto/pause/resume/stop），由编排器执行。需要支持工具调用的 LLM 提供方（`openai` 或 `mock`）。Codex 提供方不开放工具，因为它是原型且本地工具已禁用。
- **翻页时机**：以 OAC 的 `client_playback` 播放信号为准，不以 LLM 生成完成为准。实测上一页说完约 1.1–1.9 s 后翻页，翻页后约 1.1–1.5 s 开口（[实测](../benchmarks/ppt-presenter.md)）。
- **讲稿**：python-pptx 抽取文字。先去掉多数页重复出现的页眉页脚和页码，再按纵向重叠分行，大号数字与旁边的单位不会被拆开。每页讲稿在讲到这一页时现写，不预先生成整份讲稿。
- **页面图片**：LibreOffice 转 PDF 后由 `pdftoppm` 并行逐页渲染，当前页优先。没有 LibreOffice 时客户端显示每页文字。
- **讲解时长**：用户说“请用5分钟介绍”时，模型填 `minutes` 并按建议页数选页（每页约 25 s）。编排器把剩余时间按剩余页数分配，换算成每页字数写进提示，并按实际播放时长校准语速和翻页间隔；超长讲稿在句末截断，时间用完直接收尾。提问和暂停不计时，客户端显示倒计时。实测“用3分钟介绍”用时 2:55.7，“用5分钟介绍”用时 5:07.4（[实测](../benchmarks/ppt-presenter.md#讲解时长时间预算)）。
- **打断与问答**：讲解中用户提问会暂停讲解，LLM 结合当前页内容回答，用户说“继续”后接着讲。明确口令（继续、下一页、上一页、跳到第 N 页、结束讲解）由编排器直接执行；话很短时用固定语句确认，不经过 LLM。按钮翻页会先打断正在播放的讲稿。

## 4. 安全与隐私

- 云 LLM/VLM 密钥只在编排器进程环境中。OAC 只拿到内部 key：原生运行时 `scripts/oac_run.sh` 显式 `env -u` 去掉其他密钥，容器中只注入 `DA_INTERNAL_LLM_KEY`。桌面端只有客户端访问令牌，用来换取 15 分钟的会话 JWT。
- OAC HTTP 只监听 `127.0.0.1`，信令由编排器鉴权后代理。照片暂存与试听这两个 `/internal/*` 接口只接受回环地址和内部令牌。
- 摄像头：关键点在本地处理；图像仅在用户授权且服务端请求时上传、限速、限大小、不持久化。
- 相册照片只在用户确认后上传。编排器和 OAC 只在内存中为当前会话保存照片，会话关闭或过期后释放。
- 对话记录：只保存在客户端本机（IndexedDB）。用户选中一个已保存的对话再开始通话时，最近的内容随建会话请求发给编排器作为 LLM 上下文，只存于该会话内存，会话关闭即丢弃。技能文档同样只存于本机（`<userData>/skills/`），启用的技能随 `skill.sync` 发送。
- PPT：路径由 LLM 提出，客户端和编排器都只认用户技能里写明的 `.pptx`。Electron 主进程只读绝对路径下的常规 `.pptx` 文件，最大 200 MiB。文件和渲染图存放在编排器的临时目录（`DA_PRESENTATION_DIR`，默认系统临时目录下的 `da-presentations/<会话>`），会话结束即删除。PPT 文字会进入 LLM 提示，应使用本地模型，或确认云端模型可以处理这些内容。
- 上游 SenseVoice 会把用户语音写入 `dump_talk_audio.pcm`。镜像中该文件指向 `/dev/null`，适配层也已删除每个会话的写入。
- 编排器日志为结构化 JSON，不记录帧数据与令牌。**OAC 日志是上游的 loguru 文本，没有打码**，包含 ASR 文字和 LLM 的输入、输出，对外分享前需先检查。

## 5. 资源与并发

以下均为整卡读数，含同卡其他进程，详见基准。

- **LiteAvatar 路线**：OAC（LiteAvatar + SenseVoice + SileroVAD）单路空闲约 1.5 GB，对话时约 4.9–5.1 GB（[P1 基线](../benchmarks/p1-liteavatar-baseline.md)）。
- **FlashHead Lite 路线**：
  - 仅 FlashHead 时，峰值 7154 MiB。
  - 与 Ditto 同进程时，合计约 10 GB。
  - 加载动物模型后，空闲 OAC 从 9.2 GB 增至 10.8 GB（[容器化基准](../benchmarks/container-stack.md)）。
- **本地 LLM**：需要单独一张卡，模型参数配置档见 `deploy/configs/vllm/`。
  - 当前为 vLLM + Qwen3.6-35B-A3B-NVFP4（2026-12-18 起），整卡约 28.7 GB，其中权重 20.3 GiB。它是线性注意力与全注意力混合的结构，KV 池约 46.5 万 token，64K 上下文时约 7 路并发。
  - 回退选项为 Qwen3-32B-AWQ，整卡约 28.1 GB，KV 池约 31K token，16K 上下文时约 1.9 路并发。
- **当前单机分配**：vLLM 在 GPU0（`DA_LLM_GPU=0`），OAC 在 GPU1（`DA_OAC_GPU=1`）。两个变量的 Compose 默认值分别为 1 和 0。
- **并发**：默认 1 路。FlashHead Lite 的配置渲染强制单会话；LiteAvatar 多路需要提高 OAC `concurrent_limit` 与 `DA_MAX_SESSIONS` 并重新压测，**未验证**。

## 6. 相关文档

- [系统总览图](system-overview.drawio.svg) / [组件详图](system-components.drawio.svg)
- [控制协议](protocol.md)
- [部署指南](../deployment.md)
- [适配层与 `da_bridge` 处理器](../../services/avatar-adapter/README.md)
- [架构决策记录](../decisions/)
- [基准测试](../benchmarks/)
