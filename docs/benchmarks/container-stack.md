# 容器化服务栈：构建与端到端复测

- 日期：2026-11-20；整理数据：[data/container-stack.json](data/container-stack.json)
- 目的：验证 [ADR-0009](../decisions/0009-oac-container-image.md) 的镜像可在 RTX 5090 上运行，并与原生 [P1 基线](p1-liteavatar-baseline.md) 对比。
- 栈：`scripts/compose_up.sh` 启动的 `da-orchestrator` + `da-oac`（LiteAvatar，GPU0），`network_mode: host`。TTS 为 Edge TTS（公网），客户端是本机 `rtc_bench.py`（127.0.0.1，无 TURN）。

## 1. 镜像

| 镜像 | 大小 | 说明 |
| --- | --- | --- |
| `da-oac:dev` | 9.95 GB | `nvidia/cuda:12.8.0-base-ubuntu24.04` + Python 3.11.15 + 184 个带哈希锁定的包。主要体积：nvidia 4.3 GB、torch 1.7 GB、onnxruntime 0.79 GB、triton 0.55 GB |
| `da-orchestrator:dev` | 163 MB | `runtime` target，mock / OpenAI 兼容后端 |
| `da-orchestrator:dev-codex` | 607 MB | `codex` target，多含 `codex-cli 0.171.0`（musl 静态二进制） |

- 首次构建 OAC 镜像用时 3 分 01 秒，其中下载与准备 184 个包约 2 分钟。构建上下文 47.7 MB。依赖层缓存命中后，只改适配层代码时重建仅需数秒。
- 容器内检查：
  - torch 2.8.0+cu128，`cuda.is_available()` 为 True，算力 (12, 0)，cuDNN 91002，矩阵乘正常；
  - onnxruntime-gpu 1.20.2 用 `CUDAExecutionProvider` 加载 LiteAvatar `model_1.onnx`。
- 启动：模型与形象已在挂载目录中时，`initconfig` 约 15 s 后返回 200。首次启动需从 ModelScope 下载模型，容器内的这一耗时未测。

## 2. 端到端（mock LLM，3 轮对话 + 3 轮打断 + 手势 + 视觉）

| 指标 | 容器 P50 / P95 | 原生 P1 P50 / P95 | 备注 |
| --- | --- | --- | --- |
| first_audio（ms） | 2277 / 2398（n=3，最小 1537） | 1339 / 1700（n=10） | 见下文解读 |
| first_text（ms） | 90 / 459 | 70 / 98 | 459 ms 出现在会话第一轮 |
| 编排器首 token（ms，mock） | 30 / 31 | 30 / 31 | |
| interrupt_to_silence（ms） | 234 / 246（n=3） | 244 / 290 | |
| interrupt_ack（ms） | 1.0 / 1.4 | 1.5 / 3.8 | |
| speech_fps | 25.0 / 25.9 | 25.0 / 25.1 | |
| 视频帧间隔（ms，2253 帧） | 40.3 / 66.3 | 40.3 / 67.9 | 输出 890×1920 |

- 连接：创建会话 9.2 ms；信令 5149 ms；至首帧视频 6139 ms（原生为 5810 ms）。
- 打断：3 轮中 1 轮 `resumed` 为 80 ms，其余为 0。原生修复后的 18 轮中也出现过一次 80 ms 残余，属同一偶发现象。
- 手势：`perception.gesture` → 触发 1.9 ms；手势 → 首音 1568 ms。视觉问答（mock VLM，按需取帧）首音 2023 ms。
- 显存：GPU0 整卡占用 4867–5065 MiB，与原生相同；利用率均值 1.4%。GPU1 未被使用。
- 会话结束后已删除，无失败轮次。

## 3. 端到端（Codex LLM，单轮）

编排器换成 `da-orchestrator:dev-codex`，挂载宿主机 `~/.codex` 登录态。不测打断、手势和视觉，以节省账号额度。

| 指标 | 结果（n=1） |
| --- | --- |
| 编排器首 token | 6025 ms |
| first_text | 6081 ms |
| first_audio | 8164 ms |
| 至首帧视频 | 5813 ms |
| speech_fps | 25.0 |

回复为简短的中文自我介绍。首 token 与原生 Codex 冒烟测试（P50 4.8 s / P95 7.0 s，见[基准](codex-llm-smoke.md)）在同一量级，单个样本不足以比较容器与原生的差异。

## 4. 修复密钥日志泄露后的复测（mock，1 + 1 轮）

修复 `DA_INTERNAL_LLM_KEY` 被 OAC 写入日志的问题并轮换该密钥后，重建镜像再跑一次：first_audio 2346 ms，interrupt_to_silence 277 ms，`resumed` 为 0，无失败轮次。两个容器日志中命中的密钥数为 0。

## 解读与限制

- **功能**：容器内 GPU 推理、WebRTC 媒体、打断、手势触发、按需视觉、Codex 后端均已跑通，显存与帧率和原生一致。
- **first_audio 偏高**：容器的 P50 比原生高约 0.9 s，但只有 3 个样本，最小值 1537 ms 落在原生区间附近。编排器首 token（30 ms）与 first_text 和原生持平，差异出现在 Edge TTS 合成首句这一段，而 Edge TTS 是公网服务，时延波动大。目前**不能**把差异归因于容器。需要在同一时段做原生与容器各 10 轮以上的交替对比才能下结论（未做）。
- 打断 P95 246 ms 只有 3 个样本，不能证明稳定低于 300 ms。
- 本机回环；跨机器 WebRTC、TURN、多会话、长时间稳定性均未测。
