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
| React / Vite / Tauri / ajv | 见 `package-lock.json` | MIT / MIT / MIT 或 Apache-2.0 / MIT | 桌面端 | |
| coturn（可选） | 官方镜像 | BSD-3-Clause | TURN | |
| vLLM（可选，未启用） | 官方镜像 | Apache-2.0 | 本地 LLM | 未下载模型 |

## 模型与素材

| 名称 | 来源 | 许可 | 状态 |
| --- | --- | --- | --- |
| SenseVoiceSmall（`iic/SenseVoiceSmall`） | ModelScope | 模型卡标注 Apache License 2.0 | 已下载（约 0.9 GB） |
| LiteAvatar 权重与示例形象 `20250408/sample_data` | ModelScope（OAC 下载脚本） | **待核验**：需确认形象素材的肖像与商用授权 | 已下载，仅用于 PoC |
| MediaPipe `.task` 模型 | Google | Apache-2.0（以模型卡为准） | 客户端运行时下载 |
| 本地 LLM（可选） | — | 视所选模型 | 未下载 |

## 在线服务条款风险

- **Edge TTS**：通过非官方客户端调用微软 Edge 朗读服务，无 SLA，条款未明确允许商用/服务端批量使用，且需要外网。PoC 可用；生产应替换为有合同的 TTS（如 CosyVoice 自托管或云 TTS API），并用 `rtc_bench.py --interrupt-rounds` 复测打断。
- **云 LLM/VLM**（DashScope 等）：需遵守服务商数据处理条款；视觉帧属于个人数据，上传前必须有用户授权（已在协议层强制）。

## 合规提醒

- 禁止默认启用真人形象/声音克隆；任何定制形象需书面授权。
- 不默认保存原始摄像头画面与语音；编排器帧缓存仅在内存且有 TTL。
