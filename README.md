# Real-time AI Digital Human

基于双 NVIDIA RTX 5090 Ubuntu 服务器的写实 AI 数字人系统。客户端运行在 Windows/macOS，支持实时语音对话、用户打断、摄像头场景理解、人体姿态和手势识别，以及低延迟写实数字人音视频输出。

> 状态：PoC。P0 环境与 P1 单路数字人链路已在本机实测（mock LLM/VLM + Edge TTS，结果见 [docs/benchmarks](docs/benchmarks/README.md)）；“性能目标”一节仍为目标值，其他未注明实测的指标均为待测假设。

## 目标与范围

- **写实形象**：先用 OpenAvatarChat 的可用 Avatar 引擎打通链路，再对比 LiteAvatar、MuseTalk、FlashHead 的质量、延迟与许可。
- **语音交互**：流式 ASR → LLM → TTS，支持 VAD、barge-in（打断）与音视频同步。
- **视觉理解**：客户端经用户授权按需上传压缩视频帧，云端多模态 VLM 识别物体与场景。
- **动作识别**：客户端通过 MediaPipe 处理人体/手部/面部关键点，形成结构化动作事件；挥手、点头等时序动作需额外分类逻辑。
- **混合部署**：本地轻量感知，云端 AI 编排与数字人生成；尽量避免持续上传原始摄像头视频。
- **多客户端**：优先 Windows/macOS 桌面端，后续可扩展 Web。

### 非目标（首个 PoC）

- 全身 3D 骨骼数字人、动作模仿或实时换脸。
- 在首版同时自托管全部 LLM/VLM/ASR/TTS 模型。
- 未经测试就承诺多用户并发或 7×24 高可用。

## 参考架构

```mermaid
flowchart TB
    subgraph Client[Windows / macOS - Electron + React]
        Camera[Camera + Microphone]
        MP[MediaPipe Pose / Hand / Face]
        UI[Avatar Player + UI]
        Camera --> MP
    end
    subgraph Cloud[Ubuntu Server - 2 x RTX 5090]
        API[FastAPI: Auth / Session / Event Fusion]
        AV[OpenAvatarChat + Avatar Engine]
        RTC[WebRTC Signaling / Media / TURN as needed]
        STT[ASR / TTS - optional local]
    end
    subgraph External[Cloud AI APIs - initial phase]
        VLM[Multimodal VLM e.g. Qwen-VL service]
        LLM[Dialogue LLM]
        Voice[ASR / TTS API]
    end
    MP -- structured gesture events --> API
    Camera -- audio + consented sampled frames --> RTC
    RTC --> API
    API --> VLM
    API --> LLM
    API --> Voice
    API --> STT
    API --> AV
    AV --> RTC
    RTC -- synchronized audio/video --> UI
```

此图是逻辑架构，不代表 OpenAvatarChat 已原生实现所有箭头；具体适配层需在 PoC 中开发、验证。音频/视频路径应避免不必要的转码与重复传输。

## 技术栈

| 层 | 首选 | 备注 |
| --- | --- | --- |
| 写实数字人 | [OpenAvatarChat](https://github.com/HumanAIGC-Engineering/OpenAvatarChat) | 优先验证内置示例，再比较引擎 |
| 渲染候选 | LiteAvatar / MuseTalk / FlashHead | GPU/模型/许可分别核验 |
| 动作与手势 | [MediaPipe](https://github.com/google-ai-edge/mediapipe) | 本地运行；动作事件需时间窗口判断 |
| 视觉理解 | Qwen-VL 系列兼容 API | 按需上传图像，云端推理 |
| ASR / TTS | FunASR / CosyVoice 或云 API | 先 API 后自托管，避免首期复杂度 |
| 服务端 | Python + FastAPI | 鉴权、会话、事件融合、编排 |
| 客户端 | Electron + React + TypeScript | Windows/macOS；界面参考 iPhone 相机，见 [ADR-0008](docs/decisions/0008-electron-desktop-shell.md) |
| 实时传输 | WebRTC + WebSocket | 媒体与控制通道分离 |
| 数据 | PostgreSQL（按需） | 会话元数据；不默认存储原始音视频 |

## 硬件与 GPU 规划

- 主机：Ubuntu 24.04 LTS（建议），**2 × NVIDIA GeForce RTX 5090，每卡 32GB 显存**。
- 推荐主机 RAM ≥ 64GB、足够的 NVMe SSD、供电/散热/PCIe 空间；根据实际模型缓存和数据集扩容。
- NVIDIA 驱动、CUDA、PyTorch、xFormers/FlashAttention 等需匹配 **Blackwell sm_120**。不要默认旧 CUDA 镜像或扩展可直接运行。
- **GPU 0**：数字人视频生成/渲染（OpenAvatarChat Avatar 引擎）。
- **GPU 1**：可选本地 ASR/TTS、VLM 或第二路数字人渲染；初期可留作隔离测试。
- 使用 `CUDA_VISIBLE_DEVICES` 或容器 GPU device 绑定进行隔离；显存和吞吐必须逐引擎实测。双卡显存**不会自动合并为 64GB**。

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

3. 获取上游项目并固定版本：

   ```bash
   git clone https://github.com/HumanAIGC-Engineering/OpenAvatarChat.git third_party/OpenAvatarChat
   cd third_party/OpenAvatarChat
   git submodule update --init --recursive
   ```

4. **先阅读对应 commit 的上游 README、Docker 文档和配置样例**，确认 CUDA 12.8 / RTX 5090 的实际构建和运行命令，再执行。不要在未核验前把历史版本脚本当成稳定接口。
5. 使用最小配置先启动单路 LiteAvatar/可用引擎，逐步测试 MuseTalk、FlashHead；记录 `nvidia-smi`、GPU 利用率、首帧、首音、FPS、打断时延和日志。
6. 配置 HTTPS/WSS、鉴权、TURN（若 NAT 环境需要），API 密钥仅保存在服务端环境变量或密钥管理系统中。

> 生产部署前还需核查各组件代码许可、模型权重许可、肖像/声音素材授权及用户隐私合规要求。

## 代码仓库规划

```text
.
├── README.md
├── AGENTS.md
├── simple_run.py          # 服务入口：启动 / 重启 / 停止 / 监控 Docker 服务栈
├── apps/
│   └── desktop/           # Electron + React 客户端
├── services/
│   ├── orchestrator/      # FastAPI 会话与事件编排
│   ├── perception/        # 预留：可选服务端视觉适配（未实现）
│   └── avatar-adapter/    # OpenAvatarChat 适配层
├── packages/
│   ├── protocol/          # 共享消息 schema / 类型
│   └── perception-client/ # MediaPipe 本地识别
├── deploy/
│   ├── docker/            # Compose / Dockerfile
│   └── configs/           # 非敏感配置样例
├── docs/
│   ├── architecture/
│   ├── benchmarks/
│   └── decisions/
├── scripts/               # 拉取上游、安装、运行、GPU 冒烟
├── tests/                 # 仓库级测试（目前覆盖 simple_run.py）
└── third_party/           # 上游项目（按 LOCK.json 锁定版本拉取，不入库）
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

## 核心事件协议（草案）

```json
{
  "type": "perception.gesture",
  "session_id": "example-session",
  "timestamp_ms": 1730000000000,
  "gesture": "wave_hand",
  "confidence": 0.91,
  "source": "mediapipe-local"
}
```

协议需补充 schema 版本、序列号、幂等性、时间戳基准、权限和重连行为。用户摄像头帧应由明确的授权状态和采样策略控制。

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
- [LiveTalking（备选）](https://github.com/lipku/LiveTalking)
- [MediaPipe](https://github.com/google-ai-edge/mediapipe)
- [FunASR](https://github.com/modelscope/FunASR)
- [CosyVoice](https://github.com/FunAudioLLM/CosyVoice)

## 当前状态

- [x] 锁定 OpenAvatarChat 上游版本（`8b7b3b4`）并整理许可清单（LiteAvatar 示例形象的商用授权待核验）
- [x] 双 RTX 5090 环境验证（[P0](docs/benchmarks/p0-environment.md)）
- [x] P1 数字人 PoC：LiteAvatar + Edge TTS 单路对话、口型、打断（mock LLM，[P1 基线](docs/benchmarks/p1-liteavatar-baseline.md)）
- [ ] 接入真实云 LLM/VLM 并复测端到端延迟（代码已支持 OpenAI 兼容接口，未实测）
- [ ] 原型用 Codex CLI 作为 LLM/VLM（`DA_LLM_PROVIDER=codex`，[ADR-0007](docs/decisions/0007-codex-cli-prototype-llm.md)）：已用登录账号跑通文字对话与打断。首 token P50 约 4.8 s / P95 约 7.0 s（[实测](docs/benchmarks/codex-llm-smoke.md)）。线程复用后，复用轮次首 token 约 1.6–1.9 s、首音约 2.8–3.3 s；服务端 ICE 修复后，信令从 5.1 s 降到约 0.13 s（[时延分析](docs/benchmarks/latency-analysis.md)）。只适合验证功能，视觉问答未测
- [ ] 语音输入路径（VAD + SenseVoice）延迟测量
- [ ] P2/P3 感知融合（部分完成）：协议、本地检测器、编排器触发与按需视觉已实现并有单元测试；真实摄像头误报/漏报统计未做
- [ ] 桌面客户端（部分完成）：Electron + React 相机风格界面，单测通过；已在 Linux + Xvfb（假媒体设备）下对接真实后端跑通端到端；macOS / Windows 真机、安装包与 CI 打包未验证
- [x] 服务端容器化：`da-oac`（GPU0）+ `da-orchestrator`（含 Codex 变体）以 Docker Compose 跑通端到端，显存与帧率和原生一致（[ADR-0009](docs/decisions/0009-oac-container-image.md)、[实测](docs/benchmarks/container-stack.md)）
- [x] 单图形象 PoC：FlashHead Lite 在单张 RTX 5090 上完成 WebRTC 语音对话和打断测试，支持通过服务端配置换图（[部署指南](docs/deployment.md)、[实测](docs/benchmarks/container-stack.md#flashhead-lite-单图形象)）
- [x] 桌面电子相册：本地保存、全屏显示和定时换图。选择已授权的人物照片后可使用 FlashHead Lite 发起会话（[客户端说明](apps/desktop/README.md#电子相册)）
- [ ] 生产化：TURN 跨网络、多会话压测、监控告警、镜像仓库与 CI 构建

开发代理请先阅读 [AGENTS.md](AGENTS.md)。
