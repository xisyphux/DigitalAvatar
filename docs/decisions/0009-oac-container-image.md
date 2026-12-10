# ADR-0009：自建 OAC 容器镜像，依赖由已验证的原生 venv 生成哈希锁

- 状态：已采纳（单机 2×RTX 5090 上构建并跑通端到端，见[容器化基准](../benchmarks/container-stack.md)）

## 背景

[ADR-0004](0004-native-oac-first-host-network.md) 先用原生 venv 验证了 OAC（torch 2.8.0+cu128，sm_120），并计划用上游 Dockerfile 做容器化。开发者希望服务运行在容器中。实际构建时发现：

- 上游 Dockerfile 面向全部处理器，例如 `install.py --all`。本项目只用 LiteAvatar + SenseVoice + Edge TTS + Silero VAD，安装全部处理器会拉入大量无关依赖。而且上游 Dockerfile 每次构建都重新解析版本，结果可能与已验证的原生环境不同。
- `nvidia/cuda:*-base` 镜像不含 CUDA 运行库，宿主机上的 `/usr/local/cuda-12.8` 掩盖了这个问题。onnxruntime-gpu 的 CUDA EP 找不到 `libcublasLt.so.12` 时，会**静默退回 CPU**；只有先 import torch 时才碰巧能加载。
- 上游 SenseVoice 处理器无条件把用户语音写到 `<项目>/dump_talk_audio.pcm`。
- 本项目的 OAC 桥接 LLM 配置中，`api_key` 会被上游 `handler_manager` 以 `f"{config}"` 写进日志，导致 `DA_INTERNAL_LLM_KEY` 泄露。原生运行时已存在这个问题，由容器日志密钥扫描发现。

## 决策

- **依赖**：`scripts/oac_lock_requirements.sh` 冻结已通过 P1 的原生 venv（184 个包，`uv pip check` 通过），生成带哈希的 `deploy/docker/oac/requirements.lock.txt`。镜像中用 `uv pip install --require-hashes --no-deps` 安装，保证与原生 PoC 的包集合一致。
- **镜像**（`deploy/docker/oac.Dockerfile`）：
  - 基础镜像 `nvidia/cuda:12.8.0-base-ubuntu24.04` 和 uv 镜像都按 digest 固定；Python 3.11.15 由 uv 安装。
  - OAC 源码取 `third_party/LOCK.json` 锁定的 commit；`da_bridge` 处理器直接打进镜像，不再卷挂载。
  - `LD_LIBRARY_PATH` 指向 torch 自带的 nvidia wheel 库目录，并在构建期用 `ldd` 检查 ORT CUDA EP 没有未解析的库，有则构建失败。
  - `dump_talk_audio.pcm` 指向 `/dev/null`。
  - 以非 root 用户运行，UID/GID 通过构建参数与宿主数据目录的属主对齐。
  - 健康检查使用 `initconfig` 接口。
- **数据不进镜像**：模型、形象素材、LiteAvatar 权重、TLS 证书、渲染后的配置和密钥都由 Compose 挂载。OAC 容器只获得 `DA_INTERNAL_LLM_KEY`。
- **编排器镜像**分两个 target：
  - `runtime`：mock / OpenAI 兼容后端；
  - `codex`：在 `runtime` 基础上加入 npm 包中的 Codex musl 静态二进制，按 sha256 校验，不需要 Node。
  - `compose_up.sh` 在 `DA_*_PROVIDER=codex` 时自动叠加 `deploy/docker-compose.codex.yml`，以宿主用户身份运行，并**读写挂载**宿主机 `~/.codex`。之所以读写挂载而不是复制一份：Codex 会刷新 token 并写入状态，副本与宿主 CLI 会互相使对方的 refresh token 失效。
- **修复密钥泄露**：桥接配置的 `api_key` 声明为 `Field(..., repr=False)`，并轮换已泄露的开发密钥。
- 网络沿用 ADR-0004 的 `network_mode: host`；GPU 通过 Compose `device_ids` 绑定。容器内显卡索引会被重映射为 0，因此不在容器内设置 `CUDA_VISIBLE_DEVICES`。

## 后果

- 容器与原生 PoC 使用相同的依赖集合；更换 OAC 版本或处理器后，必须先在原生环境验证，再重新生成锁文件。
- OAC 镜像约 9.95 GB，大部分是 CUDA/cuDNN wheel 与 torch；首次构建约 3 分钟。只改适配层代码时，重建仅需数秒。
- 锁文件取自 x86_64 原生环境，不支持 arm64。
- `~/.codex` 等同账号密码，容器对其有写权限；这只适合单人原型，生产环境应换成 API Key 等服务端凭据（ADR-0007）。

## 备选方案

- **直接使用上游 Dockerfile**：依赖面大，且每次构建重新解析版本，与已验证的环境不一致。
- **基础镜像改用 `nvidia/cuda:*-cudnn-runtime`**：镜像中会同时存在系统 CUDA 和 wheel 两套库，体积更大，且版本可能与 torch 自带的不一致。
- **把 Codex 登录态复制进容器或镜像**：存在凭据泄露风险，且 refresh token 会冲突。

## 更新：FlashHead 镜像 target

`oac.Dockerfile` 现有两个最终 target，均基于同一个 `oac-base` 构建：

- `runtime`：LiteAvatar 路线，镜像 `da-oac:dev`。
- `flashhead`：镜像 `da-oac:flashhead-dev`，由 `deploy/docker-compose.flashhead.yml` 选择。在 base 之上：
  - 用 `requirements.flashhead.lock.txt` 按哈希安装 FlashHead 所需的额外依赖，FlashAttention wheel 取自 `third_party/wheels`；
  - 打入 SoulX-FlashHead 推理代码、Ditto `core/`，以及 LivePortrait 的 `src/modules` 与 `src/utils`。

两个 target 的模型权重都由 Compose 挂载，不打进镜像。照片角色的设计见 [ADR-0010](0010-flashhead-photo-avatar-ditto.md)。
