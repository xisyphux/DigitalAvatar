# Real-time AI Digital Human

基于双 NVIDIA RTX 5090 Ubuntu 服务器的写实 AI 数字人系统。客户端运行在 Windows/macOS，支持实时语音对话、用户打断、摄像头场景理解、人体姿态和手势识别，以及低延迟写实数字人音视频输出。

> 状态：PoC。P0 环境、P1 单路数字人链路与 Docker Compose 服务栈已在本机实测；当前单机配置为 FlashHead Lite（GPU1）+ 本地 vLLM Qwen3.6-35B-A3B-NVFP4（GPU0）+ Edge TTS，结果见 [docs/benchmarks](docs/benchmarks/README.md)。“性能目标”一节仍为目标值，其他未注明实测的指标均为待测假设。

## 目标与范围

- **写实形象**：先用 OpenAvatarChat 的可用 Avatar 引擎打通链路，再对比 LiteAvatar、MuseTalk、FlashHead 的质量、延迟与许可。
- **语音交互**：流式 ASR → LLM → TTS，支持 VAD、barge-in（打断）与音视频同步。
- **视觉理解**：客户端经用户授权按需上传压缩视频帧，云端多模态 VLM 识别物体与场景。
- **动作识别**：客户端通过 MediaPipe 处理人体/手部/面部关键点，形成结构化动作事件；挥手、点头等时序动作需额外分类逻辑。
- **混合部署**：本地轻量感知，云端 AI 编排与数字人生成；尽量避免持续上传原始摄像头视频。
- **PPT 讲解**：用户在客户端写一份技能文档（Agent Skills `SKILL.md`），可以只写 PPT 的位置。本地大模型通过工具打开、读取并逐页讲解，翻页跟随数字人的实际说话进度，讲解中可以随时提问和继续。桌面版可为指定页展示 [AKOOL 官网](apps/desktop/README.md#akool-live-camera-官网演示)，按官网段落自动滚动并同步讲解，也可在指定页讲完后 [插播本地 MP4](apps/desktop/README.md#ppt-本地-mp4-插播)（[ADR-0012](docs/decisions/0012-ppt-presenter-skills.md)）。
- **多客户端**：优先 Windows/macOS 桌面端，后续可扩展 Web。

### 非目标（首个 PoC）

- 全身 3D 骨骼数字人、动作模仿或实时换脸。
- 在首版同时自托管全部 LLM/VLM/ASR/TTS 模型。
- 未经测试就承诺多用户并发或 7×24 高可用。

## 系统架构

[![DigitalAvatar 系统总览](docs/architecture/system-overview.drawio.svg)](docs/architecture/system-overview.drawio.svg)

图中只画仓库中已实现的组件。组件、处理器和配置项见[组件详图](docs/architecture/system-components.drawio.svg)与[架构概览](docs/architecture/overview.md)。两张图均为内嵌 draw.io XML 的 SVG，可用 VS Code 的 [Draw.io Integration](https://marketplace.visualstudio.com/items?itemName=hediet.vscode-drawio) 扩展直接打开和编辑。

| 编号 | 方向 | 协议 / 端点 | 内容 |
| --- | --- | --- | --- |
| ① | 桌面端 → 编排器 | HTTPS REST `/v1/...` | 建会话：用客户端访问令牌换取 15 分钟会话 JWT。删会话。上传相册照片与音色（`PUT …/avatar/portrait`）。转发 SDP 信令（`POST …/avatar/offer`）。试听音色（`POST /v1/tts/preview`）。上传 PPT（`PUT …/presentation/file`）和读取页面图片（`GET …/presentation/{deck}/slides/{n}.png`） |
| ② | 桌面端 ⇄ 编排器 | WSS `/v1/ws?token=<JWT>` | 控制协议 v1（1.2），传输感知事件、授权、打断、触发令牌、按需视觉帧、轮次状态，以及技能和 PPT 讲解事件（`skill.sync`、`presentation.*`、`avatar.playback`）。使用 seq/ack，断线后可重放 |
| ③ | 桌面端 ⇄ OAC | WebRTC（fastrtc / aiortc）+ DataChannel `text` | 上行：麦克风 + 黑色占位视频轨，真实摄像头画面不进入 OAC。下行：数字人 H.264 视频与音频，25 FPS。DataChannel 传送触发令牌和打断 |
| ④ | 编排器 → OAC | HTTPS `127.0.0.1:8282` | 校验 `webrtc_id` 归属后转发 `/webrtc/offer`。照片会话会先用内部令牌暂存照片与音色（`/internal/v1/portraits/{id}`） |
| ⑤ | OAC → 编排器 | `POST /llm/v1/chat/completions` | 桥接处理器带 `DA_INTERNAL_LLM_KEY` 与 `X-DA-Session-Id`。编排器融合感知上下文、解析触发令牌，需要时取帧并调用 VLM，然后流式返回 |
| ⑥ | 编排器 → 模型 | OpenAI 兼容 API / `codex app-server` | `DA_LLM_PROVIDER`、`DA_VLM_PROVIDER` 可选 `mock`、`openai`（本地 vLLM 或云端）或 `codex`。当前：对话用本地 vLLM，视觉用 Codex（视觉问答未实测） |
| ⑦ | OAC → Edge TTS | wss | 复用长连接，边接收边解码。用户打断后丢弃旧文本流 |

OAC 内部链路为 `RtcClient → SileroVAD → SenseVoice → LLM Bridge → Edge TTS → 数字人引擎 → RtcClient`。上游代码不做修改，自有 `da_bridge` 处理器以子类方式注入（[ADR-0001](docs/decisions/0001-orchestrator-as-oac-llm.md)、[ADR-0005](docs/decisions/0005-adapter-side-interrupt-fix.md)）。数字人引擎二选一：

- **LiteAvatar**：默认，使用示例形象。
- **FlashHead Lite**：单张照片形象。相册照片可按会话上传，整图由 Ditto 渲染，动物正脸改用 LivePortrait 动物网络。

可在整图对话中搭配预先生成的 SenseNova-Realita 动作片段，详见[双模型原型](docs/benchmarks/ditto-realita-poc.md)。

也可以切换到 Realita 实时体验模式：整图由 SenseNova-Realita 实时生成，通话中可用按钮或语音让数字人抬手、眨眼等。该模式占用整张 GPU0，期间本地 vLLM 停用，LLM 改走 Codex。用 `./simple_run.py model realita` 一行切换，`./simple_run.py model ditto` 恢复（[Realita 实时体验模式](docs/realita-live.md)）。

桌面客户端在 Mac / Windows 的仓库副本里用 `./simple_run.py client --server http://<服务器 IP>:8100` 一行启动（[客户端说明](apps/desktop/README.md#连接远程服务器macwindows--ubuntu)）。

云端 LLM/VLM 密钥只保存在编排器中，OAC 只拿到内部密钥，桌面端只有访问令牌。

## 技术栈

| 层 | 当前实现 | 备注 |
| --- | --- | --- |
| 写实数字人框架 | [OpenAvatarChat](https://github.com/HumanAIGC-Engineering/OpenAvatarChat)（锁定 `8b7b3b4`） | 通过 `services/avatar-adapter` 的配置模板与 `da_bridge` 子类处理器适配，不改上游源码 |
| 数字人引擎 | LiteAvatar（默认）/ FlashHead Lite（单图，当前在用） | 相册整图默认 Ditto，动物正脸用 LivePortrait 动物网络。EchoMimicV2/V3、Wav2Lip 只做过离线对照；MuseTalk 1.5、FlashHead Pro、IMTalker、Avatar Forcing 只做过离线流式对比（[模型调研](docs/benchmarks/model-survey-2026-12.md)） |
| 动作与手势 | [MediaPipe](https://github.com/google-ai-edge/mediapipe) | 本地运行；动作事件需时间窗口判断 |
| 语音 | SileroVAD + SenseVoice（运行于 OAC 内）/ Edge TTS（在线） | Edge TTS 为非官方接口；CosyVoice 等自托管 TTS 未接入 |
| 对话 LLM | 本地 vLLM + Qwen3.6-35B-A3B-NVFP4（当前，64K 上下文，工具调用）/ Qwen3-32B-AWQ（回退）/ Codex CLI（原型）/ OpenAI 兼容云 API / mock | 编排器统一路由，见 [ADR-0006](docs/decisions/0006-mock-providers.md)、[ADR-0007](docs/decisions/0007-codex-cli-prototype-llm.md)。模型参数配置档在 `deploy/configs/vllm/`，选型与实测见[选型调研](docs/benchmarks/llm-survey-2026-12.md) |
| PPT 讲解 | 技能文档 + LLM 工具（`open_presentation`、`start_presentation`、`control_presentation` 等）；python-pptx 抽取文字；LibreOffice + Poppler 渲染页面图片 | 讲稿由 LLM 逐页现写，翻页跟随 OAC 的播放开始/结束信号，见 [ADR-0012](docs/decisions/0012-ppt-presenter-skills.md) |
| 视觉理解 | 按需抽帧 + VLM（对话所用的本地 Qwen3.6 / Codex 原型 / OpenAI 兼容 API） | 授权门控、限流、不落盘，见 [ADR-0003](docs/decisions/0003-on-demand-vision-frames.md)；本地 Qwen3.6 可看来电者共享的屏幕（[实测](docs/benchmarks/llm-survey-2026-12.md#看图实测2026-12-30)），摄像头画面未实测 |
| 服务端 | Python + FastAPI | 鉴权、会话、事件融合、编排 |
| 客户端 | Electron + React + TypeScript | Windows/macOS；界面参考 iPhone 相机，见 [ADR-0008](docs/decisions/0008-electron-desktop-shell.md) |
| 实时传输 | WebRTC（fastrtc / aiortc）+ WebSocket | 媒体与控制通道分离，见 [ADR-0002](docs/decisions/0002-control-ws-vs-datachannel.md) |
| 部署 | Docker Compose（host 网络）+ `simple_run.py` | 自建 OAC 镜像，见 [ADR-0009](docs/decisions/0009-oac-container-image.md) |
| 数据 | PostgreSQL（按需，未实现） | 会话元数据；不默认存储原始音视频 |

## 硬件与 GPU 规划

- 主机：Ubuntu 24.04 LTS（建议），**2 × NVIDIA GeForce RTX 5090，每卡 32GB 显存**。
- 推荐主机 RAM ≥ 64GB、足够的 NVMe SSD、供电/散热/PCIe 空间；根据实际模型缓存和数据集扩容。
- NVIDIA 驱动、CUDA、PyTorch、xFormers/FlashAttention 等需匹配 **Blackwell sm_120**。不要默认旧 CUDA 镜像或扩展可直接运行。
- 通过 Compose `device_ids` 绑定显卡（容器内索引会被重映射为 0）：
  - `DA_OAC_GPU`：OAC 数字人引擎，默认 GPU 0。
  - `DA_LLM_GPU`：可选本地 vLLM，默认 GPU 1。
- **当前单机配置**：vLLM + Qwen3.6-35B-A3B-NVFP4 在 GPU 0（实测约 28.7 GB），OAC（FlashHead Lite + Ditto）在 GPU 1（[部署指南](docs/deployment.md#本地-llmvllm已在线上使用)）。
- 显存和吞吐必须逐引擎实测。双卡显存**不会自动合并为 64GB**。
- 当前主机主板（ASUS PRIME Z790-P WIFI）只有一条 CPU 直连的 PCIe 5.0 x16 插槽，GPU1 走芯片组 PCIe 4.0 x4，两卡之间也不支持 P2P。本机不适合序列并行、张量并行等逐层通信的多卡推理；一个模型要用两张卡时，应按组件拆分（[主板与 PCIe 拓扑](docs/benchmarks/p0-environment.md#主板与-pcie-拓扑2026-12-17)）。

## 部署前置条件（Ubuntu）

1. 安装与 RTX 5090 兼容的 NVIDIA 驱动，确认两块 GPU：

   ```bash
   nvidia-smi -L
   nvidia-smi
   ```

2. 安装 Docker Engine、Docker Compose Plugin 与 NVIDIA Container Toolkit，确认容器可访问两块 GPU。下面镜像仅用于验证，具体 tag 请先检查可用性：

   ```bash
   docker run --rm --gpus all nvidia/cuda:12.8.0-base-ubuntu24.04 nvidia-smi
   ```

3. 按 `third_party/LOCK.json` 拉取锁定版本的上游，不要直接跟随上游最新提交：

   ```bash
   scripts/fetch_third_party.sh   # OpenAvatarChat；FlashHead 子模块由 oac_setup_flashhead.sh 自动拉取
   ```

4. 准备模型与运行环境：
   - LiteAvatar 路线：`scripts/oac_setup_native.sh`。
   - FlashHead Lite：再运行 `scripts/oac_setup_flashhead.sh`。
   - Ditto / LivePortrait 整图渲染：再运行 `scripts/oac_setup_ditto.sh`。

   上游版本升级前，先阅读对应 commit 的上游 README 与配置样例，并在原生环境复测。
5. 复制 `deploy/.env.example` 为 `deploy/.env` 并填写密钥，然后用 `./simple_run.py start --build` 启动 Compose 服务栈。记录 `nvidia-smi`、首帧、首音、FPS、打断时延和日志（详见[部署指南](docs/deployment.md)）。
6. 配置 HTTPS/WSS、鉴权、TURN（若 NAT 环境需要），API 密钥仅保存在服务端环境变量或密钥管理系统中。

> 生产部署前还需核查各组件代码许可、模型权重许可、肖像/声音素材授权及用户隐私合规要求。

## 代码仓库结构

```text
.
├── README.md
├── AGENTS.md
├── simple_run.py          # 服务入口：启动 / 重启 / 停止 / 监控 Docker 服务栈
├── apps/
│   └── desktop/           # Electron + React 客户端（相机风格界面、电子相册）
├── services/
│   ├── orchestrator/      # FastAPI：鉴权、会话、控制 WS、事件融合、按需视觉、LLM/VLM 路由
│   ├── avatar-adapter/    # OAC 配置渲染、信令辅助、da_bridge 处理器、端到端基准
│   └── perception/        # 预留：可选服务端视觉适配（未实现）
├── packages/
│   ├── protocol/          # 控制协议 v1：Pydantic → JSON Schema → TS 类型 / 校验器
│   └── perception-client/ # MediaPipe 本地手势 / 姿态 / 在场检测
├── deploy/
│   ├── docker-compose*.yml # 基础栈 + codex / flashhead 叠加配置
│   ├── docker/            # Dockerfile 与哈希锁定的依赖
│   └── configs/           # 非敏感配置样例；generated/ 为渲染结果（不入库）
├── docs/
│   ├── architecture/      # 架构概览、协议、draw.io 架构图
│   ├── benchmarks/
│   └── decisions/
├── scripts/               # 拉取上游、安装、运行、GPU 冒烟
├── tests/                 # 仓库级测试（目前覆盖 simple_run.py）
└── third_party/           # OAC、FlashHead、Ditto、LivePortrait（按 LOCK.json 锁定版本拉取，不入库）
```

除 `services/perception` 外均已实现。各模块说明见 [架构概览](docs/architecture/overview.md)。

## 快速开始（开发）

```bash
# Python：协议、编排器、适配层（需 uv）
uv sync && uv run pytest -q && uv run ruff check . && uv run mypy packages/protocol/python/da_protocol services/orchestrator/da_orchestrator services/avatar-adapter/da_avatar_adapter simple_run.py
# TypeScript：协议类型、感知库、桌面端（需 Node ≥ 22.12）
npm install && npm test && npm run typecheck && npm run build
# 桌面端开发模式（Vite + Electron 窗口；打包与远程连接见 apps/desktop/README.md）
npm run electron:dev -w apps/desktop
```

服务端（OAC + 编排器）的拉取、安装、启动与 Compose 部署见 [部署指南](docs/deployment.md)。推荐用容器方式：`scripts/compose_up.sh --build`；日常启停和监控用 `./simple_run.py status`、`./simple_run.py restart [--build] [oac]`、`./simple_run.py logs -f oac`（见部署指南第 3 节）。没有 LLM API Key 时可先用 Codex CLI 做原型，见部署指南第 2、3 节。协议见 [docs/architecture/protocol.md](docs/architecture/protocol.md)；第三方许可见 [docs/licenses.md](docs/licenses.md)。

## 核心事件协议（v1）

桌面端与编排器之间的控制事件都使用同一信封，经 WSS `/v1/ws` 传输：

```json
{
  "schema_version": "1.0",
  "type": "perception.gesture",
  "event_id": "c-01HZY...",
  "session_id": "s_abc123",
  "seq": 42,
  "timestamp_ms": 1730000000000,
  "source": "mediapipe-local",
  "ack": 17,
  "payload": { "gesture": "wave_hand", "confidence": 0.91, "started_at_ms": 1729999999200, "duration_ms": 800, "detector": "wave-v1" }
}
```

- `event_id`：幂等去重。
- `seq` / `ack`：用于续传；断线重连后由有界 outbox 重放。
- 授权：`consent.update` 按 seq 单调生效，摄像头上传默认关闭。
- 兼容：次版本只新增可选字段。

唯一来源是 `packages/protocol/python/da_protocol/models.py`，由它导出 JSON Schema 与 TS 类型。完整事件表、REST 接口和 OAC DataChannel 格式见 [docs/architecture/protocol.md](docs/architecture/protocol.md)。

## 实施里程碑

| 阶段 | 交付物 | 验收方式 |
| --- | --- | --- |
| P0 环境 | 双卡驱动、Docker GPU 透传、版本锁定 | 两块 GPU 均可见；sm_120 推理烟测通过 |
| P1 数字人 | 单路写实数字人 + 语音问答 | 可对话、口型同步、打断；记录基线 |
| P2 本地动作 | MediaPipe 手势/姿态识别 | 挥手等事件稳定上报，有误报/漏报统计 |
| P3 视觉理解 | VLM 按需理解物体/环境 | 用户询问手中物品时可回答，未授权不上传 |
| P4 桌面端 | Windows/macOS 客户端 | 摄像头权限、网络重连、音视频交互通过 |
| P5 生产化 | 监控、鉴权、限流、TURN、部署脚本 | 故障恢复与并发压测通过 |

## 性能目标（非实测）

- 本地姿态识别：目标 15–30 FPS。
- 手势事件响应：目标 < 200ms（视硬件/动作窗口而定）。
- 语音首响应：目标约 1–2 秒。
- 数字人输出：目标 720p / 25 FPS，优先稳定低延迟。
- 打断生效：目标 < 300ms（停止正在播放的输出）。

每次测试应记录模型版本、GPU 分配、分辨率、负载、网络 RTT、P50/P95 延迟和测试脚本；不要将目标值描述为达成值。

## 安全与隐私

- 默认本地处理人体关键点；只有用户授权后才上传压缩图像/音频。
- 不默认保存原始摄像头画面、语音或生物特征数据。
- 使用 TLS、短期会话令牌、服务端 API 密钥管理、最小权限和日志脱敏。
- 提供摄像头/麦克风开关、上传提示、会话删除与数据保留策略。
- 人物形象、声音克隆和模型权重使用前核验授权；避免未经同意仿冒真人。

## 参考链接

- [OpenAvatarChat](https://github.com/HumanAIGC-Engineering/OpenAvatarChat)
- [SoulX-FlashHead](https://huggingface.co/Soul-AILab/SoulX-FlashHead-1_3B)
- [Ditto](https://github.com/antgroup/ditto-talkinghead)
- [LivePortrait](https://github.com/KlingAIResearch/LivePortrait)
- [vLLM](https://github.com/vllm-project/vllm)
- [LiveTalking（备选）](https://github.com/lipku/LiveTalking)
- [MediaPipe](https://github.com/google-ai-edge/mediapipe)
- [FunASR](https://github.com/modelscope/FunASR)
- [CosyVoice](https://github.com/FunAudioLLM/CosyVoice)

## 当前状态

- [x] 锁定 OpenAvatarChat 上游版本（`8b7b3b4`）并整理许可清单（LiteAvatar 示例形象的商用授权待核验）
- [x] 双 RTX 5090 环境验证（[P0](docs/benchmarks/p0-environment.md)）
- [x] P1 数字人 PoC：LiteAvatar + Edge TTS 单路对话、口型、打断（mock LLM，[P1 基线](docs/benchmarks/p1-liteavatar-baseline.md)）
- [ ] 接入真实云 LLM/VLM 并复测端到端延迟（代码已支持 OpenAI 兼容接口，未实测）
- [x] 本地 LLM：2026-12-18 起改用 vLLM v0.33.0 + `nvidia/Qwen3.6-35B-A3B-NVFP4`，在 RTX 5090 上单路 11 轮首字中位 62 ms，整句中位 149 ms（[实测](docs/benchmarks/llm-survey-2026-12.md#本机实测2026-12-18)）。此前使用的 Qwen3-32B-AWQ 首字中位 84 ms（[实测](docs/benchmarks/container-stack.md#本地-llm-评估vllm--qwen32026-11-23)），保留作回退。用真实麦克风测量完整语音链路的端到端时延待做
- [ ] 原型用 Codex CLI 作为 LLM/VLM（`DA_*_PROVIDER=codex`，[ADR-0007](docs/decisions/0007-codex-cli-prototype-llm.md)），当前仍作为 VLM 使用：
  - 已用登录账号跑通文字对话与打断。首 token P50 约 4.8 s / P95 约 7.0 s（[实测](docs/benchmarks/codex-llm-smoke.md)）。
  - 线程复用后，复用轮次首 token 约 1.6–1.9 s、首音约 2.8–3.3 s。服务端 ICE 修复后，信令从 5.1 s 降到约 0.13 s（[时延分析](docs/benchmarks/latency-analysis.md)）。
  - 只适合验证功能，视觉问答未测。
- [x] 语音输入路径分段时延：Codex 时期线上 26 轮真实语音，说完到听到回复中位约 4 s。已完成的优化：
  - Edge TTS 长连接池、流式解码与首句对冲；
  - 空 ASR 恢复收音，VAD 判停改为 0.6 s；
  - 首个会话的 AGC 预热。

  见[语音多轮](docs/benchmarks/voice-multiturn.md)与[容器化基准](docs/benchmarks/container-stack.md#语音回复延迟优化2026-11-22)。
- [ ] P2/P3 感知融合（部分完成）：协议、本地检测器、编排器触发与按需视觉已实现并有单元测试；真实摄像头误报/漏报统计未做
- [ ] 桌面客户端（部分完成）：Electron + React 相机风格界面，单测通过；已在 Linux + Xvfb（假媒体设备）下对接真实后端跑通端到端；macOS / Windows 真机、安装包与 CI 打包未验证
- [x] 服务端容器化：`da-oac` + `da-orchestrator`（含 Codex 变体）以 Docker Compose 跑通端到端，显存与帧率和原生一致；可选 vLLM（`local-llm` profile）（[ADR-0009](docs/decisions/0009-oac-container-image.md)、[实测](docs/benchmarks/container-stack.md)）
- [x] 单图形象 PoC：FlashHead Lite 在单张 RTX 5090 上完成 WebRTC 语音对话和打断测试，支持通过服务端配置换图（[部署指南](docs/deployment.md)、[实测](docs/benchmarks/container-stack.md#flashhead-lite-单图形象)）
- [x] 桌面电子相册：本地保存、全屏显示和定时换图。选择已授权的人物照片后可使用 FlashHead Lite 发起会话，每张照片可设音色、语速与音高（[客户端说明](apps/desktop/README.md#电子相册)）
- [x] 相册照片整图渲染：Ditto（默认）移动原照片像素，动物正脸改由 LivePortrait 动物网络渲染；也可按照片改选「画作口型」，可附加分层头肩动作（[部署指南](docs/deployment.md#flashhead-lite可选)、[实测](docs/benchmarks/container-stack.md#ditto-整图出画与蒙娜丽莎三方对照)）
- [x] Realita 实时体验模式：单路 384×576 每 0.71 s 块耗时约 0.59 s（VAE 拆到 GPU1），回复开口 1.4–2.1 s，支持按钮与语音动作指令；需独占 GPU0（[说明与实测](docs/realita-live.md)）
- [x] PPT 讲解（技能 + 本地 Qwen3 工具调用）：已在本机 Linux Electron + FlashHead 上，用 27 页样本 PPT 跑通全流程（打开、逐页讲解、问答暂停、继续、按钮翻页、结束）。实测：
  - 点击开始后 2.2 s 进入第 1 页，约 7.9 s 出现页面图片；
  - 上一页说完到翻页约 1.0–1.7 s，翻页到开口约 1.1–2.0 s。

  Mac/Windows 真机和真实麦克风插话未验证（[实测](docs/benchmarks/ppt-presenter.md)）
- [ ] 生产化：TURN 跨网络、多会话压测、监控告警、镜像仓库与 CI 构建

开发代理请先阅读 [AGENTS.md](AGENTS.md)。
