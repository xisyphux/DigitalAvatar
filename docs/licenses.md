# 第三方组件与许可清单

> 依据锁定版本中的 LICENSE 文件与包元数据整理（2026-11 核查）。这**不是法律意见**；生产或商用前须由负责人复核，尤其是模型权重、数字人形象与语音服务条款。

## 代码

| 组件 | 版本/来源 | 许可 | 用途 | 备注 |
| --- | --- | --- | --- | --- |
| OpenAvatarChat | `8b7b3b4`（`third_party/LOCK.json`） | Apache-2.0 | 数字人引擎、VAD/ASR/TTS 编排、WebRTC | 未修改源码；子类化处理器位于 `services/avatar-adapter/oac_handlers/da_bridge`，需保留上游版权声明 |
| LiteAvatar 算法（OAC 子模块） | `5b7ec85` | MIT | 2D 写实口型/表情渲染 | |
| silero-vad（OAC 子模块） | `9060f66` | MIT | 语音活动检测 | |
| OAC 前端（子模块） | `a6182af` | Apache-2.0 | 未使用（桌面端自研） | |
| fastrtc | OAC 依赖 | MIT | WebRTC 信令/媒体 | |
| aiortc | OAC 依赖 | BSD-3-Clause | WebRTC 实现；基准客户端也使用 | |
| FunASR | OAC 依赖 | MIT（元数据同时标注 Apache 分类） | SenseVoice 推理 | |
| edge-tts | OAC 依赖 | LGPL-3.0 | 调用微软在线 TTS | 以独立 Python 包动态使用，未修改；见下文服务条款风险 |
| PyTorch | 2.8.0+cu128 | BSD-3-Clause | 推理 | |
| ONNX Runtime GPU | 1.20.2 | MIT | 推理 | |
| ModelScope SDK | OAC 依赖 | Apache-2.0 | 模型下载 | |
| MediaPipe Tasks Vision | npm `@mediapipe/tasks-vision` | Apache-2.0 | 客户端姿态/手部/面部关键点 | 模型文件运行时从 Google 存储下载（可配置镜像） |
| FastAPI / Pydantic / uvicorn / httpx / PyJWT | 见 `uv.lock` | MIT / MIT / BSD-3 / BSD-3 / MIT | 编排器 | |
| React / Vite / ajv | 见 `package-lock.json` | MIT / MIT / MIT | 桌面端渲染进程 | |
| Electron | 45.4.1（含 Chromium、Node.js） | MIT（内含 Chromium 等组件各自的许可，见随应用分发的 `LICENSES.chromium.html`） | 桌面端外壳 | |
| electron-builder | 26.18.0 | MIT | 打包（仅构建期） | |
| lucide-react | 1.76.0 | ISC | 界面图标 | |
| python-pptx | 1.0.2（见 `uv.lock`） | MIT | PPT 讲解：抽取每页文字 | 依赖 lxml（BSD-3）、Pillow（MIT-CMU）、XlsxWriter（BSD-2） |
| LibreOffice（Impress，Debian 包） | 编排器镜像内（`apt`，随基础镜像版本浮动） | MPL-2.0 | PPT 讲解：PPTX → PDF | 以独立进程调用，未修改；分发镜像时随附 Debian 的版权文件 |
| Poppler utils（`pdftoppm`、`pdfinfo`） | 编排器镜像内（`apt`） | GPL-2.0-or-later / GPL-3.0 | PPT 讲解：PDF → PNG | 以独立进程调用，未链接进编排器代码；分发镜像前按 GPL 要求提供对应源码获取方式 |
| Noto Sans/Serif CJK、Liberation、Carlito 字体 | 编排器镜像内（`apt`） | OFL-1.1 | 渲染幻灯片时替代 Mac/Windows 字体 | 别名见 `deploy/docker/orchestrator/fonts.conf` |
| coturn（可选） | 官方镜像 | BSD-3-Clause | TURN | |
| vLLM（可选，`local-llm` profile） | 官方镜像 `vllm/vllm-openai:v0.33.0` | Apache-2.0 | 本地 LLM（线上对话在用） | 镜像与模型见下方“模型与素材” |
| Codex CLI（可选，原型） | npm `@openai/codex` 0.171.0（原生方式安装在服务器用户目录；容器方式打进 `da-orchestrator:dev-codex` 镜像，不在仓库内） | Apache-2.0 | `DA_LLM_PROVIDER=codex` 的 LLM/VLM 后端 | 模型调用受 OpenAI 账户条款约束，见下文 |
| NVIDIA CUDA 基础镜像 | `nvidia/cuda:12.8.0-base-ubuntu24.04` | NVIDIA Deep Learning Container License + Ubuntu 组件各自的许可 | `da-oac` 镜像基础层 | 分发镜像前需复核 NVIDIA 条款；PyTorch 带入的 `nvidia-*` CUDA/cuDNN wheel 受 NVIDIA EULA 约束 |
| uv | 0.10.9（复制进 `da-oac` 镜像） | MIT / Apache-2.0 | 镜像内安装 Python 与依赖 | |
| LightX2V（可选，Realita 体验模式） | `20701d4`，镜像 `lightx2v/lightx2v@sha256:fdfeba…` | Apache-2.0 | `services/realita-live` 的推理代码 | 代码与镜像不在仓库内，从 `DA_REALITA_ROOT` 挂载；镜像内其他组件各有许可，未逐项核查 |

## 模型与素材

| 名称 | 来源 | 许可 | 状态 |
| --- | --- | --- | --- |
| SenseVoiceSmall（`iic/SenseVoiceSmall`） | ModelScope | 模型卡标注 Apache License 2.0 | 已下载（约 0.9 GB） |
| LiteAvatar 权重与示例形象 `20250408/sample_data` | ModelScope（OAC 下载脚本） | **待核验**：需确认形象素材的肖像与商用授权 | 已下载，仅用于 PoC |
| FlashHead Lite DiT、LTX VAE 与 wav2vec2 | [FlashHead 组件许可](https://huggingface.co/Soul-AILab/SoulX-FlashHead-1_3B#component-licenses) | DiT 和 wav2vec2 为 Apache-2.0，LTX VAE 为 Open‑RAIL‑M | 官方示例图用于本机验证。部署自定义照片需获得肖像授权，分发前核查各组件条款 |
| MediaPipe `.task` 模型 | Google | Apache-2.0（以模型卡为准） | 客户端运行时下载 |
| Ditto 代码（`antgroup/ditto-talkinghead` `c3e47ee`） | GitHub | Apache-2.0 | 仅 `core/` 推理模块进入 FlashHead 镜像 |
| SenseNova-Realita V1.0（FP8 权重） | Hugging Face `sensenova/SenseNova-Realita-V1.0` | [MiniMax H3 Community License Agreement](https://huggingface.co/MiniMaxAI/MiniMax-H3/blob/main/LICENSE)：限定适用地区与分发条件，禁止用输出改进其他模型 | 仅 Realita 体验模式使用（[说明](realita-live.md)）；不在仓库内，部署和演示前须按条款核对 |
| LivePortrait 代码（`KlingAIResearch/LivePortrait` `9b294b3`） | GitHub | MIT | 仅 `src/modules`、`src/utils` 进入 FlashHead 镜像，用于动物照片 |
| LivePortrait 动物模型 v1.1（`KlingTeam/LivePortrait` `82a4fa6`） | Hugging Face | 模型卡标注 MIT | 已下载（约 0.5 GB） |
| X-Pose 动物关键点（`xpose.pth` 及 LivePortrait 内置的 X-Pose 代码） | IDEA Research | **仅限非商业科研**（[LivePortrait 说明](https://github.com/KlingAIResearch/LivePortrait/blob/main/assets/docs/changelog/2024-08-02.md)） | 已下载（约 0.4 GB），仅用于本机研发验证。商用前须替换动物面部检测器 |
| MediaPipe EfficientDet-Lite2 物体检测（COCO） | Google | Apache-2.0 | 已下载（23 MB），用于区分人和动物 |
| Ditto PyTorch 权重（`digital-avatar/ditto-talkinghead` `e4a2f60`） | Hugging Face | **模型卡未声明许可**。其中人脸检测 `det_10g.onnx` 与关键点 `2d106det.onnx` 来自 InsightFace，[官方声明](https://github.com/deepinsight/insightface#license)仅限非商业研究；运动与渲染网络基于 LivePortrait | 已下载（约 2.3 GB），仅用于本机研发验证。商用前须替换这两个人脸模型并取得权重授权 |
| vLLM 镜像 `vllm/vllm-openai:v0.33.0`（`sha256:d825baf9…`） | Docker Hub | Apache-2.0 | 本地 LLM 推理服务，未修改 |
| Qwen3.6-35B-A3B-NVFP4（`nvidia/Qwen3.6-35B-A3B-NVFP4` `1355db6`） | Hugging Face（NVIDIA 用 ModelOpt 量化自 `Qwen/Qwen3.6-35B-A3B`） | Apache-2.0（模型卡注明的下载条款） | 已下载（约 22 GB），2026-12-18 起为线上对话模型 |
| Qwen3-32B-AWQ（`Qwen/Qwen3-32B-AWQ` `0499c3a`） | Hugging Face | Apache-2.0 | 已下载（约 19 GB），保留作回退 |
| Qwen3-8B（`Qwen/Qwen3-8B` `b968826`） | Hugging Face | Apache-2.0 | 已下载（约 16 GB），仅用于评估对照，未接入线上 |

## 在线服务条款风险

- **Edge TTS**：通过非官方客户端调用微软 Edge 朗读服务，无 SLA，条款未明确允许商用/服务端批量使用，且需要外网。PoC 可用；生产应替换为有合同的 TTS（如 CosyVoice 自托管或云 TTS API），并用 `rtc_bench.py --interrupt-rounds` 复测打断。
- **云 LLM/VLM**（DashScope 等）：需遵守服务商数据处理条款；视觉帧属于个人数据，上传前必须有用户授权（已在协议层强制）。
- **Codex CLI 后端**（`DA_LLM_PROVIDER=codex`）：消耗的是开发者个人 ChatGPT/Codex 订阅（或 `CODEX_API_KEY`）的额度，受 OpenAI 使用条款与速率限制约束。仅限单人原型验证，**不得用作产品后端或对外多用户服务**；对话与已授权的视觉帧会发送给 OpenAI。详见 [ADR-0007](decisions/0007-codex-cli-prototype-llm.md)。

## 合规提醒

- 禁止默认启用真人形象/声音克隆；任何定制形象需书面授权。
- 不默认保存原始摄像头画面与语音；编排器帧缓存仅在内存且有 TTL。
